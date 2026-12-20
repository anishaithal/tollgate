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
forwarding (for example aiohttp) or more uvicorn workers. Multiple
workers were chosen, keeping httpx; see the next section.

The 50-user run also showed a second, smaller bug: when Locust stopped, a
client closed its connection while the gateway was reading the request
body, and Starlette's `ClientDisconnect` surfaced as an unhandled
exception. The gateway now logs such requests as 499 ("client closed
request", nginx's convention) without calling the backend.

## Multiple uvicorn workers

The gateway now runs under `uvicorn --workers N`. Each worker is a
separate process that runs the app's lifespan, so it has its own httpx
client, Redis connection and request-log writer. Rate-limit state is
shared because it lives in Redis, and every worker writes to the same
SQLite log file (WAL mode, one connection per process).

Two fixes were needed before this was reliable:

1. **Start-up lock race.** Workers that start together all try to switch
   a new database to WAL. Each holds a shared lock while asking for an
   exclusive one; waiting could deadlock, so SQLite fails the losers at
   once with `database is locked`, and `busy_timeout` never applies. In a
   probe, 25 of 40 concurrent worker starts crashed. `init_db` now
   retries from a fresh connection with a short random backoff (40 of 40
   starts succeed), and does its schema work inside `BEGIN IMMEDIATE`.
   Covered by `tests/test_multiprocess_logging.py`, which starts real
   processes.
2. **Log entries dropped under heavy load.** With 2 and 4 workers at
   7,000-11,000 rejected requests/s, every run lost log entries because
   the writer's queue filled: 837 to 30,125 per 60 s run
   (`loadtests/results/workers_batch100/`). SQLite was not the limit: 4
   processes writing flat out managed about 280,000 rows/s, with no
   failures. The limit was each writer's share of its worker's event
   loop. A batch costs a few loop round trips, and a saturated loop makes
   those slow, so the rows per batch decide whether the writer keeps up.
   Raising the batch cap from 100 to 1,000 (the writer still only takes
   what is already queued) removed the drops: 0 in all 8 runs since
   (`loadtests/results/workers_batch1000_check/` and `workers/`).

### Results: 50 users, 60 seconds, 2 runs per worker count

Same machine, workload and script as above (`loadtests/run_all.sh 50 60
<workers>`), runs in the order 1, 2, 4, 4, 2, 1. Raw data in
`loadtests/results/workers/`.

**Requests forwarded to the backend** (`gateway_allowed`):

| Workers | Req/s (run 1 / 2) | Mean req/s | Avg latency | p95 | p99 | Requests | Successful | Failures | Log rows |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 667 / 665 | 666 | 75 ms | 190 / 190 ms | 300 / 290 ms | 39,978 / 39,837 | all | 0 | 40,027 / 39,884 |
| 2 | 1,302 / 1,377 | 1,339 | 37 ms | 89 / 120 ms | 130 / 200 ms | 77,994 / 82,512 | all | 0 | 78,032 / 82,556 |
| 4 | 1,856 / 1,952 | 1,904 | 26 ms | 110 / 100 ms | 220 / 190 ms | 111,201 / 116,976 | all | 0 | 111,220 / 116,996 |

**Requests rejected by the limiter** (`gateway_enforced`, real
`config.json`; all but 129 requests per run were 429s):

| Workers | Req/s (run 1 / 2) | Mean req/s | Avg latency | p95 | p99 | Requests | Failures | Log rows |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 5,319 / 5,137 | 5,228 | 9.5 ms | 10 / 10 ms | 15 / 16 ms | 318,734 / 307,814 | 0 | 318,734 / 307,815 |
| 2 | 7,084 / 7,038 | 7,061 | 7.0 ms | 10 / 9 ms | 11 / 11 ms | 424,500 / 421,738 | 0 | 424,500 / 421,738 |
| 4 | 8,573 / 8,465 | 8,519 | 5.4 ms | 10 / 13 ms | 12 / 16 ms | 513,754 / 507,013 | 0 | 513,768 / 507,020 |

The backend-only baseline stayed at 9,959-10,288 req/s across all six
runs, so the backend was never the bottleneck.

Failure rate was 0% in every run. "Successful" counts 200 and 429 as
success, as before. Log rows are never fewer than Locust's count; a few
more is normal, as Locust stops counting while some requests are still
in flight, and those are still logged.

### Reading the numbers

- **Forwarding scales well to 2 workers and less well to 4.** Mean
  throughput rose 2.0x with 2 workers and 2.9x with 4, and average
  latency fell from 75 ms to 26 ms. Each worker has its own httpx pool,
  so the httpx slowdown at high concurrency (above) is split across
  processes.
- **4-worker tail latency is uneven.** The median fell to 6-8 ms but p99
  is 190-220 ms and the maximum reached 1.3 s. One plausible cause:
  Locust's 50 keep-alive connections are shared among workers when they
  connect and stay there, and a live check showed 13/14/9/14 connections
  across 4 workers. This was not investigated further.
- **Run-to-run variation is real.** An identical 4-worker run made just
  before this set (`workers_batch1000_check/`) measured 2,217 req/s
  forwarding. Earlier batch-100 runs
  measured 2,149-2,211. All of this ran on a fanless laptop under
  sustained load for about an hour, so treat differences under about 15%
  as noise.
- **The 4-worker rejection numbers are capped by Locust, not the
  gateway.** Locust warned that its own CPU passed 90% in both 4-worker
  enforced runs. Locust, backend, Redis and the gateway workers share 10
  cores, so 8,500 req/s is a lower bound for the gateway.

## Reproducing

```bash
redis-server &                       # Redis on localhost:6379
loadtests/run_all.sh 50 60           # writes loadtests/results/
loadtests/run_all.sh 50 60 4         # same, gateway with 4 uvicorn workers
```

Probe (backend running on port 8001):

```bash
python loadtests/httpx_pool_probe.py 50 20
python loadtests/httpx_pool_probe.py 50 50
```
