#!/usr/bin/env python3
"""AgentOS Agent Runtime Host.

Runs the agent loop: accepts prompts, calls the LLM via inference-routerd,
invokes tools via broker-dispatchd, maintains session state, and manages
multi-turn conversations.

Spec §5.3: agentd is minimally privileged. All device access goes through
broker-dispatchd. Tool calls emit tool.invoked and tool.completed audit
events.

D-Bus interface: org.agentos.Agentd
  Methods:
    Health()                    → (status, details, uptime)
    Chat(session_id, message)   → JSON response
    NewSession()                → session_id
    ListSessions()              → JSON array of session summaries
    GetSession(session_id)      → JSON session with messages
    EndSession(session_id)      → bool
    GetStats()                  → JSON stats
"""

import dbus
import dbus.service
import dbus.mainloop.glib
from gi.repository import GLib
import json
import time
import uuid
import logging

logging.basicConfig(level=logging.INFO, format='%(name)s: %(message)s')
logger = logging.getLogger('agentd')

# Maximum messages per session before auto-truncation
MAX_SESSION_MESSAGES = 100
# Maximum concurrent sessions
MAX_SESSIONS = 20

# System prompt for the agent
SYSTEM_PROMPT = (
    "You are an assistant running on AgentOS, an agent-native operating "
    "system. You can use tools to interact with the device. Available "
    "tools:\n"
    "- fs_read: Read a file. Args: {\"path\": \"...\"}\n"
    "- fs_write: Write a file. Args: {\"path\": \"...\", \"content\": \"...\"}\n"
    "- fs_list: List directory. Args: {\"path\": \"...\"}\n"
    "- web_request: Make an HTTP request. Args: {\"method\": \"GET\", "
    "\"url\": \"...\"}\n"
    "- system_status: Get device health metrics. No args needed.\n\n"
    "When you want to use a tool, respond with a JSON block:\n"
    "{\"tool\": \"tool_name\", \"args\": {...}}\n\n"
    "After seeing tool results, continue your response to the user. "
    "Be concise and helpful."
)

# Tool definitions the agent can invoke
TOOLS = {
    'fs_read': {
        'capability': 'fs.read',
        'description': 'Read a file from the device filesystem',
    },
    'fs_write': {
        'capability': 'fs.write',
        'description': 'Write content to a file on the device',
    },
    'fs_list': {
        'capability': 'fs.list',
        'description': 'List files in a directory',
    },
    'web_request': {
        'capability': 'network.egress',
        'description': 'Make an HTTP request',
    },
    'system_status': {
        'capability': None,  # direct D-Bus call, not brokered
        'description': 'Get current system health metrics',
    },
}


class Session:
    """An agent conversation session."""

    def __init__(self, session_id=None):
        self.session_id = session_id or str(uuid.uuid4())[:8]
        self.created_at = time.time()
        self.updated_at = time.time()
        self.messages = []  # list of {role, content, timestamp}
        self.tool_calls = 0
        self.llm_calls = 0
        self.active = True

    def add_message(self, role, content):
        """Add a message to the session."""
        self.messages.append({
            'role': role,
            'content': content,
            'timestamp': time.time(),
        })
        self.updated_at = time.time()

        # Truncate old messages if over limit (keep first 2 + recent)
        if len(self.messages) > MAX_SESSION_MESSAGES:
            self.messages = (
                self.messages[:2] + self.messages[-(MAX_SESSION_MESSAGES - 2):]
            )

    def get_anthropic_messages(self):
        """Convert session messages to Anthropic Messages API format."""
        api_messages = []
        for msg in self.messages:
            if msg['role'] in ('user', 'assistant'):
                api_messages.append({
                    'role': msg['role'],
                    'content': msg['content'],
                })
        return api_messages

    def to_dict(self):
        """Serialize session summary."""
        return {
            'session_id': self.session_id,
            'created_at': self.created_at,
            'updated_at': self.updated_at,
            'message_count': len(self.messages),
            'tool_calls': self.tool_calls,
            'llm_calls': self.llm_calls,
            'active': self.active,
        }

    def to_full_dict(self):
        """Serialize session with all messages."""
        d = self.to_dict()
        d['messages'] = self.messages
        return d


class AgentRuntime(dbus.service.Object):
    """D-Bus service hosting the agent runtime."""

    IFACE = 'org.agentos.Agentd'
    PRINCIPAL = 'agent:default'

    def __init__(self, bus):
        self._start_time = time.monotonic()
        self._bus = bus
        self._bus_name = dbus.service.BusName(self.IFACE, bus)
        super().__init__(self._bus_name, '/org/agentos/Agentd')

        self._sessions = {}  # session_id -> Session
        self._stats = {
            'total_chats': 0,
            'total_tool_calls': 0,
            'total_llm_calls': 0,
            'sessions_created': 0,
        }

        logger.info('registered on D-Bus')

    def _get_proxy(self, bus_name, obj_path):
        """Get a D-Bus proxy."""
        try:
            return self._bus.get_object(bus_name, obj_path)
        except dbus.DBusException:
            return None

    def _emit_audit(self, event_type, data):
        """Emit audit event to auditor."""
        try:
            proxy = self._get_proxy('org.agentos.Auditor',
                                    '/org/agentos/Auditor')
            if proxy:
                iface = dbus.Interface(proxy, 'org.agentos.Auditor')
                event = dict(data)
                event['event'] = event_type
                event['source'] = 'agentd'
                event['principal'] = self.PRINCIPAL
                iface.LogEvent(json.dumps(event))
        except Exception:
            pass

    # ── Tool Execution ────────────────────────────────────────

    def _invoke_tool(self, tool_name, args):
        """Invoke a tool through broker-dispatchd.

        Emits tool.invoked and tool.completed audit events per spec.
        Returns (success, result_string).
        """
        if tool_name not in TOOLS:
            return False, 'unknown tool: %s' % tool_name

        tool_def = TOOLS[tool_name]
        start_time = time.monotonic()

        # Emit tool.invoked audit event
        # Redact long content in args for audit
        audit_args = dict(args) if args else {}
        if 'content' in audit_args and len(str(audit_args['content'])) > 200:
            audit_args['content'] = '[%d chars]' % len(
                str(audit_args['content']))

        self._emit_audit('tool.invoked', {
            'tool_id': tool_name,
            'arguments': audit_args,
        })

        try:
            if tool_name == 'system_status':
                result = self._tool_system_status()
            else:
                result = self._tool_via_broker(tool_name, tool_def, args)

            elapsed_ms = int((time.monotonic() - start_time) * 1000)
            success = result.get('success', False) if isinstance(
                result, dict) else True

            # Emit tool.completed audit event
            self._emit_audit('tool.completed', {
                'tool_id': tool_name,
                'duration_ms': elapsed_ms,
                'success': success,
            })

            if isinstance(result, dict):
                return success, json.dumps(result)
            return True, str(result)

        except Exception as e:
            elapsed_ms = int((time.monotonic() - start_time) * 1000)
            self._emit_audit('tool.completed', {
                'tool_id': tool_name,
                'duration_ms': elapsed_ms,
                'success': False,
                'error': str(e),
            })
            return False, str(e)

    def _tool_via_broker(self, tool_name, tool_def, args):
        """Execute a tool through broker-dispatchd."""
        proxy = self._get_proxy('org.agentos.BrokerDispatchd',
                                '/org/agentos/BrokerDispatchd')
        if proxy is None:
            return {'success': False, 'error': 'broker-dispatchd unavailable'}

        iface = dbus.Interface(proxy, 'org.agentos.BrokerDispatchd')
        capability = tool_def['capability']

        # Build action based on tool type
        action = {}
        metadata = {
            'purpose': 'agent tool call',
            'privacy_class': 'private',
            'duration': 'once',
        }

        if tool_name == 'fs_read':
            action = {'path': args.get('path', '')}
        elif tool_name == 'fs_write':
            action = {
                'path': args.get('path', ''),
                'content': args.get('content', ''),
            }
        elif tool_name == 'fs_list':
            action = {'path': args.get('path', '')}
        elif tool_name == 'web_request':
            action = {
                'method': args.get('method', 'GET'),
                'url': args.get('url', ''),
                'headers': args.get('headers', {}),
                'body': args.get('body', ''),
            }

        result_json = iface.RequestCapability(
            self.PRINCIPAL,
            capability,
            json.dumps(action),
            json.dumps(metadata))

        return json.loads(str(result_json))

    def _tool_system_status(self):
        """Get system status directly from sys-monitord."""
        proxy = self._get_proxy('org.agentos.SysMonitord',
                                '/org/agentos/SysMonitord')
        if proxy is None:
            return {'success': False, 'error': 'sys-monitord unavailable'}

        iface = dbus.Interface(proxy, 'org.agentos.SysMonitord')
        all_metrics = json.loads(str(iface.GetAll()))
        health = iface.Health()

        return {
            'success': True,
            'status': str(health[0]),
            'details': str(health[1]),
            'uptime_seconds': int(health[2]),
            'metrics': all_metrics,
        }

    # ── LLM interaction ──────────────────────────────────────

    def _call_llm(self, session):
        """Call inference-routerd with the session's conversation."""
        proxy = self._get_proxy('org.agentos.InferenceRouterd',
                                '/org/agentos/InferenceRouterd')
        if proxy is None:
            return '[error: inference-routerd unavailable]'

        iface = dbus.Interface(proxy, 'org.agentos.InferenceRouterd')

        messages = session.get_anthropic_messages()
        opts = {
            'system': SYSTEM_PROMPT,
            'messages': messages,
            'max_tokens': 128,
            'grammar': 'chat',
        }

        # Use last user message as prompt string for logging
        prompt = ''
        if messages:
            prompt = messages[-1].get('content', '')[:100]

        result_json = iface.Infer('llm', prompt, json.dumps(opts))
        result = json.loads(str(result_json))

        session.llm_calls += 1
        self._stats['total_llm_calls'] += 1

        if result.get('status') == 'ok':
            return result.get('response', '')
        else:
            error = result.get('error', 'unknown error')
            return '[inference error: %s]' % error

    # ── Tool call parsing ────────────────────────────────────

    def _extract_tool_call(self, text):
        """Try to extract a tool call JSON from assistant response.

        Returns (tool_name, args) or (None, None).
        """
        # Try entire response as JSON
        try:
            data = json.loads(text.strip())
            if isinstance(data, dict) and 'tool' in data:
                return data['tool'], data.get('args', {})
        except (json.JSONDecodeError, TypeError):
            pass

        # Try to find JSON block within text
        brace_depth = 0
        start = -1
        for i, ch in enumerate(text):
            if ch == '{':
                if brace_depth == 0:
                    start = i
                brace_depth += 1
            elif ch == '}':
                brace_depth -= 1
                if brace_depth == 0 and start >= 0:
                    try:
                        data = json.loads(text[start:i + 1])
                        if isinstance(data, dict) and 'tool' in data:
                            return data['tool'], data.get('args', {})
                    except (json.JSONDecodeError, TypeError):
                        pass
                    start = -1

        return None, None

    # ── Agent loop ───────────────────────────────────────────

    def _run_agent_turn(self, session, user_message):
        """Execute one full agent turn: LLM call + tool calls.

        1. Add user message to session
        2. Call LLM
        3. If LLM wants to use a tool, execute it
        4. Feed tool result back and call LLM again
        5. Return final response (max 5 tool rounds)
        """
        session.add_message('user', user_message)

        max_tool_rounds = 5
        for round_num in range(max_tool_rounds + 1):
            response = self._call_llm(session)

            # Check for tool call
            tool_name, tool_args = self._extract_tool_call(response)

            if tool_name is None or round_num == max_tool_rounds:
                # Final answer
                session.add_message('assistant', response)
                return response

            # Execute tool
            logger.info('tool call: %s(%s)', tool_name,
                        json.dumps(tool_args)[:100])
            session.tool_calls += 1
            self._stats['total_tool_calls'] += 1

            success, tool_result = self._invoke_tool(tool_name, tool_args)

            # Add messages for context
            session.add_message('assistant', response)
            session.add_message('user',
                                '[Tool result for %s (success=%s)]: %s' % (
                                    tool_name, success, tool_result[:2000]))

        return response

    # ── D-Bus Methods ────────────────────────────────────────

    @dbus.service.method(IFACE, in_signature='', out_signature='sst')
    def Health(self):
        """Return service health status."""
        uptime = int(time.monotonic() - self._start_time)
        details = '%d sessions, %d chats, %d tools, %d llm' % (
            len(self._sessions),
            self._stats['total_chats'],
            self._stats['total_tool_calls'],
            self._stats['total_llm_calls'])
        return ('healthy', details, uptime)

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def NewSession(self):
        """Create a new conversation session. Returns session_id."""
        if len(self._sessions) >= MAX_SESSIONS:
            # Evict oldest inactive session
            oldest = None
            for sid, sess in self._sessions.items():
                if not sess.active:
                    if oldest is None or sess.updated_at < self._sessions[oldest].updated_at:
                        oldest = sid
            if oldest:
                del self._sessions[oldest]
            elif self._sessions:
                oldest = min(self._sessions,
                             key=lambda s: self._sessions[s].updated_at)
                del self._sessions[oldest]

        session = Session()
        self._sessions[session.session_id] = session
        self._stats['sessions_created'] += 1
        logger.info('new session: %s', session.session_id)
        return session.session_id

    @dbus.service.method(IFACE, in_signature='ss', out_signature='s')
    def Chat(self, session_id, message):
        """Send a message and get the agent's response.

        Args:
            session_id: session to chat in ("" for auto-create)
            message: user's message text

        Returns JSON: {session_id, response, tool_calls_made, error}
        """
        session_id = str(session_id)
        message = str(message)

        if not message.strip():
            return json.dumps({
                'session_id': session_id,
                'response': '',
                'error': 'empty message',
            })

        # Auto-create session if needed
        if not session_id or session_id not in self._sessions:
            session_id = self.NewSession()

        session = self._sessions[session_id]
        if not session.active:
            return json.dumps({
                'session_id': session_id,
                'response': '',
                'error': 'session ended',
            })

        self._stats['total_chats'] += 1
        tool_calls_before = session.tool_calls

        try:
            response = self._run_agent_turn(session, message)
            tool_calls_made = session.tool_calls - tool_calls_before

            return json.dumps({
                'session_id': session_id,
                'response': response,
                'tool_calls_made': tool_calls_made,
                'error': '',
            })
        except Exception as e:
            logger.error('chat error: %s', e)
            return json.dumps({
                'session_id': session_id,
                'response': '',
                'error': str(e),
            })

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def ListSessions(self):
        """List all sessions as JSON array."""
        sessions = [s.to_dict() for s in self._sessions.values()]
        sessions.sort(key=lambda s: s['updated_at'], reverse=True)
        return json.dumps(sessions)

    @dbus.service.method(IFACE, in_signature='s', out_signature='s')
    def GetSession(self, session_id):
        """Get a session with full message history."""
        session_id = str(session_id)
        session = self._sessions.get(session_id)
        if session:
            return json.dumps(session.to_full_dict())
        return json.dumps(None)

    @dbus.service.method(IFACE, in_signature='s', out_signature='b')
    def EndSession(self, session_id):
        """End a session. Returns True if found and ended."""
        session_id = str(session_id)
        session = self._sessions.get(session_id)
        if session:
            session.active = False
            logger.info('ended session: %s', session_id)
            return True
        return False

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def GetStats(self):
        """Return agent runtime statistics as JSON."""
        stats = dict(self._stats)
        stats['active_sessions'] = sum(
            1 for s in self._sessions.values() if s.active)
        stats['total_sessions'] = len(self._sessions)
        stats['uptime_seconds'] = int(
            time.monotonic() - self._start_time)
        return json.dumps(stats)


def main():
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    logger.info('starting')
    service = AgentRuntime(bus)
    loop = GLib.MainLoop()
    logger.info('running')
    loop.run()


if __name__ == '__main__':
    main()
