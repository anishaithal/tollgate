"""
Brute-force protection for API keys.

Counts failed authentication attempts per IP address in Redis. Once an IP
reaches max_failures within window_size seconds, every request from it is
refused with 429 until the window expires, even one carrying a valid key
(otherwise an attacker's correct guess would still get through).
"""

from redis.asyncio import Redis


# Add one failure. The window starts at the first failure: EXPIRE is set
# only when the counter is created, so later failures don't extend it.
RECORD_FAILURE_SCRIPT = """
local count = redis.call('INCR', KEYS[1])

if count == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end

return count
"""

# Return seconds until unblocked, or 0 if the IP is not blocked.
BLOCKED_FOR_SCRIPT = """
local count = tonumber(redis.call('GET', KEYS[1]))

if count == nil or count < tonumber(ARGV[1]) then
    return 0
end

local ttl = redis.call('TTL', KEYS[1])

if ttl < 1 then
    ttl = 1
end

return ttl
"""


class AuthFailureGuard:
    def __init__(
        self,
        redis: Redis,
        max_failures: int,
        window_size: int
    ):
        if max_failures <= 0 or window_size <= 0:
            raise ValueError(
                "max_failures and window_size must be positive"
            )

        self.max_failures = max_failures
        self.window_size = window_size
        self._record = redis.register_script(RECORD_FAILURE_SCRIPT)
        self._blocked_for = redis.register_script(BLOCKED_FOR_SCRIPT)

    @staticmethod
    def _key(ip: str) -> str:
        return f"auth_fail:{ip}"

    async def blocked_for(self, ip: str) -> int:
        """Seconds until this IP may try again; 0 means not blocked."""
        return int(await self._blocked_for(
            keys=[self._key(ip)],
            args=[self.max_failures]
        ))

    async def record_failure(self, ip: str) -> int:
        """Count one failed attempt; returns the failures so far."""
        return int(await self._record(
            keys=[self._key(ip)],
            args=[self.window_size]
        ))
