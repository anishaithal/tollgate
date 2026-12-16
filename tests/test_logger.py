import asyncio

from gateway.request_logger import init_db


async def main():

    await init_db()

    print("Database initialized successfully")


asyncio.run(main())