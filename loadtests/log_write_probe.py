"""
Measures how fast aiosqlite writes log rows when the event loop is idle and
when it is busy, for executemany and for one multi-row INSERT per batch.

    python loadtests/log_write_probe.py

Used to find why the log writer fell behind under load; see "The cause: the
GIL" in docs/load_test_results.md. The busy loop is an artificial worst
case. Takes about 20 s and writes only to a temporary directory.
"""

import asyncio
import sys
import tempfile
import time
from pathlib import Path

import aiosqlite

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gateway.log_writer import LogEntry, insert_sql  # noqa: E402
from gateway.request_logger import init_db  # noqa: E402

BATCH = 1000
SECONDS = 5
ROW = LogEntry("api:probe", "GET", "/p", 429, False, 1.0, "default").as_row()


async def spin(stop):
    # CPU-bound slices that yield in between, like busy request handlers.
    while not stop.is_set():
        slice_end = time.perf_counter() + 0.002
        while time.perf_counter() < slice_end:
            pass
        await asyncio.sleep(0)


async def measure(method: str, busy: bool, db_path: Path):
    await init_db(db_path)
    rows = [ROW] * BATCH
    values = [value for row in rows for value in row]

    async with aiosqlite.connect(db_path) as db:
        stop = asyncio.Event()
        spinners = [asyncio.create_task(spin(stop)) for _ in range(20 * busy)]

        written, start = 0, time.perf_counter()
        while time.perf_counter() - start < SECONDS:
            if method == "executemany":
                await db.executemany(insert_sql(1), rows)
            else:
                await db.execute(insert_sql(BATCH), values)
            await db.commit()
            written += BATCH
        rate = written / (time.perf_counter() - start)

        stop.set()
        await asyncio.gather(*spinners)

    loop = "busy" if busy else "idle"
    print(f"{method:<17} {loop} event loop: {rate:>10,.0f} rows/s")


def main():
    with tempfile.TemporaryDirectory() as directory:
        for method in ("executemany", "multi-row INSERT"):
            for busy in (False, True):
                path = Path(directory) / f"{method.split()[0]}_{busy}.db"
                asyncio.run(measure(method, busy, path))


if __name__ == "__main__":
    main()
