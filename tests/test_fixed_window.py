import time

from gateway.limiters.fixed_window import FixedWindow


def test_fixed_window_limit(monkeypatch):

    monkeypatch.setattr(
        time, "monotonic", lambda: 100.0
    )

    limiter = FixedWindow(
        limit=5,
        window_size=10
    )

    for _ in range(5):
        assert limiter.allow_request() is True

    assert limiter.allow_request() is False


def test_fixed_window_reset(monkeypatch):

    current_time = 100.0

    monkeypatch.setattr(
        time, "monotonic", lambda: current_time
    )

    limiter = FixedWindow(
        limit=5,
        window_size=10
    )

    for _ in range(5):
        assert limiter.allow_request() is True

    current_time = 109.9

    assert limiter.allow_request() is False

    current_time = 110.0

    for _ in range(5):
        assert limiter.allow_request() is True

    assert limiter.allow_request() is False