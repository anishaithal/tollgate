"""
Integration tests for PolicyManager.

These run PolicyManager + factory + Redis limiters + Lua scripts against a
real Redis, so they catch bugs at the boundaries between those pieces
(wrong algorithm chosen, wrong limits applied, wrong Redis keys).
"""

import uuid

import pytest
import pytest_asyncio

from gateway.limiters.policy_manager import PolicyManager
from gateway.limiters.redis_fixed_window import RedisFixedWindow
from gateway.limiters.redis_sliding_window import RedisSlidingWindow
from gateway.limiters.redis_token_bucket import RedisTokenBucket


# Same shape as config.json, but tuned so tests are deterministic:
# - refill_rate is tiny, so no token sneaks back in mid-test
# - windows are 1 hour, so a test can't straddle a window boundary
TEST_CONFIG = {
    "default": {
        "algorithm": "token_bucket",
        "capacity": 5,
        "refill_rate": 0.001,
    },
    "routes": {
        "/products": {
            "algorithm": "token_bucket",
            "capacity": 10,
            "refill_rate": 0.001,
        },
        "/login": {
            "algorithm": "sliding_window",
            "limit": 5,
            "window_size": 3600,
        },
        "/search": {
            "algorithm": "fixed_window",
            "limit": 30,
            "window_size": 3600,
        },
    },
}


@pytest_asyncio.fixture
async def client_id(redis_client):
    """A fresh client ID per test, with its Redis keys deleted afterwards."""
    cid = f"test:{uuid.uuid4()}"

    yield cid

    async for key in redis_client.scan_iter(match=f"rate_limit:*{cid}"):
        await redis_client.delete(key)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path, expected_class",
    [
        ("/products", RedisTokenBucket),
        ("/login", RedisSlidingWindow),
        ("/search", RedisFixedWindow),
    ],
)
async def test_route_uses_configured_algorithm(
    redis_client, path, expected_class
):
    manager = PolicyManager(redis_client, TEST_CONFIG)

    assert isinstance(manager.route_limiters[path], expected_class)


@pytest.mark.asyncio
async def test_default_policy_uses_configured_algorithm(redis_client):
    manager = PolicyManager(redis_client, TEST_CONFIG)

    assert isinstance(manager.default_limiter, RedisTokenBucket)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path, expected_limit",
    [
        ("/products", 10),
        ("/login", 5),
        ("/search", 30),
        ("/not-configured", 5),  # falls back to the default policy
    ],
)
async def test_route_enforces_configured_limit(
    redis_client, client_id, path, expected_limit
):
    manager = PolicyManager(redis_client, TEST_CONFIG)

    # Every request up to the limit is allowed...
    for i in range(expected_limit):
        result = await manager.allow_request(path, client_id)
        assert result.allowed is True, f"request {i + 1} was rejected"

    # ...and the very next one is rejected.
    result = await manager.allow_request(path, client_id)

    assert result.allowed is False
    assert result.limit == expected_limit
    assert result.remaining == 0
    assert result.retry_after > 0
