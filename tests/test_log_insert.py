import asyncio
import time

from gateway.request_logger import init_db, log_request


async def main():

    await init_db()

    start_time = time.perf_counter()

    await asyncio.sleep(0.1)

    latency_ms = (
        time.perf_counter() - start_time
    ) * 1000

    await log_request(
        client_id="api:client_a",
        method="GET",
        path="/products",
        status_code=200,
        allowed=True,
        latency_ms=latency_ms
    )

    await log_request(
        client_id="api:client_a",
        method="GET",
        path="/products",
        status_code=429,
        allowed=False,
        latency_ms=1.5
    )

    await log_request(
        client_id="unknown",
        method="GET",
        path="/products",
        status_code=401,
        allowed=None,
        latency_ms=0.8
    )

    print("Request logs inserted successfully")


asyncio.run(main())