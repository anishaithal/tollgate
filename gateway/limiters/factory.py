from redis.asyncio import Redis

from gateway.limiters.async_base import AsyncRateLimiter
from gateway.limiters.redis_fixed_window import RedisFixedWindow
from gateway.limiters.redis_token_bucket import RedisTokenBucket
from gateway.limiters.redis_sliding_window import RedisSlidingWindow


def create_limiter(
    redis: Redis,
    config: dict
) -> AsyncRateLimiter:

    algorithm = config["algorithm"]

    if algorithm == "token_bucket":
        return RedisTokenBucket(
            redis=redis,
            capacity=config["capacity"],
            refill_rate=config["refill_rate"]
        )

    elif algorithm == "fixed_window":
        return RedisFixedWindow(
            redis=redis,
            limit=config["limit"],
            window_size=config["window_size"]
        )

    elif algorithm == "sliding_window":
        return RedisSlidingWindow(
            redis=redis,
            limit=config["limit"],
            window_size=config["window_size"]
        )

    raise ValueError(f"Unknown algorithm: {algorithm}")