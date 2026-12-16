import asyncio
from gateway.limiters.bucket_manager import BucketManager


async def main():
    manager = BucketManager(capacity=5, refill_rate=1)

    print("Client A sends 6 requests:")
    for i in range(6):
        allowed = await manager.allow_request("client-A")
        print(f"Request {i + 1}: {allowed}")

    print("\nClient B sends 2 requests:")
    for i in range(2):
        allowed = await manager.allow_request("client-B")
        print(f"Request {i + 1}: {allowed}")


asyncio.run(main())