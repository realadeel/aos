#!/usr/bin/env python3
"""AgentOS Update Manager Service.

Wraps RAUC's D-Bus API (de.pengutronix.rauc.Installer) with an
AgentOS-native interface. Handles bundle installation, slot status
queries, mark-good operations, rollback detection, and audit events.

Device-agnostic: all device-specific knowledge lives in RAUC's
system.conf, not in this service.
"""

import dbus
import dbus.service
import dbus.mainloop.glib
from gi.repository import GLib
import json
import logging
import os
import time

logging.basicConfig(level=logging.INFO, format='%(name)s: %(message)s')
logger = logging.getLogger('update-managerd')

RAUC_BUS_NAME = 'de.pengutronix.rauc'
RAUC_OBJ_PATH = '/'
RAUC_INSTALLER_IFACE = 'de.pengutronix.rauc.Installer'
RAUC_PROPS_IFACE = 'org.freedesktop.DBus.Properties'

EXPECTED_SLOT_FILE = '/data/rauc/expected-slot'
MARK_GOOD_DELAY_S = 60

REQUIRED_SERVICES = [
    ('sys-monitord', 'org.agentos.SysMonitord', '/org/agentos/SysMonitord'),
    ('auditor', 'org.agentos.Auditor', '/org/agentos/Auditor'),
    ('policy-engine', 'org.agentos.PolicyEngine', '/org/agentos/PolicyEngine'),
    ('audio-brokerd', 'org.agentos.AudioBrokerd', '/org/agentos/AudioBrokerd'),
    ('fs-brokerd', 'org.agentos.FsBrokerd', '/org/agentos/FsBrokerd'),
    ('net-brokerd', 'org.agentos.NetBrokerd', '/org/agentos/NetBrokerd'),
    ('broker-dispatchd', 'org.agentos.BrokerDispatchd', '/org/agentos/BrokerDispatchd'),
    ('agentd', 'org.agentos.Agentd', '/org/agentos/Agentd'),
    ('inference-routerd', 'org.agentos.InferenceRouterd', '/org/agentos/InferenceRouterd'),
    ('model-managerd', 'org.agentos.ModelManagerd', '/org/agentos/ModelManagerd'),
    ('taskd', 'org.agentos.Taskd', '/org/agentos/Taskd'),
    ('ui-web', 'org.agentos.UiWeb', '/org/agentos/UiWeb'),
]

OPTIONAL_SERVICES = [
    ('voice-pipelined', 'org.agentos.VoicePipelined', '/org/agentos/VoicePipelined'),
]


class UpdateManagerd(dbus.service.Object):
    def __init__(self, bus):
        self._bus = bus
        self._start_time = time.monotonic()
        self._status = 'healthy'
        self._details = 'starting'
        self._installing = False
        self._install_progress = 0
        self._install_message = ''
        self._last_error = ''

        bus_name = dbus.service.BusName('org.agentos.UpdateManagerd', bus)
        super().__init__(bus_name, '/org/agentos/UpdateManagerd')
        logger.info('registered on D-Bus')

        # Check for rollback on startup
        GLib.idle_add(self._check_rollback)

        # Schedule auto mark-good
        GLib.timeout_add_seconds(MARK_GOOD_DELAY_S, self._auto_mark_good)

        self._details = 'running'

    # ── RAUC proxy helpers ──────────────────────────────────

    def _rauc_proxy(self):
        """Get a fresh RAUC D-Bus proxy."""
        proxy = self._bus.get_object(RAUC_BUS_NAME, RAUC_OBJ_PATH)
        return proxy

    def _rauc_iface(self):
        return dbus.Interface(self._rauc_proxy(), RAUC_INSTALLER_IFACE)

    def _rauc_props(self):
        return dbus.Interface(self._rauc_proxy(), RAUC_PROPS_IFACE)

    def _rauc_get_prop(self, name):
        try:
            return self._rauc_props().Get(RAUC_INSTALLER_IFACE, name)
        except Exception as e:
            logger.warning('failed to read RAUC property %s: %s', name, e)
            return None

    # ── Audit ───────────────────────────────────────────────

    def _emit_audit(self, event_type, data):
        try:
            proxy = self._bus.get_object('org.agentos.Auditor',
                                         '/org/agentos/Auditor')
            iface = dbus.Interface(proxy, 'org.agentos.Auditor')
            event = dict(data)
            event['event'] = event_type
            event['source'] = 'update-managerd'
            iface.LogEvent(json.dumps(event))
        except Exception as e:
            logger.debug('audit emit failed: %s', e)

    # ── Rollback detection ──────────────────────────────────

    def _check_rollback(self):
        """Compare booted slot against expected slot to detect rollback."""
        try:
            booted = str(self._rauc_get_prop('BootSlot') or '')
            if not booted:
                logger.info('no boot slot info (RAUC may not be ready)')
                return False

            expected = ''
            if os.path.exists(EXPECTED_SLOT_FILE):
                with open(EXPECTED_SLOT_FILE) as f:
                    expected = f.read().strip()

            if expected and expected != booted:
                logger.warning('ROLLBACK DETECTED: expected slot %s, booted %s',
                               expected, booted)
                self._emit_audit('update.rollback', {
                    'from_slot': expected,
                    'to_slot': booted,
                    'reason': 'boot_counter_exhausted',
                })

            # Update expected slot to current
            self._write_expected_slot(booted)
            logger.info('booted slot: %s', booted)

        except Exception as e:
            logger.warning('rollback check failed: %s', e)

        return False  # don't repeat

    def _write_expected_slot(self, slot):
        try:
            os.makedirs(os.path.dirname(EXPECTED_SLOT_FILE), exist_ok=True)
            with open(EXPECTED_SLOT_FILE, 'w') as f:
                f.write(slot + '\n')
        except Exception as e:
            logger.warning('failed to write expected slot: %s', e)

    # ── Auto mark-good ──────────────────────────────────────

    def _auto_mark_good(self):
        """Mark current slot as good if all services are healthy."""
        try:
            healthy = self._check_all_services()
            if healthy:
                self._do_mark_good()
                logger.info('auto mark-good: all services healthy')
            else:
                logger.warning('auto mark-good: skipped — not all services healthy')
        except Exception as e:
            logger.warning('auto mark-good failed: %s', e)

        return False  # don't repeat

    def _check_all_services(self):
        """Check Health() on all AgentOS services."""
        for name, bus_name, obj_path in REQUIRED_SERVICES:
            try:
                proxy = self._bus.get_object(bus_name, obj_path)
                iface = dbus.Interface(proxy, bus_name)
                status, _, _ = iface.Health()
                if str(status) != 'healthy':
                    logger.warning('service %s is not healthy: %s', name, status)
                    return False
            except Exception as e:
                logger.warning('service %s health check failed: %s', name, e)
                return False

        for name, bus_name, obj_path in OPTIONAL_SERVICES:
            try:
                proxy = self._bus.get_object(bus_name, obj_path)
                iface = dbus.Interface(proxy, bus_name)
                status, _, _ = iface.Health()
                if str(status) != 'healthy':
                    logger.info('optional service %s is not healthy: %s',
                                name, status)
            except Exception as e:
                logger.info('optional service %s unavailable: %s', name, e)

        return True

    def _do_mark_good(self):
        """Tell RAUC to mark the booted slot as good."""
        try:
            self._rauc_iface().Mark('good', 'booted')
        except Exception as e:
            logger.warning('RAUC Mark failed: %s', e)

    # ── D-Bus methods ───────────────────────────────────────

    @dbus.service.method('org.agentos.UpdateManagerd',
                         in_signature='', out_signature='sst')
    def Health(self):
        uptime = int(time.monotonic() - self._start_time)
        return (self._status, self._details, uptime)

    @dbus.service.method('org.agentos.UpdateManagerd',
                         in_signature='', out_signature='s')
    def GetStatus(self):
        result = {
            'booted_slot': str(self._rauc_get_prop('BootSlot') or 'unknown'),
            'operation': str(self._rauc_get_prop('Operation') or 'unknown'),
            'last_error': str(self._rauc_get_prop('LastError') or ''),
            'installing': self._installing,
            'progress': self._install_progress,
            'progress_message': self._install_message,
        }
        return json.dumps(result)

    @dbus.service.method('org.agentos.UpdateManagerd',
                         in_signature='s', out_signature='s')
    def Install(self, source):
        source = str(source)

        if self._installing:
            return json.dumps({'error': 'installation already in progress'})

        if not os.path.isfile(source):
            return json.dumps({'error': 'bundle not found: %s' % source})

        logger.info('installing bundle: %s', source)
        self._installing = True
        self._install_progress = 0
        self._install_message = 'starting'
        self._last_error = ''

        self._emit_audit('update.downloaded', {
            'source': source,
            'size_bytes': os.path.getsize(source),
        })

        try:
            rauc = self._rauc_iface()

            # Subscribe to progress via PropertiesChanged
            self._rauc_proxy().connect_to_signal(
                'PropertiesChanged',
                self._on_rauc_properties_changed,
                dbus_interface='org.freedesktop.DBus.Properties',
            )

            # Trigger async install
            rauc.InstallBundle(source, {})

        except Exception as e:
            self._installing = False
            error = str(e)
            logger.error('install failed: %s', error)
            self._last_error = error
            return json.dumps({'error': error})

        return json.dumps({'status': 'installing', 'source': source})

    @dbus.service.method('org.agentos.UpdateManagerd',
                         in_signature='', out_signature='s')
    def MarkGood(self):
        try:
            self._do_mark_good()
            booted = str(self._rauc_get_prop('BootSlot') or 'unknown')
            logger.info('marked slot %s as good', booted)
            return json.dumps({'status': 'ok', 'slot': booted})
        except Exception as e:
            return json.dumps({'error': str(e)})

    @dbus.service.method('org.agentos.UpdateManagerd',
                         in_signature='', out_signature='s')
    def GetSlotStatus(self):
        try:
            rauc = self._rauc_iface()
            raw = rauc.GetSlotStatus()
            slots = []
            for slot_name, props in raw:
                slot = {'name': str(slot_name)}
                for k, v in props.items():
                    slot[str(k)] = str(v)
                slots.append(slot)
            return json.dumps(slots)
        except Exception as e:
            return json.dumps({'error': str(e)})

    # ── D-Bus signals ───────────────────────────────────────

    @dbus.service.signal('org.agentos.UpdateManagerd',
                         signature='is')
    def UpdateProgress(self, percentage, message):
        pass

    @dbus.service.signal('org.agentos.UpdateManagerd',
                         signature='bs')
    def UpdateCompleted(self, success, message):
        pass

    # ── RAUC progress tracking ──────────────────────────────

    def _on_rauc_properties_changed(self, interface, changed, invalidated):
        if interface != RAUC_INSTALLER_IFACE:
            return

        if 'Progress' in changed:
            progress = changed['Progress']
            if len(progress) >= 3:
                pct = int(progress[0])
                msg = str(progress[1])
                self._install_progress = pct
                self._install_message = msg
                self.UpdateProgress(pct, msg)
                logger.info('install progress: %d%% — %s', pct, msg)

                # Detect signature verification
                if 'verified' in msg.lower() or 'checking' in msg.lower():
                    self._emit_audit('update.verified', {
                        'progress': pct,
                    })

        if 'Operation' in changed:
            op = str(changed['Operation'])
            if op == 'idle' and self._installing:
                self._installing = False
                error = str(self._rauc_get_prop('LastError') or '')
                if error:
                    logger.error('install completed with error: %s', error)
                    self._last_error = error
                    self.UpdateCompleted(False, error)
                else:
                    logger.info('install completed successfully')
                    # Record which slot we expect to boot into next
                    booted = str(self._rauc_get_prop('BootSlot') or '')
                    # After install, the other slot becomes primary
                    new_slot = 'B' if booted == 'A' else 'A'
                    self._write_expected_slot(new_slot)

                    self._emit_audit('update.applied', {
                        'previous_slot': booted,
                        'new_slot': new_slot,
                    })
                    self.UpdateCompleted(True, 'update applied, reboot to activate')


def main():
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    logger.info('starting')
    service = UpdateManagerd(bus)
    loop = GLib.MainLoop()
    logger.info('running')
    loop.run()


if __name__ == '__main__':
    main()
