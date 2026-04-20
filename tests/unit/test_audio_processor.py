"""Unit tests for audio preprocessing configuration."""

from types import SimpleNamespace
from unittest.mock import MagicMock


def test_noise_suppressor_supports_agc_without_denoise(
        audio_processor_mod, monkeypatch):
    """AGC should stay active even when denoise is disabled."""
    ctl_calls = []

    def fake_ctl(state, command, value_ptr):
        ctl_calls.append((command.value, value_ptr._obj.value))
        return 0

    fake_speex = SimpleNamespace(
        speex_preprocess_state_init=MagicMock(return_value=1234),
        speex_preprocess_ctl=MagicMock(side_effect=fake_ctl),
        speex_preprocess_state_destroy=MagicMock(),
    )

    monkeypatch.setattr(audio_processor_mod, '_speexdsp_available', True)
    monkeypatch.setattr(audio_processor_mod, '_speexdsp', fake_speex)

    suppressor = audio_processor_mod.NoiseSuppressor(
        denoise_enabled=False,
        agc_enabled=True,
        agc_level=12000)

    try:
        assert suppressor._enabled is True
        assert (0, 0) in ctl_calls
        assert (6, 1) in ctl_calls
        assert (8, 12000.0) in ctl_calls
        assert (2, -25) not in ctl_calls
    finally:
        suppressor.destroy()
