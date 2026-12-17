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
async def make_client_id(redis_client):
    """
    Factory fixture: call it to get a fresh client ID. Every ID it hands
    out has its Redis keys deleted after the test.
    """
    created = []

    def _make():
        cid = f"test:{uuid.uuid4()}"
        created.append(cid)
        return cid

    yield _make

    for cid in created:
        async for key in redis_client.scan_iter(match=f"rate_limit:*{cid}"):
            await redis_client.delete(key)


@pytest.fixture
def client_id(make_client_id):
    """A single fresh client ID for tests that only need one client."""
    return make_client_id()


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


# --- Redis key scoping -------------------------------------------------------
#
# Final key = limiter prefix + PolicyManager scope + client ID, e.g.
#   rate_limit:sliding_window : route:/login : api:client_a
# If any of these three parts were wrong, clients or routes could end up
# sharing (or silently losing) rate-limit state.


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path, expected_key_prefix",
    [
        ("/products", "rate_limit:token_bucket:route:/products:"),
        ("/login", "rate_limit:sliding_window:route:/login:"),
        ("/search", "rate_limit:fixed:route:/search:"),
        ("/not-configured", "rate_limit:token_bucket:default:"),
    ],
)
async def test_request_writes_expected_redis_key(
    redis_client, client_id, path, expected_key_prefix
):
    manager = PolicyManager(redis_client, TEST_CONFIG)

    await manager.allow_request(path, client_id)

    expected_key = f"{expected_key_prefix}{client_id}"
    written_keys = [
        key async for key in redis_client.scan_iter(match=f"*{client_id}")
    ]

    # Exactly one key, with exactly the name we expect.
    assert written_keys == [expected_key]

    # Every key must expire, or Redis memory grows forever.
    assert await redis_client.pttl(expected_key) > 0


# --- Isolation ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_exhausting_one_route_does_not_affect_another(
    redis_client, client_id
):
    manager = PolicyManager(redis_client, TEST_CONFIG)

    # Use up the whole /login budget (5 allowed + 1 rejected).
    for _ in range(5):
        await manager.allow_request("/login", client_id)
    assert (await manager.allow_request("/login", client_id)).allowed is False

    # Same client, different route: still has its full /products budget.
    result = await manager.allow_request("/products", client_id)
    assert result.allowed is True
    assert result.remaining == 9


@pytest.mark.asyncio
async def test_exhausting_one_client_does_not_affect_another(
    redis_client, make_client_id
):
    manager = PolicyManager(redis_client, TEST_CONFIG)
    client_a = make_client_id()
    client_b = make_client_id()

    for _ in range(5):
        await manager.allow_request("/login", client_a)
    assert (await manager.allow_request("/login", client_a)).allowed is False

    # Different client, same route: has its own full budget.
    result = await manager.allow_request("/login", client_b)
    assert result.allowed is True
    assert result.remaining == 4


@pytest.mark.asyncio
async def test_unconfigured_routes_share_one_default_budget(
    redis_client, client_id
):
    """
    Documents current behaviour: every path without its own policy shares
    the client's single default bucket (key scope is just "default").
    """
    manager = PolicyManager(redis_client, TEST_CONFIG)

    for _ in range(5):
        await manager.allow_request("/unconfigured-a", client_id)

    # A *different* unconfigured path is already rejected.
    result = await manager.allow_request("/unconfigured-b", client_id)
    assert result.allowed is False
