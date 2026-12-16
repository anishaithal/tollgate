import asyncio
import uuid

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

        # Unique client ID avoids leftover counters from earlier tests
        client_id = f"concurrent-{uuid.uuid4()}"

        # Send 20 requests concurrently
        tasks = [
            limiter.allow_request(client_id)
            for _ in range(20)
        ]

        results = await asyncio.gather(*tasks)

        allowed = results.count(True)
        rejected = results.count(False)

        print("Total requests:", len(results))
        print("Allowed:", allowed)
        print("Rejected:", rejected)

        assert allowed == 5
        assert rejected == 15

        print("Concurrency test passed")

    finally:
        await redis.aclose()


asyncio.run(main())