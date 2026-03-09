"""Unit tests for CircuitBreaker — cloud inference failure protection.

Tests failure counting, time window expiry, threshold triggering,
cooldown transitions, and success reset. Uses monkeypatched time.
"""

import pytest
from unittest.mock import patch


class TestCircuitBreakerBasics:
    """Test basic circuit breaker states."""

    def test_starts_closed(self, inference_routerd_mod):
        cb = inference_routerd_mod.CircuitBreaker()
        assert cb.is_open is False

    def test_success_clears_failures(self, inference_routerd_mod):
        cb = inference_routerd_mod.CircuitBreaker()
        cb.record_failure()
        cb.record_failure()
        assert len(cb.failures) == 2
        cb.record_success()
        assert len(cb.failures) == 0

    def test_opens_at_threshold(self, inference_routerd_mod):
        """5 failures in 60s → circuit opens."""
        cb = inference_routerd_mod.CircuitBreaker()
        for i in range(4):
            opened = cb.record_failure()
            assert opened is False
            assert cb.is_open is False

        opened = cb.record_failure()
        assert opened is True
        assert cb.is_open is True

    def test_open_blocks_requests(self, inference_routerd_mod):
        """While open, is_open returns True."""
        cb = inference_routerd_mod.CircuitBreaker()
        for _ in range(5):
            cb.record_failure()
        assert cb.is_open is True
        assert cb.is_open is True  # stays open


class TestCircuitBreakerTiming:
    """Test time-dependent circuit breaker behavior."""

    def test_cooldown_closes_breaker(self, inference_routerd_mod):
        """After cooldown period, breaker closes."""
        cb = inference_routerd_mod.CircuitBreaker()

        import time as time_mod
        base_time = time_mod.monotonic()

        with patch('time.monotonic') as mock_time:
            # Open the breaker
            mock_time.return_value = base_time
            for _ in range(5):
                cb.record_failure()
            assert cb.is_open is True

            # Advance past cooldown (120s)
            mock_time.return_value = base_time + 121
            assert cb.is_open is False

    def test_just_closed_flag(self, inference_routerd_mod):
        """check_just_closed returns True once after breaker closes."""
        cb = inference_routerd_mod.CircuitBreaker()

        import time as time_mod
        base_time = time_mod.monotonic()

        with patch('time.monotonic') as mock_time:
            mock_time.return_value = base_time
            for _ in range(5):
                cb.record_failure()

            # Advance past cooldown
            mock_time.return_value = base_time + 121
            cb.is_open  # triggers close
            assert cb.check_just_closed() is True
            assert cb.check_just_closed() is False  # only once

    def test_old_failures_expire(self, inference_routerd_mod):
        """Failures older than the window (60s) are pruned."""
        cb = inference_routerd_mod.CircuitBreaker()

        import time as time_mod
        base_time = time_mod.monotonic()

        with patch('time.monotonic') as mock_time:
            # Record 3 failures at t=0
            mock_time.return_value = base_time
            for _ in range(3):
                cb.record_failure()

            # At t=65, the first 3 have expired
            mock_time.return_value = base_time + 65

            # Record 2 more — should NOT trip (only 2 in window)
            cb.record_failure()
            opened = cb.record_failure()
            assert opened is False
            assert cb.is_open is False

    def test_reopen_after_close(self, inference_routerd_mod):
        """Breaker can reopen after closing if failures resume."""
        cb = inference_routerd_mod.CircuitBreaker()

        import time as time_mod
        base_time = time_mod.monotonic()

        with patch('time.monotonic') as mock_time:
            # Open
            mock_time.return_value = base_time
            for _ in range(5):
                cb.record_failure()
            assert cb.is_open is True

            # Close (cooldown expires)
            mock_time.return_value = base_time + 121
            assert cb.is_open is False

            # Reopen with new failures
            for _ in range(5):
                cb.record_failure()
            assert cb.is_open is True
