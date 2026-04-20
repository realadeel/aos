"""Unit tests for voice-pipelined diagnostics."""

import struct


def _pcm_from_constant(sample, frames=320):
    return struct.pack('<%dh' % frames, *([sample] * frames))


def test_summarize_levels_flags_quiet_input_and_gain_delta(
        voice_pipelined_mod):
    """Utterance diagnostics should expose quiet inputs and AGC uplift."""
    raw = _pcm_from_constant(64)
    processed = _pcm_from_constant(512)

    levels = voice_pipelined_mod.VoicePipeline._summarize_levels(
        raw, processed)

    assert levels['raw']['peak_dbfs'] == -54.2
    assert levels['processed']['peak_dbfs'] == -36.1
    assert levels['gain_delta_db'] == 18.1
    assert levels['too_quiet'] is True
    assert levels['clipping'] is False


def test_summarize_levels_detects_clipping(voice_pipelined_mod):
    """Diagnostics should flag clipped utterance audio."""
    clipped = _pcm_from_constant(32767, frames=640)

    levels = voice_pipelined_mod.VoicePipeline._summarize_levels(
        clipped, clipped)

    assert levels['processed']['clipped_pct'] == 100.0
    assert levels['clipping'] is True
