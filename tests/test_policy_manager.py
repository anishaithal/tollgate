"""
Integration tests for PolicyManager.

These run PolicyManager + factory + Redis limiters + Lua scripts against a
real Redis, so they catch bugs at the boundaries between those pieces
(wrong algorithm chosen, wrong limits applied, wrong Redis keys).
"""

import copy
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


# --- Invalid configuration ---------------------------------------------------
#
# PolicyManager builds every limiter in __init__, which runs inside the
# gateway's lifespan. So a bad config must raise *here*: the gateway then
# refuses to start, instead of starting and failing on the first request.


def config_with_login_policy(policy: dict) -> dict:
    """A copy of TEST_CONFIG with /login's policy replaced."""
    config = copy.deepcopy(TEST_CONFIG)
    config["routes"]["/login"] = policy
    return config


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_policy, expected_error",
    [
        # Unknown algorithm name (e.g. a typo)
        ({"algorithm": "leaky_bucket", "limit": 5, "window_size": 60},
         ValueError),
        # No algorithm at all
        ({"limit": 5, "window_size": 60}, KeyError),
        # Required field missing for the chosen algorithm
        ({"algorithm": "sliding_window", "limit": 5}, KeyError),
        ({"algorithm": "token_bucket", "capacity": 5}, KeyError),
        # Values that make no sense
        ({"algorithm": "sliding_window", "limit": 0, "window_size": 60},
         ValueError),
        ({"algorithm": "token_bucket", "capacity": 5, "refill_rate": -1},
         ValueError),
        # Wrong type (a string where a number belongs)
        ({"algorithm": "fixed_window", "limit": "5", "window_size": 60},
         TypeError),
    ],
)
async def test_invalid_route_policy_fails_at_startup(
    redis_client, bad_policy, expected_error
):
    with pytest.raises(expected_error):
        PolicyManager(redis_client, config_with_login_policy(bad_policy))


@pytest.mark.asyncio
@pytest.mark.parametrize("missing_section", ["default", "routes"])
async def test_config_missing_top_level_section_fails_at_startup(
    redis_client, missing_section
):
    config = copy.deepcopy(TEST_CONFIG)
    del config[missing_section]

    with pytest.raises(KeyError):
        PolicyManager(redis_client, config)


# --- Changing configuration --------------------------------------------------
#
# Config is read once at startup, so "changing config" means restarting the
# gateway with a new file. Redis state survives that restart, which is what
# these tests simulate: a second PolicyManager over the same Redis keys.


@pytest.mark.asyncio
async def test_changed_limit_changes_behaviour(redis_client, client_id):
    config = config_with_login_policy(
        {"algorithm": "sliding_window", "limit": 2, "window_size": 3600}
    )
    manager = PolicyManager(redis_client, config)

    assert (await manager.allow_request("/login", client_id)).allowed is True
    assert (await manager.allow_request("/login", client_id)).allowed is True
    assert (await manager.allow_request("/login", client_id)).allowed is False


@pytest.mark.asyncio
async def test_new_route_gets_its_own_budget(redis_client, client_id):
    config = copy.deepcopy(TEST_CONFIG)
    config["routes"]["/orders"] = {
        "algorithm": "fixed_window",
        "limit": 2,
        "window_size": 3600,
    }
    manager = PolicyManager(redis_client, config)

    # Uses its own limit of 2, not the default of 5.
    result = await manager.allow_request("/orders", client_id)
    assert isinstance(manager.route_limiters["/orders"], RedisFixedWindow)
    assert result.limit == 2


@pytest.mark.asyncio
async def test_lowered_token_bucket_capacity_applies_to_existing_client(
    redis_client, client_id
):
    old = PolicyManager(redis_client, TEST_CONFIG)   # /products capacity 10
    await old.allow_request("/products", client_id)  # 9 tokens stored

    config = copy.deepcopy(TEST_CONFIG)
    config["routes"]["/products"]["capacity"] = 3
    new = PolicyManager(redis_client, config)

    # Stored 9 tokens must be clamped to the new capacity of 3.
    result = await new.allow_request("/products", client_id)
    assert result.allowed is True
    assert result.limit == 3
    assert result.remaining == 2


@pytest.mark.asyncio
async def test_lowered_fixed_window_limit_applies_to_existing_client(
    redis_client, client_id
):
    old = PolicyManager(redis_client, TEST_CONFIG)   # /search limit 30
    for _ in range(10):
        await old.allow_request("/search", client_id)  # count = 10

    config = copy.deepcopy(TEST_CONFIG)
    config["routes"]["/search"]["limit"] = 5
    new = PolicyManager(redis_client, config)

    # Already over the new limit, so rejected straight away.
    result = await new.allow_request("/search", client_id)
    assert result.allowed is False
    assert result.limit == 5
    assert result.remaining == 0   # never negative


@pytest.mark.asyncio
async def test_changing_algorithm_starts_client_with_fresh_state(
    redis_client, client_id
):
    old = PolicyManager(redis_client, TEST_CONFIG)   # /login sliding window
    for _ in range(5):
        await old.allow_request("/login", client_id)
    assert (await old.allow_request("/login", client_id)).allowed is False

    new = PolicyManager(
        redis_client,
        config_with_login_policy(
            {"algorithm": "fixed_window", "limit": 5, "window_size": 3600}
        ),
    )

    # Different algorithm -> different key prefix -> old state not seen.
    result = await new.allow_request("/login", client_id)
    assert result.allowed is True
    assert result.remaining == 4


# --- Policy IDs (used in Redis keys and request logs) -------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/products", "route:/products"),
        ("/login", "route:/login"),
        ("/search", "route:/search"),
        ("/not-configured", "default"),
        ("/products/1", "default"),  # matching is exact-path only
    ],
)
async def test_policy_id_for_path(redis_client, path, expected):
    manager = PolicyManager(redis_client, TEST_CONFIG)

    assert manager.policy_id_for(path) == expected


@pytest.mark.asyncio
async def test_policy_id_matches_redis_key_prefix(redis_client, client_id):
    # The ID written to the log must be the same one used to scope the
    # Redis key, so log rows can be matched to rate-limit state.
    manager = PolicyManager(redis_client, TEST_CONFIG)

    await manager.allow_request("/login", client_id)

    policy_id = manager.policy_id_for("/login")
    keys = [k async for k in redis_client.scan_iter(f"*{client_id}")]
    assert keys == [f"rate_limit:sliding_window:{policy_id}:{client_id}"]
