"""
Check a correctness run (loadtests/run_correctness.sh) against config.json.

    python loadtests/check_correctness.py <log.db> <locust_stats.csv> [config.json]

Reads the gateway's own request log and Locust's per-route counts, and checks:

  1. Rate limits: per client and route, the requests the gateway allowed
     never exceed what the algorithm permits (exact limits, below).
  2. Client isolation: each client is checked on its own; neither client's
     traffic used up the other's budget, and no other client ids appear.
  3. Policies: every row names the policy for its route.
  4. Logging: for every client and route, the log has at least as many rows
     as Locust counted (a few more is fine: Locust stops counting while some
     requests are still in flight, and the gateway still logs them).

Timing: each row's timestamp is taken when the response is ready and
latency_ms is stored too, so the limiter's decision happened somewhere in
[timestamp - latency, timestamp]. Every check uses the end of that interval
that favours passing, so the checks can miss a sliver of a violation but
never report a false one. The limiters read Redis TIME and the gateway
reads the local clock; both run on this machine.

Prints a report and exits 1 if any check fails.
"""

import csv
import json
import math
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

CLIENTS = ("client_a", "client_b")
FAILURES = []


def check(ok: bool, message: str):
    print(("  PASS  " if ok else "  FAIL  ") + message)
    if not ok:
        FAILURES.append(message)


def epoch(ts: str) -> float:
    return datetime.fromisoformat(ts).timestamp()


def load_rows(db_path):
    """{(client, path): [(start, end, allowed), ...]} sorted by end time."""
    rows = defaultdict(list)
    policies = defaultdict(set)
    with sqlite3.connect(db_path) as db:
        for ts, client_id, path, allowed, latency_ms, policy in db.execute(
            "SELECT timestamp, client_id, path, allowed, latency_ms, policy "
            "FROM request_logs"
        ):
            end = epoch(ts)
            rows[(client_id, path)].append((end - latency_ms / 1000, end, allowed))
            policies[(client_id, path)].add(policy)
    for key in rows:
        rows[key].sort(key=lambda r: r[1])
    return rows, policies


def load_locust_counts(stats_csv):
    counts = {}
    with open(stats_csv) as f:
        for row in csv.DictReader(f):
            if row["Name"] != "Aggregated":
                counts[row["Name"]] = int(row["Request Count"])
    return counts


def check_token_bucket(rows, capacity, refill_rate):
    """k-th allowed request at time t: k <= capacity + refill_rate * (t - t0)."""
    t0 = min(start for start, _, _ in rows)          # bucket created no earlier
    allowed_ends = sorted(end for _, end, a in rows if a == 1)  # decided no later
    worst = -math.inf
    for k, t in enumerate(allowed_ends, start=1):
        worst = max(worst, k - (capacity + refill_rate * (t - t0)))
    span = max(end for _, end, _ in rows) - t0
    ceiling = capacity + refill_rate * span
    return len(allowed_ends), ceiling, worst <= 0, worst


def check_fixed_window(rows, limit, window_size):
    """Per window: requests decided inside it for certain must be <= limit."""
    definite = defaultdict(int)
    straddling = 0
    for start, end, allowed in rows:
        if allowed != 1:
            continue
        first, last = int(start // window_size), int(end // window_size)
        if first == last:
            definite[first] += 1
        else:
            straddling += 1
    busiest = max(definite.values(), default=0)
    windows = int(max(e for _, e, _ in rows) // window_size) - int(
        min(s for s, _, _ in rows) // window_size) + 1
    total = sum(1 for *_, a in rows if a == 1)
    ok = busiest <= limit and total <= limit * windows
    return total, dict(sorted(definite.items())), straddling, windows, ok


def check_sliding_window(rows, limit, window_size):
    """For every allowed request, allowed requests in the window before it <= limit."""
    allowed = sorted((s, e) for s, e, a in rows if a == 1)
    worst = 0
    for i, (s_i, e_i) in enumerate(allowed):
        # j is certainly inside (d_i - window, d_i] when it started after
        # e_i - window and ended before s_i, or j is i itself.
        inside = 1 + sum(
            1 for j, (s_j, e_j) in enumerate(allowed)
            if j != i and s_j > e_i - window_size and e_j <= s_i
        )
        worst = max(worst, inside)
    return len(allowed), worst, worst <= limit


def main():
    db_path, stats_csv = sys.argv[1], sys.argv[2]
    config_path = sys.argv[3] if len(sys.argv) > 3 else "config.json"
    routes = json.loads(Path(config_path).read_text())["routes"]

    rows, policies = load_rows(db_path)
    locust = load_locust_counts(stats_csv)

    print("Client ids in the log")
    seen = sorted({client for client, _ in rows})
    check(seen == [f"api:{c}" for c in CLIENTS], f"only the two load-test clients: {seen}")

    for client in CLIENTS:
        cid = f"api:{client}"
        print(f"\n{client}")
        for path, rule in routes.items():
            route_rows = rows.get((cid, path), [])
            if not route_rows:
                check(False, f"{path}: no requests logged")
                continue

            check(policies[(cid, path)] == {f"route:{path}"},
                  f"{path}: policy column is route:{path} on all {len(route_rows):,} rows")

            sent = locust.get(f"{client} {path}", 0)
            check(len(route_rows) >= sent,
                  f"{path}: {len(route_rows):,} log rows for {sent:,} requests Locust counted "
                  f"({len(route_rows) - sent:+d})")

            algorithm = rule["algorithm"]
            if algorithm == "token_bucket":
                n, ceiling, ok, worst = check_token_bucket(
                    route_rows, rule["capacity"], rule["refill_rate"])
                check(ok, f"{path} token bucket: {n} allowed, ceiling "
                          f"{rule['capacity']} + {rule['refill_rate']}/s x elapsed = {ceiling:.1f}; "
                          f"never ahead of the bucket (closest: {worst:+.2f} tokens)")
            elif algorithm == "fixed_window":
                n, per_window, straddling, windows, ok = check_fixed_window(
                    route_rows, rule["limit"], rule["window_size"])
                counts = ", ".join(str(v) for v in per_window.values())
                check(ok, f"{path} fixed window: {n} allowed across {windows} window(s) "
                          f"(per window: {counts}; {straddling} on a boundary), "
                          f"limit {rule['limit']} per window")
            elif algorithm == "sliding_window":
                n, worst, ok = check_sliding_window(
                    route_rows, rule["limit"], rule["window_size"])
                check(ok, f"{path} sliding window: {n} allowed; at most {worst} in any "
                          f"{rule['window_size']} s window, limit {rule['limit']}")

    total_rows = sum(len(r) for r in rows.values())
    total_locust = sum(locust.values())
    print(f"\nTotals: {total_rows:,} log rows, {total_locust:,} requests counted by Locust")
    print("\nRESULT:", "FAIL" if FAILURES else "all checks passed")
    sys.exit(1 if FAILURES else 0)


if __name__ == "__main__":
    main()
