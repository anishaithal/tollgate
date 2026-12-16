import asyncio
from redis.asyncio import Redis
from gateway.limiters.redis_fixed_window import RedisFixedWindow


async def main():
    redis = Redis(
        host="localhost",
        port=6379,
        decode_responses=True
    )

    try:
        limiter = RedisFixedWindow(
            redis=redis,
            limit=5,
            window_size=10
        )

        print("Client A sends 7 requests:")

        for i in range(7):
            allowed = await limiter.allow_request("test-client-A")
            print(f"Request {i + 1}: {allowed}")

        print("\nClient B sends 2 requests:")

        for i in range(2):
            allowed = await limiter.allow_request("test-client-B")
            print(f"Request {i + 1}: {allowed}")

    finally:
        await redis.aclose()


asyncio.run(main())