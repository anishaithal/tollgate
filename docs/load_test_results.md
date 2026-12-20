# Load test results

Measured on 2026-12-20. Every number below comes from a run whose raw
output is in `loadtests/results/` (full runs) or can be reproduced with the
commands shown. Nothing here is estimated.

## Setup

| | |
|---|---|
| Machine | Apple M5, 10 logical CPUs, 16 GB RAM, macOS (Darwin 27.2.0) |
| Software | Python 3.15.2, Locust 2.48.0 (`FastHttpUser`), Redis 8.10.3 |
| Servers | gateway and dummy backend: one uvicorn worker each, access log off |
| Load | closed loop: each Locust user sends its next request as soon as the last one returns (no think time) |
| Endpoint | `GET /products` |

**Caveat:** Locust, the gateway, the backend and Redis all ran on this one
laptop and competed for its CPUs. The numbers compare configurations on
the same machine; they are not production capacity figures.

Scenarios (`loadtests/run_all.sh 50 60`):

- **baseline**: Locust → backend directly.
- **gateway_allowed**: Locust → gateway → backend, with
  `loadtests/config.load.json` (limits too high to hit; the Redis Lua check
  still runs on every request).
- **gateway_enforced**: Locust → gateway with the real `config.json`
  (`/products`: token bucket, capacity 10, refill 2/s), one API key.

## Results: 50 users, 60 seconds

| Scenario | Requests | Req/s | Median | p95 | p99 | Max | Failures |
|---|---:|---:|---:|---:|---:|---:|---:|
| baseline | 608,130 | 10,148 | 5 ms | 6 ms | 7 ms | 24 ms | 0 |
| gateway_allowed | 41,876 | 699 | 55 ms | 180 ms | 270 ms | 670 ms | 0 |
| gateway_enforced | 317,692 | 5,305 | 9 ms | 10 ms | 14 ms | 59 ms | 0 |

### Rate limiting held under load

In **gateway_enforced**, 50 concurrent users shared one API key. The
gateway's own request log for the run:

| Status | Count |
|---|---:|
| 200 (allowed) | 129 |
| 429 (rate limited) | 317,563 |

The logged requests span 59.86 s. A token bucket with capacity 10 and
refill 2/s can allow at most 10 + 2 × 59.86 = 129.7 requests in that time,
so **129 is exactly the maximum possible**: no over-admission, even with
about 5,300 checks per second racing on the same Redis key. This is what the
atomic Lua script is for.

The log's total (317,692) also matches Locust's request count exactly: the
background log writer dropped nothing at about 5,300 entries/s.

In gateway_allowed, the log has 41,925 rows against Locust's 41,876; the
49 extra are requests still in flight when Locust stopped counting.

### Rejecting is cheaper than forwarding

A 429 is answered after the API-key check and two Redis round trips,
without calling the backend: 5,305 req/s at a 9 ms median, against 699
req/s at 55 ms for allowed requests that are forwarded. The forwarding
step is the expensive part, which the next section looks into.

## Why gateway throughput falls as concurrency rises

30-second runs at increasing concurrency (same commands as above, with
`-u` and `-t 30s`):

| Users | Baseline req/s | Baseline median / p99 | Gateway req/s | Gateway median / p99 |
|---:|---:|---:|---:|---:|
| 5 | 7,730 | 1 / 1 ms | 1,411 | 3 / 4 ms |
| 20 | 9,837 | 2 / 3 ms | 838 | 19 / 83 ms |
| 50 | 10,307 | 5 / 6 ms | 693 | 55 / 270 ms |

The backend gets faster with more users; the gateway gets *slower*. More
load lowering total throughput points to contention, not CPU limits.

What the scenarios rule out:

- **Not the backend**: it serves 10,000+ req/s at 50 users.
- **Not auth, Redis or logging**: the 429 path does all of that at 5,305
  req/s at 50 users.

That leaves forwarding through the shared `httpx.AsyncClient`. To isolate
it, `loadtests/httpx_pool_probe.py` drives the backend with an httpx client
alone (no gateway), 10 s per run, with the system's `TIME_WAIT` sockets
drained before each run. Each setting was run twice:

| httpx pool, 50 concurrent requests | Requests OK | Connect errors | `TIME_WAIT` sockets after |
|---|---:|---:|---:|
| default (`max_keepalive_connections=20`) | 16,350 / 16,339 | 11,077 / 10,969 | 16,364 / 16,364 |
| `max_keepalive_connections=50` | 5,424 / 6,665 | 0 / 0 | 62 / 53 |

Two findings:

1. **Port exhaustion with the default pool.** httpx keeps at most 20 idle
   connections. With 50 requests in flight, the other 30 open a new TCP
   connection and close it afterwards, leaving it in `TIME_WAIT`. In about
   10 seconds that filled the whole ephemeral port range (49152–65535, or
   16,384 ports), and new connections then failed. The gateway runs did not
   last long enough to show errors, but they left about 16,000 sockets in
   `TIME_WAIT` behind; a longer run would have produced 502s. Keeping as
   many idle connections as there can be concurrent requests removes the
   churn (0 errors, about 60 `TIME_WAIT`).
2. **httpx itself slows down at high concurrency.** Even with every
   connection reused, the probe reached only 539–664 req/s at 50 concurrent
   requests (and 2,404 req/s at 5, one run). That matches the gateway's
   curve, so at high concurrency the HTTP client, not the rate limiter, sets
   the gateway's throughput.

## After the fix: keep every pooled connection alive

The gateway now sets `max_keepalive_connections` equal to
`max_connections` (`BACKEND_MAX_CONNECTIONS`, default 100). The same
30-second gateway runs, with `TIME_WAIT` drained before each
(`loadtests/results/after_pool_fix/`):

| Users | Req/s before | Req/s after | Median / p99 after | Failures | `TIME_WAIT` after the run |
|---:|---:|---:|---:|---:|---:|
| 5 | 1,411 | 1,425 | 3 / 4 ms | 0 | 11 |
| 20 | 838 | 851 | 18 / 80 ms | 0 | 20 |
| 50 | 693 | 709 | 54 / 260 ms | 0 | 64 |

The port exhaustion is fixed: after the 50-user run 64 sockets were in
`TIME_WAIT`, against about 16,000 before. Throughput barely changed,
which fits finding 2: the remaining limit is httpx's own slowdown at high
concurrency. Raising it would mean a different HTTP client for
forwarding (for example aiohttp) or more uvicorn workers. That is a
separate design decision and has not been made.

The 50-user run also showed a second, smaller bug: when Locust stopped, a
client closed its connection while the gateway was reading the request
body, and Starlette's `ClientDisconnect` surfaced as an unhandled
exception. The gateway now logs such requests as 499 ("client closed
request", nginx's convention) without calling the backend.

## Reproducing

```bash
redis-server &                       # Redis on localhost:6379
loadtests/run_all.sh 50 60           # writes loadtests/results/
```

Probe (backend running on port 8001):

```bash
python loadtests/httpx_pool_probe.py 50 20
python loadtests/httpx_pool_probe.py 50 50
```
