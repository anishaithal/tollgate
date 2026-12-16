import asyncio
import httpx


async def main():
    async with httpx.AsyncClient(timeout=10) as client:

        async def send_request():
            response = await client.get(
                "http://127.0.0.1:8000/products"
            )
            return response.status_code

        results = await asyncio.gather(
            *(send_request() for _ in range(20))
        )

        print("200 responses:", results.count(200))
        print("429 responses:", results.count(429))
        print("Other responses:", [
            code for code in results
            if code not in (200, 429)
        ])


asyncio.run(main())