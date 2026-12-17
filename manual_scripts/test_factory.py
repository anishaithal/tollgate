import asyncio
import json
import uuid

from redis.asyncio import Redis
from gateway.limiters.factory import create_limiter


async def main():
    with open("config.json") as file:
        config = json.load(file)

    redis = Redis(
        host="localhost",
        port=6379,
        decode_responses=True
    )

    try:
        limiter = create_limiter(
            redis,
            config["rate_limiter"]
        )

        print("Selected algorithm:", type(limiter).__name__)

        client_id = f"factory-test-{uuid.uuid4()}"

        for i in range(7):
            allowed = await limiter.allow_request(client_id)
            print(f"Request {i + 1}: {allowed}")

    finally:
        await redis.aclose()


asyncio.run(main())