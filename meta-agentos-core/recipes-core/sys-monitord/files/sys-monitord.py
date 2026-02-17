#!/usr/bin/env python3
"""AgentOS System Monitor Service - D-Bus stub.

Exposes system health metrics over D-Bus at org.agentos.SysMonitord.
"""

import dbus
import dbus.service
import dbus.mainloop.glib
from gi.repository import GLib
import time
import logging

logging.basicConfig(level=logging.INFO, format='%(name)s: %(message)s')
logger = logging.getLogger('sys-monitord')


class SysMonitord(dbus.service.Object):
    """D-Bus service object exposing system health metrics."""

    def __init__(self, bus):
        self._start_time = time.monotonic()
        bus_name = dbus.service.BusName('org.agentos.SysMonitord', bus)
        super().__init__(bus_name, '/org/agentos/SysMonitord')
        logger.info('registered on D-Bus')

    @dbus.service.method('org.agentos.SysMonitord',
                         in_signature='', out_signature='sst')
    def Health(self):
        """Return current health status.

        Returns:
            tuple: (status, details, uptime_seconds)
                - status (str): "healthy" when operating normally
                - details (str): human-readable description
                - uptime_seconds (uint64): seconds since service start
        """
        uptime = int(time.monotonic() - self._start_time)
        return ('healthy', 'sys-monitord stub running', uptime)


def main():
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    logger.info('starting')
    service = SysMonitord(bus)
    loop = GLib.MainLoop()
    logger.info('running')
    loop.run()


if __name__ == '__main__':
    main()
