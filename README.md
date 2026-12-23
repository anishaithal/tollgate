# Tollgate: API Rate Limiter & Gateway

An async API gateway in Python. It sits in front of a backend service, checks
each request's API key, applies a per-client rate limit for the route, forwards
allowed requests, and logs every outcome.

Limits live in Redis and are enforced by atomic Lua scripts, so they stay
correct when the gateway runs as several worker processes.

**Stack:** Python, FastAPI, Redis, Lua, HTTPX, SQLite, Pytest, Locust

## Features

- **Three rate-limit algorithms**, chosen per route in `config.json`: token
  bucket, fixed window and sliding window.
- **API-key authentication.** The gateway stores only SHA-256 hashes of keys.
- **Brute-force protection.** An IP with too many failed keys is blocked for a
  while.
- **Isolated budgets.** Each client has its own budget for each configured
  route.
- **Multiple workers** share limits through Redis.
- **Background request logging** to SQLite in batches, so requests don't wait
  for disk writes.
- **Clear failure responses:** 504 when the backend times out, 502 when it is
  unreachable.

## How it works

```mermaid
flowchart LR
    C[Client] -->|X-API-Key| G

    subgraph G[Gateway worker, 1 to N processes]
        direction LR
        A[Brute-force guard<br/>and API key check] --> L[Rate-limit policy<br/>for the route]
        L -->|allowed| F[Forward<br/>with HTTPX]
        W[Background<br/>log writer]
    end

    A <-->|failed attempts| R[(Redis)]
    L <-->|atomic Lua script| R
    F <--> B[Backend service]
    W -->|batched inserts| S[(SQLite)]
```

| Outcome | Response |
|---|---|
| Allowed | The backend's response, plus `X-RateLimit-Limit` and `X-RateLimit-Remaining` |
| Missing or invalid API key | `401` |
| Over the rate limit | `429` with `Retry-After` |
| Too many failed keys from one IP | `429` with `Retry-After` |
| Backend unreachable / too slow | `502` / `504` |

Every one of these outcomes is logged.

## Getting started

You need Python and a Redis server. The project was developed and tested on
Python 3.15 and Redis 8.10, on macOS.

**1. Install**

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements-dev.txt
```

`requirements.txt` alone is enough to run the gateway without the tests.

**2. Create an API key**

```bash
python -m scripts.generate_api_key client_a
```

This prints the key, shown only once, and a `client_a:<hash>` entry. Copy the
example settings, then replace the placeholder `API_KEY_HASHES` value in `.env`
with that entry:

```bash
cp .env.example .env
```

For several clients, separate the entries with commas.

**3. Start Redis, the demo backend and the gateway**, each in its own terminal
(activate the virtual environment in the last two):

```bash
redis-server
```

```bash
uvicorn backend.main:app --port 8001
```

```bash
uvicorn gateway.main:app --port 8000 --workers 4
```

**4. Send a request**

```bash
curl -i http://127.0.0.1:8000/products -H "X-API-Key: <your key>"
```

Send more than 10 in quick succession and the gateway starts answering `429`.

## Configuration

Rate-limit policies are in [`config.json`](config.json). Routes not listed
there share the `default` policy's budget:

| Route | Algorithm | Limit per client |
|---|---|---|
| `/products` | token bucket | 10 at once, refilling 2 per second |
| `/login` | sliding window | 5 in any 60 seconds |
| `/search` | fixed window | 30 per 60-second window |
| everything else | token bucket | 5 at once, refilling 1 per second |

Deployment settings such as the backend URL, timeout and Redis address are
environment variables, listed in [`.env.example`](.env.example). They are
checked at startup, and an invalid value stops the gateway with an error naming
the variable.

## Tests

With Redis running on `localhost:6379`:

```bash
python -m pytest
```

There are 172 tests, covering the limiters, authentication, settings, the full
request path, and several real processes logging to one database.

## Load-test results

50 concurrent Locust users for 60 seconds, two runs per worker count, with every
request forwarded to the backend:

| Gateway workers | Mean requests/s | Average latency | Failures |
|---:|---:|---:|---:|
| 1 | 634 | 79 ms | 0 |
| 2 | 1,368 | 37 ms | 0 |
| 4 | 1,797 | 28 ms | 0 |

Locust, the gateway, the backend and Redis all shared one laptop (Apple M5), so
use these to compare configurations, not as production capacity. Identical runs
varied by up to about 30%.

**Limits held under load.** With 4 workers and two clients sending about 9,800
requests/s in total, no client exceeded any limit, and every request Locust
counted was in the log. A script checks this from the gateway's own log after
each correctness run.

Load testing also exposed bugs that the unit tests had missed:

- **Port exhaustion.** HTTPX's default pool kept only 20 idle connections, so
  higher concurrency opened and closed thousands of sockets.
- **Lost log entries.** `executemany` needs Python's GIL back after every row,
  so a busy event loop starved the log writer. Writing each batch as one
  multi-row `INSERT` fixed it.

Full method, raw data and caveats:
[`docs/load_test_results.md`](docs/load_test_results.md).

To rerun the load tests, put a plaintext key in `.env.client` (ignored by git)
as `CLIENT_A_API_KEY=...`. The correctness run also needs a second client,
`client_b`, and its `CLIENT_B_API_KEY`. Stop anything using ports 8000 and 8001
first.

```bash
loadtests/run_all.sh 50 60 4
```

```bash
loadtests/run_correctness.sh 4
```

## Design decisions

- **Lua scripts for limits.** Checking and updating a counter in separate Redis
  calls would let two workers both take the last token. A Lua script runs as one
  atomic step, and it reads Redis's clock, so workers can't disagree on the time.
- **Logging is best effort.** If the log queue fills up, entries are dropped and
  counted instead of slowing requests down.
- **More workers instead of a faster HTTP client.** HTTPX slows down at high
  concurrency. Extra workers split that load and use more CPU cores without
  replacing the client.

## Known limitations

- **Redis is required.** If it goes down, requests fail with a `500`. The
  gateway doesn't yet choose between letting traffic through and blocking it.
- **Routes match exactly.** `/products/1` uses the default policy, not the one
  for `/products`.
- **The brute-force limit is approximate.** Checking for a block and recording a
  failure are separate steps, so parallel bad keys can slip slightly past it.
- **Responses are buffered in memory**, not streamed.
- **No built-in HTTPS.** Put it behind a TLS-terminating proxy in production,
  and make sure the gateway sees real client IPs, or brute-force blocking will
  treat all clients as one.

## Project structure

```text
gateway/      the gateway: request handling, auth, settings, logging
  limiters/   Redis limiters, policy manager, and in-memory reference versions
backend/      small demo backend
tests/        test suite
loadtests/    Locust scenarios, correctness checker, probes and results
scripts/      API key generator
docs/         load-test write-up
```

## License

[MIT](LICENSE)
