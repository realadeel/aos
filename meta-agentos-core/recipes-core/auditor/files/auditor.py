#!/usr/bin/env python3
"""AgentOS Audit Log Service.

Append-only audit log for all agent actions, capability decisions,
inference routing, and tool usage. Events are stored as JSON lines.

Features:
  - LogEvent() D-Bus method for structured audit event ingestion
  - Append-only log at /var/log/agentos/audit.log
  - Log rotation: 50MB per file, 3 rotations retained
  - Query() method for searching recent events
  - In-memory ring buffer (1000 events) as fallback if disk fails
"""

import dbus
import dbus.service
import dbus.mainloop.glib
from gi.repository import GLib
import collections
import json
import os
import time
import logging

logging.basicConfig(level=logging.INFO, format='%(name)s: %(message)s')
logger = logging.getLogger('auditor')

LOG_DIR = '/var/log/agentos'
LOG_FILE = os.path.join(LOG_DIR, 'audit.log')
MAX_LOG_SIZE = 50 * 1024 * 1024  # 50MB
MAX_ROTATIONS = 3
RING_BUFFER_SIZE = 1000


class AuditLog:
    """Manages the append-only audit log with rotation."""

    def __init__(self, log_file=LOG_FILE):
        self.log_file = log_file
        self.ring_buffer = collections.deque(maxlen=RING_BUFFER_SIZE)
        self.event_count = 0
        self._disk_ok = True

        # Ensure log directory exists
        log_dir = os.path.dirname(self.log_file)
        try:
            os.makedirs(log_dir, exist_ok=True)
            # Test write access
            with open(self.log_file, 'a') as f:
                pass
            logger.info('audit log: %s', self.log_file)
        except OSError as e:
            logger.error('cannot write to %s: %s — buffering in memory',
                         self.log_file, e)
            self._disk_ok = False

    def append(self, event):
        """Append an event to the log. Returns True on success."""
        # Always add to ring buffer for queries
        self.ring_buffer.append(event)
        self.event_count += 1

        if not self._disk_ok:
            return False

        try:
            # Check rotation
            self._maybe_rotate()

            # Append
            line = json.dumps(event, separators=(',', ':')) + '\n'
            with open(self.log_file, 'a') as f:
                f.write(line)
            return True
        except OSError as e:
            logger.error('write failed: %s', e)
            self._disk_ok = False
            return False

    def _maybe_rotate(self):
        """Rotate log file if it exceeds MAX_LOG_SIZE."""
        try:
            size = os.path.getsize(self.log_file)
        except OSError:
            return

        if size < MAX_LOG_SIZE:
            return

        logger.info('rotating log (size=%d bytes)', size)

        # Delete oldest rotation
        oldest = '%s.%d' % (self.log_file, MAX_ROTATIONS)
        if os.path.exists(oldest):
            os.unlink(oldest)

        # Shift existing rotations
        for i in range(MAX_ROTATIONS - 1, 0, -1):
            src = '%s.%d' % (self.log_file, i)
            dst = '%s.%d' % (self.log_file, i + 1)
            if os.path.exists(src):
                os.rename(src, dst)

        # Rotate current
        os.rename(self.log_file, '%s.1' % self.log_file)

    def query(self, event_type=None, principal=None, limit=100):
        """Query recent events from the ring buffer.

        Args:
            event_type: filter by event type (e.g. "capability.denied")
            principal: filter by principal
            limit: max results to return

        Returns:
            list of matching events (most recent first)
        """
        results = []
        for event in reversed(self.ring_buffer):
            if event_type and event.get('event') != event_type:
                continue
            if principal and event.get('principal') != principal:
                continue
            results.append(event)
            if len(results) >= limit:
                break
        return results

    def flush_buffer(self):
        """Try to flush ring buffer to disk if disk is now available."""
        if self._disk_ok:
            return 0

        try:
            os.makedirs(os.path.dirname(self.log_file), exist_ok=True)
            with open(self.log_file, 'a') as f:
                pass
            self._disk_ok = True
        except OSError:
            return 0

        flushed = 0
        for event in self.ring_buffer:
            try:
                line = json.dumps(event, separators=(',', ':')) + '\n'
                with open(self.log_file, 'a') as f:
                    f.write(line)
                flushed += 1
            except OSError:
                self._disk_ok = False
                break

        logger.info('flushed %d buffered events to disk', flushed)
        return flushed


class AuditorService(dbus.service.Object):
    """D-Bus service for audit log ingestion and query."""

    IFACE = 'org.agentos.Auditor'

    def __init__(self, bus):
        self._start_time = time.monotonic()
        self._bus_name = dbus.service.BusName(self.IFACE, bus)
        super().__init__(self._bus_name, '/org/agentos/Auditor')
        self._log = AuditLog()
        logger.info('registered on D-Bus')

    @dbus.service.method(IFACE, in_signature='', out_signature='sst')
    def Health(self):
        """Return service health status."""
        uptime = int(time.monotonic() - self._start_time)
        disk_status = 'disk ok' if self._log._disk_ok else 'disk failed'
        details = '%d events logged, %s' % (
            self._log.event_count, disk_status)
        return ('healthy', details, uptime)

    @dbus.service.method(IFACE, in_signature='s', out_signature='b')
    def LogEvent(self, event_json):
        """Log an audit event.

        Args:
            event_json: JSON string with event data. Expected fields:
                - event: event type (e.g. "capability.requested")
                - principal: who initiated (e.g. "agent:default")
                - Additional fields per event type (see spec Appendix B)

        Returns:
            True if written to disk, False if only buffered in memory.
        """
        try:
            event = json.loads(event_json)
        except (json.JSONDecodeError, TypeError):
            logger.error('invalid event JSON')
            return False

        # Add server-side timestamp
        event['timestamp'] = time.time()
        event['timestamp_iso'] = time.strftime(
            '%Y-%m-%dT%H:%M:%SZ', time.gmtime())

        return self._log.append(event)

    @dbus.service.method(IFACE, in_signature='ssi', out_signature='s')
    def Query(self, event_type, principal, limit):
        """Query recent audit events.

        Args:
            event_type: filter by event type (empty string for all)
            principal: filter by principal (empty string for all)
            limit: max number of results (0 for default 100)

        Returns:
            JSON array of matching events, most recent first.
        """
        et = str(event_type) if event_type else None
        pr = str(principal) if principal else None
        lim = int(limit) if limit > 0 else 100

        results = self._log.query(
            event_type=et, principal=pr, limit=lim)
        return json.dumps(results)

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def Stats(self):
        """Return audit log statistics.

        Returns:
            JSON: {event_count, buffer_size, disk_ok, log_file}
        """
        return json.dumps({
            'event_count': self._log.event_count,
            'buffer_size': len(self._log.ring_buffer),
            'disk_ok': self._log._disk_ok,
            'log_file': self._log.log_file,
        })


def main():
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    logger.info('starting')
    service = AuditorService(bus)
    loop = GLib.MainLoop()
    logger.info('running')
    loop.run()


if __name__ == '__main__':
    main()
