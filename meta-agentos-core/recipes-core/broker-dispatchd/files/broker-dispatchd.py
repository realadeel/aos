#!/usr/bin/env python3
"""AgentOS Capability Dispatch Broker.

Single entry point for all capability requests from agents and tools.
Routes requests to domain brokers after policy check.

Flow:
  1. Receive capability request via D-Bus
  2. Call policy-engine with request + principal identity
  3. On allow: forward to the relevant domain broker
  4. On deny: return denial + reason to caller
  5. Emit audit event regardless of outcome
"""

import dbus
import dbus.service
import dbus.mainloop.glib
from gi.repository import GLib
import json
import time
import logging
import uuid

logging.basicConfig(level=logging.INFO, format='%(name)s: %(message)s')
logger = logging.getLogger('broker-dispatchd')

# Capability prefix -> (D-Bus bus name, object path, interface)
BROKER_MAP = {
    'fs.': ('org.agentos.FsBrokerd',
            '/org/agentos/FsBrokerd',
            'org.agentos.FsBrokerd'),
    'network.': ('org.agentos.NetBrokerd',
                 '/org/agentos/NetBrokerd',
                 'org.agentos.NetBrokerd'),
    'audio.': ('org.agentos.AudioBrokerd',
               '/org/agentos/AudioBrokerd',
               'org.agentos.AudioBrokerd'),
    'bluetooth.': ('org.agentos.AudioBrokerd',
                   '/org/agentos/AudioBrokerd',
                   'org.agentos.AudioBrokerd'),
}


class BrokerDispatchService(dbus.service.Object):
    """Central capability dispatch broker."""

    IFACE = 'org.agentos.BrokerDispatchd'

    def __init__(self, bus, proxy_factory=None):
        self._start_time = time.monotonic()
        self._bus = bus
        self._proxy_factory = proxy_factory
        self._bus_name = dbus.service.BusName(self.IFACE, bus)
        super().__init__(self._bus_name, '/org/agentos/BrokerDispatchd')
        self._request_count = 0
        self._allow_count = 0
        self._deny_count = 0
        self._pending_requests = {}
        logger.info('registered on D-Bus')

    def _get_proxy(self, bus_name, obj_path):
        """Get a D-Bus proxy for a service."""
        if self._proxy_factory:
            return self._proxy_factory(bus_name, obj_path)
        try:
            return self._bus.get_object(bus_name, obj_path)
        except dbus.DBusException as e:
            logger.error('cannot reach %s: %s', bus_name, e)
            return None

    def _call_policy(self, principal, capability, metadata):
        """Call the policy engine to evaluate a request.

        Returns dict: {action, rule_name, constraints, reason}
        Falls back to deny-all if policy-engine is unavailable.
        """
        try:
            proxy = self._get_proxy('org.agentos.PolicyEngine',
                                    '/org/agentos/PolicyEngine')
            if proxy is None:
                return {
                    'action': 'deny',
                    'rule_name': '__policy_unavailable__',
                    'constraints': {},
                    'reason': 'policy-engine unreachable, deny-all',
                }

            iface = dbus.Interface(proxy, 'org.agentos.PolicyEngine')
            result_json = iface.Evaluate(
                principal, capability, json.dumps(metadata))
            return json.loads(str(result_json))
        except Exception as e:
            logger.error('policy evaluation failed: %s', e)
            return {
                'action': 'deny',
                'rule_name': '__policy_error__',
                'constraints': {},
                'reason': 'policy evaluation error: %s' % e,
            }

    def _emit_audit(self, event_type, data):
        """Emit an audit event to the auditor service.

        Non-blocking — failure to audit does not block the request.
        """
        try:
            proxy = self._get_proxy('org.agentos.Auditor',
                                    '/org/agentos/Auditor')
            if proxy is None:
                return

            iface = dbus.Interface(proxy, 'org.agentos.Auditor')
            event = dict(data)
            event['event'] = event_type
            iface.LogEvent(json.dumps(event))
        except Exception as e:
            logger.warning('audit emission failed: %s', e)

    def _find_broker(self, capability):
        """Find the domain broker for a capability."""
        for prefix, broker_info in BROKER_MAP.items():
            if capability.startswith(prefix):
                return broker_info
        return None

    def _redact_action(self, action):
        """Return an audit/UI-safe action summary."""
        redacted = dict(action) if action else {}
        if 'content' in redacted and len(str(redacted['content'])) > 200:
            redacted['content'] = '[%d chars]' % len(str(redacted['content']))
        if 'body' in redacted and len(str(redacted['body'])) > 200:
            redacted['body'] = '[%d chars]' % len(str(redacted['body']))
        if 'headers' in redacted and isinstance(redacted['headers'], dict):
            headers = dict(redacted['headers'])
            for key in list(headers):
                if key.lower() in ('authorization', 'x-api-key', 'cookie'):
                    headers[key] = '[redacted]'
            redacted['headers'] = headers
        return redacted

    def _approval_summary(self, request_id, request):
        """Serialize a pending approval without exposing oversized payloads."""
        return {
            'request_id': request_id,
            'principal': request['principal'],
            'capability': request['capability'],
            'action': self._redact_action(request['action']),
            'metadata': request['metadata'],
            'rule_name': request['rule_name'],
            'prompt_text': request['prompt_text'],
            'created_at': request['created_at'],
        }

    def _create_pending_request(self, principal, capability, action, metadata,
                                policy_result):
        """Store a policy-prompted capability request for later approval."""
        request_id = str(uuid.uuid4())[:12]
        prompt_text = policy_result.get('prompt_message',
                                        'User consent required')
        self._pending_requests[request_id] = {
            'principal': principal,
            'capability': capability,
            'action': dict(action) if action else {},
            'metadata': dict(metadata) if metadata else {},
            'rule_name': policy_result.get('rule_name', ''),
            'prompt_text': prompt_text,
            'created_at': time.time(),
        }
        return request_id

    def _execute_allowed_request(self, principal, capability, action,
                                 policy_result):
        """Dispatch an already-authorized capability request."""
        broker_info = self._find_broker(capability)

        if broker_info is None:
            reason = 'no broker for capability: %s' % capability

            self._emit_audit('capability.denied', {
                'principal': principal,
                'capability': capability,
                'reason': reason,
            })

            return {
                'allowed': True,
                'result': None,
                'reason': reason,
                'rule_name': policy_result.get('rule_name', ''),
            }

        bus_name, obj_path, iface_name = broker_info
        broker_result = self._dispatch_to_broker(
            bus_name, obj_path, iface_name, capability, action)

        self._emit_audit('capability.allowed', {
            'principal': principal,
            'capability': capability,
            'constraints': policy_result.get('constraints', {}),
            'rule_name': policy_result.get('rule_name', ''),
        })

        logger.info('ALLOWED: %s requesting %s -> %s',
                    principal, capability, bus_name)

        return {
            'allowed': True,
            'result': broker_result,
            'reason': 'allowed',
            'rule_name': policy_result.get('rule_name', ''),
        }

    @dbus.service.method(IFACE, in_signature='', out_signature='sst')
    def Health(self):
        """Return service health status."""
        uptime = int(time.monotonic() - self._start_time)
        details = '%d requests (%d allowed, %d denied)' % (
            self._request_count, self._allow_count, self._deny_count)
        return ('healthy', details, uptime)

    @dbus.service.method(IFACE, in_signature='ssss', out_signature='s')
    def RequestCapability(self, principal, capability, action_json,
                          metadata_json):
        """Request a capability on behalf of a principal.

        This is the primary entry point for all capability requests.

        Args:
            principal: identity, e.g. "agent:default", "tool:web-search"
            capability: e.g. "fs.read:/tmp/data", "network.egress"
            action_json: JSON describing what to do, broker-specific.
                e.g. for fs.read: {"path": "/tmp/data/file.txt"}
                e.g. for network.egress: {"method": "GET", "url": "..."}
            metadata_json: policy metadata (privacy_class, purpose, etc.)

        Returns:
            JSON: {allowed: bool, result: <broker response or null>,
                   reason: str, rule_name: str}
        """
        self._request_count += 1
        principal = str(principal)
        capability = str(capability)

        try:
            action = json.loads(action_json) if action_json else {}
        except (json.JSONDecodeError, TypeError):
            action = {}

        try:
            metadata = json.loads(metadata_json) if metadata_json else {}
        except (json.JSONDecodeError, TypeError):
            metadata = {}

        # Step 1: Policy check
        policy_result = self._call_policy(principal, capability, metadata)
        policy_action = policy_result.get('action', 'deny')

        # Emit capability.requested audit event
        self._emit_audit('capability.requested', {
            'principal': principal,
            'capability': capability,
            'metadata': metadata,
        })

        if policy_action == 'prompt':
            request_id = self._create_pending_request(
                principal, capability, action, metadata, policy_result)
            pending = self._pending_requests[request_id]
            self._emit_audit('capability.prompted', {
                'request_id': request_id,
                'principal': principal,
                'capability': capability,
                'action': self._redact_action(action),
                'prompt_text': pending['prompt_text'],
                'rule_name': policy_result.get('rule_name', ''),
            })
            logger.info('PROMPTED: %s requesting %s (%s)',
                        principal, capability, request_id)
            return json.dumps({
                'allowed': False,
                'result': None,
                'reason': 'user consent required: %s' % pending['prompt_text'],
                'rule_name': policy_result.get('rule_name', ''),
                'needs_consent': True,
                'request_id': request_id,
                'request': self._approval_summary(request_id, pending),
            })

        if policy_action != 'allow':
            self._deny_count += 1
            reason = policy_result.get('reason', 'denied by policy')

            # Emit capability.denied audit event
            self._emit_audit('capability.denied', {
                'principal': principal,
                'capability': capability,
                'reason': reason,
                'rule_name': policy_result.get('rule_name', ''),
            })

            logger.info('DENIED: %s requesting %s (%s)',
                         principal, capability, reason)

            return json.dumps({
                'allowed': False,
                'result': None,
                'reason': reason,
                'rule_name': policy_result.get('rule_name', ''),
            })

        # Step 2: Route to domain broker
        self._allow_count += 1
        result = self._execute_allowed_request(
            principal, capability, action, policy_result)
        return json.dumps(result)

    def _dispatch_to_broker(self, bus_name, obj_path, iface_name,
                            capability, action):
        """Forward a request to the appropriate domain broker."""
        try:
            proxy = self._get_proxy(bus_name, obj_path)
            if proxy is None:
                return {'error': 'broker unavailable: %s' % bus_name}

            iface = dbus.Interface(proxy, iface_name)

            # Route based on capability type
            if capability.startswith('fs.read'):
                path = action.get('path', '')
                scope = action.get('scope', 'default')
                success, data = iface.ReadFile(path, scope)
                return {'success': bool(success), 'data': str(data)}

            elif capability.startswith('fs.write'):
                path = action.get('path', '')
                content = action.get('content', '')
                scope = action.get('scope', 'default')
                success, error = iface.WriteFile(path, content, scope)
                return {'success': bool(success), 'error': str(error)}

            elif capability.startswith('fs.list'):
                path = action.get('path', '')
                scope = action.get('scope', 'default')
                success, data = iface.ListDir(path, scope)
                return {'success': bool(success), 'data': str(data)}

            elif capability.startswith('network.egress'):
                method = action.get('method', 'GET')
                url = action.get('url', '')
                headers = json.dumps(action.get('headers', {}))
                body = action.get('body', '')
                success, status, resp = iface.HttpRequest(
                    method, url, headers, body)
                return {
                    'success': bool(success),
                    'status_code': int(status),
                    'body': str(resp),
                }

            elif capability == 'audio.capture':
                socket_path = action.get('socket_path', '')
                success, error = iface.StartCapture(socket_path)
                return {'success': bool(success), 'error': str(error)}

            elif capability == 'audio.capture.stop':
                success = iface.StopCapture()
                return {'success': bool(success)}

            elif capability == 'audio.playback':
                socket_path = action.get('socket_path', '')
                success, error = iface.StartPlayback(socket_path)
                return {'success': bool(success), 'error': str(error)}

            elif capability == 'audio.playback.stop':
                success = iface.StopPlayback()
                return {'success': bool(success)}

            elif capability == 'audio.device':
                device_name = action.get('device', 'default')
                direction = action.get('direction', 'both')
                success, error = iface.SetAudioDevice(device_name, direction)
                return {'success': bool(success), 'error': str(error)}

            elif capability.startswith('audio.'):
                state_json = iface.GetAudioState()
                return json.loads(str(state_json))

            else:
                return {'error': 'unhandled capability: %s' % capability}

        except Exception as e:
            logger.error('broker dispatch failed: %s', e)
            return {'error': 'dispatch failed: %s' % e}

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def GetStats(self):
        """Return dispatch statistics as JSON."""
        return json.dumps({
            'total_requests': self._request_count,
            'allowed': self._allow_count,
            'denied': self._deny_count,
            'pending_approvals': len(self._pending_requests),
            'uptime_seconds': int(time.monotonic() - self._start_time),
        })

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def ListPendingApprovals(self):
        """Return pending policy approval requests as JSON."""
        pending = [
            self._approval_summary(request_id, request)
            for request_id, request in self._pending_requests.items()
        ]
        pending.sort(key=lambda req: req['created_at'])
        return json.dumps(pending)

    @dbus.service.method(IFACE, in_signature='s', out_signature='s')
    def ApproveRequest(self, request_id):
        """Approve and execute a pending capability request."""
        request_id = str(request_id)
        request = self._pending_requests.pop(request_id, None)
        if request is None:
            return json.dumps({
                'allowed': False,
                'result': None,
                'reason': 'approval request not found',
            })

        self._allow_count += 1
        self._emit_audit('capability.approved', {
            'request_id': request_id,
            'principal': request['principal'],
            'capability': request['capability'],
            'rule_name': request['rule_name'],
        })

        policy_result = {
            'rule_name': request['rule_name'],
            'constraints': {},
        }
        result = self._execute_allowed_request(
            request['principal'],
            request['capability'],
            request['action'],
            policy_result)
        result['request_id'] = request_id
        return json.dumps(result)

    @dbus.service.method(IFACE, in_signature='ss', out_signature='s')
    def DenyRequest(self, request_id, reason):
        """Deny and discard a pending capability request."""
        request_id = str(request_id)
        reason = str(reason) or 'denied by user'
        request = self._pending_requests.pop(request_id, None)
        if request is None:
            return json.dumps({
                'denied': False,
                'reason': 'approval request not found',
            })

        self._deny_count += 1
        self._emit_audit('capability.denied', {
            'request_id': request_id,
            'principal': request['principal'],
            'capability': request['capability'],
            'reason': reason,
            'rule_name': request['rule_name'],
        })
        logger.info('DENIED BY USER: %s requesting %s (%s)',
                    request['principal'], request['capability'], request_id)
        return json.dumps({
            'denied': True,
            'request_id': request_id,
            'reason': reason,
        })


def main():
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    logger.info('starting')
    service = BrokerDispatchService(bus)
    loop = GLib.MainLoop()
    logger.info('running')
    loop.run()


if __name__ == '__main__':
    main()
