"""
Measures httpx.AsyncClient on its own (no gateway) against the backend.

    python loadtests/httpx_pool_probe.py <concurrency> <max_keepalive_connections>

Used to find why gateway throughput fell as concurrency rose; see
docs/load_test_results.md. Needs the backend on 127.0.0.1:8001.
Run with TIME_WAIT drained between runs (netstat -an -p tcp | grep -c TIME_WAIT).
"""
import asyncio, sys, time
import httpx

errors = []

async def worker(client, stop, counts):
    while time.perf_counter() < stop:
        try:
            r = await client.get("http://127.0.0.1:8001/products")
            counts.append(r.status_code)
        except httpx.RequestError:
            errors.append(1)

async def main(concurrency, keepalive, seconds=10):
    limits = httpx.Limits(max_connections=100, max_keepalive_connections=keepalive)
    async with httpx.AsyncClient(timeout=httpx.Timeout(5.0), limits=limits) as client:
        counts = []
        start = time.perf_counter()
        stop = start + seconds
        await asyncio.gather(*(worker(client, stop, counts) for _ in range(concurrency)))
        elapsed = time.perf_counter() - start
    print(f"concurrency={concurrency} keepalive={keepalive} ok={len(counts)} "
          f"errors={len(errors)} rps={len(counts)/elapsed:.0f}")

asyncio.run(main(int(sys.argv[1]), int(sys.argv[2])))
