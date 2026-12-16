import pytest
import uuid
import asyncio
from gateway.limiters.redis_token_bucket import RedisTokenBucket
from gateway.limiters.redis_fixed_window import RedisFixedWindow
from gateway.limiters.redis_sliding_window import RedisSlidingWindow


@pytest.mark.asyncio
async def test_redis_token_bucket(redis_client):

    limiter = RedisTokenBucket(
        redis=redis_client,
        capacity=5,
        refill_rate=0.01
    )

    client_id = f"test:{uuid.uuid4()}"

    for _ in range(5):
        result = await limiter.allow_request(client_id)
        assert result.allowed is True

    result = await limiter.allow_request(client_id)

    assert result.allowed is False
    assert result.remaining == 0
    assert result.limit == 5
    assert result.retry_after > 0


@pytest.mark.asyncio
async def test_redis_sliding_window(redis_client):

    limiter = RedisSlidingWindow(
        redis=redis_client,
        limit=5,
        window_size=60
    )

    client_id = f"test:{uuid.uuid4()}"

    for _ in range(5):
        result = await limiter.allow_request(client_id)
        assert result.allowed is True

    result = await limiter.allow_request(client_id)

    assert result.allowed is False
    assert result.remaining == 0
    assert result.retry_after > 0

@pytest.mark.asyncio
async def test_concurrent_requests(redis_client):

    limiter = RedisTokenBucket(
        redis=redis_client,
        capacity=5,
        refill_rate=0.01
    )

    client_id = f"test:{uuid.uuid4()}"

    results = await asyncio.gather(
        *[
            limiter.allow_request(client_id)
            for _ in range(100)
        ]
    )

    allowed = sum(
        result.allowed for result in results
    )

    rejected = len(results) - allowed

    assert allowed == 5
    assert rejected == 95

@pytest.mark.asyncio
async def test_client_isolation(redis_client):

    limiter = RedisTokenBucket(
        redis=redis_client,
        capacity=5,
        refill_rate=0.01
    )

    client_a = f"test:{uuid.uuid4()}"
    client_b = f"test:{uuid.uuid4()}"

    for _ in range(5):
        result = await limiter.allow_request(client_a)
        assert result.allowed is True

    result = await limiter.allow_request(client_a)
    assert result.allowed is False

    result = await limiter.allow_request(client_b)

    assert result.allowed is True
    assert result.remaining == 4

@pytest.mark.asyncio
async def test_redis_fixed_window(redis_client):

    limiter = RedisFixedWindow(
        redis=redis_client,
        limit=5,
        window_size=3600
    )

    client_id = f"test:{uuid.uuid4()}"

    for _ in range(5):

        result = await limiter.allow_request(client_id)

        assert result.allowed is True

    result = await limiter.allow_request(client_id)

    assert result.allowed is False
    assert result.remaining == 0
    assert result.limit == 5
    assert result.retry_after > 0