"""Service-level tests for InferenceRouterService.

Tests routing decisions, local→cloud fallback, circuit breaker integration,
and subprocess dispatch — all with mocked D-Bus proxies and config.
"""

import json
import os
import pytest
from unittest.mock import MagicMock, patch


@pytest.fixture
def create_router(inference_routerd_mod, mock_bus, tmp_path):
    """Factory to create InferenceRouterService with mock config and proxies."""

    def _create(config=None, proxy_factory=None):
        # Write a temp config file
        conf_path = str(tmp_path / 'inference.conf')
        if config is None:
            config = {
                'cloud': {
                    'provider': 'anthropic',
                    'api_key': 'test-key-123',
                    'model': 'claude-haiku-4-5-20251001',
                    'max_tokens': 1024,
                },
            }
        with open(conf_path, 'w') as f:
            json.dump(config, f)

        service = inference_routerd_mod.InferenceRouterService(
            mock_bus, proxy_factory=proxy_factory)

        # Override config (default arg captures CONFIG_FILE at import time)
        service._config = inference_routerd_mod.load_config(conf_path)

        return service

    return _create


def make_metrics_proxy(cpu=30.0, thermal=50.0, ram_mb=2048,
                       network_up=True):
    """Create a mock sys-monitord proxy returning specified metrics."""
    proxy = MagicMock()
    iface = MagicMock()
    iface.GetCpu.return_value = json.dumps({'cpu': cpu})
    iface.GetMemory.return_value = json.dumps({'available_mb': ram_mb})
    iface.GetThermal.return_value = json.dumps([{'temp_c': thermal}])
    iface.GetNetwork.return_value = json.dumps({'network_up': network_up})
    return proxy, iface


def make_model_proxy(has_model=True, model_info=None):
    """Create a mock model-managerd proxy."""
    proxy = MagicMock()
    iface = MagicMock()
    iface.HasCapability.return_value = has_model
    if model_info is None:
        model_info = {
            'name': 'phi4-mini',
            'model_path': '/var/lib/agentos/models/phi4-mini/model.gguf',
            'backend': 'llama.cpp',
            'priority': 3,
            'parameters': {'threads': 4, 'context_size': 2048},
        }
    iface.GetBestModel.return_value = json.dumps(model_info)
    return proxy, iface


class TestRoutingDecision:
    """Test _decide_route logic without executing inference."""

    def test_local_when_available_and_unstressed(
            self, inference_routerd_mod, create_router):
        """Local model + device not stressed → local."""
        sys_proxy, sys_iface = make_metrics_proxy(cpu=30, thermal=50, ram_mb=2048)
        model_proxy, model_iface = make_model_proxy(has_model=True)

        proxies = {
            'org.agentos.SysMonitord': (sys_proxy, sys_iface),
            'org.agentos.ModelManagerd': (model_proxy, model_iface),
        }

        import dbus
        orig_interface = dbus.Interface

        def mock_interface(proxy, iface_name):
            for _, (p, i) in proxies.items():
                if p is proxy:
                    return i
            return MagicMock()

        dbus.Interface = mock_interface

        def pf(bus_name, obj_path):
            entry = proxies.get(bus_name)
            return entry[0] if entry else MagicMock()

        try:
            router = create_router(proxy_factory=pf)
            backend, reasons = router._decide_route('llm', {})
            assert backend == 'local'
            assert 'local_model_available' in reasons
        finally:
            dbus.Interface = orig_interface

    def test_cloud_when_cpu_high(
            self, inference_routerd_mod, create_router):
        """CPU > 80% → prefer cloud."""
        sys_proxy, sys_iface = make_metrics_proxy(cpu=90, thermal=50)
        model_proxy, model_iface = make_model_proxy(has_model=True)

        proxies = {
            'org.agentos.SysMonitord': (sys_proxy, sys_iface),
            'org.agentos.ModelManagerd': (model_proxy, model_iface),
        }

        import dbus
        orig_interface = dbus.Interface
        dbus.Interface = lambda proxy, iface_name: next(
            (i for p, i in proxies.values() if p is proxy), MagicMock())

        def pf(bus_name, obj_path):
            entry = proxies.get(bus_name)
            return entry[0] if entry else MagicMock()

        try:
            router = create_router(proxy_factory=pf)
            backend, reasons = router._decide_route('llm', {})
            assert backend == 'cloud'
            assert 'cpu_high' in reasons
        finally:
            dbus.Interface = orig_interface

    def test_cloud_when_thermal_high(
            self, inference_routerd_mod, create_router):
        """Thermal > 75°C → prefer cloud."""
        sys_proxy, sys_iface = make_metrics_proxy(thermal=80)
        model_proxy, model_iface = make_model_proxy(has_model=True)

        proxies = {
            'org.agentos.SysMonitord': (sys_proxy, sys_iface),
            'org.agentos.ModelManagerd': (model_proxy, model_iface),
        }

        import dbus
        orig_interface = dbus.Interface
        dbus.Interface = lambda proxy, iface_name: next(
            (i for p, i in proxies.values() if p is proxy), MagicMock())

        def pf(bus_name, obj_path):
            entry = proxies.get(bus_name)
            return entry[0] if entry else MagicMock()

        try:
            router = create_router(proxy_factory=pf)
            backend, reasons = router._decide_route('llm', {})
            assert backend == 'cloud'
            assert 'thermal_high' in reasons
        finally:
            dbus.Interface = orig_interface

    def test_cloud_when_ram_low(
            self, inference_routerd_mod, create_router):
        """RAM < 256MB → prefer cloud."""
        sys_proxy, sys_iface = make_metrics_proxy(ram_mb=128)
        model_proxy, model_iface = make_model_proxy(has_model=True)

        proxies = {
            'org.agentos.SysMonitord': (sys_proxy, sys_iface),
            'org.agentos.ModelManagerd': (model_proxy, model_iface),
        }

        import dbus
        orig_interface = dbus.Interface
        dbus.Interface = lambda proxy, iface_name: next(
            (i for p, i in proxies.values() if p is proxy), MagicMock())

        def pf(bus_name, obj_path):
            entry = proxies.get(bus_name)
            return entry[0] if entry else MagicMock()

        try:
            router = create_router(proxy_factory=pf)
            backend, reasons = router._decide_route('llm', {})
            assert backend == 'cloud'
            assert 'ram_low' in reasons
        finally:
            dbus.Interface = orig_interface

    def test_local_fallback_when_no_cloud_key(
            self, inference_routerd_mod, create_router):
        """No API key + local model → forced local."""
        sys_proxy, sys_iface = make_metrics_proxy(cpu=90)  # stressed
        model_proxy, model_iface = make_model_proxy(has_model=True)

        proxies = {
            'org.agentos.SysMonitord': (sys_proxy, sys_iface),
            'org.agentos.ModelManagerd': (model_proxy, model_iface),
        }

        import dbus
        orig_interface = dbus.Interface
        dbus.Interface = lambda proxy, iface_name: next(
            (i for p, i in proxies.values() if p is proxy), MagicMock())

        def pf(bus_name, obj_path):
            entry = proxies.get(bus_name)
            return entry[0] if entry else MagicMock()

        try:
            router = create_router(
                config={'cloud': {'api_key': ''}},
                proxy_factory=pf)
            backend, reasons = router._decide_route('llm', {})
            # Local model exists but no cloud key → local despite stress
            assert backend == 'local'
            assert 'no_cloud_fallback_local' in reasons
        finally:
            dbus.Interface = orig_interface

    def test_no_local_no_cloud(
            self, inference_routerd_mod, create_router):
        """No local model + no cloud key → cloud with error reasons."""
        sys_proxy, sys_iface = make_metrics_proxy()
        model_proxy, model_iface = make_model_proxy(has_model=False)

        proxies = {
            'org.agentos.SysMonitord': (sys_proxy, sys_iface),
            'org.agentos.ModelManagerd': (model_proxy, model_iface),
        }

        import dbus
        orig_interface = dbus.Interface
        dbus.Interface = lambda proxy, iface_name: next(
            (i for p, i in proxies.values() if p is proxy), MagicMock())

        def pf(bus_name, obj_path):
            entry = proxies.get(bus_name)
            return entry[0] if entry else MagicMock()

        try:
            router = create_router(
                config={'cloud': {'api_key': ''}},
                proxy_factory=pf)
            backend, reasons = router._decide_route('llm', {})
            assert 'no_local_model' in reasons
            assert 'no_api_key' in reasons
        finally:
            dbus.Interface = orig_interface


class TestCircuitBreakerIntegration:
    """Test circuit breaker interacts with routing decisions."""

    def test_circuit_open_forces_local(
            self, inference_routerd_mod, create_router):
        """Open circuit breaker → force local if available."""
        sys_proxy, sys_iface = make_metrics_proxy()
        model_proxy, model_iface = make_model_proxy(has_model=True)

        proxies = {
            'org.agentos.SysMonitord': (sys_proxy, sys_iface),
            'org.agentos.ModelManagerd': (model_proxy, model_iface),
            'org.agentos.Auditor': (MagicMock(), MagicMock()),
        }

        import dbus
        orig_interface = dbus.Interface
        dbus.Interface = lambda proxy, iface_name: next(
            (i for p, i in proxies.values() if p is proxy), MagicMock())

        def pf(bus_name, obj_path):
            entry = proxies.get(bus_name)
            return entry[0] if entry else MagicMock()

        try:
            router = create_router(proxy_factory=pf)

            # Open the circuit breaker
            for _ in range(5):
                router._circuit_breaker.record_failure()
            assert router._circuit_breaker.is_open is True

            backend, reasons = router._decide_route('llm', {})
            assert backend == 'local'
            assert 'circuit_breaker_open' in reasons
        finally:
            dbus.Interface = orig_interface


class TestLocalTts:
    """Test Piper subprocess dispatch details."""

    def test_run_piper_uses_shared_runtime_dir_and_utf8_input(
            self, inference_routerd_mod, mock_bus, tmp_path, monkeypatch):
        """TTS output should land in a shared runtime dir and stdin must be bytes."""
        model_path = tmp_path / 'voice.onnx'
        config_path = tmp_path / 'voice.onnx.json'
        model_path.write_bytes(b'model')
        config_path.write_text('{}')

        router = inference_routerd_mod.InferenceRouterService(mock_bus)

        mkstemp_call = {}
        real_mkstemp = inference_routerd_mod.tempfile.mkstemp

        def fake_mkstemp(*args, **kwargs):
            mkstemp_call.update(kwargs)
            return real_mkstemp(
                suffix=kwargs['suffix'],
                prefix=kwargs['prefix'],
                dir=str(tmp_path))

        proc = MagicMock()
        proc.returncode = 0
        proc.stdout = b'\x00\x01' * 1600
        proc.stderr = b''

        monkeypatch.setattr(inference_routerd_mod.tempfile, 'mkstemp',
                            fake_mkstemp)
        monkeypatch.setattr(inference_routerd_mod.subprocess, 'run',
                            MagicMock(return_value=proc))

        result = router._run_piper({
            'model_path': str(model_path),
            'config_path': str(config_path),
        }, 'hello world', {})

        assert result['status'] == 'ok'
        assert mkstemp_call['dir'] == inference_routerd_mod.TTS_OUTPUT_DIR
        assert (inference_routerd_mod.subprocess.run.call_args.kwargs['input']
                == b'hello world')


class TestPolicyTraceAndCost:
    """Test inference trace and cost accounting helpers."""

    def test_estimate_cloud_cost_uses_configured_rates(
            self, inference_routerd_mod, create_router):
        router = create_router(config={
            'cloud': {'api_key': 'test-key'},
            'cost': {
                'currency': 'USD',
                'input_per_million_tokens': 1.0,
                'output_per_million_tokens': 2.0,
            },
        })

        cost = router._estimate_cloud_cost({
            'input_tokens': 1000,
            'output_tokens': 500,
        })

        assert cost['pricing_configured'] is True
        assert cost['currency'] == 'USD'
        assert cost['estimated'] == pytest.approx(0.002)

    def test_estimate_cloud_cost_marks_missing_pricing(
            self, inference_routerd_mod, create_router):
        router = create_router(config={'cloud': {'api_key': 'test-key'}})

        cost = router._estimate_cloud_cost({'input_tokens': 10})

        assert cost['pricing_configured'] is False
        assert cost['estimated'] is None

    def test_decorate_result_attaches_trace_and_updates_stats(
            self, inference_routerd_mod, create_router):
        router = create_router(config={
            'cloud': {'api_key': 'test-key'},
            'cost': {
                'currency': 'USD',
                'input_per_million_tokens': 1.0,
                'output_per_million_tokens': 1.0,
            },
        })

        result = router._decorate_result(
            {
                'backend': 'cloud',
                'status': 'ok',
                'model': 'test-model',
                'latency_ms': 123,
                'usage': {'input_tokens': 100, 'output_tokens': 50},
            },
            'req-1',
            'llm',
            'cloud',
            ['cpu_high'],
            {
                'action': 'allow',
                'rule_name': 'cloud-ok',
                'reason': 'matched',
            })

        assert result['request_id'] == 'req-1'
        assert result['trace']['route_decision']['backend'] == 'cloud'
        assert result['trace']['policy_decision']['rule_name'] == 'cloud-ok'
        assert result['cost']['estimated'] == pytest.approx(0.00015)
        assert router._stats['cloud_input_tokens'] == 100
        assert router._stats['cloud_output_tokens'] == 50


class TestConfigLoading:
    """Test config loading and merging."""

    def test_default_config_no_file(self, inference_routerd_mod, tmp_path):
        """Missing config file → defaults with no API key."""
        conf = inference_routerd_mod.load_config(
            str(tmp_path / 'nonexistent.conf'))
        assert conf['cloud']['provider'] == 'anthropic'
        assert conf['cloud']['api_key'] == ''
        assert conf['cost']['input_per_million_tokens'] is None

    def test_partial_config_merges(self, inference_routerd_mod, tmp_path):
        """Partial config merges with defaults."""
        conf_path = str(tmp_path / 'test.conf')
        with open(conf_path, 'w') as f:
            json.dump({'cloud': {'api_key': 'my-key'}}, f)

        conf = inference_routerd_mod.load_config(conf_path)
        assert conf['cloud']['api_key'] == 'my-key'
        # Other defaults preserved
        assert conf['cloud']['provider'] == 'anthropic'
        assert conf['cloud']['model'] == 'claude-haiku-4-5-20251001'
