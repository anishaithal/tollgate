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
            redis=redis,
            limit=5,
            window_size=3
        )

        client_id = f"sliding-test-{uuid.uuid4()}"

        print("Sending 7 requests:")

        for i in range(7):
            allowed = await limiter.allow_request(client_id)
            print(f"Request {i + 1}: {allowed}")

        print("\nWaiting 3.2 seconds...")
        await asyncio.sleep(3.2)

        print("Request 8:", await limiter.allow_request(client_id))

    finally:
        await redis.aclose()


asyncio.run(main()) 