"""Audio processing module for the AgentOS voice pipeline.

Provides echo cancellation, noise suppression, and voice activity detection
as composable processing stages. Each stage can operate independently.

Audio format: 16kHz, 16-bit signed LE, mono (matching audio-brokerd).

Echo cancellation and noise suppression use SpeexDSP via ctypes.
Voice activity detection uses webrtcvad.
"""

import ctypes
import ctypes.util
import logging
import struct
import time

logger = logging.getLogger('audio-processor')

# Audio constants (must match audio-brokerd)
SAMPLE_RATE = 16000
FRAME_DURATION_MS = 20       # 20ms frames for VAD (webrtcvad requirement)
FRAME_SAMPLES = SAMPLE_RATE * FRAME_DURATION_MS // 1000  # 320 samples
FRAME_BYTES = FRAME_SAMPLES * 2  # 640 bytes per frame (16-bit)


# ── SpeexDSP ctypes bindings ─────────────────────────────────────────

def _load_speexdsp():
    """Load libspeexdsp via ctypes. Returns (lib, available)."""
    try:
        path = ctypes.util.find_library('speexdsp')
        if path is None:
            # Try direct path on Yocto
            for p in ['/usr/lib/libspeexdsp.so', '/usr/lib/libspeexdsp.so.1']:
                try:
                    lib = ctypes.CDLL(p)
                    logger.info('loaded speexdsp from %s', p)
                    return lib, True
                except OSError:
                    continue
            logger.warning('speexdsp not found, AEC/NS disabled')
            return None, False
        lib = ctypes.CDLL(path)
        logger.info('loaded speexdsp from %s', path)
        return lib, True
    except Exception as e:
        logger.warning('cannot load speexdsp: %s', e)
        return None, False


_speexdsp, _speexdsp_available = _load_speexdsp()


class EchoCanceller:
    """Acoustic Echo Cancellation using SpeexDSP.

    Removes speaker audio (far-end) from the microphone signal (near-end)
    to prevent feedback loops during voice conversations.

    When SpeexDSP is unavailable or when the audio device handles AEC
    (e.g., some BLE headsets), falls back to passthrough mode.
    """

    def __init__(self, frame_size=FRAME_SAMPLES, filter_length=None,
                 enabled=True):
        """
        Args:
            frame_size: samples per frame (default: 320 = 20ms @ 16kHz)
            filter_length: echo tail length in samples (default: 4800 = 300ms)
            enabled: set False to force passthrough (e.g., BLE headset AEC)
        """
        self.frame_size = frame_size
        self.filter_length = filter_length or (SAMPLE_RATE * 300 // 1000)
        self._enabled = enabled and _speexdsp_available
        self._state = None

        if self._enabled:
            try:
                self._init_speexdsp()
            except Exception as e:
                logger.warning('AEC init failed: %s, using passthrough', e)
                self._enabled = False

    def _init_speexdsp(self):
        """Initialize SpeexDSP echo cancellation state."""
        # speex_echo_state_init(frame_size, filter_length)
        _speexdsp.speex_echo_state_init.restype = ctypes.c_void_p
        _speexdsp.speex_echo_state_init.argtypes = [
            ctypes.c_int, ctypes.c_int]

        self._state = _speexdsp.speex_echo_state_init(
            self.frame_size, self.filter_length)

        if not self._state:
            raise RuntimeError('speex_echo_state_init returned NULL')

        # Set sample rate
        rate = ctypes.c_int(SAMPLE_RATE)
        SPEEX_ECHO_SET_SAMPLING_RATE = 24
        _speexdsp.speex_echo_ctl(
            ctypes.c_void_p(self._state),
            ctypes.c_int(SPEEX_ECHO_SET_SAMPLING_RATE),
            ctypes.byref(rate))

        logger.info('AEC initialized (frame=%d, filter=%d)',
                     self.frame_size, self.filter_length)

    def process(self, mic_frame, speaker_frame=None):
        """Process a frame of audio, cancelling echo.

        Args:
            mic_frame: bytes, near-end (microphone) audio
            speaker_frame: bytes, far-end (speaker) audio. If None, passthrough.

        Returns:
            bytes: echo-cancelled audio frame
        """
        if not self._enabled or speaker_frame is None or not self._state:
            return mic_frame

        out = ctypes.create_string_buffer(len(mic_frame))
        _speexdsp.speex_echo_cancellation(
            ctypes.c_void_p(self._state),
            mic_frame, speaker_frame, out)
        return out.raw

    def reset(self):
        """Reset the echo canceller state."""
        if self._state:
            _speexdsp.speex_echo_state_reset(ctypes.c_void_p(self._state))

    def destroy(self):
        """Free SpeexDSP resources."""
        if self._state:
            _speexdsp.speex_echo_state_destroy(ctypes.c_void_p(self._state))
            self._state = None

    def __del__(self):
        self.destroy()


class NoiseSuppressor:
    """SpeexDSP preprocessor for denoise and automatic gain control."""

    def __init__(self, frame_size=FRAME_SAMPLES, noise_suppress_db=-25,
                 denoise_enabled=True, agc_enabled=True, agc_level=16000,
                 enabled=True):
        """
        Args:
            frame_size: samples per frame
            noise_suppress_db: suppression level in dB (more negative = more)
            denoise_enabled: enable noise suppression
            agc_enabled: enable automatic gain control
            agc_level: AGC target level (0-32768, default 16000 ~= -6dB)
            enabled: set False to force passthrough
        """
        self.frame_size = frame_size
        self._noise_suppress_db = noise_suppress_db
        self._denoise_enabled = denoise_enabled
        self._agc_enabled = agc_enabled
        self._agc_level = agc_level
        self._enabled = (
            enabled and _speexdsp_available and
            (self._denoise_enabled or self._agc_enabled))
        self._state = None

        if self._enabled:
            try:
                self._init_speexdsp()
            except Exception as e:
                logger.warning('NS init failed: %s, using passthrough', e)
                self._enabled = False

    def _init_speexdsp(self):
        """Initialize SpeexDSP preprocessor state."""
        _speexdsp.speex_preprocess_state_init.restype = ctypes.c_void_p
        _speexdsp.speex_preprocess_state_init.argtypes = [
            ctypes.c_int, ctypes.c_int]

        self._state = _speexdsp.speex_preprocess_state_init(
            self.frame_size, SAMPLE_RATE)

        if not self._state:
            raise RuntimeError('speex_preprocess_state_init returned NULL')

        # Enable or disable noise suppression explicitly.
        SPEEX_PREPROCESS_SET_DENOISE = 0
        val = ctypes.c_int(1 if self._denoise_enabled else 0)
        _speexdsp.speex_preprocess_ctl(
            ctypes.c_void_p(self._state),
            ctypes.c_int(SPEEX_PREPROCESS_SET_DENOISE),
            ctypes.byref(val))

        if self._denoise_enabled:
            SPEEX_PREPROCESS_SET_NOISE_SUPPRESS = 2
            val = ctypes.c_int(self._noise_suppress_db)
            _speexdsp.speex_preprocess_ctl(
                ctypes.c_void_p(self._state),
                ctypes.c_int(SPEEX_PREPROCESS_SET_NOISE_SUPPRESS),
                ctypes.byref(val))

        # Enable AGC (automatic gain control)
        if self._agc_enabled:
            SPEEX_PREPROCESS_SET_AGC = 6
            val = ctypes.c_int(1)
            _speexdsp.speex_preprocess_ctl(
                ctypes.c_void_p(self._state),
                ctypes.c_int(SPEEX_PREPROCESS_SET_AGC),
                ctypes.byref(val))

            SPEEX_PREPROCESS_SET_AGC_LEVEL = 8
            val = ctypes.c_float(float(self._agc_level))
            _speexdsp.speex_preprocess_ctl(
                ctypes.c_void_p(self._state),
                ctypes.c_int(SPEEX_PREPROCESS_SET_AGC_LEVEL),
                ctypes.byref(val))

        logger.info(
            'preprocessor initialized '
            '(frame=%d, denoise=%s, suppress=%ddB, agc=%s, agc_level=%d)',
            self.frame_size,
            'on' if self._denoise_enabled else 'off',
            self._noise_suppress_db,
            'on' if self._agc_enabled else 'off',
            self._agc_level)

    def process(self, frame):
        """Process a frame of audio, suppressing noise.

        Args:
            frame: bytes, raw PCM audio frame

        Returns:
            bytes: noise-suppressed audio frame
        """
        if not self._enabled or not self._state:
            return frame

        # speex_preprocess_run operates in-place on a short* buffer
        buf = ctypes.create_string_buffer(frame)
        _speexdsp.speex_preprocess_run(
            ctypes.c_void_p(self._state), buf)
        return buf.raw

    def destroy(self):
        """Free SpeexDSP resources."""
        if self._state:
            _speexdsp.speex_preprocess_state_destroy(
                ctypes.c_void_p(self._state))
            self._state = None

    def __del__(self):
        self.destroy()


class VoiceActivityDetector:
    """Voice Activity Detection using WebRTC VAD.

    Classifies audio frames as speech or non-speech. Implements a state
    machine to detect utterance boundaries (start and end of speech).

    State machine:
      SILENCE → SPEECH_PENDING → SPEECH → SILENCE_PENDING → SILENCE
      (avoids rapid toggling with padding frames)
    """

    # States
    SILENCE = 'silence'
    SPEECH_PENDING = 'speech_pending'
    SPEECH = 'speech'
    SILENCE_PENDING = 'silence_pending'

    def __init__(self, aggressiveness=2, speech_pad_frames=8,
                 silence_pad_frames=15):
        """
        Args:
            aggressiveness: webrtcvad aggressiveness (0-3).
                0 = least aggressive (more false positives, fewer misses)
                3 = most aggressive (fewer false positives, more misses)
            speech_pad_frames: number of consecutive speech frames to
                confirm speech onset (default: 8 = 160ms)
            silence_pad_frames: number of consecutive silence frames to
                confirm speech end (default: 15 = 300ms)
        """
        self._aggressiveness = aggressiveness
        self._speech_pad = speech_pad_frames
        self._silence_pad = silence_pad_frames
        self._available = False

        try:
            import webrtcvad
            self._vad = webrtcvad.Vad(aggressiveness)
            self._available = True
            logger.info('VAD initialized (aggressiveness=%d)', aggressiveness)
        except ImportError:
            logger.warning('webrtcvad not available, VAD disabled')
            self._vad = None

        self.reset()

    def reset(self):
        """Reset the state machine."""
        self._state = self.SILENCE
        self._counter = 0
        self._utterance_start = None
        self._frames_buffered = 0

    @property
    def state(self):
        return self._state

    @property
    def is_speaking(self):
        return self._state in (self.SPEECH, self.SILENCE_PENDING)

    def process_frame(self, frame):
        """Process a single audio frame through the VAD.

        Args:
            frame: bytes, exactly FRAME_BYTES (640) bytes of 16kHz 16-bit PCM

        Returns:
            dict with keys:
                is_speech: bool, whether this frame contains speech
                event: str or None, one of:
                    'utterance_start' — speech onset detected
                    'utterance_end' — speech offset detected (silence confirmed)
                    None — no state change
                state: str, current state machine state
        """
        if not self._available or len(frame) != FRAME_BYTES:
            return {'is_speech': False, 'event': None, 'state': self._state}

        is_speech = self._vad.is_speech(frame, SAMPLE_RATE)
        event = None

        if self._state == self.SILENCE:
            if is_speech:
                self._counter = 1
                self._state = self.SPEECH_PENDING
        elif self._state == self.SPEECH_PENDING:
            if is_speech:
                self._counter += 1
                if self._counter >= self._speech_pad:
                    self._state = self.SPEECH
                    self._utterance_start = time.monotonic()
                    event = 'utterance_start'
            else:
                self._state = self.SILENCE
                self._counter = 0
        elif self._state == self.SPEECH:
            if not is_speech:
                self._counter = 1
                self._state = self.SILENCE_PENDING
        elif self._state == self.SILENCE_PENDING:
            if not is_speech:
                self._counter += 1
                if self._counter >= self._silence_pad:
                    self._state = self.SILENCE
                    event = 'utterance_end'
                    self._counter = 0
            else:
                self._state = self.SPEECH
                self._counter = 0

        return {
            'is_speech': is_speech,
            'event': event,
            'state': self._state,
        }


class AudioPipeline:
    """Composable audio processing pipeline.

    Chains AEC → NS → VAD. Each stage can be enabled/disabled independently.
    Input: raw PCM frames from audio-brokerd capture socket.
    Output: processed frames + VAD events.
    """

    def __init__(self, aec_enabled=True, ns_enabled=True, agc_enabled=True,
                 vad_enabled=True, vad_aggressiveness=2,
                 silence_pad_frames=50):
        self.aec = EchoCanceller(enabled=aec_enabled)
        self.ns = NoiseSuppressor(
            denoise_enabled=ns_enabled,
            agc_enabled=agc_enabled)
        self.vad = VoiceActivityDetector(
            aggressiveness=vad_aggressiveness,
            silence_pad_frames=silence_pad_frames)

        self._frames_processed = 0
        self._speech_frames = 0

    def process_frame(self, mic_frame, speaker_frame=None):
        """Process a single frame through the full pipeline.

        Args:
            mic_frame: bytes, raw PCM from microphone
            speaker_frame: bytes or None, playback audio for echo cancellation

        Returns:
            dict with keys:
                audio: bytes, processed audio frame
                vad: dict from VoiceActivityDetector.process_frame()
        """
        # Stage 1: Echo cancellation
        frame = self.aec.process(mic_frame, speaker_frame)

        # Stage 2: Noise suppression
        frame = self.ns.process(frame)

        # Stage 3: Voice activity detection
        vad_result = self.vad.process_frame(frame)

        self._frames_processed += 1
        if vad_result.get('is_speech'):
            self._speech_frames += 1

        return {
            'audio': frame,
            'vad': vad_result,
        }

    def reset(self):
        """Reset all stages."""
        self.aec.reset()
        self.vad.reset()
        self._frames_processed = 0
        self._speech_frames = 0

    def get_stats(self):
        """Return processing statistics."""
        return {
            'frames_processed': self._frames_processed,
            'speech_frames': self._speech_frames,
            'speech_ratio': (self._speech_frames / max(1, self._frames_processed)),
            'vad_state': self.vad.state,
        }

    def destroy(self):
        """Clean up resources."""
        self.aec.destroy()
        self.ns.destroy()
