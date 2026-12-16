import pytest_asyncio
from redis.asyncio import Redis


@pytest_asyncio.fixture
async def redis_client():

    client = Redis(
        host="localhost",
        port=6379,
        decode_responses=True
    )

    try:
        await client.ping()

        yield client

    finally:
        await client.aclose()