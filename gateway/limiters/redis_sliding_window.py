import uuid
from redis.asyncio import Redis
from gateway.limiters.async_base import AsyncRateLimiter
from gateway.limiters.result import RateLimitResult

SLIDING_WINDOW_SCRIPT = SLIDING_WINDOW_SCRIPT = """
local limit = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local request_id = ARGV[3]

local redis_time = redis.call('TIME')

local now = tonumber(redis_time[1]) * 1000
    + tonumber(redis_time[2]) / 1000

local cutoff = now - window_ms

redis.call(
    'ZREMRANGEBYSCORE',
    KEYS[1],
    '-inf',
    cutoff
)

local count = redis.call('ZCARD', KEYS[1])

if count >= limit then

    local oldest = redis.call(
        'ZRANGE', KEYS[1], 0, 0, 'WITHSCORES'
    )

    local oldest_time = tonumber(oldest[2])

    local retry_after = math.ceil(
        (oldest_time + window_ms - now) / 1000
    )

    return {0, 0, retry_after}
end

redis.call('ZADD', KEYS[1], now, request_id)

redis.call('PEXPIRE', KEYS[1], window_ms)

return {1, limit - count - 1, 0}
"""


class RedisSlidingWindow:
    def __init__(
        self,
        redis: Redis,
        limit: int = 5,
        window_size: int = 10
    ):
        if limit <= 0 or window_size <= 0:
            raise ValueError(
                "Limit and window size must be positive"
            )

        self.redis = redis
        self.limit = limit
        self.window_size = window_size

        self.script = redis.register_script(
            SLIDING_WINDOW_SCRIPT
        )

    async def allow_request(
        self,
        client_id: str
    ) -> RateLimitResult:

        key = f"rate_limit:sliding_window:{client_id}"

        request_id = str(uuid.uuid4())

        result = await self.script(
            keys=[key],
            args=[
                self.limit,
                self.window_size * 1000,
                request_id
            ]
        )

        return RateLimitResult(
            allowed=bool(result[0]),
            limit=self.limit,
            remaining=int(result[1]),
            retry_after=int(result[2])
        )