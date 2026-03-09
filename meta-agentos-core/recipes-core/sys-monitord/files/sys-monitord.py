#!/usr/bin/env python3
"""AgentOS System Monitor Service.

Collects CPU, RAM, thermal, disk, and network metrics from /proc and /sys.
Exposes them over D-Bus at org.agentos.SysMonitord with:
  - Properties interface for point-in-time queries
  - Signals on threshold crossings (thermal critical, memory critical)
  - Health() method returning service status

Polling intervals per spec:
  - Thermal: every 2 seconds
  - CPU/RAM: every 5 seconds
  - Disk: every 30 seconds
"""

import dbus
import dbus.service
import dbus.mainloop.glib
from gi.repository import GLib
import os
import time
import json
import logging

logging.basicConfig(level=logging.INFO, format='%(name)s: %(message)s')
logger = logging.getLogger('sys-monitord')

# Thresholds
MEMORY_CRITICAL_MB = 128
THERMAL_CRITICAL_MILLICELSIUS = 80000  # 80°C


def read_file(path):
    """Read a file, return stripped contents or None."""
    try:
        with open(path, 'r') as f:
            return f.read().strip()
    except (OSError, IOError):
        return None


class SysMonitord(dbus.service.Object):
    """D-Bus service exposing real system metrics."""

    IFACE = 'org.agentos.SysMonitord'

    def __init__(self, bus):
        self._start_time = time.monotonic()
        self._bus = bus
        self._bus_name = dbus.service.BusName(self.IFACE, bus)
        super().__init__(self._bus_name, '/org/agentos/SysMonitord')

        # State
        self._cpu = {}         # aggregate + per-core
        self._prev_cpu = {}    # previous /proc/stat snapshot for delta calc
        self._memory = {}
        self._thermal = []     # list of {zone, temp_c, critical_c}
        self._disk = {}
        self._network = {}
        self._status = 'healthy'
        self._details = 'initializing'

        # Alert state (to avoid spamming signals)
        self._memory_critical_fired = False
        self._thermal_critical_fired = {}

        # Initial reads
        self._read_cpu_snapshot()

        # Set up polling timers
        GLib.timeout_add_seconds(2, self._poll_thermal)
        GLib.timeout_add_seconds(5, self._poll_cpu_ram)
        GLib.timeout_add_seconds(30, self._poll_disk)

        # Do an initial poll of everything
        self._poll_cpu_ram()
        self._poll_thermal()
        self._poll_disk()
        self._poll_network()

        self._details = 'running'
        logger.info('registered on D-Bus, polling started')

    def _set_health(self, new_status, new_details):
        """Update health status and emit audit event on change."""
        old_status = self._status
        self._status = new_status
        self._details = new_details
        if old_status != new_status:
            self._emit_audit('service.health.changed', {
                'service': 'sys-monitord',
                'old_status': old_status,
                'new_status': new_status,
            })

    # ── Audit ────────────────────────────────────────────────

    def _emit_audit(self, event_type, data):
        """Log an audit event to the auditor service."""
        try:
            proxy = self._bus.get_object('org.agentos.Auditor',
                                         '/org/agentos/Auditor')
            iface = dbus.Interface(proxy, 'org.agentos.Auditor')
            event = dict(data)
            event['event'] = event_type
            event['source'] = 'sys-monitord'
            iface.LogEvent(json.dumps(event))
        except Exception as e:
            logger.debug('audit emit failed (auditor may not be up): %s', e)

    # ── Polling ──────────────────────────────────────────────

    def _read_cpu_snapshot(self):
        """Read /proc/stat and store raw jiffies."""
        content = read_file('/proc/stat')
        if not content:
            return
        snapshot = {}
        for line in content.splitlines():
            if line.startswith('cpu'):
                parts = line.split()
                name = parts[0]
                values = [int(v) for v in parts[1:]]
                snapshot[name] = values
        self._prev_cpu = snapshot

    def _poll_cpu_ram(self):
        """Poll CPU utilization and memory usage."""
        try:
            self._update_cpu()
            self._update_memory()
        except Exception as e:
            logger.error('cpu/ram poll error: %s', e)
        return True  # keep timer alive

    def _update_cpu(self):
        """Calculate CPU usage from /proc/stat deltas."""
        content = read_file('/proc/stat')
        if not content:
            return
        current = {}
        for line in content.splitlines():
            if line.startswith('cpu'):
                parts = line.split()
                name = parts[0]
                values = [int(v) for v in parts[1:]]
                current[name] = values

        cpu_info = {}
        for name, cur_vals in current.items():
            prev_vals = self._prev_cpu.get(name)
            if prev_vals and len(cur_vals) >= 4 and len(prev_vals) >= 4:
                deltas = [c - p for c, p in zip(cur_vals, prev_vals)]
                total = sum(deltas)
                if total > 0:
                    idle = deltas[3]  # idle is 4th field
                    usage = round(100.0 * (1.0 - idle / total), 1)
                    cpu_info[name] = usage

        self._prev_cpu = current
        self._cpu = cpu_info

    def _update_memory(self):
        """Read memory info from /proc/meminfo."""
        content = read_file('/proc/meminfo')
        if not content:
            return
        mem = {}
        for line in content.splitlines():
            parts = line.split()
            if len(parts) >= 2:
                key = parts[0].rstrip(':')
                mem[key] = int(parts[1])  # kB

        total_mb = mem.get('MemTotal', 0) // 1024
        available_mb = mem.get('MemAvailable', 0) // 1024
        used_mb = total_mb - available_mb

        self._memory = {
            'total_mb': total_mb,
            'available_mb': available_mb,
            'used_mb': used_mb,
            'percent': round(100.0 * used_mb / total_mb, 1) if total_mb > 0 else 0.0,
        }

        # Check critical threshold
        if available_mb < MEMORY_CRITICAL_MB:
            if not self._memory_critical_fired:
                self._memory_critical_fired = True
                logger.warning('CRITICAL: available memory %d MB < %d MB',
                               available_mb, MEMORY_CRITICAL_MB)
                self._set_health('degraded',
                                 'memory critical: %d MB available' %
                                 available_mb)
                self.MemoryCritical(available_mb)
                self._emit_audit('system.memory.critical', {
                    'available_mb': available_mb,
                    'threshold_mb': MEMORY_CRITICAL_MB,
                })
        else:
            if self._memory_critical_fired:
                self._set_health('healthy', 'running')
            self._memory_critical_fired = False

    def _poll_thermal(self):
        """Read thermal zones from /sys/class/thermal/."""
        try:
            self._update_thermal()
        except Exception as e:
            logger.error('thermal poll error: %s', e)
        return True  # keep timer alive

    def _update_thermal(self):
        """Read all thermal zones."""
        thermal_base = '/sys/class/thermal'
        if not os.path.isdir(thermal_base):
            return

        zones = []
        for entry in sorted(os.listdir(thermal_base)):
            if not entry.startswith('thermal_zone'):
                continue
            zone_path = os.path.join(thermal_base, entry)
            temp_str = read_file(os.path.join(zone_path, 'temp'))
            type_str = read_file(os.path.join(zone_path, 'type')) or entry

            if temp_str is None:
                continue

            try:
                temp_mc = int(temp_str)
            except ValueError:
                continue

            temp_c = round(temp_mc / 1000.0, 1)

            # Read trip point 0 as critical threshold
            critical_str = read_file(
                os.path.join(zone_path, 'trip_point_0_temp'))
            critical_c = None
            if critical_str:
                try:
                    critical_c = round(int(critical_str) / 1000.0, 1)
                except ValueError:
                    pass

            zones.append({
                'zone': type_str,
                'temp_c': temp_c,
                'critical_c': critical_c,
            })

            # Check critical threshold
            if temp_mc >= THERMAL_CRITICAL_MILLICELSIUS:
                if not self._thermal_critical_fired.get(type_str):
                    self._thermal_critical_fired[type_str] = True
                    logger.warning('CRITICAL: %s at %.1f°C', type_str, temp_c)
                    self.ThermalCritical(type_str, temp_c)
                    self._emit_audit('system.thermal.critical', {
                        'zone': type_str,
                        'temperature_c': temp_c,
                    })
            else:
                self._thermal_critical_fired[type_str] = False

        self._thermal = zones

    def _poll_disk(self):
        """Read disk usage for root filesystem."""
        try:
            st = os.statvfs('/')
            total_gb = round((st.f_blocks * st.f_frsize) / (1024 ** 3), 1)
            free_gb = round((st.f_bavail * st.f_frsize) / (1024 ** 3), 1)
            used_gb = round(total_gb - free_gb, 1)
            self._disk = {
                'total_gb': total_gb,
                'free_gb': free_gb,
                'used_gb': used_gb,
                'percent': round(100.0 * used_gb / total_gb, 1) if total_gb > 0 else 0.0,
            }
        except Exception as e:
            logger.error('disk poll error: %s', e)
        return True  # keep timer alive

    def _poll_network(self):
        """Read network state for all interfaces.

        Checks /sys/class/net/*/operstate for all non-loopback interfaces.
        Sets 'network_up' to True if ANY interface is 'up'.
        Preserves 'wlan0_state' for backward compatibility.
        """
        try:
            net_info = {}
            any_up = False

            # Check all network interfaces
            net_dir = '/sys/class/net'
            try:
                ifaces = os.listdir(net_dir)
            except OSError:
                ifaces = []

            for iface in ifaces:
                if iface == 'lo':
                    continue  # skip loopback
                operstate = read_file(
                    os.path.join(net_dir, iface, 'operstate'))
                state = operstate or 'unknown'
                net_info['%s_state' % iface] = state
                if state == 'up':
                    any_up = True

            net_info['network_up'] = any_up

            # Try to read wireless signal strength
            wireless = read_file('/proc/net/wireless')
            if wireless:
                for line in wireless.splitlines()[2:]:  # skip headers
                    parts = line.split()
                    if len(parts) >= 4 and parts[0].startswith('wlan0'):
                        try:
                            net_info['wlan0_signal_dbm'] = int(
                                float(parts[3]))
                        except (ValueError, IndexError):
                            pass

            self._network = net_info
        except Exception as e:
            logger.error('network poll error: %s', e)

    # ── D-Bus Signals ────────────────────────────────────────

    @dbus.service.signal(IFACE, signature='i')
    def MemoryCritical(self, available_mb):
        """Emitted when available memory drops below threshold."""
        pass

    @dbus.service.signal(IFACE, signature='sd')
    def ThermalCritical(self, zone, temp_c):
        """Emitted when a thermal zone exceeds critical temperature."""
        pass

    # ── D-Bus Methods ────────────────────────────────────────

    @dbus.service.method(IFACE, in_signature='', out_signature='sst')
    def Health(self):
        """Return service health status."""
        uptime = int(time.monotonic() - self._start_time)
        return (self._status, self._details, uptime)

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def GetCpu(self):
        """Return CPU utilization as JSON.

        Returns JSON: {"cpu": 23.5, "cpu0": 30.1, "cpu1": 17.2, ...}
        """
        return json.dumps(self._cpu)

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def GetMemory(self):
        """Return memory usage as JSON.

        Returns JSON: {"total_mb": 4096, "available_mb": 2048,
                        "used_mb": 2048, "percent": 50.0}
        """
        return json.dumps(self._memory)

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def GetThermal(self):
        """Return thermal zone readings as JSON.

        Returns JSON: [{"zone": "cpu-thermal", "temp_c": 45.2,
                         "critical_c": 85.0}, ...]
        """
        return json.dumps(self._thermal)

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def GetDisk(self):
        """Return root filesystem disk usage as JSON.

        Returns JSON: {"total_gb": 32.0, "free_gb": 25.1,
                        "used_gb": 6.9, "percent": 21.6}
        """
        return json.dumps(self._disk)

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def GetNetwork(self):
        """Return network link state as JSON.

        Returns JSON: {"network_up": true, "eth0_state": "up",
                        "wlan0_state": "down", "wlan0_signal_dbm": -45}
        """
        self._poll_network()  # refresh on demand
        return json.dumps(self._network)

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def GetAll(self):
        """Return all metrics as a single JSON object."""
        self._poll_network()
        return json.dumps({
            'cpu': self._cpu,
            'memory': self._memory,
            'thermal': self._thermal,
            'disk': self._disk,
            'network': self._network,
        })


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
