import asyncio
from redis.asyncio import Redis


async def main():
    redis = Redis(
        host="localhost",
        port=6379,
        decode_responses=True
    )

    try:
        await redis.ping()
        print("Connected to Redis!")

        await redis.set("test_key", "Hello Redis")
        value = await redis.get("test_key")

        print("Stored value:", value)

        await redis.delete("test_key")
        print("Test key deleted!")

    finally:
        await redis.aclose()


asyncio.run(main())