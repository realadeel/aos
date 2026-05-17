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


def test_call_llm_records_turn_trace(agentd_mod, mock_bus, monkeypatch):
    """agentd should attach inference metadata when a turn trace is provided."""
    infer_proxy = MagicMock()
    infer_iface = MagicMock()

    def infer_side_effect(request_type, prompt, opts_json, **kwargs):
        kwargs['reply_handler'](json.dumps({
            'status': 'ok',
            'response': 'Done.',
            'backend': 'cloud',
            'model': 'test-model',
            'usage': {'input_tokens': 10, 'output_tokens': 2},
            'route_decision': {
                'backend': 'cloud',
                'reason_codes': ['cpu_high'],
            },
        }))

    monkeypatch.setattr(agentd_mod, 'MemoryStore',
                        MagicMock(side_effect=RuntimeError('disabled')))
    infer_iface.Infer.side_effect = infer_side_effect

    runtime = agentd_mod.AgentRuntime(mock_bus)
    session = agentd_mod.Session(session_id='trace-test')
    session.add_message('user', 'summarize status')

    import dbus
    orig_interface = dbus.Interface
    dbus.Interface = lambda proxy, iface_name: (
        infer_iface if proxy is infer_proxy else MagicMock())

    runtime._get_proxy = lambda bus_name, obj_path: (
        infer_proxy if bus_name == 'org.agentos.InferenceRouterd' else None)

    try:
        trace = {'model_calls': [], 'tool_calls': []}
        response = runtime._call_llm(session, turn_trace=trace)
    finally:
        dbus.Interface = orig_interface

    assert response == 'Done.'
    assert trace['model_calls'][0]['backend'] == 'cloud'
    assert trace['model_calls'][0]['usage']['input_tokens'] == 10


def test_summarize_tool_result_redacts_large_content(agentd_mod, mock_bus,
                                                     monkeypatch):
    """Tool summaries should not echo large write bodies into chat metadata."""
    monkeypatch.setattr(agentd_mod, 'MemoryStore',
                        MagicMock(side_effect=RuntimeError('disabled')))
    runtime = agentd_mod.AgentRuntime(mock_bus)

    summary = runtime._summarize_tool_result(
        'fs_write',
        {'path': '/tmp/a.txt', 'content': 'x' * 250},
        False,
        json.dumps({
            'allowed': False,
            'needs_consent': True,
            'request_id': 'req-1',
            'reason': 'user consent required',
            'rule_name': 'prompt-write',
        }))

    assert summary['args']['content'] == '[250 chars]'
    assert summary['result']['needs_consent'] is True
    assert summary['result']['request_id'] == 'req-1'
