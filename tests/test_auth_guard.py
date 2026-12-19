"""
Integration tests for AuthFailureGuard against a real Redis.

Each test uses made-up "IP" strings with a UUID in them, so tests never
touch the real auth_fail:<ip> keys of a running gateway.
"""

import asyncio
import uuid

import pytest
import pytest_asyncio

from gateway.auth_guard import AuthFailureGuard


MAX_FAILURES = 3
WINDOW = 300


@pytest_asyncio.fixture
async def make_ip(redis_client):
    """Factory for unique fake IPs; their Redis keys are deleted after."""
    created = []

    def _make():
        ip = f"test-ip-{uuid.uuid4()}"
        created.append(ip)
        return ip

    yield _make

    for ip in created:
        await redis_client.delete(f"auth_fail:{ip}")


@pytest.fixture
def guard(redis_client):
    return AuthFailureGuard(
        redis_client,
        max_failures=MAX_FAILURES,
        window_size=WINDOW
    )


@pytest.mark.asyncio
async def test_new_ip_is_not_blocked(guard, make_ip):
    assert await guard.blocked_for(make_ip()) == 0


@pytest.mark.asyncio
async def test_failures_below_limit_do_not_block(guard, make_ip):
    ip = make_ip()

    for _ in range(MAX_FAILURES - 1):
        await guard.record_failure(ip)

    assert await guard.blocked_for(ip) == 0


@pytest.mark.asyncio
async def test_reaching_limit_blocks_with_retry_after(guard, make_ip):
    ip = make_ip()

    for _ in range(MAX_FAILURES):
        await guard.record_failure(ip)

    retry_after = await guard.blocked_for(ip)

    assert 0 < retry_after <= WINDOW


@pytest.mark.asyncio
async def test_record_failure_counts_up(guard, make_ip):
    ip = make_ip()

    counts = [await guard.record_failure(ip) for _ in range(3)]

    assert counts == [1, 2, 3]


@pytest.mark.asyncio
async def test_ips_are_isolated(guard, make_ip):
    attacker, bystander = make_ip(), make_ip()

    for _ in range(MAX_FAILURES):
        await guard.record_failure(attacker)

    assert await guard.blocked_for(attacker) > 0
    assert await guard.blocked_for(bystander) == 0


@pytest.mark.asyncio
async def test_window_starts_at_first_failure_and_is_not_extended(
    redis_client, guard, make_ip
):
    ip = make_ip()
    key = f"auth_fail:{ip}"

    await guard.record_failure(ip)
    await redis_client.expire(key, 100)   # pretend 200s have passed

    await guard.record_failure(ip)         # a later failure...

    # ...must not reset the expiry back to the full window.
    assert await redis_client.ttl(key) <= 100


@pytest.mark.asyncio
async def test_block_lifts_when_key_expires(redis_client, guard, make_ip):
    ip = make_ip()

    for _ in range(MAX_FAILURES):
        await guard.record_failure(ip)
    assert await guard.blocked_for(ip) > 0

    # Simulate the window ending without waiting 5 minutes.
    await redis_client.pexpire(f"auth_fail:{ip}", 50)
    await asyncio.sleep(0.1)

    assert await guard.blocked_for(ip) == 0


@pytest.mark.asyncio
async def test_concurrent_failures_are_all_counted(guard, make_ip):
    ip = make_ip()

    # INCR runs inside Lua, so 50 simultaneous failures can't lose updates.
    counts = await asyncio.gather(
        *(guard.record_failure(ip) for _ in range(50))
    )

    assert sorted(counts) == list(range(1, 51))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "max_failures, window_size",
    [(0, 300), (-1, 300), (10, 0), (10, -5)],
)
async def test_invalid_settings_are_rejected(
    redis_client, max_failures, window_size
):
    with pytest.raises(ValueError):
        AuthFailureGuard(redis_client, max_failures, window_size)
