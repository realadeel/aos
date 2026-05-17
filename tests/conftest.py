"""Shared test fixtures for aOS service tests.

Sets up mock dbus/gi modules so service code can be imported without
a running D-Bus system bus. Provides importers for service modules
whose filenames contain hyphens.
"""

import importlib.util
import os
import sys
import types
from unittest.mock import MagicMock

# ---------------------------------------------------------------------------
# Mock dbus and gi modules BEFORE any service code is imported.
# This lets us import service .py files without a real D-Bus daemon.
# ---------------------------------------------------------------------------

_MOCK_INSTALLED = False


def _install_dbus_mocks():
    """Install mock dbus and gi.repository.GLib into sys.modules."""
    global _MOCK_INSTALLED
    if _MOCK_INSTALLED:
        return
    _MOCK_INSTALLED = True

    # --- dbus ---
    dbus_mod = types.ModuleType('dbus')
    dbus_mod.DBusException = type('DBusException', (Exception,), {})
    dbus_mod.String = str
    dbus_mod.Boolean = bool
    dbus_mod.Int32 = int
    dbus_mod.UInt64 = int
    dbus_mod.Interface = MagicMock

    # dbus.service
    dbus_service = types.ModuleType('dbus.service')

    class _MockDBusObject:
        """Stand-in for dbus.service.Object so services can subclass it."""
        def __init__(self, *args, **kwargs):
            pass

    def _mock_method(iface, in_signature='', out_signature='', **kwargs):
        """No-op decorator replacing @dbus.service.method."""
        def decorator(func):
            return func
        return decorator

    def _mock_signal(iface, signature='', **kwargs):
        """No-op decorator replacing @dbus.service.signal."""
        def decorator(func):
            return func
        return decorator

    dbus_service.Object = _MockDBusObject
    dbus_service.BusName = MagicMock
    dbus_service.method = _mock_method
    dbus_service.signal = _mock_signal
    dbus_mod.service = dbus_service

    # dbus.mainloop.glib
    dbus_mainloop = types.ModuleType('dbus.mainloop')
    dbus_mainloop_glib = types.ModuleType('dbus.mainloop.glib')
    dbus_mainloop_glib.DBusGMainLoop = MagicMock
    dbus_mainloop.glib = dbus_mainloop_glib
    dbus_mod.mainloop = dbus_mainloop

    sys.modules['dbus'] = dbus_mod
    sys.modules['dbus.service'] = dbus_service
    sys.modules['dbus.mainloop'] = dbus_mainloop
    sys.modules['dbus.mainloop.glib'] = dbus_mainloop_glib

    # --- gi / GLib ---
    gi_mod = types.ModuleType('gi')
    gi_repository = types.ModuleType('gi.repository')
    mock_glib = MagicMock()
    mock_glib.MainLoop = MagicMock
    mock_glib.timeout_add_seconds = MagicMock(return_value=1)
    gi_repository.GLib = mock_glib
    gi_mod.repository = gi_repository

    sys.modules['gi'] = gi_mod
    sys.modules['gi.repository'] = gi_repository


# Install mocks at import time so conftest is usable by all tests
_install_dbus_mocks()


# ---------------------------------------------------------------------------
# Module loader: import service .py files by filesystem path
# ---------------------------------------------------------------------------

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_MODULE_PATHS = {
    'policy_engine': os.path.join(
        _REPO_ROOT,
        'meta-agentos-core/recipes-core/policy-engine/files/policy-engine.py'),
    'agentd': os.path.join(
        _REPO_ROOT,
        'meta-agentos-agent/recipes-agent/agentd/files/agentd.py'),
    'fs_brokerd': os.path.join(
        _REPO_ROOT,
        'meta-agentos-core/recipes-core/fs-brokerd/files/fs-brokerd.py'),
    'inference_routerd': os.path.join(
        _REPO_ROOT,
        'meta-agentos-agent/recipes-agent/inference-routerd/files/'
        'inference-routerd.py'),
    'broker_dispatchd': os.path.join(
        _REPO_ROOT,
        'meta-agentos-core/recipes-core/broker-dispatchd/files/'
        'broker-dispatchd.py'),
    'audio_brokerd': os.path.join(
        _REPO_ROOT,
        'meta-agentos-core/recipes-core/audio-brokerd/files/'
        'audio-brokerd.py'),
    'audio_processor': os.path.join(
        _REPO_ROOT,
        'meta-agentos-agent/recipes-agent/voice-pipelined/files/'
        'audio_processor.py'),
    'voice_pipelined': os.path.join(
        _REPO_ROOT,
        'meta-agentos-agent/recipes-agent/voice-pipelined/files/'
        'voice-pipelined.py'),
    'model_managerd': os.path.join(
        _REPO_ROOT,
        'meta-agentos-agent/recipes-agent/model-managerd/files/'
        'model-managerd.py'),
    'update_managerd': os.path.join(
        _REPO_ROOT,
        'meta-agentos-core/recipes-core/update-managerd/files/'
        'update-managerd.py'),
}

_loaded_modules = {}


def load_service_module(name):
    """Import a service module by short name.

    >>> mod = load_service_module('policy_engine')
    >>> mod.PolicyStore  # class is now accessible
    """
    if name in _loaded_modules:
        return _loaded_modules[name]

    path = _MODULE_PATHS.get(name)
    if path is None:
        raise ValueError('Unknown service module: %s' % name)
    if not os.path.exists(path):
        raise FileNotFoundError('Service file not found: %s' % path)

    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    _loaded_modules[name] = mod
    return mod


# ---------------------------------------------------------------------------
# Pytest fixtures
# ---------------------------------------------------------------------------

import pytest  # noqa: E402


@pytest.fixture
def policy_engine_mod():
    """Import and return the policy-engine module."""
    return load_service_module('policy_engine')


@pytest.fixture
def agentd_mod():
    """Import and return the agentd module."""
    return load_service_module('agentd')


@pytest.fixture
def fs_brokerd_mod():
    """Import and return the fs-brokerd module."""
    return load_service_module('fs_brokerd')


@pytest.fixture
def inference_routerd_mod():
    """Import and return the inference-routerd module."""
    return load_service_module('inference_routerd')


@pytest.fixture
def broker_dispatchd_mod():
    """Import and return the broker-dispatchd module."""
    return load_service_module('broker_dispatchd')


@pytest.fixture
def audio_brokerd_mod():
    """Import and return the audio-brokerd module."""
    return load_service_module('audio_brokerd')


@pytest.fixture
def audio_processor_mod():
    """Import and return the audio processor module."""
    return load_service_module('audio_processor')


@pytest.fixture
def voice_pipelined_mod():
    """Import and return the voice-pipelined module."""
    return load_service_module('voice_pipelined')


@pytest.fixture
def model_managerd_mod():
    """Import and return the model-managerd module."""
    return load_service_module('model_managerd')


@pytest.fixture
def update_managerd_mod():
    """Import and return the update-managerd module."""
    return load_service_module('update_managerd')


@pytest.fixture
def mock_bus():
    """Provide a MagicMock standing in for dbus.SystemBus()."""
    bus = MagicMock()
    bus.get_object = MagicMock(return_value=MagicMock())
    return bus
