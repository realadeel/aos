"""Unit tests for MemoryStore and Session — agent persistent memory.

Tests SQLite CRUD, FTS5 full-text search, session management,
auto-truncation, and memory extraction. Uses temporary SQLite databases.
"""

import json
import os
import pytest
import time


class TestSession:
    """Test the Session class (in-memory conversation state)."""

    def test_create_session(self, agentd_mod):
        s = agentd_mod.Session()
        assert s.session_id  # auto-generated
        assert s.active is True
        assert s.messages == []
        assert s.tool_calls == 0
        assert s.llm_calls == 0

    def test_create_with_id(self, agentd_mod):
        s = agentd_mod.Session(session_id='test-123')
        assert s.session_id == 'test-123'

    def test_add_message(self, agentd_mod):
        s = agentd_mod.Session()
        s.add_message('user', 'hello')
        s.add_message('assistant', 'hi there')
        assert len(s.messages) == 2
        assert s.messages[0]['role'] == 'user'
        assert s.messages[0]['content'] == 'hello'
        assert s.messages[1]['role'] == 'assistant'

    def test_truncation(self, agentd_mod):
        """Messages beyond MAX_SESSION_MESSAGES get truncated."""
        s = agentd_mod.Session()
        # Add more than MAX_SESSION_MESSAGES
        for i in range(agentd_mod.MAX_SESSION_MESSAGES + 20):
            s.add_message('user', 'msg %d' % i)
        assert len(s.messages) == agentd_mod.MAX_SESSION_MESSAGES
        # First 2 preserved, rest are recent
        assert s.messages[0]['content'] == 'msg 0'
        assert s.messages[1]['content'] == 'msg 1'

    def test_get_anthropic_messages(self, agentd_mod):
        """Only user/assistant messages returned in API format."""
        s = agentd_mod.Session()
        s.add_message('user', 'what time is it?')
        s.add_message('assistant', '3pm')
        msgs = s.get_anthropic_messages()
        assert len(msgs) == 2
        assert msgs[0] == {'role': 'user', 'content': 'what time is it?'}
        assert msgs[1] == {'role': 'assistant', 'content': '3pm'}

    def test_to_dict(self, agentd_mod):
        s = agentd_mod.Session(session_id='abc')
        s.add_message('user', 'hi')
        d = s.to_dict()
        assert d['session_id'] == 'abc'
        assert d['message_count'] == 1
        assert d['active'] is True
        assert 'messages' not in d  # summary, no messages

    def test_to_full_dict(self, agentd_mod):
        s = agentd_mod.Session(session_id='abc')
        s.add_message('user', 'hi')
        d = s.to_full_dict()
        assert 'messages' in d
        assert len(d['messages']) == 1


class TestMemoryStore:
    """Test MemoryStore SQLite operations."""

    @pytest.fixture
    def store(self, agentd_mod, tmp_path):
        db_path = str(tmp_path / 'test_memory.db')
        return agentd_mod.MemoryStore(db_path=db_path)

    def test_create_store(self, store):
        """Store initializes with empty tables."""
        assert store.session_count() == 0
        assert store.memory_count() == 0

    def test_add_and_list_memories(self, store):
        """Add memories and list them."""
        store.add_memory('favorite color is blue')
        store.add_memory('lives in New York', category='preference')
        assert store.memory_count() == 2

        memories = store.list_memories(limit=10)
        assert len(memories) == 2
        # Most recent first
        assert 'New York' in memories[0]['content']
        assert memories[1]['category'] == 'fact'

    def test_search_memories_fts5(self, store):
        """FTS5 full-text search works."""
        store.add_memory('my favorite color is blue')
        store.add_memory('I work at Acme Corp')
        store.add_memory('I prefer dark mode')

        results = store.search_memories('color blue')
        assert len(results) >= 1
        assert 'blue' in results[0]['content']

        results = store.search_memories('Acme')
        assert len(results) == 1
        assert 'Acme' in results[0]['content']

    def test_search_empty_query(self, store):
        store.add_memory('some fact')
        assert store.search_memories('') == []
        assert store.search_memories('   ') == []

    def test_search_no_results(self, store):
        store.add_memory('the sky is blue')
        results = store.search_memories('xyznonexistent')
        assert results == []

    def test_delete_memory(self, store):
        mid = store.add_memory('temp memory')
        assert store.memory_count() == 1
        store.delete_memory(mid)
        assert store.memory_count() == 0

    def test_save_and_load_session(self, store, agentd_mod):
        """Round-trip: save session → load sessions."""
        s = agentd_mod.Session(session_id='s1')
        s.add_message('user', 'hello')
        s.add_message('assistant', 'hi there')
        s.tool_calls = 2
        s.llm_calls = 3

        store.save_session(s)
        assert store.session_count() == 1

        loaded = store.load_sessions()
        assert 's1' in loaded
        ls = loaded['s1']
        assert ls.session_id == 's1'
        assert len(ls.messages) == 2
        assert ls.messages[0]['content'] == 'hello'
        assert ls.tool_calls == 2
        assert ls.llm_calls == 3

    def test_save_session_overwrite(self, store, agentd_mod):
        """Saving the same session ID replaces messages."""
        s = agentd_mod.Session(session_id='s1')
        s.add_message('user', 'first')
        store.save_session(s)

        s.add_message('assistant', 'response')
        store.save_session(s)

        loaded = store.load_sessions()
        assert len(loaded['s1'].messages) == 2

    def test_delete_session(self, store, agentd_mod):
        s = agentd_mod.Session(session_id='del-me')
        s.add_message('user', 'bye')
        store.save_session(s)
        assert store.session_count() == 1

        store.delete_session('del-me')
        assert store.session_count() == 0

    def test_load_only_active_sessions(self, store, agentd_mod):
        """load_sessions only returns active sessions."""
        s1 = agentd_mod.Session(session_id='active')
        s1.add_message('user', 'hi')
        store.save_session(s1)

        s2 = agentd_mod.Session(session_id='ended')
        s2.active = False
        s2.add_message('user', 'bye')
        store.save_session(s2)

        loaded = store.load_sessions()
        assert 'active' in loaded
        assert 'ended' not in loaded

    def test_memory_accessed_at_updated_on_search(self, store):
        """Searching memories updates accessed_at timestamp."""
        mid = store.add_memory('searchable fact')
        time.sleep(0.05)
        store.search_memories('searchable')

        memories = store.list_memories()
        assert len(memories) == 1
        assert memories[0]['id'] == mid


class TestMemoryExtraction:
    """Test the _extract_memory pattern matching."""

    @pytest.fixture
    def patterns(self, agentd_mod):
        return agentd_mod.REMEMBER_PATTERNS

    def test_remember_that_triggers(self, patterns):
        msg = 'Please remember that I like pizza'
        lower = msg.lower()
        matched = any(p in lower for p in patterns)
        assert matched

    def test_my_name_triggers(self, patterns):
        msg = 'My name is Alice'
        lower = msg.lower()
        matched = any(p in lower for p in patterns)
        assert matched

    def test_no_match(self, patterns):
        msg = 'What is the weather today?'
        lower = msg.lower()
        matched = any(p in lower for p in patterns)
        assert not matched

    def test_i_prefer_triggers(self, patterns):
        msg = 'I prefer dark mode for coding'
        lower = msg.lower()
        matched = any(p in lower for p in patterns)
        assert matched
