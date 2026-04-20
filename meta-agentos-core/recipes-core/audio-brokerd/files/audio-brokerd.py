#!/usr/bin/env python3
"""audio-brokerd -- Audio capture, playback, and Bluetooth broker for AgentOS.

Owns all audio hardware: microphone capture, speaker playback, device
selection (USB mic, onboard, BLE headset). Exposes streaming via Unix
domain sockets for the voice pipeline.

Spec §5.1.2: Runs as _audio-broker user with audio group.
Spec §4.2: Audio streams use Unix sockets with raw PCM (16kHz 16-bit mono).

D-Bus interface: org.agentos.AudioBrokerd
  Existing: Health, GetAudioState, SetVolume, GetVolume, ListDevices
  New (6A): StartCapture, StopCapture, StartPlayback, StopPlayback,
            GetPipelineState, SetAudioDevice, RefreshDevices
"""

import dbus
import dbus.service
import dbus.mainloop.glib
from gi.repository import GLib
import grp
import json
import os
import socket
import struct
import subprocess
import threading
import time
import logging

logging.basicConfig(level=logging.INFO, format='%(name)s: %(message)s')
logger = logging.getLogger('audio-brokerd')

# Import BLE manager (installed alongside audio-brokerd)
import sys
for _p in ['/usr/lib/python3/agentos', os.path.dirname(os.path.abspath(__file__))]:
    if _p not in sys.path:
        sys.path.insert(0, _p)
try:
    from ble_manager import BLEManager
    _ble_available = True
except ImportError:
    _ble_available = False
    logger.info('ble_manager not available, BLE features disabled')

DEFAULT_VOLUME = 50
AUDIO_SOCKET_DIR = '/run/agentos/audio'
SAMPLE_RATE = 16000
SAMPLE_FORMAT = 'S16_LE'
CHANNELS = 1  # Output channel count (mono) sent to voice pipeline
# Bytes per second: 16000 samples * 2 bytes = 32000
BYTES_PER_SECOND = SAMPLE_RATE * 2 * CHANNELS


class AudioStreamer:
    """Manages a subprocess (arecord/aplay) streaming to/from a Unix socket."""

    def __init__(self, direction, device, socket_path):
        self.direction = direction  # 'capture' or 'playback'
        self.device = device
        self.socket_path = socket_path
        self.process = None
        self.server_sock = None
        self.client_sock = None
        self.thread = None
        self.running = False
        self.bytes_transferred = 0
        self.started_at = None
        self._startup_event = None
        self._startup_error = ''
        self._stderr_output = ''

    def start(self):
        """Start the streamer: create socket, launch subprocess, bridge."""
        # Clean up stale socket
        if os.path.exists(self.socket_path):
            os.unlink(self.socket_path)

        # Create Unix socket
        self.server_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server_sock.bind(self.socket_path)
        os.chmod(self.socket_path, 0o660)
        # Set socket group to 'audio' so voice-pipelined can connect
        try:
            audio_gid = grp.getgrnam('audio').gr_gid
            os.chown(self.socket_path, -1, audio_gid)
        except (KeyError, OSError):
            pass
        self.server_sock.listen(1)
        self.server_sock.settimeout(10)  # timeout for accept

        self.running = True
        self.started_at = time.monotonic()
        self.bytes_transferred = 0
        self._startup_event = threading.Event()
        self._startup_error = ''
        self._stderr_output = ''

        if self.direction == 'capture':
            self.thread = threading.Thread(target=self._capture_loop,
                                           daemon=True)
        else:
            self.thread = threading.Thread(target=self._playback_loop,
                                           daemon=True)
        self.thread.start()

        if self._startup_event.wait(timeout=2) and self._startup_error:
            self.stop()
            raise RuntimeError(self._startup_error)

    def _signal_startup(self, error=''):
        """Record the subprocess startup result exactly once."""
        if error and not self._startup_error:
            self._startup_error = str(error)
        if self._startup_event and not self._startup_event.is_set():
            self._startup_event.set()

    def _read_process_stderr(self):
        """Read and cache subprocess stderr once it has exited."""
        if self._stderr_output or not self.process or self.process.poll() is None:
            return self._stderr_output
        try:
            if self.process.stderr is None:
                return ''
            stderr = self.process.stderr.read() or b''
            if isinstance(stderr, bytes):
                stderr = stderr.decode('utf-8', errors='replace')
            self._stderr_output = stderr.strip()
        except Exception:
            self._stderr_output = ''
        return self._stderr_output

    def _log_process_exit(self, name):
        """Log stderr from arecord/aplay when the subprocess exits abnormally."""
        if not self.process or self.process.poll() is None:
            return
        stderr = self._read_process_stderr()
        if self.process.returncode not in (0, -15):
            if stderr:
                logger.error('%s exited rc=%d: %s',
                             name, self.process.returncode, stderr[:500])
            else:
                logger.error('%s exited rc=%d', name, self.process.returncode)

    def stop(self):
        """Stop the streamer."""
        self.running = False
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
        if self.client_sock:
            try:
                self.client_sock.close()
            except Exception:
                pass
        if self.server_sock:
            try:
                self.server_sock.close()
            except Exception:
                pass
        if os.path.exists(self.socket_path):
            try:
                os.unlink(self.socket_path)
            except Exception:
                pass
        self.process = None
        self.client_sock = None
        self.server_sock = None

    def _capture_loop(self):
        """Capture: arecord -> subprocess stdout -> Unix socket.

        For multi-channel USB interfaces (e.g. Focusrite Scarlett), captures
        stereo via plughw (ALSA handles format/rate conversion in C), then
        extracts channel 1 and applies gain correction for 24-bit devices
        whose S32->S16 conversion loses dynamic range.
        """
        try:
            # Probe if the hw device is multi-channel (needs stereo capture)
            multichannel = False
            if self.device.startswith('plughw:'):
                hw_device = self.device.replace('plughw:', 'hw:')
                try:
                    probe = subprocess.run(
                        ['arecord', '-D', hw_device, '--dump-hw-params'],
                        capture_output=True, text=True, timeout=5)
                    dump = probe.stderr + probe.stdout
                    for line in dump.splitlines():
                        if line.strip().startswith('CHANNELS:'):
                            parts = line.strip().split()
                            if len(parts) >= 2:
                                try:
                                    if int(parts[1]) > 2:
                                        multichannel = True
                                except ValueError:
                                    pass
                        if line.strip().startswith('FORMAT:') and 'S32_LE' in line:
                            multichannel = True  # needs gain correction
                except Exception:
                    pass

            if multichannel:
                # Stereo capture via plughw (ALSA converts S32→S16 and
                # resamples 48→16kHz in C — fast). Then extract ch1 in
                # Python and apply x256 gain to fix plughw's broken
                # S32→S16 conversion (it does >>16 but 24-bit devices
                # put audio in upper 24 bits, so we lose 8 bits).
                hw_device = self.device
                cap_ch = 2
                logger.info('stereo+gain capture from %s (multichannel)',
                            hw_device)
            else:
                hw_device = self.device
                cap_ch = CHANNELS

            cmd = [
                'arecord', '-D', hw_device,
                '-f', SAMPLE_FORMAT,
                '-r', str(SAMPLE_RATE),
                '-c', str(cap_ch),
                '-t', 'raw',
                '--buffer-size', '4096',
            ]
            logger.info('capture starting: %s', ' '.join(cmd))
            self.process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE)
            time.sleep(0.1)
            if self.process.poll() is not None:
                err = self._read_process_stderr() or 'arecord exited immediately'
                logger.error('capture startup failed on %s: %s',
                             self.device, err[:500])
                self._signal_startup(err)
                return
            self._signal_startup()

            # Wait for a client to connect
            try:
                self.client_sock, _ = self.server_sock.accept()
            except socket.timeout:
                logger.warning('capture: no client connected within timeout')
                self.stop()
                return

            if multichannel:
                # Stereo S16_LE at 16kHz via plughw. Extract ch1 and
                # apply x256 gain. plughw's S32→S16 does >>16 which
                # loses 8 bits on 24-bit devices. x256 (<<8) restores
                # the full dynamic range.
                GAIN = 256
                while self.running and self.process.poll() is None:
                    data = self.process.stdout.read(6400)  # 100ms stereo
                    if not data:
                        break
                    stereo = struct.unpack('<%dh' % (len(data) // 2), data)
                    ch1 = stereo[0::2]
                    # Apply gain with clipping protection
                    ch1 = [max(-32767, min(32767, s * GAIN))
                           for s in ch1]
                    mono = struct.pack('<%dh' % len(ch1), *ch1)
                    try:
                        self.client_sock.sendall(mono)
                        self.bytes_transferred += len(mono)
                    except (BrokenPipeError, ConnectionError):
                        break
            else:
                # Simple passthrough for S16_LE mono devices
                while self.running and self.process.poll() is None:
                    data = self.process.stdout.read(3200)  # 100ms
                    if not data:
                        break
                    try:
                        self.client_sock.sendall(data)
                        self.bytes_transferred += len(data)
                    except (BrokenPipeError, ConnectionError):
                        break

        except Exception as e:
            self._signal_startup(str(e))
            logger.error('capture error: %s', e)
        finally:
            self._log_process_exit('arecord')
            logger.info('capture stopped (%d bytes)',
                        self.bytes_transferred)

    def _playback_loop(self):
        """Playback: Unix socket → subprocess stdin → aplay."""
        try:
            # Launch aplay
            cmd = [
                'aplay', '-D', self.device,
                '-f', SAMPLE_FORMAT,
                '-r', str(SAMPLE_RATE),
                '-c', str(CHANNELS),
                '-t', 'raw',
                '--buffer-size', '4096',
            ]
            logger.info('playback starting: %s', ' '.join(cmd))
            self.process = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stderr=subprocess.PIPE)
            time.sleep(0.1)
            if self.process.poll() is not None:
                err = self._read_process_stderr() or 'aplay exited immediately'
                logger.error('playback startup failed on %s: %s',
                             self.device, err[:500])
                self._signal_startup(err)
                return
            self._signal_startup()

            # Wait for a client to connect
            try:
                self.client_sock, _ = self.server_sock.accept()
            except socket.timeout:
                logger.warning('playback: no client connected within timeout')
                self.stop()
                return

            # Stream audio data from socket to aplay
            while self.running and self.process.poll() is None:
                try:
                    data = self.client_sock.recv(3200)
                except (ConnectionError, OSError):
                    break
                if not data:
                    break
                try:
                    self.process.stdin.write(data)
                    self.process.stdin.flush()
                    self.bytes_transferred += len(data)
                except (BrokenPipeError, OSError):
                    break

        except Exception as e:
            self._signal_startup(str(e))
            logger.error('playback error: %s', e)
        finally:
            # Close aplay stdin to let it drain
            if self.process and self.process.stdin:
                try:
                    self.process.stdin.close()
                except Exception:
                    pass
            self._log_process_exit('aplay')
            logger.info('playback stopped (%d bytes)',
                        self.bytes_transferred)


class AudioBrokerd(dbus.service.Object):
    IFACE = 'org.agentos.AudioBrokerd'

    def __init__(self, bus):
        self._start_time = time.monotonic()
        self._bus = bus
        bus_name = dbus.service.BusName(self.IFACE, bus)
        super().__init__(bus_name, '/org/agentos/AudioBrokerd')

        # Device state
        self._volume = self._read_alsa_volume() or DEFAULT_VOLUME
        self._capture_device = 'default'
        self._playback_device = 'default'
        self._ble_connected = False

        # Fallback devices (used when BLE disconnects)
        self._fallback_capture_device = 'default'
        self._fallback_playback_device = 'default'

        # Active streamers
        self._capture_streamer = None
        self._playback_streamer = None

        # Device inventory
        self._devices = []
        self._refresh_devices()

        # Ensure socket directory exists
        self._ensure_socket_dir()

        # Initialize BLE manager
        self._ble_manager = None
        if _ble_available:
            try:
                self._ble_manager = BLEManager(
                    bus,
                    on_connect=self._on_ble_connect,
                    on_disconnect=self._on_ble_disconnect)
                if self._ble_manager.available:
                    logger.info('BLE manager initialized')
                else:
                    logger.info('BLE hardware not available')
            except Exception as e:
                logger.warning('BLE manager init failed: %s', e)

        logger.info('registered on D-Bus (vol %d%%, cap=%s, play=%s)',
                     self._volume, self._capture_device,
                     self._playback_device)

    def _ensure_socket_dir(self):
        """Ensure the audio socket directory exists."""
        try:
            os.makedirs(AUDIO_SOCKET_DIR, exist_ok=True)
        except OSError as e:
            logger.warning('cannot create socket dir %s: %s',
                           AUDIO_SOCKET_DIR, e)

    # ── ALSA helpers ──────────────────────────────────────────

    @staticmethod
    def _read_alsa_volume():
        """Read master playback volume via amixer."""
        try:
            out = subprocess.check_output(
                ['amixer', 'get', 'Master'],
                stderr=subprocess.DEVNULL, timeout=5,
            ).decode('utf-8', errors='replace')
            for line in out.splitlines():
                if '[' in line and '%' in line:
                    start = line.index('[') + 1
                    end = line.index('%')
                    return max(0, min(100, int(line[start:end])))
        except Exception:
            pass
        return None

    @staticmethod
    def _set_alsa_volume(level):
        """Set master volume via amixer."""
        try:
            subprocess.check_call(
                ['amixer', 'set', 'Master', '{}%'.format(level)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=5)
            return True
        except Exception:
            return False

    def _refresh_devices(self):
        """Scan for available ALSA audio devices."""
        devices = []
        for direction, cmd in [('playback', 'aplay'), ('capture', 'arecord')]:
            try:
                out = subprocess.check_output(
                    [cmd, '-l'], stderr=subprocess.DEVNULL, timeout=5,
                ).decode('utf-8', errors='replace')
                for line in out.splitlines():
                    if line.startswith('card '):
                        # Parse: "card 0: Headphones [...]"
                        parts = line.split(':')
                        card_num = parts[0].replace('card ', '').strip()
                        desc = line.strip()
                        # Extract device number if present
                        dev_num = '0'
                        if 'device' in line.lower():
                            for p in line.split(','):
                                if 'device' in p.lower():
                                    dev_num = ''.join(
                                        c for c in p if c.isdigit()) or '0'
                        devices.append({
                            'name': 'hw:%s,%s' % (card_num, dev_num),
                            'description': desc,
                            'direction': direction,
                        })
            except Exception:
                pass

        # Always include 'default' device
        if not any(d['name'] == 'default' for d in devices):
            devices.insert(0, {
                'name': 'default',
                'description': 'ALSA default device',
                'direction': 'both',
            })

        self._devices = devices
        logger.info('found %d audio devices', len(devices))

    def _emit_audit(self, event_type, data):
        """Emit audit event to auditor."""
        try:
            proxy = self._bus.get_object('org.agentos.Auditor',
                                          '/org/agentos/Auditor')
            iface = dbus.Interface(proxy, 'org.agentos.Auditor')
            event = dict(data)
            event['event'] = event_type
            event['source'] = 'audio-brokerd'
            iface.LogEvent(json.dumps(event))
        except Exception:
            pass

    # ── D-Bus methods: existing ───────────────────────────────

    @dbus.service.method(IFACE, in_signature='', out_signature='sst')
    def Health(self):
        uptime = int(time.monotonic() - self._start_time)
        cap = 'capturing' if self._capture_streamer else 'idle'
        play = 'playing' if self._playback_streamer else 'idle'
        details = 'vol:%d%% cap:%s play:%s dev:%d ble:%s' % (
            self._volume, cap, play, len(self._devices),
            'yes' if self._ble_connected else 'no')
        return ('healthy', details, uptime)

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def GetAudioState(self):
        """Return current audio state as JSON."""
        hw_vol = self._read_alsa_volume()
        if hw_vol is not None:
            self._volume = hw_vol

        return json.dumps({
            'capture_device': self._capture_device,
            'playback_device': self._playback_device,
            'volume': self._volume,
            'ble_connected': self._ble_connected,
            'capturing': self._capture_streamer is not None,
            'playing': self._playback_streamer is not None,
            'backend': 'alsa',
        })

    @dbus.service.method(IFACE, in_signature='i', out_signature='b')
    def SetVolume(self, level):
        """Set playback volume (0-100)."""
        level = int(level)
        if level < 0 or level > 100:
            return False
        if self._set_alsa_volume(level):
            self._volume = level
            logger.info('volume set to %d%%', level)
            return True
        self._volume = level
        logger.info('volume stored %d%% (ALSA unavailable)', level)
        return True

    @dbus.service.method(IFACE, in_signature='', out_signature='i')
    def GetVolume(self):
        """Get current playback volume (0-100)."""
        hw_vol = self._read_alsa_volume()
        if hw_vol is not None:
            self._volume = hw_vol
        return self._volume

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def ListDevices(self):
        """List available audio devices as JSON array."""
        return json.dumps(self._devices)

    # ── D-Bus methods: streaming (6A) ────────────────────────

    @dbus.service.method(IFACE, in_signature='s', out_signature='bs')
    def StartCapture(self, socket_path):
        """Start audio capture, streaming PCM to a Unix socket.

        Args:
            socket_path: path for the Unix domain socket
                (e.g., /run/agentos/audio/capture.sock)

        Audio format: 16kHz, 16-bit signed LE, mono.

        Returns (success, error_message).
        """
        socket_path = str(socket_path)

        if self._capture_streamer:
            return (False, 'capture already active')

        if not socket_path:
            socket_path = os.path.join(AUDIO_SOCKET_DIR, 'capture.sock')

        streamer = AudioStreamer('capture', self._capture_device, socket_path)
        try:
            streamer.start()
            self._capture_streamer = streamer
            logger.info('capture started on %s -> %s',
                        self._capture_device, socket_path)
            self._emit_audit('audio.capture.started', {
                'device': self._capture_device,
                'socket': socket_path,
            })
            return (True, '')
        except Exception as e:
            streamer.stop()
            logger.error('capture start failed: %s', e)
            return (False, str(e))

    @dbus.service.method(IFACE, in_signature='', out_signature='b')
    def StopCapture(self):
        """Stop audio capture. Returns True if capture was active."""
        if not self._capture_streamer:
            return False

        bytes_transferred = self._capture_streamer.bytes_transferred
        self._capture_streamer.stop()
        self._capture_streamer = None
        logger.info('capture stopped (%d bytes total)', bytes_transferred)
        self._emit_audit('audio.capture.stopped', {
            'bytes': bytes_transferred,
        })
        return True

    @dbus.service.method(IFACE, in_signature='s', out_signature='bs')
    def StartPlayback(self, socket_path):
        """Start audio playback, reading PCM from a Unix socket.

        Args:
            socket_path: path for the Unix domain socket

        Audio format: 16kHz, 16-bit signed LE, mono.

        Returns (success, error_message).
        """
        socket_path = str(socket_path)

        if self._playback_streamer:
            return (False, 'playback already active')

        if not socket_path:
            socket_path = os.path.join(AUDIO_SOCKET_DIR, 'playback.sock')

        streamer = AudioStreamer('playback', self._playback_device,
                                 socket_path)
        try:
            streamer.start()
            self._playback_streamer = streamer
            logger.info('playback started on %s <- %s',
                        self._playback_device, socket_path)
            self._emit_audit('audio.playback.started', {
                'device': self._playback_device,
                'socket': socket_path,
            })
            return (True, '')
        except Exception as e:
            streamer.stop()
            logger.error('playback start failed: %s', e)
            return (False, str(e))

    @dbus.service.method(IFACE, in_signature='', out_signature='b')
    def StopPlayback(self):
        """Stop audio playback. Returns True if playback was active."""
        if not self._playback_streamer:
            return False

        bytes_transferred = self._playback_streamer.bytes_transferred
        self._playback_streamer.stop()
        self._playback_streamer = None
        logger.info('playback stopped (%d bytes total)', bytes_transferred)
        self._emit_audit('audio.playback.stopped', {
            'bytes': bytes_transferred,
        })
        return True

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def GetPipelineState(self):
        """Return streaming pipeline state as JSON."""
        state = {
            'capturing': False,
            'playing': False,
            'capture_device': self._capture_device,
            'playback_device': self._playback_device,
        }
        if self._capture_streamer:
            state['capturing'] = True
            state['capture_bytes'] = self._capture_streamer.bytes_transferred
            state['capture_seconds'] = round(
                self._capture_streamer.bytes_transferred / BYTES_PER_SECOND, 1)
            state['capture_socket'] = self._capture_streamer.socket_path
        if self._playback_streamer:
            state['playing'] = True
            state['playback_bytes'] = self._playback_streamer.bytes_transferred
            state['playback_seconds'] = round(
                self._playback_streamer.bytes_transferred / BYTES_PER_SECOND,
                1)
            state['playback_socket'] = self._playback_streamer.socket_path
        return json.dumps(state)

    # ── D-Bus methods: device management ─────────────────────

    @dbus.service.method(IFACE, in_signature='ss', out_signature='bs')
    def SetAudioDevice(self, device_name, direction):
        """Set the ALSA device for capture or playback.

        Args:
            device_name: ALSA device name (e.g., "default", "hw:0,0",
                         "bluealsa")
            direction: "capture", "playback", or "both"

        Returns (success, error_message).
        Active streams are NOT interrupted — changes take effect on next
        StartCapture/StartPlayback call.
        """
        device_name = str(device_name)
        direction = str(direction)

        if direction in ('capture', 'both'):
            old = self._capture_device
            self._capture_device = device_name
            logger.info('capture device: %s -> %s', old, device_name)

        if direction in ('playback', 'both'):
            old = self._playback_device
            self._playback_device = device_name
            logger.info('playback device: %s -> %s', old, device_name)

        if direction not in ('capture', 'playback', 'both'):
            return (False, 'direction must be capture, playback, or both')

        return (True, '')

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def RefreshDevices(self):
        """Rescan available audio devices. Returns updated device list."""
        self._refresh_devices()
        return json.dumps(self._devices)

    # ── BLE callbacks ─────────────────────────────────────────

    def _on_ble_connect(self, device_path, device_name):
        """Called when a BLE audio device connects."""
        self._ble_connected = True

        # Save current devices as fallback
        self._fallback_capture_device = self._capture_device
        self._fallback_playback_device = self._playback_device

        # Switch to bluealsa device
        self._capture_device = 'bluealsa'
        self._playback_device = 'bluealsa'
        logger.info('BLE connected: %s, switched to bluealsa', device_name)

        self._emit_audit('audio.ble.connected', {
            'device_name': device_name,
            'device_path': device_path,
        })

    def _on_ble_disconnect(self, device_path, device_name):
        """Called when a BLE audio device disconnects."""
        self._ble_connected = False

        # Restore fallback devices
        self._capture_device = self._fallback_capture_device
        self._playback_device = self._fallback_playback_device
        logger.info('BLE disconnected: %s, reverted to %s/%s',
                     device_name, self._capture_device,
                     self._playback_device)

        self._emit_audit('audio.ble.disconnected', {
            'device_name': device_name,
            'fallback_capture': self._capture_device,
            'fallback_playback': self._playback_device,
        })

    # ── D-Bus methods: BLE (6C) ──────────────────────────────

    @dbus.service.method(IFACE, in_signature='i', out_signature='s')
    def ScanBLE(self, duration_seconds):
        """Scan for BLE audio devices.

        Args:
            duration_seconds: how long to scan (1-30)

        Returns JSON array of discovered audio devices.
        Blocking call — runs for duration_seconds.
        """
        if not self._ble_manager or not self._ble_manager.available:
            return json.dumps({'error': 'Bluetooth unavailable'})

        duration = max(1, min(30, int(duration_seconds)))
        devices = self._ble_manager.scan(duration)
        return json.dumps(devices)

    @dbus.service.method(IFACE, in_signature='s', out_signature='bs')
    def PairBLE(self, device_path):
        """Pair with a BLE audio device.

        Args:
            device_path: BlueZ device path from ScanBLE results

        Returns (success, error_message).
        """
        if not self._ble_manager or not self._ble_manager.available:
            return (False, 'Bluetooth unavailable')
        return self._ble_manager.pair(str(device_path))

    @dbus.service.method(IFACE, in_signature='s', out_signature='bs')
    def ConnectBLE(self, device_path):
        """Connect to a paired BLE audio device.

        On success, capture and playback devices are switched to 'bluealsa'.

        Args:
            device_path: BlueZ device path

        Returns (success, error_message).
        """
        if not self._ble_manager or not self._ble_manager.available:
            return (False, 'Bluetooth unavailable')
        return self._ble_manager.connect(str(device_path))

    @dbus.service.method(IFACE, in_signature='', out_signature='bs')
    def DisconnectBLE(self):
        """Disconnect the current BLE audio device.

        Audio devices revert to the previous (USB/onboard) setting.

        Returns (success, error_message).
        """
        if not self._ble_manager or not self._ble_manager.available:
            return (False, 'Bluetooth unavailable')
        return self._ble_manager.disconnect()

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def GetBLEState(self):
        """Return BLE state as JSON.

        Includes: available, scanning, connected, connected_device,
        known_devices, auto_reconnect.
        """
        if not self._ble_manager:
            return json.dumps({'available': False})
        return json.dumps(self._ble_manager.get_state())


def main():
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    logger.info('starting')
    service = AudioBrokerd(bus)
    loop = GLib.MainLoop()
    logger.info('running')
    loop.run()


if __name__ == '__main__':
    main()
