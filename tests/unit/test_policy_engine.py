"""Unit tests for PolicyStore — the core policy evaluation engine.

Tests rule matching, wildcards, conditions, first-match-wins semantics,
and deny-by-default behavior. No D-Bus required.
"""

import json
import os
import pytest
import tempfile


class TestPolicyStoreBasics:
    """Test PolicyStore initialization and loading."""

    def test_empty_dir_deny_all(self, policy_engine_mod):
        """Missing policy dir → deny-by-default, no rules."""
        store = policy_engine_mod.PolicyStore('/nonexistent/path')
        assert store.rules == []
        assert store.default_action == 'deny'

    def test_load_json_policy(self, policy_engine_mod, tmp_path):
        """Load a JSON policy file with rules."""
        policy = {
            'defaults': {'action': 'deny'},
            'rules': [
                {
                    'name': 'allow-fs',
                    'match': {'capability': 'fs.*'},
                    'action': 'allow',
                },
            ],
        }
        (tmp_path / 'default.json').write_text(json.dumps(policy))

        store = policy_engine_mod.PolicyStore(str(tmp_path))
        assert len(store.rules) == 1
        assert store.rules[0]['name'] == 'allow-fs'
        assert store.default_action == 'deny'

    def test_multiple_files_sorted(self, policy_engine_mod, tmp_path):
        """Multiple policy files loaded in sorted order."""
        p1 = {'rules': [{'name': 'rule-a', 'match': {}, 'action': 'allow'}]}
        p2 = {'rules': [{'name': 'rule-b', 'match': {}, 'action': 'deny'}]}

        (tmp_path / '01-first.json').write_text(json.dumps(p1))
        (tmp_path / '02-second.json').write_text(json.dumps(p2))

        store = policy_engine_mod.PolicyStore(str(tmp_path))
        assert len(store.rules) == 2
        assert store.rules[0]['name'] == 'rule-a'
        assert store.rules[1]['name'] == 'rule-b'

    def test_reload(self, policy_engine_mod, tmp_path):
        """Reload picks up new rules from disk."""
        p = {'rules': [{'name': 'r1', 'match': {}, 'action': 'allow'}]}
        (tmp_path / 'p.json').write_text(json.dumps(p))

        store = policy_engine_mod.PolicyStore(str(tmp_path))
        assert len(store.rules) == 1

        # Add another rule file
        p2 = {'rules': [{'name': 'r2', 'match': {}, 'action': 'deny'}]}
        (tmp_path / 'q.json').write_text(json.dumps(p2))

        store.load()
        assert len(store.rules) == 2

    def test_malformed_json_skipped(self, policy_engine_mod, tmp_path):
        """Malformed JSON files are skipped without crashing."""
        (tmp_path / 'bad.json').write_text('{not valid json')
        (tmp_path / 'good.json').write_text(
            json.dumps({'rules': [{'name': 'ok', 'match': {}, 'action': 'allow'}]}))

        store = policy_engine_mod.PolicyStore(str(tmp_path))
        assert len(store.rules) == 1
        assert store.rules[0]['name'] == 'ok'


class TestPolicyEvaluation:
    """Test the evaluate() method — first-match-wins, deny-by-default."""

    @pytest.fixture
    def store(self, policy_engine_mod, tmp_path):
        """Create a PolicyStore with a standard test policy."""
        policy = {
            'defaults': {'action': 'deny'},
            'rules': [
                {
                    'name': 'allow-agent-fs',
                    'match': {
                        'principal': 'agent:*',
                        'capability': 'fs.*',
                    },
                    'action': 'allow',
                },
                {
                    'name': 'allow-network-egress',
                    'match': {
                        'capability': 'network.egress',
                    },
                    'action': 'allow',
                    'constraints': {'max_bytes': 1048576},
                },
                {
                    'name': 'deny-pii',
                    'match': {
                        'capability': 'fs.*',
                        'privacy_class': 'pii',
                    },
                    'action': 'deny',
                },
                {
                    'name': 'prompt-audio',
                    'match': {
                        'capability': 'audio.*',
                    },
                    'action': 'prompt',
                },
            ],
        }
        (tmp_path / 'default.json').write_text(json.dumps(policy))
        return policy_engine_mod.PolicyStore(str(tmp_path))

    def test_allow_matching_rule(self, store):
        """Agent requesting fs.read matches allow-agent-fs."""
        result = store.evaluate('agent:default', 'fs.read', {})
        assert result['action'] == 'allow'
        assert result['rule_name'] == 'allow-agent-fs'

    def test_allow_with_constraints(self, store):
        """Network egress allowed with constraints."""
        result = store.evaluate('tool:web-search', 'network.egress', {})
        assert result['action'] == 'allow'
        assert result['constraints'] == {'max_bytes': 1048576}

    def test_deny_by_default(self, store):
        """Unmatched capability gets default deny."""
        result = store.evaluate('unknown:thing', 'bluetooth.scan', {})
        assert result['action'] == 'deny'
        assert result['rule_name'] == '__default__'

    def test_first_match_wins(self, store):
        """Agent fs.read matches allow-agent-fs before deny-pii."""
        result = store.evaluate('agent:default', 'fs.read',
                                {'privacy_class': 'pii'})
        # allow-agent-fs matches first (no privacy_class constraint)
        assert result['action'] == 'allow'
        assert result['rule_name'] == 'allow-agent-fs'

    def test_prompt_action(self, store):
        """Audio capabilities trigger prompt action."""
        result = store.evaluate('agent:default', 'audio.capture', {})
        assert result['action'] == 'prompt'
        assert result['rule_name'] == 'prompt-audio'

    def test_prompt_message_passthrough(self, policy_engine_mod, tmp_path):
        """Prompt rules can include UI text for approval requests."""
        policy = {
            'rules': [{
                'name': 'prompt-network',
                'match': {'capability': 'network.egress'},
                'action': 'prompt',
                'prompt_message': 'Approve network request?',
            }],
        }
        (tmp_path / 'prompt.json').write_text(json.dumps(policy))
        store = policy_engine_mod.PolicyStore(str(tmp_path))

        result = store.evaluate('agent:x', 'network.egress', {})

        assert result['action'] == 'prompt'
        assert result['prompt_message'] == 'Approve network request?'

    def test_wildcard_principal(self, store):
        """Principal wildcard agent:* matches agent:custom."""
        result = store.evaluate('agent:custom', 'fs.write', {})
        assert result['action'] == 'allow'

    def test_wildcard_no_match(self, store):
        """Principal tool:x does NOT match agent:*."""
        result = store.evaluate('tool:x', 'fs.write', {})
        # tool:x doesn't match agent:*, falls through to default deny
        # (network.egress rule doesn't match fs.write)
        assert result['action'] == 'deny'

    def test_empty_rules_deny_all(self, policy_engine_mod, tmp_path):
        """No rules loaded → everything denied."""
        (tmp_path / 'empty.json').write_text(json.dumps({'rules': []}))
        store = policy_engine_mod.PolicyStore(str(tmp_path))
        result = store.evaluate('agent:default', 'fs.read', {})
        assert result['action'] == 'deny'


class TestConditions:
    """Test condition evaluation in policy rules."""

    @pytest.fixture
    def store_with_conditions(self, policy_engine_mod, tmp_path):
        policy = {
            'rules': [
                {
                    'name': 'allow-if-small',
                    'match': {'capability': 'network.egress'},
                    'conditions': ['size < 1000'],
                    'action': 'allow',
                },
                {
                    'name': 'deny-large',
                    'match': {'capability': 'network.egress'},
                    'conditions': ['size >= 1000'],
                    'action': 'deny',
                },
            ],
        }
        (tmp_path / 'cond.json').write_text(json.dumps(policy))
        return policy_engine_mod.PolicyStore(str(tmp_path))

    def test_condition_less_than(self, store_with_conditions):
        result = store_with_conditions.evaluate(
            'agent:x', 'network.egress', {'size': 500})
        assert result['action'] == 'allow'
        assert result['rule_name'] == 'allow-if-small'

    def test_condition_greater_equal(self, store_with_conditions):
        result = store_with_conditions.evaluate(
            'agent:x', 'network.egress', {'size': 1000})
        assert result['action'] == 'deny'
        assert result['rule_name'] == 'deny-large'

    def test_condition_missing_key(self, store_with_conditions):
        """Missing metadata key → condition fails → no match → default deny."""
        result = store_with_conditions.evaluate(
            'agent:x', 'network.egress', {})
        assert result['action'] == 'deny'
        assert result['rule_name'] == '__default__'

    def test_string_equality(self, policy_engine_mod, tmp_path):
        policy = {
            'rules': [{
                'name': 'allow-public',
                'match': {'capability': 'fs.*'},
                'conditions': ['privacy_class == public'],
                'action': 'allow',
            }],
        }
        (tmp_path / 'c.json').write_text(json.dumps(policy))
        store = policy_engine_mod.PolicyStore(str(tmp_path))

        result = store.evaluate('a', 'fs.read', {'privacy_class': 'public'})
        assert result['action'] == 'allow'

        result = store.evaluate('a', 'fs.read', {'privacy_class': 'pii'})
        assert result['action'] == 'deny'

    def test_string_inequality(self, policy_engine_mod, tmp_path):
        policy = {
            'rules': [{
                'name': 'deny-pii',
                'match': {'capability': 'fs.*'},
                'conditions': ['privacy_class != public'],
                'action': 'deny',
            }],
        }
        (tmp_path / 'c.json').write_text(json.dumps(policy))
        store = policy_engine_mod.PolicyStore(str(tmp_path))

        result = store.evaluate('a', 'fs.read', {'privacy_class': 'pii'})
        assert result['action'] == 'deny'
        assert result['rule_name'] == 'deny-pii'

    def test_dotted_key_resolution(self, policy_engine_mod, tmp_path):
        """Conditions can reference nested keys like device.network."""
        policy = {
            'rules': [{
                'name': 'online-only',
                'match': {'capability': 'network.*'},
                'conditions': ['device.network == up'],
                'action': 'allow',
            }],
        }
        (tmp_path / 'c.json').write_text(json.dumps(policy))
        store = policy_engine_mod.PolicyStore(str(tmp_path))

        result = store.evaluate('a', 'network.egress',
                                {'device': {'network': 'up'}})
        assert result['action'] == 'allow'

        result = store.evaluate('a', 'network.egress',
                                {'device': {'network': 'down'}})
        assert result['action'] == 'deny'
