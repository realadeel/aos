"""Service-level tests for AgentRuntime."""

import json
from unittest.mock import MagicMock


def test_call_llm_uses_async_infer(agentd_mod, mock_bus, monkeypatch):
    """agentd should keep its main loop alive while waiting on inference."""
    infer_proxy = MagicMock()
    infer_iface = MagicMock()
    loops = []
    pending = {}

    class FakeLoop:
        def __init__(self):
            self.run_called = False
            self.quit_called = False

        def run(self):
            self.run_called = True
            pending['reply_handler'](json.dumps({
                'status': 'ok',
                'response': 'It is noon.',
            }))

        def quit(self):
            self.quit_called = True

    def make_loop():
        loop = FakeLoop()
        loops.append(loop)
        return loop

    def infer_side_effect(request_type, prompt, opts_json, **kwargs):
        pending['reply_handler'] = kwargs['reply_handler']
        pending['error_handler'] = kwargs['error_handler']
        pending['timeout'] = kwargs['timeout']
        pending['request_type'] = request_type
        pending['prompt'] = prompt
        pending['opts'] = json.loads(opts_json)

    monkeypatch.setattr(agentd_mod, 'MemoryStore',
                        MagicMock(side_effect=RuntimeError('disabled')))
    monkeypatch.setattr(agentd_mod.GLib, 'MainLoop', make_loop)
    infer_iface.Infer.side_effect = infer_side_effect

    runtime = agentd_mod.AgentRuntime(mock_bus)
    session = agentd_mod.Session(session_id='voice-test')
    session.add_message('user', 'what time is it?')

    import dbus
    orig_interface = dbus.Interface
    dbus.Interface = lambda proxy, iface_name: (
        infer_iface if proxy is infer_proxy else MagicMock())

    runtime._get_proxy = lambda bus_name, obj_path: (
        infer_proxy if bus_name == 'org.agentos.InferenceRouterd' else None)

    try:
        response = runtime._call_llm(session)
    finally:
        dbus.Interface = orig_interface

    assert response == 'It is noon.'
    assert pending['request_type'] == 'llm'
    assert pending['prompt'] == 'what time is it?'
    assert pending['timeout'] == 120
    assert pending['opts']['grammar'] == 'chat'
    assert loops[0].run_called is True
    assert loops[0].quit_called is True
    assert session.llm_calls == 1
    assert runtime._stats['total_llm_calls'] == 1
