from gateway.limiters.token_bucket import TokenBucket
import time


def test_first_request_allowed():

    bucket = TokenBucket(
        capacity=5,
        refill_rate=1
    )

    assert bucket.allow_request() is True


def test_bucket_capacity():

    bucket = TokenBucket(
        capacity=5,
        refill_rate=1
    )

    for _ in range(5):
        assert bucket.allow_request() is True


def test_request_rejected_when_empty():

    bucket = TokenBucket(
        capacity=5,
        refill_rate=1
    )

    for _ in range(5):
        bucket.allow_request()

    assert bucket.allow_request() is False

def test_token_refill(monkeypatch):

    current_time = 100.0

    monkeypatch.setattr(
        time,
        "monotonic",
        lambda: current_time
    )

    bucket = TokenBucket(
        capacity=5,
        refill_rate=1
    )

    for _ in range(5):
        assert bucket.allow_request() is True

    assert bucket.allow_request() is False

    current_time += 3

    for _ in range(3):
        assert bucket.allow_request() is True

    assert bucket.allow_request() is False


def test_refill_does_not_exceed_capacity(monkeypatch):

    current_time = 100.0

    monkeypatch.setattr(
        time,
        "monotonic",
        lambda: current_time
    )

    bucket = TokenBucket(
        capacity=5,
        refill_rate=1
    )

    for _ in range(5):
        assert bucket.allow_request() is True

    current_time += 100

    for _ in range(5):
        assert bucket.allow_request() is True

    assert bucket.allow_request() is False