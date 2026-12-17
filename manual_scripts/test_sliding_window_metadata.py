import asyncio
import uuid

from redis.asyncio import Redis
from gateway.limiters.redis_sliding_window import RedisSlidingWindow


async def main():

    redis = Redis(
        host="localhost",
        port=6379,
        decode_responses=True
    )

    try:
        limiter = RedisSlidingWindow(
            redis,
            limit=5,
            window_size=10
        )

        client_id = str(uuid.uuid4())

        for i in range(7):
            result = await limiter.allow_request(client_id)

            print(f"Request {i + 1}: {result}")

        if not result.allowed:

            print(
                f"\nWaiting {result.retry_after} seconds..."
            )

            await asyncio.sleep(result.retry_after + 0.1)

            print(await limiter.allow_request(client_id))

    finally:
        await redis.aclose()


asyncio.run(main())