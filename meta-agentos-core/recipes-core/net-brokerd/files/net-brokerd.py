#!/usr/bin/env python3
"""net-brokerd -- Network egress broker for AgentOS.

All outbound HTTP requests from agents and tools are funnelled through
this service.  It provides an allowlist check (permissive in v0.1) and
tracks per-host statistics for auditing.

Uses Python stdlib urllib.request -- no third-party deps required.
"""

import dbus
import dbus.service
import dbus.mainloop.glib
from gi.repository import GLib
import json
import time
import logging
import threading
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError
from urllib.parse import urlparse

logging.basicConfig(level=logging.INFO, format='%(name)s: %(message)s')
logger = logging.getLogger('net-brokerd')

# v0.1: empty set means *all* hosts allowed.  When populated, only
# listed hostnames may be contacted.
ALLOWLIST = set()

# Default timeout for outbound requests (seconds).
REQUEST_TIMEOUT = 30


class NetBrokerd(dbus.service.Object):
    IFACE = 'org.agentos.NetBrokerd'

    def __init__(self, bus):
        self._start_time = time.monotonic()
        self._bus = bus
        bus_name = dbus.service.BusName(self.IFACE, bus)
        super().__init__(bus_name, '/org/agentos/NetBrokerd')

        # Stats tracking (protected by a lock for thread safety with
        # urllib blocking calls dispatched via GLib idle helpers).
        self._lock = threading.Lock()
        self._total_requests = 0
        self._total_bytes = 0
        self._per_host = {}  # hostname -> {"requests": int, "bytes": int}

        logger.info('registered on D-Bus')

    def _emit_audit(self, event_type, data):
        """Emit audit event to auditor."""
        try:
            proxy = self._bus.get_object('org.agentos.Auditor',
                                          '/org/agentos/Auditor')
            iface = dbus.Interface(proxy, 'org.agentos.Auditor')
            event = dict(data)
            event['event'] = event_type
            event['source'] = 'net-brokerd'
            iface.LogEvent(json.dumps(event))
        except Exception:
            pass

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    def _host_allowed(self, hostname):
        """Return True if *hostname* passes the egress allowlist."""
        if not ALLOWLIST:
            return True  # v0.1: permissive
        return hostname in ALLOWLIST

    def _record_stats(self, hostname, response_bytes):
        """Thread-safe stats accounting."""
        with self._lock:
            self._total_requests += 1
            self._total_bytes += response_bytes
            entry = self._per_host.setdefault(hostname, {'requests': 0, 'bytes': 0})
            entry['requests'] += 1
            entry['bytes'] += response_bytes

    # ------------------------------------------------------------------
    # D-Bus methods
    # ------------------------------------------------------------------

    @dbus.service.method(IFACE, in_signature='', out_signature='sst')
    def Health(self):
        uptime = int(time.monotonic() - self._start_time)
        return ('healthy', 'net-brokerd running', uptime)

    @dbus.service.method(IFACE, in_signature='ssss', out_signature='bis')
    def HttpRequest(self, method, url, headers_json, body):
        """Make an HTTP request on behalf of a caller.

        Parameters
        ----------
        method : str
            HTTP method (GET, POST, PUT, DELETE, ...).
        url : str
            Full URL to request.
        headers_json : str
            JSON object of extra headers (may be "{}").
        body : str
            Request body (empty string for no body).

        Returns (success, status_code, response_body_or_error).
        status_code is 0 when success is False and no HTTP response was
        received (e.g. DNS failure, timeout, blocked host).
        """
        method = str(method).upper()
        url = str(url)
        headers_json = str(headers_json)
        body = str(body)

        # Parse and validate URL.
        try:
            parsed = urlparse(url)
            hostname = parsed.hostname or ''
        except Exception:
            return (False, 0, 'invalid URL')

        if not hostname:
            return (False, 0, 'no hostname in URL')

        if not self._host_allowed(hostname):
            logger.warning('host blocked by allowlist: %s', hostname)
            return (False, 0, 'host not in allowlist')

        # Parse optional headers.
        try:
            extra_headers = json.loads(headers_json) if headers_json else {}
        except json.JSONDecodeError:
            return (False, 0, 'invalid headers JSON')

        # Build request.
        data = body.encode('utf-8') if body else None
        req = Request(url, data=data, method=method)
        for key, value in extra_headers.items():
            req.add_header(str(key), str(value))

        # Set a User-Agent so servers don't reject the request outright.
        if 'User-Agent' not in extra_headers:
            req.add_header('User-Agent', 'AgentOS-NetBrokerd/0.1')

        # Execute.
        try:
            logger.info('HttpRequest %s %s', method, url)
            resp = urlopen(req, timeout=REQUEST_TIMEOUT)
            resp_body = resp.read()
            status = resp.status
            self._record_stats(hostname, len(resp_body))
            logger.info('HttpRequest %s %s -> %d (%d bytes)',
                        method, url, status, len(resp_body))
            self._emit_audit('network.egress', {
                'destination': hostname,
                'method': method,
                'status_code': status,
                'bytes': len(resp_body),
            })
            return (True, status, resp_body.decode('utf-8', errors='replace'))
        except HTTPError as exc:
            # We still got an HTTP response, just an error code.
            try:
                err_body = exc.read()
            except Exception:
                err_body = b''
            self._record_stats(hostname, len(err_body))
            logger.warning('HttpRequest %s %s -> HTTP %d', method, url, exc.code)
            self._emit_audit('network.egress', {
                'destination': hostname,
                'method': method,
                'status_code': exc.code,
                'bytes': len(err_body),
            })
            return (True, exc.code, err_body.decode('utf-8', errors='replace'))
        except URLError as exc:
            logger.error('HttpRequest %s %s -> URLError: %s', method, url, exc.reason)
            return (False, 0, str(exc.reason))
        except Exception as exc:
            logger.exception('HttpRequest error')
            return (False, 0, str(exc))

    @dbus.service.method(IFACE, in_signature='s', out_signature='b')
    def CheckHost(self, hostname):
        """Check whether a hostname is permitted by the egress allowlist."""
        hostname = str(hostname)
        allowed = self._host_allowed(hostname)
        logger.info('CheckHost %s -> %s', hostname, allowed)
        return allowed

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def GetStats(self):
        """Return request statistics as JSON.

        Shape: {
            "total_requests": int,
            "total_bytes": int,
            "uptime_seconds": int,
            "per_host": { hostname: {"requests": int, "bytes": int}, ... }
        }
        """
        with self._lock:
            stats = {
                'total_requests': self._total_requests,
                'total_bytes': self._total_bytes,
                'uptime_seconds': int(time.monotonic() - self._start_time),
                'per_host': dict(self._per_host),
            }
        return json.dumps(stats)


def main():
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    logger.info('starting')
    service = NetBrokerd(bus)
    loop = GLib.MainLoop()
    logger.info('running')
    loop.run()


if __name__ == '__main__':
    main()
