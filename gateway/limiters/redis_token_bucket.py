import math
from redis.asyncio import Redis
from gateway.limiters.async_base import AsyncRateLimiter
from gateway.limiters.result import RateLimitResult

TOKEN_BUCKET_SCRIPT = """
local capacity = tonumber(ARGV[1])
local refill_rate = tonumber(ARGV[2])
local ttl_ms = tonumber(ARGV[3])

local redis_time = redis.call('TIME')
local now = tonumber(redis_time[1])
    + tonumber(redis_time[2]) / 1000000

local data = redis.call(
    'HMGET', KEYS[1], 'tokens', 'last_refill'
)

local tokens = tonumber(data[1]) or capacity
local last_refill = tonumber(data[2]) or now

local elapsed = math.max(0, now - last_refill)

tokens = math.min(
    capacity, tokens + elapsed * refill_rate
)

local allowed = 0
local retry_after = 0

if tokens >= 1 then
    tokens = tokens - 1
    allowed = 1
else
    retry_after = math.ceil(
        (1 - tokens) / refill_rate
    )
end

local remaining = math.floor(tokens)

redis.call(
    'HSET', KEYS[1],
    'tokens', tokens,
    'last_refill', now
)

redis.call('PEXPIRE', KEYS[1], ttl_ms)

return {allowed, remaining, retry_after}
"""


class RedisTokenBucket(AsyncRateLimiter):
    def __init__(
        self,
        redis: Redis,
        capacity: int = 5,
        refill_rate: float = 1
    ):
        if capacity <= 0 or refill_rate <= 0:
            raise ValueError(
                "Capacity and refill rate must be positive"
            )

        self.redis = redis
        self.capacity = capacity
        self.refill_rate = refill_rate
        self.script = redis.register_script(TOKEN_BUCKET_SCRIPT)

    async def allow_request(
        self,
        client_id: str
    ) -> RateLimitResult:

        key = f"rate_limit:token_bucket:{client_id}"

        ttl_ms = max(
            1000,
            math.ceil(
                (self.capacity / self.refill_rate) * 2000
            )
        )

        result = await self.script(
            keys=[key],
            args=[
                self.capacity,
                self.refill_rate,
                ttl_ms
            ]
        )

        return RateLimitResult(
            allowed=bool(result[0]),
            limit=self.capacity,
            remaining=int(result[1]),
            retry_after=int(result[2])
        )