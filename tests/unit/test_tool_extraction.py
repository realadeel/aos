"""Unit tests for _extract_tool_call — LLM response JSON parsing.

Tests the brace-depth JSON extraction from various LLM output formats.
This is the most fragile parsing code in agentd and a prime regression target.
"""

import pytest


@pytest.fixture
def extract(agentd_mod):
    """Return the _extract_tool_call function bound to a runtime instance."""
    # _extract_tool_call is a method on AgentRuntime, but it only uses self
    # for nothing — it's effectively a static function. Create a minimal
    # instance to call it.
    class FakeRuntime:
        pass

    fr = FakeRuntime()
    # Bind the unbound method
    import types
    return types.MethodType(agentd_mod.AgentRuntime._extract_tool_call, fr)


class TestToolExtractionCleanJSON:
    """Test extraction from clean JSON responses."""

    def test_exact_json(self, extract):
        """Entire response is a valid tool call JSON."""
        text = '{"tool": "fs_read", "args": {"path": "/tmp/file.txt"}}'
        tool, args = extract(text)
        assert tool == 'fs_read'
        assert args == {'path': '/tmp/file.txt'}

    def test_json_with_whitespace(self, extract):
        """JSON with leading/trailing whitespace."""
        text = '  \n  {"tool": "system_status", "args": {}}  \n'
        tool, args = extract(text)
        assert tool == 'system_status'
        assert args == {}

    def test_tool_no_args(self, extract):
        """Tool call without args key → default empty dict."""
        text = '{"tool": "system_status"}'
        tool, args = extract(text)
        assert tool == 'system_status'
        assert args == {}


class TestToolExtractionEmbedded:
    """Test extraction from JSON embedded in natural language."""

    def test_json_in_text(self, extract):
        """JSON block embedded in assistant prose."""
        text = ('Let me check the file for you.\n'
                '{"tool": "fs_read", "args": {"path": "/data/config.json"}}\n'
                'I\'ll show you the contents.')
        tool, args = extract(text)
        assert tool == 'fs_read'
        assert args['path'] == '/data/config.json'

    def test_json_after_text(self, extract):
        """JSON at the end of response."""
        text = 'I\'ll read that file now.\n{"tool": "fs_read", "args": {"path": "/tmp/x"}}'
        tool, args = extract(text)
        assert tool == 'fs_read'

    def test_json_before_text(self, extract):
        """JSON at the start followed by explanation."""
        text = '{"tool": "web_request", "args": {"method": "GET", "url": "https://example.com"}} Let me fetch that.'
        tool, args = extract(text)
        assert tool == 'web_request'
        assert args['url'] == 'https://example.com'

    def test_nested_json_in_args(self, extract):
        """Tool call with nested JSON in args."""
        text = '{"tool": "fs_write", "args": {"path": "/tmp/data.json", "content": "{\\"key\\": \\"value\\"}"}}'
        tool, args = extract(text)
        assert tool == 'fs_write'
        assert args['path'] == '/tmp/data.json'


class TestToolExtractionEdgeCases:
    """Test edge cases that could cause regressions."""

    def test_no_tool_key(self, extract):
        """Valid JSON but no 'tool' key → no extraction."""
        text = '{"action": "read", "path": "/tmp"}'
        tool, args = extract(text)
        assert tool is None
        assert args is None

    def test_plain_text(self, extract):
        """Plain text with no JSON → no extraction."""
        text = 'The weather today is sunny and warm.'
        tool, args = extract(text)
        assert tool is None
        assert args is None

    def test_empty_string(self, extract):
        """Empty input → no extraction."""
        tool, args = extract('')
        tool2, args2 = extract('   ')
        assert tool is None
        assert tool2 is None

    def test_malformed_json(self, extract):
        """Broken JSON → no extraction, no crash."""
        text = '{"tool": "fs_read", "args": {"path": "/tmp"'  # missing }
        tool, args = extract(text)
        assert tool is None

    def test_multiple_json_blocks(self, extract):
        """Multiple JSON blocks — first valid tool call wins."""
        text = ('{"not_a_tool": true}\n'
                '{"tool": "system_status", "args": {}}\n'
                '{"tool": "fs_read", "args": {"path": "/x"}}')
        tool, args = extract(text)
        assert tool == 'system_status'

    def test_curly_braces_in_text(self, extract):
        """Curly braces in prose that aren't JSON."""
        text = 'Use {curly braces} for formatting. No tool call here.'
        tool, args = extract(text)
        assert tool is None

    def test_grammar_constrained_output(self, extract):
        """Tool grammar output (from GBNF-constrained llama-cli)."""
        text = '{"tool": "system_status", "args": {"user_id": 1, "query": "status"}}'
        tool, args = extract(text)
        assert tool == 'system_status'
        assert args['user_id'] == 1
