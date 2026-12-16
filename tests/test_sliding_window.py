import time

from gateway.limiters.sliding_window import SlidingWindow


def test_sliding_window_limit(monkeypatch):

    monkeypatch.setattr(
        time, "monotonic", lambda: 100.0
    )

    limiter = SlidingWindow(
        limit=5,
        window_size=10
    )

    for _ in range(5):
        assert limiter.allow_request() is True

    assert limiter.allow_request() is False


def test_sliding_window_expiration(monkeypatch):

    current_time = 100.0

    monkeypatch.setattr(
        time, "monotonic", lambda: current_time
    )

    limiter = SlidingWindow(
        limit=5,
        window_size=10
    )

    for timestamp in [100, 102, 104, 106, 108]:

        current_time = timestamp

        assert limiter.allow_request() is True

    current_time = 109

    assert limiter.allow_request() is False

    current_time = 110

    assert limiter.allow_request() is True

    assert limiter.allow_request() is False

    current_time = 112

    assert limiter.allow_request() is True

    assert limiter.allow_request() is False