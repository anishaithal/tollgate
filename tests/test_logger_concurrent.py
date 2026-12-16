import asyncio
import time
import uuid
import aiosqlite

from gateway.request_logger import (
    init_db,
    log_request,
    DB_PATH
)


async def main():

    await init_db()

    client_id = f"test:{uuid.uuid4()}"

    start_time = time.perf_counter()

    tasks = [
        log_request(
            client_id=client_id,
            method="GET",
            path="/products",
            status_code=200,
            allowed=True,
            latency_ms=2.5
        )
        for _ in range(100)
    ]

    await asyncio.gather(*tasks)

    elapsed = time.perf_counter() - start_time

    async with aiosqlite.connect(DB_PATH) as db:

        async with db.execute(
            """
            SELECT COUNT(*)
            FROM request_logs
            WHERE client_id = ?
            """,
            (client_id,)
        ) as cursor:

            row = await cursor.fetchone()

    print("Expected records:", 100)
    print("Actual records:", row[0])
    print(f"Total time: {elapsed:.3f} seconds")
    print(f"Insertion rate: {100 / elapsed:.2f} logs/sec")

    assert row[0] == 100


asyncio.run(main())