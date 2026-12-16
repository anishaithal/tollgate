import asyncio
import json
import uuid

from redis.asyncio import Redis
from gateway.limiters.policy_manager import PolicyManager


async def main():
    with open("config.json") as file:
        config = json.load(file)

    redis = Redis(
        host="localhost",
        port=6379,
        decode_responses=True
    )

    try:
        manager = PolicyManager(redis, config)

        client_id = str(uuid.uuid4())

        print("Testing /products:")

        for i in range(12):
            allowed = await manager.allow_request(
                "/products", client_id
            )
            print(f"Request {i + 1}: {allowed}")

        print("\nTesting /login:")

        for i in range(7):
            allowed = await manager.allow_request(
                "/login", client_id
            )
            print(f"Request {i + 1}: {allowed}")

        print("\nTesting default policy:")

        for i in range(7):
            allowed = await manager.allow_request(
                "/unknown", client_id
            )
            print(f"Request {i + 1}: {allowed}")

    finally:
        await redis.aclose()


asyncio.run(main())