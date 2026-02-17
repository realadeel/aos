#!/usr/bin/env python3
import dbus
import dbus.service
import dbus.mainloop.glib
from gi.repository import GLib
import time
import logging

logging.basicConfig(level=logging.INFO, format='%(name)s: %(message)s')
logger = logging.getLogger('policy-engine')

class PolicyEngine(dbus.service.Object):
    def __init__(self, bus):
        self._start_time = time.monotonic()
        bus_name = dbus.service.BusName('org.agentos.PolicyEngine', bus)
        super().__init__(bus_name, '/org/agentos/PolicyEngine')
        logger.info('registered on D-Bus')

    @dbus.service.method('org.agentos.PolicyEngine',
                         in_signature='', out_signature='sst')
    def Health(self):
        uptime = int(time.monotonic() - self._start_time)
        return ('healthy', 'policy-engine stub running', uptime)

def main():
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    logger.info('starting')
    service = PolicyEngine(bus)
    loop = GLib.MainLoop()
    logger.info('running')
    loop.run()

if __name__ == '__main__':
    main()
