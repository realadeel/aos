#!/usr/bin/env python3
"""AgentOS Web Control Plane.

Serves a web UI on port 8080 and provides REST API endpoints
that proxy D-Bus calls to backend services.

D-Bus interface: org.agentos.UiWeb
  Methods:
    Health() -> (status, details, uptime)
"""

import dbus
import dbus.service
import dbus.mainloop.glib
from gi.repository import GLib
from http.server import HTTPServer, BaseHTTPRequestHandler
from socketserver import ThreadingMixIn
import json
import mimetypes
import os
import threading
import time
import logging
import urllib.parse

logging.basicConfig(level=logging.INFO, format='%(name)s: %(message)s')
logger = logging.getLogger('ui-web')

HTTP_PORT = 8080
STATIC_DIR = '/usr/share/agentos/ui-web'

# All AgentOS services for health polling
SERVICES = [
    ('sys-monitord',      'org.agentos.SysMonitord',       '/org/agentos/SysMonitord'),
    ('auditor',           'org.agentos.Auditor',           '/org/agentos/Auditor'),
    ('policy-engine',     'org.agentos.PolicyEngine',      '/org/agentos/PolicyEngine'),
    ('audio-brokerd',     'org.agentos.AudioBrokerd',      '/org/agentos/AudioBrokerd'),
    ('fs-brokerd',        'org.agentos.FsBrokerd',         '/org/agentos/FsBrokerd'),
    ('net-brokerd',       'org.agentos.NetBrokerd',        '/org/agentos/NetBrokerd'),
    ('broker-dispatchd',  'org.agentos.BrokerDispatchd',   '/org/agentos/BrokerDispatchd'),
    ('agentd',            'org.agentos.Agentd',            '/org/agentos/Agentd'),
    ('taskd',             'org.agentos.Taskd',             '/org/agentos/Taskd'),
    ('inference-routerd', 'org.agentos.InferenceRouterd',  '/org/agentos/InferenceRouterd'),
    ('model-managerd',    'org.agentos.ModelManagerd',     '/org/agentos/ModelManagerd'),
    ('voice-pipelined',   'org.agentos.VoicePipelined',    '/org/agentos/VoicePipelined'),
    ('update-managerd',   'org.agentos.UpdateManagerd',    '/org/agentos/UpdateManagerd'),
    ('ui-web',            'org.agentos.UiWeb',             '/org/agentos/UiWeb'),
]

mimetypes.add_type('application/javascript', '.js')
mimetypes.add_type('text/css', '.css')


class DBusClient:
    """Thread-safe D-Bus method caller for REST API handlers."""

    def __init__(self):
        self._bus = dbus.SystemBus()

    def call(self, bus_name, obj_path, iface_name, method, *args):
        """Call a D-Bus method. Returns (ok, result_or_error)."""
        try:
            proxy = self._bus.get_object(bus_name, obj_path)
            iface = dbus.Interface(proxy, iface_name)
            result = getattr(iface, method)(*args)
            return True, result
        except Exception as e:
            return False, str(e)


class UiWeb(dbus.service.Object):
    """D-Bus service for health checks."""

    IFACE = 'org.agentos.UiWeb'

    def __init__(self, bus):
        self._start_time = time.monotonic()
        bus_name = dbus.service.BusName(self.IFACE, bus)
        super().__init__(bus_name, '/org/agentos/UiWeb')
        logger.info('registered on D-Bus')

    @dbus.service.method(IFACE, in_signature='', out_signature='sst')
    def Health(self):
        uptime = int(time.monotonic() - self._start_time)
        return ('healthy', 'http on port %d' % HTTP_PORT, uptime)


class ApiHandler(BaseHTTPRequestHandler):
    """HTTP handler for static files and REST API."""

    dbus_client = None

    def log_message(self, fmt, *args):
        logger.info('%s %s', self.client_address[0], fmt % args)

    # ── Helpers ───────────────────────────────────────────

    def _send_json(self, code, data):
        body = json.dumps(data).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', len(body))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self):
        length = int(self.headers.get('Content-Length', 0))
        return self.rfile.read(length) if length else b''

    def _parse_json_body(self):
        body = self._read_body()
        if not body:
            return {}
        try:
            return json.loads(body)
        except (json.JSONDecodeError, TypeError):
            return None

    def _dbus(self, bus_name, method, *args):
        """D-Bus call using standard path/iface convention."""
        obj_path = '/' + bus_name.replace('.', '/')
        return self.dbus_client.call(bus_name, obj_path, bus_name,
                                     method, *args)

    # ── Routing ───────────────────────────────────────────

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        if path == '/api/health':
            self._handle_health()
        elif path == '/api/system':
            self._handle_system()
        elif path == '/api/sessions':
            self._handle_list_sessions()
        elif path.startswith('/api/sessions/'):
            parts = path.split('/')
            sid = parts[3] if len(parts) > 3 else ''
            self._handle_get_session(sid)
        elif path == '/api/tasks':
            self._handle_list_tasks()
        elif path == '/api/inference':
            self._handle_inference()
        elif path == '/api/policies':
            self._handle_list_policies()
        elif path == '/api/approvals':
            self._handle_list_approvals()
        elif path == '/api/audit':
            self._handle_audit(query)
        elif path == '/api/update/status':
            self._handle_update_status()
        elif path == '/api/update/slots':
            self._handle_update_slots()
        else:
            self._serve_static(path)

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path

        if path == '/api/chat':
            self._handle_chat()
        elif path == '/api/sessions':
            self._handle_new_session()
        elif path == '/api/tasks':
            self._handle_create_task()
        elif path.startswith('/api/tasks/') and path.endswith('/cancel'):
            self._handle_task_action(path.split('/')[3], 'CancelTask')
        elif path.startswith('/api/tasks/') and path.endswith('/pause'):
            self._handle_task_action(path.split('/')[3], 'PauseTask')
        elif path.startswith('/api/tasks/') and path.endswith('/resume'):
            self._handle_task_action(path.split('/')[3], 'ResumeTask')
        elif path == '/api/policies/evaluate':
            self._handle_policy_evaluate()
        elif path == '/api/policies/reload':
            self._handle_policy_reload()
        elif path.startswith('/api/approvals/') and path.endswith('/approve'):
            self._handle_approval_action(path.split('/')[3], 'ApproveRequest')
        elif path.startswith('/api/approvals/') and path.endswith('/deny'):
            self._handle_approval_deny(path.split('/')[3])
        elif path == '/api/update/install':
            self._handle_update_install()
        elif path == '/api/update/mark-good':
            self._handle_update_mark_good()
        else:
            self._send_json(404, {'error': 'not found'})

    def do_DELETE(self):
        path = urllib.parse.urlparse(self.path).path
        if path.startswith('/api/sessions/'):
            parts = path.split('/')
            sid = parts[3] if len(parts) > 3 else ''
            self._handle_end_session(sid)
        else:
            self._send_json(404, {'error': 'not found'})

    # ── Static files ──────────────────────────────────────

    def _serve_static(self, path):
        if path in ('/', ''):
            path = '/index.html'

        safe = os.path.normpath(path.lstrip('/'))
        if safe.startswith('..'):
            self._send_json(403, {'error': 'forbidden'})
            return

        file_path = os.path.join(STATIC_DIR, safe)
        if not os.path.abspath(file_path).startswith(
                os.path.abspath(STATIC_DIR)):
            self._send_json(403, {'error': 'forbidden'})
            return

        if not os.path.isfile(file_path):
            self._send_json(404, {'error': 'not found'})
            return

        ctype = mimetypes.guess_type(file_path)[0] or 'application/octet-stream'

        with open(file_path, 'rb') as f:
            content = f.read()

        self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', len(content))
        self.end_headers()
        self.wfile.write(content)

    # ── Health ────────────────────────────────────────────

    def _handle_health(self):
        results = {}
        for name, bus_name, obj_path in SERVICES:
            ok, result = self.dbus_client.call(
                bus_name, obj_path, bus_name, 'Health')
            if ok:
                results[name] = {
                    'status': str(result[0]),
                    'details': str(result[1]),
                    'uptime': int(result[2]),
                }
            else:
                results[name] = {
                    'status': 'unreachable',
                    'details': str(result),
                    'uptime': 0,
                }
        self._send_json(200, results)

    # ── System metrics ────────────────────────────────────

    def _handle_system(self):
        ok, result = self._dbus('org.agentos.SysMonitord', 'GetAll')
        if ok:
            self._send_json(200, json.loads(str(result)))
        else:
            self._send_json(502, {'error': str(result)})

    # ── Chat / Sessions ───────────────────────────────────

    def _handle_chat(self):
        data = self._parse_json_body()
        if data is None:
            self._send_json(400, {'error': 'invalid JSON'})
            return
        message = data.get('message', '')
        if not message:
            self._send_json(400, {'error': 'message required'})
            return
        session_id = data.get('session_id', '')
        ok, result = self._dbus('org.agentos.Agentd', 'Chat',
                                session_id, message)
        if ok:
            self._send_json(200, json.loads(str(result)))
        else:
            self._send_json(502, {'error': str(result)})

    def _handle_new_session(self):
        ok, result = self._dbus('org.agentos.Agentd', 'NewSession')
        if ok:
            self._send_json(200, {'session_id': str(result)})
        else:
            self._send_json(502, {'error': str(result)})

    def _handle_list_sessions(self):
        ok, result = self._dbus('org.agentos.Agentd', 'ListSessions')
        if ok:
            self._send_json(200, json.loads(str(result)))
        else:
            self._send_json(502, {'error': str(result)})

    def _handle_get_session(self, session_id):
        ok, result = self._dbus('org.agentos.Agentd', 'GetSession',
                                session_id)
        if ok:
            self._send_json(200, json.loads(str(result)))
        else:
            self._send_json(502, {'error': str(result)})

    def _handle_end_session(self, session_id):
        ok, result = self._dbus('org.agentos.Agentd', 'EndSession',
                                session_id)
        if ok:
            self._send_json(200, {'ended': bool(result)})
        else:
            self._send_json(502, {'error': str(result)})

    # ── Tasks ─────────────────────────────────────────────

    def _handle_list_tasks(self):
        ok, result = self._dbus('org.agentos.Taskd', 'ListTasks')
        if ok:
            self._send_json(200, json.loads(str(result)))
        else:
            self._send_json(502, {'error': str(result)})

    def _handle_create_task(self):
        data = self._parse_json_body()
        if data is None:
            self._send_json(400, {'error': 'invalid JSON'})
            return
        name = data.get('name', '')
        task_type = data.get('type', 'oneshot')
        config = data.get('config', {})
        if not name:
            self._send_json(400, {'error': 'name required'})
            return
        ok, result = self._dbus('org.agentos.Taskd', 'CreateTask',
                                name, task_type, json.dumps(config))
        if ok:
            self._send_json(200, json.loads(str(result)))
        else:
            self._send_json(502, {'error': str(result)})

    def _handle_task_action(self, task_id, method):
        ok, result = self._dbus('org.agentos.Taskd', method, task_id)
        if ok:
            self._send_json(200, {'success': bool(result)})
        else:
            self._send_json(502, {'error': str(result)})

    # ── Inference ─────────────────────────────────────────

    def _handle_inference(self):
        ok_s, stats = self._dbus('org.agentos.InferenceRouterd', 'GetStats')
        ok_r, route = self._dbus('org.agentos.InferenceRouterd',
                                 'GetRoutePreview')
        data = {}
        data['stats'] = json.loads(str(stats)) if ok_s else {'error': str(stats)}
        data['route_preview'] = json.loads(str(route)) if ok_r else {
            'error': str(route)}
        self._send_json(200, data)

    # ── Policies ──────────────────────────────────────────

    def _handle_list_policies(self):
        ok, result = self._dbus('org.agentos.PolicyEngine', 'ListRules')
        if ok:
            self._send_json(200, json.loads(str(result)))
        else:
            self._send_json(502, {'error': str(result)})

    def _handle_policy_evaluate(self):
        data = self._parse_json_body()
        if data is None:
            self._send_json(400, {'error': 'invalid JSON'})
            return
        principal = data.get('principal', '')
        capability = data.get('capability', '')
        metadata = data.get('metadata', {})
        ok, result = self._dbus('org.agentos.PolicyEngine', 'Evaluate',
                                principal, capability, json.dumps(metadata))
        if ok:
            self._send_json(200, json.loads(str(result)))
        else:
            self._send_json(502, {'error': str(result)})

    def _handle_policy_reload(self):
        ok, result = self._dbus('org.agentos.PolicyEngine', 'Reload')
        if ok:
            self._send_json(200, json.loads(str(result)))
        else:
            self._send_json(502, {'error': str(result)})

    # ── Approvals ─────────────────────────────────────────

    def _handle_list_approvals(self):
        ok, result = self._dbus('org.agentos.BrokerDispatchd',
                                'ListPendingApprovals')
        if ok:
            self._send_json(200, json.loads(str(result)))
        else:
            self._send_json(502, {'error': str(result)})

    def _handle_approval_action(self, request_id, method):
        ok, result = self._dbus('org.agentos.BrokerDispatchd',
                                method, request_id)
        if ok:
            self._send_json(200, json.loads(str(result)))
        else:
            self._send_json(502, {'error': str(result)})

    def _handle_approval_deny(self, request_id):
        data = self._parse_json_body()
        reason = ''
        if data:
            reason = data.get('reason', '')
        ok, result = self._dbus('org.agentos.BrokerDispatchd',
                                'DenyRequest', request_id, reason)
        if ok:
            self._send_json(200, json.loads(str(result)))
        else:
            self._send_json(502, {'error': str(result)})

    # ── Audit ─────────────────────────────────────────────

    def _handle_audit(self, query):
        event_type = query.get('type', [''])[0]
        principal = query.get('principal', [''])[0]
        try:
            limit = int(query.get('limit', ['100'])[0])
        except (ValueError, IndexError):
            limit = 100
        ok, result = self._dbus('org.agentos.Auditor', 'Query',
                                event_type, principal, limit)
        if ok:
            self._send_json(200, json.loads(str(result)))
        else:
            self._send_json(502, {'error': str(result)})


    # ── Update ─────────────────────────────────────────────

    def _handle_update_status(self):
        ok, result = self._dbus('org.agentos.UpdateManagerd', 'GetStatus')
        if ok:
            self._send_json(200, json.loads(str(result)))
        else:
            self._send_json(502, {'error': str(result)})

    def _handle_update_slots(self):
        ok, result = self._dbus('org.agentos.UpdateManagerd', 'GetSlotStatus')
        if ok:
            self._send_json(200, json.loads(str(result)))
        else:
            self._send_json(502, {'error': str(result)})

    def _handle_update_install(self):
        data = self._parse_json_body()
        if data is None:
            return
        source = data.get('source', '')
        if not source:
            self._send_json(400, {'error': 'missing source path'})
            return
        ok, result = self._dbus('org.agentos.UpdateManagerd', 'Install', source)
        if ok:
            self._send_json(200, json.loads(str(result)))
        else:
            self._send_json(502, {'error': str(result)})

    def _handle_update_mark_good(self):
        ok, result = self._dbus('org.agentos.UpdateManagerd', 'MarkGood')
        if ok:
            self._send_json(200, json.loads(str(result)))
        else:
            self._send_json(502, {'error': str(result)})


class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True


def main():
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()

    logger.info('starting')
    service = UiWeb(bus)

    ApiHandler.dbus_client = DBusClient()

    server = ThreadedHTTPServer(('0.0.0.0', HTTP_PORT), ApiHandler)
    http_thread = threading.Thread(target=server.serve_forever, daemon=True)
    http_thread.start()
    logger.info('http on port %d', HTTP_PORT)

    loop = GLib.MainLoop()
    logger.info('running')
    loop.run()


if __name__ == '__main__':
    main()
