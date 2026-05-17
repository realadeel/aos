#!/usr/bin/env python3
"""AgentOS Policy Engine.

Evaluates capability requests against a declarative YAML policy DSL.
Deny-by-default. Rules are evaluated top-to-bottom, first match wins.

Policy files are loaded from /etc/agentos/policies/ in sorted order.
"""

import dbus
import dbus.service
import dbus.mainloop.glib
from gi.repository import GLib
import fnmatch
import glob
import json
import os
import time
import logging

try:
    import yaml
except ImportError:
    yaml = None

logging.basicConfig(level=logging.INFO, format='%(name)s: %(message)s')
logger = logging.getLogger('policy-engine')

POLICY_DIR = '/etc/agentos/policies'


def load_policy_file(path):
    """Load a policy file (YAML or JSON)."""
    if path.endswith('.json'):
        with open(path, 'r') as f:
            return json.load(f)
    elif yaml:
        with open(path, 'r') as f:
            return yaml.safe_load(f)
    else:
        logger.warning('YAML not available, skipping %s', path)
        return None


class PolicyStore:
    """Loads and indexes policy rules from YAML files."""

    def __init__(self, policy_dir=POLICY_DIR):
        self.policy_dir = policy_dir
        self.default_action = 'deny'
        self.rules = []
        self.load()

    def load(self):
        """Load all policy files from the policy directory."""
        self.rules = []
        self.default_action = 'deny'

        if not os.path.isdir(self.policy_dir):
            logger.warning('policy dir %s not found, deny-all active',
                           self.policy_dir)
            return

        # Load both YAML and JSON policy files, sorted by name
        files = sorted(
            glob.glob(os.path.join(self.policy_dir, '*.yaml'))
            + glob.glob(os.path.join(self.policy_dir, '*.json'))
        )

        for path in files:
            try:
                doc = load_policy_file(path)
                if not doc:
                    continue

                if 'defaults' in doc:
                    self.default_action = doc['defaults'].get(
                        'action', 'deny')

                for rule in doc.get('rules', []):
                    self.rules.append(rule)

                logger.info('loaded %s (%d rules)',
                            os.path.basename(path), len(doc.get('rules', [])))
            except Exception as e:
                logger.error('failed to load %s: %s', path, e)

        logger.info('total rules: %d, default action: %s',
                     len(self.rules), self.default_action)

    def evaluate(self, principal, capability, metadata):
        """Evaluate a request against all rules.

        Args:
            principal: e.g. "agent:default", "tool:web-search"
            capability: e.g. "network.egress", "fs.read:/tmp"
            metadata: dict with optional keys: privacy_class, purpose, etc.

        Returns:
            dict: {action, rule_name, constraints, reason}
        """
        for rule in self.rules:
            if self._matches(rule, principal, capability, metadata):
                action = rule.get('action', self.default_action)
                result = {
                    'action': action,
                    'rule_name': rule.get('name', 'unnamed'),
                    'constraints': rule.get('constraints', {}),
                    'reason': 'matched rule: %s' % rule.get('name', 'unnamed'),
                }
                if 'prompt_message' in rule:
                    result['prompt_message'] = rule['prompt_message']
                return result

        # No rule matched — apply default
        return {
            'action': self.default_action,
            'rule_name': '__default__',
            'constraints': {},
            'reason': 'no matching rule, default %s' % self.default_action,
        }

    def _matches(self, rule, principal, capability, metadata):
        """Check if a rule's match block matches the request."""
        match = rule.get('match', {})

        # Match principal (supports wildcards)
        rule_principal = match.get('principal')
        if rule_principal and not fnmatch.fnmatch(principal, rule_principal):
            return False

        # Match capability (supports wildcards)
        rule_capability = match.get('capability')
        if rule_capability and not fnmatch.fnmatch(
                capability, rule_capability):
            return False

        # Match privacy_class
        rule_privacy = match.get('privacy_class')
        if rule_privacy:
            req_privacy = metadata.get('privacy_class', 'public')
            if rule_privacy != req_privacy:
                return False

        # Check conditions (simple string equality for v0.1)
        conditions = rule.get('conditions', [])
        for cond in conditions:
            if not self._eval_condition(cond, metadata):
                return False

        return True

    def _eval_condition(self, condition, metadata):
        """Evaluate a simple condition string.

        Supports: "key == value", "key != value", "key > number",
                  "key < number"
        Uses metadata and a built-in device context.
        """
        # Build context from metadata + defaults
        context = dict(metadata)

        # Parse condition
        for op in ('==', '!=', '>=', '<=', '>', '<'):
            if op in condition:
                parts = condition.split(op, 1)
                if len(parts) != 2:
                    return False
                key = parts[0].strip()
                value = parts[1].strip().strip('"').strip("'")
                actual = self._resolve_key(key, context)
                if actual is None:
                    return False
                return self._compare(actual, op, value)

        return False

    def _resolve_key(self, key, context):
        """Resolve a dotted key like 'device.network' from context."""
        parts = key.split('.')
        obj = context
        for part in parts:
            if isinstance(obj, dict):
                obj = obj.get(part)
            else:
                return None
            if obj is None:
                return None
        return obj

    def _compare(self, actual, op, expected):
        """Compare actual value with expected using operator."""
        # Try numeric comparison
        try:
            actual_num = float(actual)
            expected_num = float(expected)
            if op == '==':
                return actual_num == expected_num
            if op == '!=':
                return actual_num != expected_num
            if op == '>':
                return actual_num > expected_num
            if op == '<':
                return actual_num < expected_num
            if op == '>=':
                return actual_num >= expected_num
            if op == '<=':
                return actual_num <= expected_num
        except (ValueError, TypeError):
            pass

        # Fall back to string comparison
        actual_str = str(actual)
        if op == '==':
            return actual_str == expected
        if op == '!=':
            return actual_str != expected
        return False


class PolicyEngineService(dbus.service.Object):
    """D-Bus service for policy evaluation."""

    IFACE = 'org.agentos.PolicyEngine'

    def __init__(self, bus):
        self._start_time = time.monotonic()
        self._bus_name = dbus.service.BusName(self.IFACE, bus)
        super().__init__(self._bus_name, '/org/agentos/PolicyEngine')
        self._store = PolicyStore()
        logger.info('registered on D-Bus (%d rules loaded)',
                     len(self._store.rules))

    @dbus.service.method(IFACE, in_signature='', out_signature='sst')
    def Health(self):
        """Return service health status."""
        uptime = int(time.monotonic() - self._start_time)
        details = '%d rules loaded, default: %s' % (
            len(self._store.rules), self._store.default_action)
        return ('healthy', details, uptime)

    @dbus.service.method(IFACE, in_signature='sss', out_signature='s')
    def Evaluate(self, principal, capability, metadata_json):
        """Evaluate a capability request against loaded policies.

        Args:
            principal: identity string, e.g. "agent:default"
            capability: capability string, e.g. "network.egress"
            metadata_json: JSON string with request metadata
                           (privacy_class, purpose, duration, scope, device)

        Returns:
            JSON string: {action, rule_name, constraints, reason}
        """
        try:
            metadata = json.loads(metadata_json) if metadata_json else {}
        except (json.JSONDecodeError, TypeError):
            metadata = {}

        result = self._store.evaluate(
            str(principal), str(capability), metadata)

        logger.info('evaluate: %s requesting %s -> %s (%s)',
                     principal, capability, result['action'],
                     result['rule_name'])

        return json.dumps(result)

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def Reload(self):
        """Reload policy files from disk.

        Returns:
            JSON string: {rules_loaded, default_action}
        """
        self._store.load()
        return json.dumps({
            'rules_loaded': len(self._store.rules),
            'default_action': self._store.default_action,
        })

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def ListRules(self):
        """List all loaded rules.

        Returns:
            JSON string: [{name, match, action}, ...]
        """
        summary = []
        for rule in self._store.rules:
            summary.append({
                'name': rule.get('name', 'unnamed'),
                'match': rule.get('match', {}),
                'action': rule.get('action', self._store.default_action),
            })
        return json.dumps(summary)


def main():
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    logger.info('starting')
    service = PolicyEngineService(bus)
    loop = GLib.MainLoop()
    logger.info('running')
    loop.run()


if __name__ == '__main__':
    main()
