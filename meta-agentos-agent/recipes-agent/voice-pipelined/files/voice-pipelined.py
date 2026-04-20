#!/usr/bin/env python3
"""voice-pipelined -- Voice pipeline orchestrator for AgentOS.

Orchestrates the full voice pipeline:
  capture → AEC → NS → VAD → ASR → LLM → TTS → playback

Does NOT own hardware — audio-brokerd handles all device management.
This service reads from audio-brokerd's capture socket, processes audio
through the pipeline stages, and writes to the playback socket.

Phase 6B: capture → AEC → NS → VAD, emits UtteranceDetected signals.
Phase 6E: complete pipeline with ASR → LLM → TTS → playback.

D-Bus interface: org.agentos.VoicePipelined
  Methods:
    Health()         → (status, details, uptime)
    StartListening() → bool (begin capture + VAD)
    StopListening()  → bool (stop capture)
    PushToTalk()     → bool (start capture + VAD, manual trigger)
    Release()        → bool (stop capture, trigger ASR→LLM→TTS)
    Cancel()         → bool (abort, return to IDLE)
    GetState()       → JSON pipeline state
    GetStats()       → JSON latency/counts
  Signals:
    UtteranceDetected(audio_path: s, duration_ms: i)
    StateChanged(new_state: s)
"""

import dbus
import dbus.service
import dbus.mainloop.glib
from gi.repository import GLib
import json
import math
import os
import socket
import struct
import tempfile
import threading
import time
import logging

logging.basicConfig(level=logging.INFO, format='%(name)s: %(message)s')
logger = logging.getLogger('voice-pipelined')

# Import audio processing module
# Installed to /usr/lib/python3/agentos/ by recipe, or same dir for dev
import sys
_script_dir = os.path.dirname(os.path.abspath(__file__))
for _p in ['/usr/lib/python3/agentos', _script_dir]:
    if _p not in sys.path:
        sys.path.insert(0, _p)
from audio_processor import AudioPipeline, FRAME_BYTES, SAMPLE_RATE

# Pipeline states
STATE_IDLE = 'idle'
STATE_LISTENING = 'listening'
STATE_PROCESSING = 'processing'
STATE_SPEAKING = 'speaking'

# Paths
AUDIO_SOCKET_DIR = '/run/agentos/audio'
CAPTURE_SOCKET = os.path.join(AUDIO_SOCKET_DIR, 'capture.sock')
PLAYBACK_SOCKET = os.path.join(AUDIO_SOCKET_DIR, 'playback.sock')
UTTERANCE_DIR = '/run/agentos/utterances'

# Limits
MAX_UTTERANCE_SECONDS = 30
MAX_UTTERANCE_BYTES = MAX_UTTERANCE_SECONDS * SAMPLE_RATE * 2


class VoicePipeline(dbus.service.Object):
    """D-Bus service for voice pipeline orchestration."""

    IFACE = 'org.agentos.VoicePipelined'

    def __init__(self, bus):
        self._start_time = time.monotonic()
        self._bus = bus
        self._bus_name = dbus.service.BusName(self.IFACE, bus)
        super().__init__(self._bus_name, '/org/agentos/VoicePipelined')

        self._state = STATE_IDLE
        self._pipeline = AudioPipeline(
            aec_enabled=True,
            ns_enabled=False,
            agc_enabled=True,
            vad_enabled=True,
            vad_aggressiveness=2,
        )

        # Capture thread state
        self._capture_thread = None
        self._capture_running = False

        # Utterance buffers (raw mic frames and processed frames for ASR)
        self._utterance_raw_buffer = bytearray()
        self._utterance_buffer = bytearray()
        self._utterance_start_time = None

        # Session for agent conversations (voice carries context)
        self._session_id = ''

        # Statistics
        self._stats = {
            'utterances_detected': 0,
            'conversations_completed': 0,
            'total_capture_seconds': 0.0,
            'total_speech_seconds': 0.0,
            'last_utterance_ms': 0,
            'last_asr_ms': 0,
            'last_llm_ms': 0,
            'last_tts_ms': 0,
            'last_total_ms': 0,
            'last_input_level': {},
        }

        # Ensure utterance temp directory
        os.makedirs(UTTERANCE_DIR, exist_ok=True)

        logger.info('registered on D-Bus')

    def _get_proxy(self, bus_name, obj_path):
        """Get a D-Bus proxy."""
        try:
            return self._bus.get_object(bus_name, obj_path)
        except dbus.DBusException:
            return None

    def _emit_audit(self, event_type, data):
        """Emit audit event to auditor."""
        try:
            proxy = self._get_proxy('org.agentos.Auditor',
                                      '/org/agentos/Auditor')
            if proxy:
                iface = dbus.Interface(proxy, 'org.agentos.Auditor')
                event = dict(data)
                event['event'] = event_type
                event['source'] = 'voice-pipelined'
                iface.LogEvent(json.dumps(event))
        except Exception:
            pass

    def _set_state(self, new_state):
        """Update pipeline state and emit signal."""
        if new_state != self._state:
            old = self._state
            self._state = new_state
            logger.info('state: %s -> %s', old, new_state)
            self.StateChanged(new_state)

    @staticmethod
    def _analyze_pcm16(data):
        """Summarize a signed 16-bit LE PCM buffer."""
        if not data:
            return {
                'samples': 0,
                'peak': 0,
                'rms': 0,
                'peak_dbfs': None,
                'rms_dbfs': None,
                'clipped_samples': 0,
                'clipped_pct': 0.0,
            }

        if len(data) % 2:
            data = data[:-1]
        sample_count = len(data) // 2
        if sample_count <= 0:
            return {
                'samples': 0,
                'peak': 0,
                'rms': 0,
                'peak_dbfs': None,
                'rms_dbfs': None,
                'clipped_samples': 0,
                'clipped_pct': 0.0,
            }

        samples = struct.unpack('<%dh' % sample_count, data)
        abs_samples = [abs(s) for s in samples]
        peak = max(abs_samples)
        rms = math.sqrt(sum(s * s for s in samples) / sample_count)
        clipped_samples = sum(1 for s in abs_samples if s >= 32760)

        def _to_dbfs(level):
            if level <= 0:
                return None
            return round(20.0 * math.log10(level / 32767.0), 1)

        return {
            'samples': sample_count,
            'peak': peak,
            'rms': int(rms),
            'peak_dbfs': _to_dbfs(peak),
            'rms_dbfs': _to_dbfs(rms),
            'clipped_samples': clipped_samples,
            'clipped_pct': round((clipped_samples / sample_count) * 100.0, 2),
        }

    @classmethod
    def _summarize_levels(cls, raw_audio, processed_audio):
        """Compute utterance-level diagnostics for raw and processed audio."""
        raw = cls._analyze_pcm16(raw_audio)
        processed = cls._analyze_pcm16(processed_audio)

        gain_delta_db = None
        if (raw.get('rms_dbfs') is not None and
                processed.get('rms_dbfs') is not None):
            gain_delta_db = round(
                processed['rms_dbfs'] - raw['rms_dbfs'], 1)

        too_quiet = False
        if processed.get('samples', 0) > 0:
            peak_dbfs = processed.get('peak_dbfs')
            rms_dbfs = processed.get('rms_dbfs')
            too_quiet = (
                (peak_dbfs is not None and peak_dbfs <= -28.0) or
                (rms_dbfs is not None and rms_dbfs <= -38.0))

        clipping = processed.get('clipped_pct', 0.0) >= 1.0

        return {
            'raw': raw,
            'processed': processed,
            'gain_delta_db': gain_delta_db,
            'too_quiet': too_quiet,
            'clipping': clipping,
        }

    @staticmethod
    def _fmt_dbfs(value):
        """Format a dBFS value for logs."""
        if value is None:
            return 'n/a'
        return '%.1fdBFS' % value

    # ── Audio capture loop ────────────────────────────────────

    def _start_capture(self):
        """Start audio capture via audio-brokerd and process through pipeline."""
        if self._capture_running:
            return False

        # Tell audio-brokerd to start capture
        proxy = self._get_proxy('org.agentos.AudioBrokerd',
                                  '/org/agentos/AudioBrokerd')
        if proxy is None:
            logger.error('audio-brokerd unavailable')
            return False

        iface = dbus.Interface(proxy, 'org.agentos.AudioBrokerd')
        success, error = iface.StartCapture(CAPTURE_SOCKET)
        if not success:
            logger.error('StartCapture failed: %s', error)
            return False

        self._capture_running = True
        self._pipeline.reset()
        self._utterance_raw_buffer = bytearray()
        self._utterance_buffer = bytearray()
        self._utterance_start_time = None

        self._capture_thread = threading.Thread(
            target=self._capture_loop, daemon=True)
        self._capture_thread.start()
        return True

    def _stop_capture(self):
        """Stop audio capture."""
        self._capture_running = False

        # Tell audio-brokerd to stop
        try:
            proxy = self._get_proxy('org.agentos.AudioBrokerd',
                                      '/org/agentos/AudioBrokerd')
            if proxy:
                iface = dbus.Interface(proxy, 'org.agentos.AudioBrokerd')
                iface.StopCapture()
        except Exception:
            pass

        if self._capture_thread:
            self._capture_thread.join(timeout=5)
            self._capture_thread = None

    def _capture_loop(self):
        """Read audio from capture socket, process through pipeline."""
        # Brief delay to let audio-brokerd set up the socket
        time.sleep(0.2)

        sock = None
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(5)
            sock.connect(CAPTURE_SOCKET)
            logger.info('connected to capture socket')

            buf = b''
            capture_start = time.monotonic()

            while self._capture_running:
                try:
                    data = sock.recv(FRAME_BYTES * 4)
                except socket.timeout:
                    continue
                except (ConnectionError, OSError):
                    break
                if not data:
                    break

                buf += data

                # Process complete frames
                while len(buf) >= FRAME_BYTES:
                    frame = buf[:FRAME_BYTES]
                    buf = buf[FRAME_BYTES:]

                    result = self._pipeline.process_frame(frame)
                    vad = result['vad']

                    if vad.get('event') == 'utterance_start':
                        self._utterance_start_time = time.monotonic()
                        self._utterance_raw_buffer = bytearray()
                        self._utterance_buffer = bytearray()
                        logger.info('utterance start detected')

                    # Buffer speech audio
                    if self._pipeline.vad.is_speaking:
                        self._utterance_raw_buffer.extend(frame)
                        self._utterance_buffer.extend(result['audio'])
                        # Safety limit
                        if len(self._utterance_buffer) > MAX_UTTERANCE_BYTES:
                            logger.warning('utterance too long, forcing end')
                            self._handle_utterance_end()

                    if vad.get('event') == 'utterance_end':
                        self._handle_utterance_end()

            # Update stats
            self._stats['total_capture_seconds'] += (
                time.monotonic() - capture_start)

        except Exception as e:
            logger.error('capture loop error: %s', e)
        finally:
            if sock:
                try:
                    sock.close()
                except Exception:
                    pass
            logger.info('capture loop ended')

    def _handle_utterance_end(self):
        """Handle end of an utterance: save audio, emit signal."""
        if not self._utterance_buffer:
            return

        duration_ms = int(len(self._utterance_buffer) / (SAMPLE_RATE * 2) * 1000)

        if duration_ms < 200:
            # Too short, likely noise
            logger.info('utterance too short (%dms), discarding', duration_ms)
            self._utterance_raw_buffer = bytearray()
            self._utterance_buffer = bytearray()
            return

        levels = self._summarize_levels(
            self._utterance_raw_buffer,
            self._utterance_buffer)
        self._stats['last_input_level'] = levels

        # Save utterance to temp file
        audio_path = os.path.join(
            UTTERANCE_DIR,
            'utt_%d.raw' % int(time.time() * 1000))
        try:
            with open(audio_path, 'wb') as f:
                f.write(self._utterance_buffer)
        except OSError as e:
            logger.error('cannot save utterance: %s', e)
            self._utterance_buffer = bytearray()
            return

        self._stats['utterances_detected'] += 1
        self._stats['total_speech_seconds'] += duration_ms / 1000.0
        self._stats['last_utterance_ms'] = duration_ms

        logger.info('utterance detected: %dms, saved to %s',
                     duration_ms, audio_path)
        logger.info(
            'utterance level: raw rms=%s peak=%s | proc rms=%s peak=%s '
            'gain=%s clip=%.2f%%',
            self._fmt_dbfs(levels['raw']['rms_dbfs']),
            self._fmt_dbfs(levels['raw']['peak_dbfs']),
            self._fmt_dbfs(levels['processed']['rms_dbfs']),
            self._fmt_dbfs(levels['processed']['peak_dbfs']),
            ('%.1fdB' % levels['gain_delta_db']
             if levels['gain_delta_db'] is not None else 'n/a'),
            levels['processed']['clipped_pct'])
        if levels['too_quiet']:
            logger.warning(
                'utterance level is low; ASR may miss words '
                '(proc rms=%s peak=%s)',
                self._fmt_dbfs(levels['processed']['rms_dbfs']),
                self._fmt_dbfs(levels['processed']['peak_dbfs']))
        if levels['clipping']:
            logger.warning(
                'utterance audio is clipping (proc clip=%.2f%%)',
                levels['processed']['clipped_pct'])

        self._emit_audit('voice.utterance.detected', {
            'duration_ms': duration_ms,
            'audio_path': audio_path,
            'bytes': len(self._utterance_buffer),
            'levels': levels,
        })

        # Emit D-Bus signal
        self.UtteranceDetected(audio_path, duration_ms)

        # Trigger full pipeline: ASR → LLM → TTS → playback
        # Run in a thread to not block the capture loop
        pipeline_thread = threading.Thread(
            target=self._process_utterance_full,
            args=(audio_path, duration_ms),
            daemon=True)
        pipeline_thread.start()

        # Clear buffer
        self._utterance_raw_buffer = bytearray()
        self._utterance_buffer = bytearray()
        self._utterance_start_time = None

    # ── Full pipeline: ASR → LLM → TTS → playback ────────

    def _process_utterance_full(self, audio_path, duration_ms):
        """Process a detected utterance through the full voice pipeline.

        1. ASR: speech-to-text via inference-routerd
        2. LLM: get agent response via agentd
        3. TTS: text-to-speech via inference-routerd
        4. Playback: send TTS audio to audio-brokerd
        """
        total_start = time.monotonic()
        tts_audio_path = ''

        try:
            # Use GLib.idle_add to update state from main thread
            GLib.idle_add(lambda: self._set_state(STATE_PROCESSING) or False)

            # ── Stage 1: ASR ──────────────────────────────────
            asr_start = time.monotonic()
            transcription = self._run_asr(audio_path)
            asr_ms = int((time.monotonic() - asr_start) * 1000)
            self._stats['last_asr_ms'] = asr_ms

            if not transcription:
                logger.warning('ASR returned empty transcription')
                GLib.idle_add(lambda: self._set_state(STATE_IDLE) or False)
                return

            logger.info('ASR (%dms): "%s"', asr_ms, transcription[:100])

            self._emit_audit('voice.asr.completed', {
                'transcription': transcription[:200],
                'audio_path': audio_path,
                'duration_ms': duration_ms,
                'asr_latency_ms': asr_ms,
            })

            # ── Stage 2: LLM ──────────────────────────────────
            llm_start = time.monotonic()
            response_text = self._run_llm(transcription)
            llm_ms = int((time.monotonic() - llm_start) * 1000)
            self._stats['last_llm_ms'] = llm_ms

            if not response_text:
                logger.warning('LLM returned empty response')
                GLib.idle_add(lambda: self._set_state(STATE_IDLE) or False)
                return

            logger.info('LLM (%dms): "%s"', llm_ms, response_text[:100])

            self._emit_audit('voice.llm.completed', {
                'input': transcription[:200],
                'response': response_text[:200],
                'llm_latency_ms': llm_ms,
            })

            # ── Stage 3: TTS ──────────────────────────────────
            tts_start = time.monotonic()
            tts_audio_path = self._run_tts(response_text)
            tts_ms = int((time.monotonic() - tts_start) * 1000)
            self._stats['last_tts_ms'] = tts_ms

            if not tts_audio_path:
                logger.warning('TTS returned no audio')
                GLib.idle_add(lambda: self._set_state(STATE_IDLE) or False)
                return

            logger.info('TTS (%dms): %s', tts_ms, tts_audio_path)

            # ── Stage 4: Playback ─────────────────────────────
            GLib.idle_add(lambda: self._set_state(STATE_SPEAKING) or False)

            playback_start = time.monotonic()
            self._playback_audio(tts_audio_path)
            playback_ms = int((time.monotonic() - playback_start) * 1000)

            total_ms = int((time.monotonic() - total_start) * 1000)
            self._stats['last_total_ms'] = total_ms
            self._stats['conversations_completed'] += 1

            logger.info('pipeline complete: ASR=%dms LLM=%dms TTS=%dms '
                        'play=%dms total=%dms',
                        asr_ms, llm_ms, tts_ms, playback_ms, total_ms)

            self._emit_audit('voice.pipeline.completed', {
                'asr_ms': asr_ms,
                'llm_ms': llm_ms,
                'tts_ms': tts_ms,
                'playback_ms': playback_ms,
                'total_ms': total_ms,
                'transcription': transcription[:200],
                'response': response_text[:200],
            })

        except Exception as e:
            logger.error('pipeline error: %s', e)
            self._emit_audit('voice.pipeline.error', {
                'error': str(e),
            })
        finally:
            GLib.idle_add(lambda: self._set_state(STATE_IDLE) or False)

            # Clean up temp files
            for path in [audio_path, tts_audio_path]:
                try:
                    if path and os.path.exists(path):
                        os.unlink(path)
                except OSError:
                    pass

    def _run_asr(self, audio_path):
        """Run ASR (speech-to-text) via inference-routerd.

        Args:
            audio_path: path to raw PCM audio file

        Returns:
            str: transcribed text, or empty string on failure
        """
        try:
            proxy = self._get_proxy('org.agentos.InferenceRouterd',
                                      '/org/agentos/InferenceRouterd')
            if proxy is None:
                logger.error('inference-routerd unavailable for ASR')
                return ''

            iface = dbus.Interface(proxy, 'org.agentos.InferenceRouterd')
            result_json = iface.Infer('asr', audio_path, '{}')
            result = json.loads(str(result_json))

            if result.get('status') == 'ok':
                return result.get('response', '').strip()
            else:
                logger.error('ASR failed: %s', result.get('error', 'unknown'))
                return ''
        except Exception as e:
            logger.error('ASR error: %s', e)
            return ''

    def _run_llm(self, text):
        """Run LLM via agentd.Chat for context-aware response.

        Uses the voice session to maintain conversation context.

        Args:
            text: user's transcribed speech

        Returns:
            str: LLM response text, or empty string on failure
        """
        try:
            proxy = self._get_proxy('org.agentos.Agentd',
                                      '/org/agentos/Agentd')
            if proxy is None:
                logger.error('agentd unavailable for LLM')
                return ''

            iface = dbus.Interface(proxy, 'org.agentos.Agentd')
            result_json = iface.Chat(self._session_id, text,
                                     timeout=120)
            result = json.loads(str(result_json))

            if result.get('error'):
                logger.error('LLM error: %s', result['error'])
                return ''

            # Capture session_id for conversation continuity
            if result.get('session_id'):
                self._session_id = result['session_id']

            return result.get('response', '').strip()
        except Exception as e:
            logger.error('LLM error: %s', e)
            return ''

    def _run_tts(self, text):
        """Run TTS (text-to-speech) via inference-routerd.

        Args:
            text: text to synthesize

        Returns:
            str: path to audio file, or empty string on failure
        """
        try:
            proxy = self._get_proxy('org.agentos.InferenceRouterd',
                                      '/org/agentos/InferenceRouterd')
            if proxy is None:
                logger.error('inference-routerd unavailable for TTS')
                return ''

            iface = dbus.Interface(proxy, 'org.agentos.InferenceRouterd')
            result_json = iface.Infer('tts', text, '{}')
            result = json.loads(str(result_json))

            if result.get('status') == 'ok':
                return result.get('output_path', result.get('response', ''))
            else:
                logger.error('TTS failed: %s', result.get('error', 'unknown'))
                return ''
        except Exception as e:
            logger.error('TTS error: %s', e)
            return ''

    def _playback_audio(self, audio_path):
        """Play audio file through audio-brokerd.

        Starts playback via audio-brokerd's socket interface,
        streams the audio file, then stops playback.
        """
        try:
            proxy = self._get_proxy('org.agentos.AudioBrokerd',
                                      '/org/agentos/AudioBrokerd')
            if proxy is None:
                logger.error('audio-brokerd unavailable for playback')
                return

            iface = dbus.Interface(proxy, 'org.agentos.AudioBrokerd')

            # Start playback
            success, error = iface.StartPlayback(PLAYBACK_SOCKET)
            if not success:
                logger.error('StartPlayback failed: %s', error)
                return

            # Brief delay for socket setup
            time.sleep(0.2)

            # Connect to playback socket and stream audio
            sock = None
            try:
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                sock.settimeout(5)
                sock.connect(PLAYBACK_SOCKET)

                with open(audio_path, 'rb') as f:
                    while True:
                        chunk = f.read(3200)  # 100ms chunks
                        if not chunk:
                            break
                        try:
                            sock.sendall(chunk)
                        except (BrokenPipeError, ConnectionError):
                            break

                # Brief pause to let audio drain
                time.sleep(0.2)

            except Exception as e:
                logger.error('playback streaming error: %s', e)
            finally:
                if sock:
                    try:
                        sock.close()
                    except Exception:
                        pass

            # Stop playback
            iface.StopPlayback()

        except Exception as e:
            logger.error('playback error: %s', e)

    # ── D-Bus Signals ─────────────────────────────────────────

    @dbus.service.signal(IFACE, signature='si')
    def UtteranceDetected(self, audio_path, duration_ms):
        """Emitted when a complete utterance is detected."""
        pass

    @dbus.service.signal(IFACE, signature='s')
    def StateChanged(self, new_state):
        """Emitted when the pipeline state changes."""
        pass

    # ── D-Bus Methods ─────────────────────────────────────────

    @dbus.service.method(IFACE, in_signature='', out_signature='sst')
    def Health(self):
        uptime = int(time.monotonic() - self._start_time)
        details = 'state:%s utts:%d speech:%.1fs' % (
            self._state,
            self._stats['utterances_detected'],
            self._stats['total_speech_seconds'])
        return ('healthy', details, uptime)

    @dbus.service.method(IFACE, in_signature='', out_signature='b')
    def StartListening(self):
        """Start continuous listening (capture + VAD).

        The pipeline will detect utterances and emit UtteranceDetected
        signals. Use StopListening() to stop.
        """
        if self._state != STATE_IDLE:
            logger.warning('cannot start listening: state=%s', self._state)
            return False

        if self._start_capture():
            self._set_state(STATE_LISTENING)
            self._emit_audit('voice.listening.started', {})
            return True
        return False

    @dbus.service.method(IFACE, in_signature='', out_signature='b')
    def StopListening(self):
        """Stop listening."""
        if self._state != STATE_LISTENING:
            return False

        self._stop_capture()
        self._set_state(STATE_IDLE)
        self._emit_audit('voice.listening.stopped', {
            'utterances': self._stats['utterances_detected'],
        })
        return True

    @dbus.service.method(IFACE, in_signature='', out_signature='b')
    def PushToTalk(self):
        """Start push-to-talk capture.

        Same as StartListening but semantically indicates the user
        explicitly triggered capture. Call Release() when done speaking.
        """
        if self._state != STATE_IDLE:
            return False

        if self._start_capture():
            self._set_state(STATE_LISTENING)
            self._emit_audit('voice.ptt.started', {})
            return True
        return False

    @dbus.service.method(IFACE, in_signature='', out_signature='b')
    def Release(self):
        """Release push-to-talk: stop capture, trigger ASR → LLM → TTS.

        Stops capture and processes any buffered speech through the full
        pipeline. The pipeline runs async — state transitions to PROCESSING
        then SPEAKING then back to IDLE.
        """
        if self._state != STATE_LISTENING:
            return False

        self._stop_capture()

        # If there's buffered speech that hasn't ended naturally,
        # treat it as a complete utterance (this triggers the full pipeline)
        if self._utterance_buffer:
            self._handle_utterance_end()
        else:
            self._set_state(STATE_IDLE)

        self._emit_audit('voice.ptt.released', {})
        return True

    @dbus.service.method(IFACE, in_signature='', out_signature='b')
    def Cancel(self):
        """Cancel current operation, return to IDLE."""
        if self._state == STATE_IDLE:
            return False

        self._stop_capture()
        self._utterance_raw_buffer = bytearray()
        self._utterance_buffer = bytearray()
        self._set_state(STATE_IDLE)
        self._emit_audit('voice.cancelled', {})
        return True

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def GetState(self):
        """Return pipeline state as JSON."""
        return json.dumps({
            'state': self._state,
            'pipeline': self._pipeline.get_stats(),
            'utterance_buffered_bytes': len(self._utterance_buffer),
        })

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def GetStats(self):
        """Return pipeline statistics as JSON."""
        stats = dict(self._stats)
        stats['pipeline'] = self._pipeline.get_stats()
        stats['session_id'] = self._session_id
        stats['uptime_seconds'] = int(time.monotonic() - self._start_time)
        return json.dumps(stats)


def main():
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    logger.info('starting')
    service = VoicePipeline(bus)
    loop = GLib.MainLoop()
    logger.info('running')
    loop.run()


if __name__ == '__main__':
    main()
