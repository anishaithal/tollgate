# Load test results

Measured on 2026-12-20 and 2026-12-21. The full runs have their Locust
statistics and request-log counts in `loadtests/results/`; the httpx and
log-write probes can be rerun with the commands at the end. Three figures
came from one-off checks whose scripts were not kept: the 25-of-40 worker
start-up crashes, the ~280,000 rows/s with 4 writer processes, and the
connections per worker. The 5- and 20-user sweep "before" figures were also
not saved as raw files. Nothing here is estimated.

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

Three fixes were needed before this was reliable. Each was found by a
test or a load run, not by inspection.

1. **Start-up lock race.** Workers that start together all try to switch
   a new database to WAL. Each holds a shared lock while asking for an
   exclusive one. Waiting could deadlock, so SQLite fails the losers at
   once with `database is locked`, and `busy_timeout` never applies. In a
   probe, 25 of 40 concurrent worker starts crashed. `init_db` now
   retries from a fresh connection with a short random backoff (40 of 40
   starts succeed), and does its schema work inside `BEGIN IMMEDIATE`.
   Covered by `tests/test_multiprocess_logging.py`, which starts real
   processes.
2. **Log entries dropped under heavy load: batch size.** With 2 and 4
   workers at 7,000-11,000 rejected requests/s, every run lost log
   entries because the writer's queue filled: 837 to 30,125 per 60 s run
   (`loadtests/results/workers_batch100/`). Raising the batch cap from 100
   to 1,000 helped (0 drops in the next 8 benchmark runs) but did not fix
   the cause. The first 2-worker correctness run still lost 1,338 entries
   (`loadtests/results/correctness_executemany/w2/`).
3. **The cause: the GIL.** SQLite was never the limit: 4 processes
   writing flat out managed about 280,000 rows/s. But aiosqlite runs
   SQLite on its own thread, and that thread needs the GIL back after
   every statement it executes. `executemany` executes once per row.
   When the event-loop thread is saturated with requests, each hand-back
   can wait a full GIL switch interval (5 ms). A benchmark with a busy
   event loop (`loadtests/log_write_probe.py`):

   | Write method | Idle event loop | Busy event loop |
   |---|---:|---:|
   | `executemany`, 1,000 rows | 648,862 rows/s | 509 rows/s |
   | one multi-row `INSERT`, 1,000 rows | 873,142 rows/s | 5,351 rows/s |

   The writer now sends each batch as a single multi-row `INSERT` (at
   most 4,095 rows, which keeps it under SQLite's 32,766 bound-parameter
   limit). Since then, all 4 correctness runs and all 6 benchmark runs
   below dropped 0 entries.

The writer still drops and counts entries if its queue fills, by design:
a request never waits for the log. What has not been measured is how
much headroom is left. The busy-loop benchmark, which keeps the event
loop busier than real traffic does, measured about 5,000 rows/s. The
heaviest run here reached about 4,600 rejected requests/s per worker
(the failed 2-worker run, 830,464 requests in 90 s).

### Results: 50 users, 60 seconds, 2 runs per worker count

Same machine, workload and script as above (`loadtests/run_all.sh 50 60
<workers>`), runs in the order 1, 2, 4, 4, 2, 1, on the final code. Raw
data in `loadtests/results/workers/`.

**Requests forwarded to the backend** (`gateway_allowed`):

| Workers | Req/s (run 1 / 2) | Mean req/s | Avg latency | p95 | p99 | Requests | Successful | Failures | Log rows |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 642 / 625 | 634 | 79 ms | 200 / 210 ms | 310 / 320 ms | 38,476 / 37,435 | all | 0 | 38,522 / 37,484 |
| 2 | 1,449 / 1,288 | 1,368 | 37 ms | 120 / 97 ms | 200 / 150 ms | 86,813 / 77,167 | all | 0 | 86,859 / 77,212 |
| 4 | 1,880 / 1,713 | 1,797 | 28 ms | 91 / 64 ms | 190 / 100 ms | 112,671 / 102,635 | all | 0 | 112,688 / 102,643 |

**Requests rejected by the limiter** (`gateway_enforced`, real
`config.json`; exactly 129 requests per run were allowed, the rest 429):

| Workers | Req/s (run 1 / 2) | Mean req/s | Avg latency | p95 | p99 | Requests | Failures | Log rows |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 5,800 / 5,245 | 5,523 | 9.1 ms | 9 / 10 ms | 13 / 15 ms | 347,533 / 314,152 | 0 | 347,533 / 314,152 |
| 2 | 7,014 / 7,045 | 7,029 | 7.1 ms | 13 / 10 ms | 14 / 12 ms | 420,176 / 422,144 | 0 | 420,177 / 422,144 |
| 4 | 8,196 / 8,349 | 8,272 | 5.6 ms | 13 / 9 ms | 15 / 12 ms | 490,889 / 500,231 | 0 | 490,897 / 500,234 |

The backend-only baseline stayed at 9,910-10,348 req/s across all six
runs, so the backend was never the bottleneck.

Failure rate was 0% in every run. "Successful" counts 200 and 429 as
success, as before. Log rows are never fewer than Locust's count. A few
more is normal: Locust stops counting while some requests are still in
flight, and the gateway still logs them.

### Reading the numbers

- **Forwarding scales well to 2 workers and less well to 4.** Mean
  throughput rose 2.2x with 2 workers and 2.8x with 4, and average
  latency fell from 79 ms to 28 ms. Each worker has its own httpx pool,
  so the httpx slowdown at high concurrency (above) is split across
  processes. Locust, the backend, Redis and the gateway workers share 10
  cores, so 4 workers do not get 4 cores to themselves.
- **4-worker tail latency varies from run to run.** p99 was 190 ms in one
  run and 100 ms in the other, and earlier 4-worker runs reached a 1.3 s
  maximum. One plausible cause: Locust's 50 keep-alive connections are
  shared among workers when they connect and stay there, and a live check
  showed 13/14/9/14 connections across 4 workers. This was not
  investigated further.
- **Run-to-run variation is real.** Across all 4-worker forwarding runs
  in this work (the two above, two in `workers_executemany/`, one in
  `workers_batch1000_check/`, two in `workers_batch100/`), throughput
  ranged from 1,713 to 2,217 req/s on the same workload. Everything ran
  on a fanless laptop under sustained load for hours. That range is
  about 30%, so treat smaller differences as noise.
- **The 4-worker rejection numbers are capped by Locust, not the
  gateway.** Locust warned that its own CPU passed 90% in both 4-worker
  enforced runs, so 8,300 req/s is a lower bound for the gateway.

## Correctness under load with multiple workers

`loadtests/run_correctness.sh <workers>` runs two clients (`client_a`
and `client_b`, 25 Locust users each) for 90 s against three routes, one
per algorithm, with the real `config.json`. Then
`loadtests/check_correctness.py` checks the gateway's own log against
the exact limits:

| Route | Algorithm | Check, per client |
|---|---|---|
| `/products` | token bucket, 10 + 2/s | by any time *t*, allowed requests <= 10 + 2 x (*t* - first request) |
| `/search` | fixed window, 30 / 60 s | allowed requests in each Redis-time window <= 30 |
| `/login` | sliding window, 5 / 60 s | for every allowed request, allowed requests in the 60 s before it <= 5 |

The log stores when each response finished and how long it took, so the
limiter decided somewhere in that interval. The checker always uses the
end of the interval that favours passing. It can miss a fraction of a
token but never reports a false violation. Its unit tests
(`tests/test_check_correctness.py`) confirm it catches one extra request
for each algorithm.

It also checks that only the two clients appear, that every row names
the policy for its route, and that each client's log rows per route are
at least Locust's count.

**Results** (raw reports in `loadtests/results/correctness/`):

| Workers | Requests | Rate | Failures | Each client: `/products` / `/search` / `/login` allowed | Log rows vs Locust | All checks |
|---:|---:|---:|---:|---|---|---|
| 1 | 517,144 | ~5,700/s | 0 | 189 / 90 / 10 | +1 | pass |
| 2 | 777,920 | ~8,600/s | 0 | 189 / 60 / 10 | +2 | pass |
| 2 | 754,289 | ~8,400/s | 0 | 189 / 60 / 10 | +0 | pass |
| 4 | 881,050 | ~9,800/s | 0 | 189 / 60 / 10 | +9 | pass |

What this shows:

- **Limits and Redis atomicity.** Up to 4 processes, sharing 50
  connections (about 12 each with 4 workers), raced on the same Redis
  keys at close to 10,000 requests/s. No client was ever allowed more
  than its limit:
  - the token bucket never got ahead of its refill (the closest it came
    was 0.01 tokens short)
  - the fixed window allowed 30 per window: 60 when a run touched two
    windows, 90 when it touched three
  - the sliding window allowed 5, then 5 more once the first ones were
    60 s old

  If the Lua scripts were not atomic, two workers could both read "one
  token left" and both allow a request. The token-bucket check would
  show that as a count above the ceiling.
- **Client isolation.** Both clients got their full budget on every
  route, 189 each on `/products` against a ceiling of 189.7, even
  though they sent different volumes. Neither used up the other's.
- **Logging.** Every request Locust counted is in the log, with the
  right client and policy.

The first 2-worker run, before fix 3 above, passed every limit check
but lost 1,338 log entries (`loadtests/results/correctness_executemany/`).
That is how the GIL problem was found.

## Reproducing

```bash
redis-server &                       # Redis on localhost:6379
loadtests/run_all.sh 50 60           # writes loadtests/results/
loadtests/run_all.sh 50 60 4         # same, gateway with 4 uvicorn workers
loadtests/run_correctness.sh 4       # correctness check, 4 workers, 90 s
```

Probe (backend running on port 8001):

```bash
python loadtests/httpx_pool_probe.py 50 20
python loadtests/httpx_pool_probe.py 50 50
```

Log-write probe (needs nothing else running):

```bash
python loadtests/log_write_probe.py
```
