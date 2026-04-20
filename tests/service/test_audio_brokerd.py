"""Service-level tests for audio-brokerd."""

from unittest.mock import MagicMock

import pytest


def test_playback_start_surfaces_aplay_startup_error(
        audio_brokerd_mod, tmp_path, monkeypatch):
    """Immediate ALSA startup failures should not look like successful playback."""
    socket_path = '/tmp/aos-playback-test.sock'

    class FakeSocket:
        def bind(self, path):
            return None

        def listen(self, backlog):
            return None

        def settimeout(self, timeout):
            return None

        def close(self):
            return None

    class InlineThread:
        def __init__(self, target=None, daemon=None):
            self._target = target

        def start(self):
            self._target()

    class FakeProcess:
        def __init__(self):
            self.returncode = 1
            self.stdin = MagicMock()
            self.stderr = MagicMock(
                read=MagicMock(
                    return_value=(
                        b'aplay: main:831: audio open error: '
                        b'Device or resource busy')))

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            return self.returncode

        def terminate(self):
            self.returncode = -15

        def kill(self):
            self.returncode = -9

    monkeypatch.setattr(audio_brokerd_mod.threading, 'Thread', InlineThread)
    monkeypatch.setattr(audio_brokerd_mod.socket, 'socket',
                        MagicMock(return_value=FakeSocket()))
    monkeypatch.setattr(audio_brokerd_mod.os, 'chmod', lambda *args, **kwargs: None)
    monkeypatch.setattr(audio_brokerd_mod.subprocess, 'Popen',
                        MagicMock(return_value=FakeProcess()))
    monkeypatch.setattr(audio_brokerd_mod.time, 'sleep', lambda _: None)

    streamer = audio_brokerd_mod.AudioStreamer(
        'playback', 'plughw:2,0', socket_path)

    with pytest.raises(RuntimeError, match='Device or resource busy'):
        streamer.start()

    popen_kwargs = audio_brokerd_mod.subprocess.Popen.call_args.kwargs
    assert popen_kwargs['stdin'] == audio_brokerd_mod.subprocess.PIPE
    assert popen_kwargs['stderr'] == audio_brokerd_mod.subprocess.PIPE
    assert 'text' not in popen_kwargs


def test_capture_start_surfaces_arecord_startup_error_with_binary_stderr(
        audio_brokerd_mod, monkeypatch):
    """Capture startup must preserve binary PCM pipes while decoding stderr."""
    socket_path = '/tmp/aos-capture-test.sock'

    class FakeSocket:
        def bind(self, path):
            return None

        def listen(self, backlog):
            return None

        def settimeout(self, timeout):
            return None

        def close(self):
            return None

    class InlineThread:
        def __init__(self, target=None, daemon=None):
            self._target = target

        def start(self):
            self._target()

    class FakeProcess:
        def __init__(self):
            self.returncode = 1
            self.stdout = MagicMock()
            self.stderr = MagicMock(
                read=MagicMock(
                    return_value=(
                        b'arecord: main:831: audio open error: '
                        b'No such file or directory')))

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            return self.returncode

        def terminate(self):
            self.returncode = -15

        def kill(self):
            self.returncode = -9

    monkeypatch.setattr(audio_brokerd_mod.threading, 'Thread', InlineThread)
    monkeypatch.setattr(audio_brokerd_mod.socket, 'socket',
                        MagicMock(return_value=FakeSocket()))
    monkeypatch.setattr(audio_brokerd_mod.os, 'chmod', lambda *args, **kwargs: None)
    monkeypatch.setattr(audio_brokerd_mod.subprocess, 'Popen',
                        MagicMock(return_value=FakeProcess()))
    monkeypatch.setattr(audio_brokerd_mod.time, 'sleep', lambda _: None)

    streamer = audio_brokerd_mod.AudioStreamer(
        'capture', 'plughw:2,0', socket_path)

    with pytest.raises(RuntimeError, match='No such file or directory'):
        streamer.start()

    popen_kwargs = audio_brokerd_mod.subprocess.Popen.call_args.kwargs
    assert popen_kwargs['stdout'] == audio_brokerd_mod.subprocess.PIPE
    assert popen_kwargs['stderr'] == audio_brokerd_mod.subprocess.PIPE
    assert 'text' not in popen_kwargs
