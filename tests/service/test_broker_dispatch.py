"""Service-level tests for BrokerDispatchService.

Tests the full dispatch flow: policy check → broker routing → audit emission,
using injected mock proxies instead of real D-Bus.
"""

import json
import pytest
from unittest.mock import MagicMock, call


class MockProxyRegistry:
    """Simulates D-Bus service proxies for testing.

    Provides a proxy_factory that returns mock proxies with configurable
    method responses, keyed by D-Bus bus name.
    """

    def __init__(self):
        self.proxies = {}  # bus_name -> mock proxy
        self.interfaces = {}  # bus_name -> mock interface

    def add_service(self, bus_name, methods=None):
        """Register a mock service with method return values.

        Args:
            bus_name: e.g. 'org.agentos.PolicyEngine'
            methods: dict of method_name -> return_value
        """
        proxy = MagicMock()
        iface = MagicMock()
        if methods:
            for method_name, return_value in methods.items():
                getattr(iface, method_name).return_value = return_value
        self.proxies[bus_name] = proxy
        self.interfaces[bus_name] = iface

    def proxy_factory(self, bus_name, obj_path):
        """Drop-in replacement for _get_proxy."""
        return self.proxies.get(bus_name)

    def get_iface(self, bus_name):
        return self.interfaces.get(bus_name)


@pytest.fixture
def registry():
    return MockProxyRegistry()


@pytest.fixture
def create_service(broker_dispatchd_mod, mock_bus):
    """Factory to create BrokerDispatchService with mock proxies."""
    def _create(proxy_factory):
        return broker_dispatchd_mod.BrokerDispatchService(
            mock_bus, proxy_factory=proxy_factory)
    return _create


class TestDispatchFlow:
    """Test the RequestCapability dispatch flow."""

    def test_policy_allow_routes_to_fs_broker(
            self, broker_dispatchd_mod, create_service, registry):
        """Allow decision → routes to FsBrokerd.ReadFile."""
        # Set up policy engine to allow
        policy_result = json.dumps({
            'action': 'allow',
            'rule_name': 'test-allow',
            'constraints': {},
            'reason': 'allowed',
        })
        registry.add_service('org.agentos.PolicyEngine', {
            'Evaluate': policy_result,
        })

        # Set up fs-brokerd to return file content
        fs_proxy = MagicMock()
        fs_iface = MagicMock()
        fs_iface.ReadFile.return_value = (True, 'file contents here')
        registry.proxies['org.agentos.FsBrokerd'] = fs_proxy
        registry.interfaces['org.agentos.FsBrokerd'] = fs_iface

        # Set up auditor (fire and forget)
        registry.add_service('org.agentos.Auditor', {'LogEvent': None})

        # Patch dbus.Interface to return our mock interfaces
        import dbus
        orig_interface = dbus.Interface

        def mock_dbus_interface(proxy, iface_name):
            for bus_name, p in registry.proxies.items():
                if p is proxy:
                    return registry.interfaces.get(bus_name, MagicMock())
            return MagicMock()

        dbus.Interface = mock_dbus_interface

        try:
            service = create_service(registry.proxy_factory)

            result_json = service.RequestCapability(
                'agent:default',
                'fs.read',
                json.dumps({'path': '/data/file.txt'}),
                json.dumps({'purpose': 'test'}))

            result = json.loads(result_json)
            assert result['allowed'] is True
            assert result['result']['success'] is True
            assert result['result']['data'] == 'file contents here'
        finally:
            dbus.Interface = orig_interface

    def test_policy_deny_blocks_request(
            self, broker_dispatchd_mod, create_service, registry):
        """Deny decision → request blocked, no broker call."""
        policy_result = json.dumps({
            'action': 'deny',
            'rule_name': 'test-deny',
            'constraints': {},
            'reason': 'denied by policy',
        })
        registry.add_service('org.agentos.PolicyEngine', {
            'Evaluate': policy_result,
        })
        registry.add_service('org.agentos.Auditor', {'LogEvent': None})

        import dbus
        orig_interface = dbus.Interface

        def mock_dbus_interface(proxy, iface_name):
            for bus_name, p in registry.proxies.items():
                if p is proxy:
                    return registry.interfaces.get(bus_name, MagicMock())
            return MagicMock()

        dbus.Interface = mock_dbus_interface

        try:
            service = create_service(registry.proxy_factory)

            result_json = service.RequestCapability(
                'agent:default', 'fs.read',
                json.dumps({'path': '/secret'}),
                json.dumps({}))

            result = json.loads(result_json)
            assert result['allowed'] is False
            assert 'denied' in result['reason']
            assert result['rule_name'] == 'test-deny'
        finally:
            dbus.Interface = orig_interface

    def test_prompt_action_queues_pending_consent(
            self, broker_dispatchd_mod, create_service, registry):
        """Prompt action → queued with needs_consent and request_id."""
        policy_result = json.dumps({
            'action': 'prompt',
            'rule_name': 'prompt-audio',
            'constraints': {},
            'reason': 'consent needed',
        })
        registry.add_service('org.agentos.PolicyEngine', {
            'Evaluate': policy_result,
        })
        registry.add_service('org.agentos.Auditor', {'LogEvent': None})

        import dbus
        orig_interface = dbus.Interface
        dbus.Interface = lambda proxy, iface: registry.interfaces.get(
            next((k for k, v in registry.proxies.items() if v is proxy), ''),
            MagicMock())

        try:
            service = create_service(registry.proxy_factory)

            result_json = service.RequestCapability(
                'agent:default', 'audio.capture',
                json.dumps({}), json.dumps({}))

            result = json.loads(result_json)
            assert result['allowed'] is False
            assert result.get('needs_consent') is True
            assert result.get('request_id')
            assert len(service._pending_requests) == 1
        finally:
            dbus.Interface = orig_interface

    def test_approve_prompted_request_executes_broker(
            self, broker_dispatchd_mod, create_service, registry):
        """Approving a queued prompt dispatches the original action."""
        policy_result = json.dumps({
            'action': 'prompt',
            'rule_name': 'prompt-fs',
            'constraints': {},
            'reason': 'consent needed',
        })
        registry.add_service('org.agentos.PolicyEngine', {
            'Evaluate': policy_result,
        })
        registry.add_service('org.agentos.Auditor', {'LogEvent': None})

        fs_proxy = MagicMock()
        fs_iface = MagicMock()
        fs_iface.WriteFile.return_value = (True, '')
        registry.proxies['org.agentos.FsBrokerd'] = fs_proxy
        registry.interfaces['org.agentos.FsBrokerd'] = fs_iface

        import dbus
        orig_interface = dbus.Interface
        dbus.Interface = lambda proxy, iface: registry.interfaces.get(
            next((k for k, v in registry.proxies.items() if v is proxy), ''),
            MagicMock())

        try:
            service = create_service(registry.proxy_factory)

            result_json = service.RequestCapability(
                'agent:default', 'fs.write',
                json.dumps({'path': '/tmp/a.txt', 'content': 'hello'}),
                json.dumps({}))
            request_id = json.loads(result_json)['request_id']

            approved = json.loads(service.ApproveRequest(request_id))

            assert approved['allowed'] is True
            assert approved['result']['success'] is True
            assert request_id not in service._pending_requests
            fs_iface.WriteFile.assert_called_once_with(
                '/tmp/a.txt', 'hello', 'default')
        finally:
            dbus.Interface = orig_interface

    def test_deny_prompted_request_discards_without_dispatch(
            self, broker_dispatchd_mod, create_service, registry):
        """Denying a queued prompt removes it without calling a broker."""
        policy_result = json.dumps({
            'action': 'prompt',
            'rule_name': 'prompt-fs',
            'constraints': {},
            'reason': 'consent needed',
        })
        registry.add_service('org.agentos.PolicyEngine', {
            'Evaluate': policy_result,
        })
        registry.add_service('org.agentos.Auditor', {'LogEvent': None})
        registry.add_service('org.agentos.FsBrokerd', {
            'WriteFile': (True, ''),
        })

        import dbus
        orig_interface = dbus.Interface
        dbus.Interface = lambda proxy, iface: registry.interfaces.get(
            next((k for k, v in registry.proxies.items() if v is proxy), ''),
            MagicMock())

        try:
            service = create_service(registry.proxy_factory)

            result_json = service.RequestCapability(
                'agent:default', 'fs.write',
                json.dumps({'path': '/tmp/a.txt', 'content': 'hello'}),
                json.dumps({}))
            request_id = json.loads(result_json)['request_id']

            denied = json.loads(service.DenyRequest(request_id, 'not now'))

            assert denied['denied'] is True
            assert request_id not in service._pending_requests
            registry.get_iface('org.agentos.FsBrokerd').WriteFile.assert_not_called()
        finally:
            dbus.Interface = orig_interface


class TestBrokerRouting:
    """Test _find_broker capability routing."""

    def test_fs_routes_to_fs_broker(self, broker_dispatchd_mod):
        service = broker_dispatchd_mod.BrokerDispatchService(MagicMock())
        info = service._find_broker('fs.read')
        assert info is not None
        assert info[0] == 'org.agentos.FsBrokerd'

    def test_network_routes_to_net_broker(self, broker_dispatchd_mod):
        service = broker_dispatchd_mod.BrokerDispatchService(MagicMock())
        info = service._find_broker('network.egress')
        assert info is not None
        assert info[0] == 'org.agentos.NetBrokerd'

    def test_audio_routes_to_audio_broker(self, broker_dispatchd_mod):
        service = broker_dispatchd_mod.BrokerDispatchService(MagicMock())
        info = service._find_broker('audio.capture')
        assert info is not None
        assert info[0] == 'org.agentos.AudioBrokerd'

    def test_bluetooth_routes_to_audio_broker(self, broker_dispatchd_mod):
        service = broker_dispatchd_mod.BrokerDispatchService(MagicMock())
        info = service._find_broker('bluetooth.scan')
        assert info is not None
        assert info[0] == 'org.agentos.AudioBrokerd'

    def test_unknown_capability(self, broker_dispatchd_mod):
        service = broker_dispatchd_mod.BrokerDispatchService(MagicMock())
        info = service._find_broker('camera.capture')
        assert info is None


class TestPolicyUnavailable:
    """Test behavior when policy-engine is unreachable."""

    def test_policy_unavailable_denies(
            self, broker_dispatchd_mod, create_service):
        """If policy-engine is down, deny everything."""

        def no_proxies(bus_name, obj_path):
            return None

        import dbus
        orig_interface = dbus.Interface
        dbus.Interface = MagicMock

        try:
            service = create_service(no_proxies)

            result_json = service.RequestCapability(
                'agent:default', 'fs.read',
                json.dumps({}), json.dumps({}))

            result = json.loads(result_json)
            assert result['allowed'] is False
            assert 'unreachable' in result['reason'] or 'deny' in result['reason'].lower()
        finally:
            dbus.Interface = orig_interface
