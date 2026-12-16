import asyncio
import uuid

from redis.asyncio import Redis
from gateway.limiters.redis_token_bucket import RedisTokenBucket


async def main():

    redis = Redis(
        host="localhost",
        port=6379,
        decode_responses=True
    )

    try:
        limiter = RedisTokenBucket(
            redis,
            capacity=5,
            refill_rate=1
        )

        client_id = str(uuid.uuid4())

        for i in range(7):
            result = await limiter.allow_request(client_id)

            print(
                f"Request {i + 1}: "
                f"Allowed={result.allowed}, "
                f"Limit={result.limit}, "
                f"Remaining={result.remaining}, "
                f"Retry-After={result.retry_after}"
            )

        print("\nWaiting for 2 seconds...")
        await asyncio.sleep(2)

        result = await limiter.allow_request(client_id)
        print(result)

    finally:
        await redis.aclose()


asyncio.run(main())