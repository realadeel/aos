#!/usr/bin/env python3
"""AgentOS Agent Runtime Host.

Runs the agent loop: accepts prompts, calls the LLM via inference-routerd,
invokes tools via broker-dispatchd, maintains session state, and manages
multi-turn conversations. Persistent memory via SQLite (FTS5 search).

Spec §5.3: agentd is minimally privileged. All device access goes through
broker-dispatchd. Tool calls emit tool.invoked and tool.completed audit
events.

D-Bus interface: org.agentos.Agentd
  Methods:
    Health()                    → (status, details, uptime)
    Chat(session_id, message)   → JSON response with turn metadata
    NewSession()                → session_id
    ListSessions()              → JSON array of session summaries
    GetSession(session_id)      → JSON session with messages
    EndSession(session_id)      → bool
    GetStats()                  → JSON stats
    SearchMemories(query)       → JSON array of matching memories
    AddMemory(content, category)→ bool
    ListMemories(limit)         → JSON array of recent memories
    DeleteMemory(memory_id)     → bool
"""

import dbus
import dbus.service
import dbus.mainloop.glib
from gi.repository import GLib
import json
import os
import sqlite3
import time
import uuid
import logging

logging.basicConfig(level=logging.INFO, format='%(name)s: %(message)s')
logger = logging.getLogger('agentd')

# Maximum messages per session before auto-truncation
MAX_SESSION_MESSAGES = 100
# Maximum concurrent sessions
MAX_SESSIONS = 20
# Persistent memory database (on /data partition, survives OTA)
DB_PATH = '/var/lib/agentos/data/memory.db'
# Flush dirty sessions to disk every 30 seconds
FLUSH_INTERVAL_SECS = 30
# Patterns that trigger automatic memory extraction from user messages
REMEMBER_PATTERNS = [
    'remember that', 'my name is', 'i prefer', 'i like',
    'i always', 'i live', 'i work', 'call me',
]

# System prompt for the agent
SYSTEM_PROMPT = (
    "You are an assistant running on aOS, an agent-native operating "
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


class MemoryStore:
    """SQLite-backed persistent memory for agent sessions and facts.

    Stores conversation sessions, messages, and extracted memories
    (facts/preferences) with FTS5 full-text search.
    DB lives on /data partition and survives OTA updates.
    """

    def __init__(self, db_path=DB_PATH):
        self._db_path = db_path
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self._db = sqlite3.connect(db_path)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._init_schema()
        logger.info('memory store opened: %s', db_path)

    def _init_schema(self):
        """Create tables if they don't exist."""
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS sessions (
                session_id TEXT PRIMARY KEY,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                active INTEGER DEFAULT 1,
                tool_calls INTEGER DEFAULT 0,
                llm_calls INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL REFERENCES sessions(session_id),
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                timestamp REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_messages_session
                ON messages(session_id, timestamp);
            CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                content TEXT NOT NULL,
                source_session TEXT,
                category TEXT DEFAULT 'fact',
                created_at REAL NOT NULL,
                accessed_at REAL NOT NULL
            );
        """)
        # FTS5 virtual table — created separately (can't use IF NOT EXISTS)
        try:
            self._db.execute(
                "CREATE VIRTUAL TABLE memories_fts USING fts5("
                "content, content=memories, content_rowid=id)")
        except sqlite3.OperationalError:
            pass  # already exists
        self._db.commit()

    def save_session(self, session):
        """Persist a session's metadata and messages."""
        c = self._db
        c.execute(
            "INSERT OR REPLACE INTO sessions "
            "(session_id, created_at, updated_at, active, tool_calls, llm_calls) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (session.session_id, session.created_at, session.updated_at,
             1 if session.active else 0, session.tool_calls, session.llm_calls))
        # Delete existing messages and rewrite (simple, correct)
        c.execute("DELETE FROM messages WHERE session_id = ?",
                  (session.session_id,))
        for msg in session.messages:
            c.execute(
                "INSERT INTO messages (session_id, role, content, timestamp) "
                "VALUES (?, ?, ?, ?)",
                (session.session_id, msg['role'], msg['content'],
                 msg['timestamp']))
        c.commit()

    def load_sessions(self):
        """Load all active sessions from disk. Returns dict of session_id→Session."""
        sessions = {}
        rows = self._db.execute(
            "SELECT * FROM sessions WHERE active = 1 "
            "ORDER BY updated_at DESC LIMIT ?", (MAX_SESSIONS,)).fetchall()
        for row in rows:
            s = Session(session_id=row['session_id'])
            s.created_at = row['created_at']
            s.updated_at = row['updated_at']
            s.active = bool(row['active'])
            s.tool_calls = row['tool_calls']
            s.llm_calls = row['llm_calls']
            # Load messages
            msgs = self._db.execute(
                "SELECT role, content, timestamp FROM messages "
                "WHERE session_id = ? ORDER BY timestamp",
                (row['session_id'],)).fetchall()
            s.messages = [
                {'role': m['role'], 'content': m['content'],
                 'timestamp': m['timestamp']} for m in msgs]
            sessions[s.session_id] = s
        return sessions

    def delete_session(self, session_id):
        """Remove a session and its messages."""
        self._db.execute("DELETE FROM messages WHERE session_id = ?",
                         (session_id,))
        self._db.execute("DELETE FROM sessions WHERE session_id = ?",
                         (session_id,))
        self._db.commit()

    def add_memory(self, content, source_session=None, category='fact'):
        """Store an extracted fact or preference."""
        now = time.time()
        c = self._db.execute(
            "INSERT INTO memories (content, source_session, category, "
            "created_at, accessed_at) VALUES (?, ?, ?, ?, ?)",
            (content, source_session, category, now, now))
        # Keep FTS index in sync
        self._db.execute(
            "INSERT INTO memories_fts(rowid, content) VALUES (?, ?)",
            (c.lastrowid, content))
        self._db.commit()
        logger.info('memory stored: %s', content[:60])
        return c.lastrowid

    def search_memories(self, query, limit=5):
        """FTS5 keyword search across memories."""
        if not query or not query.strip():
            return []
        try:
            rows = self._db.execute(
                "SELECT m.id, m.content, m.category, m.created_at "
                "FROM memories_fts f JOIN memories m ON f.rowid = m.id "
                "WHERE memories_fts MATCH ? ORDER BY rank LIMIT ?",
                (query, limit)).fetchall()
            # Update accessed_at for returned memories
            ids = [r['id'] for r in rows]
            if ids:
                placeholders = ','.join('?' * len(ids))
                self._db.execute(
                    "UPDATE memories SET accessed_at = ? WHERE id IN (%s)"
                    % placeholders, [time.time()] + ids)
                self._db.commit()
            return [dict(r) for r in rows]
        except sqlite3.OperationalError:
            return []  # malformed query

    def list_memories(self, limit=10):
        """Get most recent memories."""
        rows = self._db.execute(
            "SELECT id, content, category, source_session, created_at "
            "FROM memories ORDER BY created_at DESC LIMIT ?",
            (limit,)).fetchall()
        return [dict(r) for r in rows]

    def delete_memory(self, memory_id):
        """Remove a memory by ID."""
        self._db.execute(
            "DELETE FROM memories_fts WHERE rowid = ?", (memory_id,))
        self._db.execute(
            "DELETE FROM memories WHERE id = ?", (memory_id,))
        self._db.commit()

    def session_count(self):
        """Total sessions in DB."""
        row = self._db.execute("SELECT COUNT(*) FROM sessions").fetchone()
        return row[0] if row else 0

    def memory_count(self):
        """Total memories in DB."""
        row = self._db.execute("SELECT COUNT(*) FROM memories").fetchone()
        return row[0] if row else 0


class AgentRuntime(dbus.service.Object):
    """D-Bus service hosting the agent runtime."""

    IFACE = 'org.agentos.Agentd'
    PRINCIPAL = 'agent:default'

    def __init__(self, bus):
        self._start_time = time.monotonic()
        self._bus = bus
        self._bus_name = dbus.service.BusName(self.IFACE, bus)
        super().__init__(self._bus_name, '/org/agentos/Agentd')

        # Persistent memory store (SQLite)
        try:
            self._memory = MemoryStore()
        except Exception as e:
            logger.error('failed to open memory store: %s', e)
            self._memory = None

        # Load sessions from disk (recover state after restart)
        if self._memory:
            self._sessions = self._memory.load_sessions()
            logger.info('restored %d sessions from disk', len(self._sessions))
        else:
            self._sessions = {}

        self._dirty_sessions = set()  # session IDs needing flush
        self._stats = {
            'total_chats': 0,
            'total_tool_calls': 0,
            'total_llm_calls': 0,
            'sessions_created': 0,
        }

        # Periodic flush of dirty sessions to SQLite
        GLib.timeout_add_seconds(FLUSH_INTERVAL_SECS, self._flush_sessions)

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

    def _summarize_inference(self, result):
        """Return a compact inference summary safe for UI/API responses."""
        trace = result.get('trace') if isinstance(result, dict) else None
        if isinstance(trace, dict):
            return trace

        summary = {
            'request_id': result.get('request_id', ''),
            'backend': result.get('backend', ''),
            'model': result.get('model', ''),
            'status': result.get('status', ''),
            'latency_ms': result.get('latency_ms', 0),
            'route_decision': result.get('route_decision', {}),
            'policy_decision': result.get('policy_decision', {}),
            'usage': result.get('usage', {}),
            'cost': result.get('cost'),
        }
        if result.get('fallback_from'):
            summary['fallback_from'] = result.get('fallback_from')
        if result.get('error'):
            summary['error'] = result.get('error')
        return summary

    def _call_llm(self, session, turn_trace=None):
        """Call inference-routerd with the session's conversation."""
        proxy = self._get_proxy('org.agentos.InferenceRouterd',
                                '/org/agentos/InferenceRouterd')
        if proxy is None:
            return '[error: inference-routerd unavailable]'

        iface = dbus.Interface(proxy, 'org.agentos.InferenceRouterd')

        messages = session.get_anthropic_messages()

        # Inject relevant memories into system prompt
        system = SYSTEM_PROMPT
        if self._memory and messages:
            last_msg = messages[-1].get('content', '')
            memories = self._memory.search_memories(last_msg, limit=3)
            if memories:
                memory_ctx = "\n\nThings you remember:\n" + "\n".join(
                    "- %s" % m['content'] for m in memories)
                system = SYSTEM_PROMPT + memory_ctx

        opts = {
            'system': system,
            'messages': messages,
            'max_tokens': 64,
            'grammar': 'chat',
        }

        # Use last user message as prompt string for logging
        prompt = ''
        if messages:
            prompt = messages[-1].get('content', '')[:100]

        result = self._call_inference(iface, 'llm', prompt, opts, timeout=120)

        session.llm_calls += 1
        self._stats['total_llm_calls'] += 1

        if turn_trace is not None:
            turn_trace['model_calls'].append(
                self._summarize_inference(result))

        if result.get('status') == 'ok':
            return result.get('response', '')
        else:
            error = result.get('error', 'unknown error')
            return '[inference error: %s]' % error

    def _call_inference(self, iface, request_type, prompt, opts, timeout=120):
        """Call inference-routerd without blocking agentd's main loop.

        agentd itself is a D-Bus service. Waiting synchronously on another
        D-Bus service from inside a method handler can block the GLib main
        loop long enough for dbus-daemon to declare agentd unresponsive.
        """
        state = {
            'result_json': None,
            'error': None,
        }
        loop = GLib.MainLoop()

        def _on_reply(result_json):
            state['result_json'] = str(result_json)
            loop.quit()

        def _on_error(error):
            state['error'] = error
            loop.quit()

        iface.Infer(
            request_type,
            prompt,
            json.dumps(opts),
            reply_handler=_on_reply,
            error_handler=_on_error,
            timeout=timeout)

        if state['result_json'] is None and state['error'] is None:
            loop.run()

        if state['error'] is not None:
            raise RuntimeError(str(state['error']))

        return json.loads(state['result_json'])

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

    def _summarize_tool_result(self, tool_name, args, success, result_text):
        """Return a compact tool summary with large payloads redacted."""
        summary = {
            'tool': tool_name,
            'success': success,
            'args': {},
            'result': {},
        }
        if args:
            summary['args'] = dict(args)
            if 'content' in summary['args']:
                content = str(summary['args']['content'])
                summary['args']['content'] = '[%d chars]' % len(content)

        try:
            parsed = json.loads(result_text)
            if isinstance(parsed, dict):
                summary['result'] = {
                    'allowed': parsed.get('allowed'),
                    'needs_consent': parsed.get('needs_consent', False),
                    'request_id': parsed.get('request_id', ''),
                    'reason': parsed.get('reason', ''),
                    'rule_name': parsed.get('rule_name', ''),
                }
                broker_result = parsed.get('result')
                if isinstance(broker_result, dict):
                    summary['result']['broker_success'] = broker_result.get(
                        'success')
                    if broker_result.get('status_code') is not None:
                        summary['result']['status_code'] = broker_result.get(
                            'status_code')
                    if broker_result.get('error'):
                        summary['result']['error'] = broker_result.get(
                            'error')
            else:
                summary['result'] = {'text': str(parsed)[:200]}
        except (json.JSONDecodeError, TypeError):
            summary['result'] = {'text': str(result_text)[:200]}

        return summary

    def _run_agent_turn(self, session, user_message):
        """Execute one full agent turn: LLM call + tool calls.

        1. Add user message to session
        2. Call LLM
        3. If LLM wants to use a tool, execute it
        4. Feed tool result back and call LLM again
        5. Return final response (max 5 tool rounds)
        """
        session.add_message('user', user_message)
        turn_trace = {
            'started_at': time.time(),
            'model_calls': [],
            'tool_calls': [],
        }

        max_tool_rounds = 5
        for round_num in range(max_tool_rounds + 1):
            response = self._call_llm(session, turn_trace=turn_trace)

            # Check for tool call
            tool_name, tool_args = self._extract_tool_call(response)

            if tool_name is None or round_num == max_tool_rounds:
                # Final answer
                session.add_message('assistant', response)
                turn_trace['completed_at'] = time.time()
                turn_trace['duration_ms'] = int(
                    (turn_trace['completed_at'] - turn_trace['started_at'])
                    * 1000)
                return response, turn_trace

            # Execute tool
            logger.info('tool call: %s(%s)', tool_name,
                        json.dumps(tool_args)[:100])
            session.tool_calls += 1
            self._stats['total_tool_calls'] += 1

            success, tool_result = self._invoke_tool(tool_name, tool_args)
            turn_trace['tool_calls'].append(
                self._summarize_tool_result(
                    tool_name, tool_args, success, tool_result))

            # Add messages for context
            session.add_message('assistant', response)
            session.add_message('user',
                                '[Tool result for %s (success=%s)]: %s' % (
                                    tool_name, success, tool_result[:2000]))

        turn_trace['completed_at'] = time.time()
        turn_trace['duration_ms'] = int(
            (turn_trace['completed_at'] - turn_trace['started_at']) * 1000)
        return response, turn_trace

    # ── Persistence ────────────────────────────────────────────

    def _flush_sessions(self):
        """Periodic callback: save dirty sessions to SQLite."""
        if not self._memory or not self._dirty_sessions:
            return True  # keep timer alive
        for sid in list(self._dirty_sessions):
            session = self._sessions.get(sid)
            if session:
                try:
                    self._memory.save_session(session)
                except Exception as e:
                    logger.error('flush session %s: %s', sid, e)
        self._dirty_sessions.clear()
        return True  # keep timer alive

    def _extract_memory(self, message, session_id):
        """Check if user message contains something to remember."""
        if not self._memory:
            return
        lower = message.lower()
        for pattern in REMEMBER_PATTERNS:
            if pattern in lower:
                # Extract the fact (everything from the pattern onward)
                idx = lower.index(pattern)
                fact = message[idx:].strip()
                # Clean up trailing punctuation for storage
                fact = fact.rstrip('.!?')
                if len(fact) > 10:  # skip trivially short matches
                    self._memory.add_memory(fact, source_session=session_id,
                                            category='fact')
                    self._emit_audit('memory.stored', {
                        'category': 'fact',
                        'length': len(fact),
                    })
                return  # one extraction per message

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
        # Persist immediately
        if self._memory:
            try:
                self._memory.save_session(session)
            except Exception as e:
                logger.error('save new session: %s', e)
        logger.info('new session: %s', session.session_id)
        return session.session_id

    @dbus.service.method(IFACE, in_signature='ss', out_signature='s')
    def Chat(self, session_id, message):
        """Send a message and get the agent's response.

        Args:
            session_id: session to chat in ("" for auto-create)
            message: user's message text

        Returns JSON: {session_id, response, tool_calls_made, turn, error}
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
            # Check for memory extraction triggers
            self._extract_memory(message, session_id)

            response, turn_trace = self._run_agent_turn(session, message)
            tool_calls_made = session.tool_calls - tool_calls_before

            # Mark session for periodic flush
            self._dirty_sessions.add(session_id)

            return json.dumps({
                'session_id': session_id,
                'response': response,
                'tool_calls_made': tool_calls_made,
                'turn': turn_trace,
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
            # Persist immediately
            if self._memory:
                try:
                    self._memory.save_session(session)
                except Exception as e:
                    logger.error('save ended session: %s', e)
            self._dirty_sessions.discard(session_id)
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
        if self._memory:
            stats['persisted_sessions'] = self._memory.session_count()
            stats['memories'] = self._memory.memory_count()
        return json.dumps(stats)

    # ── Memory D-Bus Methods ──────────────────────────────────

    @dbus.service.method(IFACE, in_signature='s', out_signature='s')
    def SearchMemories(self, query):
        """Search agent memories by keyword. Returns JSON array."""
        if not self._memory:
            return json.dumps([])
        results = self._memory.search_memories(str(query), limit=10)
        return json.dumps(results)

    @dbus.service.method(IFACE, in_signature='ss', out_signature='b')
    def AddMemory(self, content, category):
        """Manually add a memory. Returns True on success."""
        if not self._memory:
            return False
        content = str(content).strip()
        category = str(category).strip() or 'fact'
        if not content:
            return False
        self._memory.add_memory(content, category=category)
        return True

    @dbus.service.method(IFACE, in_signature='i', out_signature='s')
    def ListMemories(self, limit):
        """List recent memories. Returns JSON array."""
        if not self._memory:
            return json.dumps([])
        limit = max(1, min(int(limit), 100))
        return json.dumps(self._memory.list_memories(limit))

    @dbus.service.method(IFACE, in_signature='i', out_signature='b')
    def DeleteMemory(self, memory_id):
        """Delete a memory by ID. Returns True on success."""
        if not self._memory:
            return False
        try:
            self._memory.delete_memory(int(memory_id))
            return True
        except Exception:
            return False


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
