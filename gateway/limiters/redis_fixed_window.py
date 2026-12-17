import time
from redis.asyncio import Redis
from gateway.limiters.async_base import AsyncRateLimiter
from gateway.limiters.result import RateLimitResult

FIXED_WINDOW_SCRIPT = FIXED_WINDOW_SCRIPT = """
local limit = tonumber(ARGV[1])
local window_size = tonumber(ARGV[2])

local redis_time = redis.call('TIME')
local now = tonumber(redis_time[1])
    + tonumber(redis_time[2]) / 1000000

local window_id = math.floor(now / window_size)
local window_end = (window_id + 1) * window_size

local data = redis.call(
    'HMGET', KEYS[1], 'window_id', 'count'
)

local stored_window = tonumber(data[1])
local count = tonumber(data[2]) or 0

if stored_window ~= window_id then
    count = 0
end

local allowed = 0
local retry_after = 0

if count < limit then
    count = count + 1
    allowed = 1
else
    retry_after = math.ceil(window_end - now)
end

redis.call(
    'HSET', KEYS[1],
    'window_id', window_id,
    'count', count
)

redis.call(
    'PEXPIRE', KEYS[1],
    math.ceil((window_end - now) * 1000)
)

-- count can exceed limit if the limit was lowered while a window was open
return {allowed, math.max(0, limit - count), retry_after}
"""


class RedisFixedWindow(AsyncRateLimiter):
    def __init__(
        self,
        redis: Redis,
        limit: int = 5,
        window_size: int = 10
    ):
        if limit <= 0 or window_size <= 0:
            raise ValueError("Limit and window size must be positive")

        self.redis = redis
        self.limit = limit
        self.window_size = window_size
        self.script = redis.register_script(FIXED_WINDOW_SCRIPT)

    async def allow_request(
        self,
        client_id: str
    ) -> RateLimitResult:

        key = f"rate_limit:fixed:{client_id}"

        result = await self.script(
            keys=[key],
            args=[
                self.limit,
                self.window_size
            ]
        )

        return RateLimitResult(
            allowed=bool(result[0]),
            limit=self.limit,
            remaining=int(result[1]),
            retry_after=int(result[2])
        )