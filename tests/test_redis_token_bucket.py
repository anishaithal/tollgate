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
            redis=redis,
            capacity=5,
            refill_rate=1
        )

        client_id = f"token-test-{uuid.uuid4()}"

        for i in range(7):
            allowed = await limiter.allow_request(client_id)
            print(f"Request {i + 1}: {allowed}")

        print("\nWaiting 2.1 seconds...")
        await asyncio.sleep(2.1)

        for i in range(8, 11):
            allowed = await limiter.allow_request(client_id)
            print(f"Request {i}: {allowed}")

    finally:
        await redis.aclose()


asyncio.run(main())