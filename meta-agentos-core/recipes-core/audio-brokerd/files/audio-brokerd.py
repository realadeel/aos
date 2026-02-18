#!/usr/bin/env python3
"""audio-brokerd -- Audio capture, playback, and Bluetooth broker for AgentOS.

Exposes a D-Bus interface for querying and controlling audio state.
v0.1 is largely a placeholder: it tries to read ALSA mixer state when
available and falls back to sensible defaults otherwise.

Actual PipeWire / ALSA deep integration is deferred to a later phase.
"""

import dbus
import dbus.service
import dbus.mainloop.glib
from gi.repository import GLib
import json
import subprocess
import time
import logging

logging.basicConfig(level=logging.INFO, format='%(name)s: %(message)s')
logger = logging.getLogger('audio-brokerd')

DEFAULT_VOLUME = 50  # percent


class AudioBrokerd(dbus.service.Object):
    IFACE = 'org.agentos.AudioBrokerd'

    def __init__(self, bus):
        self._start_time = time.monotonic()
        bus_name = dbus.service.BusName(self.IFACE, bus)
        super().__init__(bus_name, '/org/agentos/AudioBrokerd')

        # Internal state -- replaced by real hardware queries when possible.
        self._volume = self._read_alsa_volume() or DEFAULT_VOLUME
        self._capture_device = 'default'
        self._playback_device = 'default'
        self._ble_connected = False

        logger.info('registered on D-Bus (initial volume %d%%)', self._volume)

    # ------------------------------------------------------------------
    # ALSA helpers (best-effort)
    # ------------------------------------------------------------------

    @staticmethod
    def _read_alsa_volume():
        """Try to read the master playback volume from ALSA via amixer.

        Returns an integer percentage or None on failure.
        """
        try:
            out = subprocess.check_output(
                ['amixer', 'get', 'Master'],
                stderr=subprocess.DEVNULL,
                timeout=5,
            ).decode('utf-8', errors='replace')
            # Parse lines like: "  Mono: Playback 54 [84%] [-10.50dB] [on]"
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
        """Try to set master volume via amixer.  Returns True on success."""
        try:
            subprocess.check_call(
                ['amixer', 'set', 'Master', '{}%'.format(level)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
            return True
        except Exception:
            return False

    @staticmethod
    def _list_alsa_devices():
        """Return a list of ALSA playback/capture device dicts, or None."""
        devices = []
        try:
            out = subprocess.check_output(
                ['aplay', '-l'],
                stderr=subprocess.DEVNULL,
                timeout=5,
            ).decode('utf-8', errors='replace')
            for line in out.splitlines():
                if line.startswith('card '):
                    devices.append({
                        'description': line.strip(),
                        'direction': 'playback',
                    })
        except Exception:
            pass
        try:
            out = subprocess.check_output(
                ['arecord', '-l'],
                stderr=subprocess.DEVNULL,
                timeout=5,
            ).decode('utf-8', errors='replace')
            for line in out.splitlines():
                if line.startswith('card '):
                    devices.append({
                        'description': line.strip(),
                        'direction': 'capture',
                    })
        except Exception:
            pass
        return devices if devices else None

    # ------------------------------------------------------------------
    # D-Bus methods
    # ------------------------------------------------------------------

    @dbus.service.method(IFACE, in_signature='', out_signature='sst')
    def Health(self):
        uptime = int(time.monotonic() - self._start_time)
        return ('healthy', 'audio-brokerd running', uptime)

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def GetAudioState(self):
        """Return current audio routing state as JSON.

        Shape: {
            "capture_device": str,
            "playback_device": str,
            "volume": int,
            "ble_connected": bool,
            "backend": "alsa-stub"
        }
        """
        # Refresh volume from hardware if possible.
        hw_vol = self._read_alsa_volume()
        if hw_vol is not None:
            self._volume = hw_vol

        state = {
            'capture_device': self._capture_device,
            'playback_device': self._playback_device,
            'volume': self._volume,
            'ble_connected': self._ble_connected,
            'backend': 'alsa-stub',
        }
        return json.dumps(state)

    @dbus.service.method(IFACE, in_signature='i', out_signature='b')
    def SetVolume(self, level):
        """Set playback volume (0-100).  Returns True on success."""
        level = int(level)
        if level < 0 or level > 100:
            logger.warning('SetVolume: level %d out of range', level)
            return False

        # Try real hardware first.
        if self._set_alsa_volume(level):
            self._volume = level
            logger.info('SetVolume: ALSA set to %d%%', level)
            return True

        # Fallback: just store the value internally.
        self._volume = level
        logger.info('SetVolume: stored %d%% (ALSA unavailable)', level)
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
        """List available audio devices as JSON.

        Shape: [
            {"description": str, "direction": "playback"|"capture"},
            ...
        ]

        Falls back to a synthetic default entry when ALSA tools are
        not available.
        """
        devices = self._list_alsa_devices()
        if devices is None:
            devices = [
                {
                    'description': 'default (ALSA unavailable)',
                    'direction': 'playback',
                },
                {
                    'description': 'default (ALSA unavailable)',
                    'direction': 'capture',
                },
            ]
        return json.dumps(devices)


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
