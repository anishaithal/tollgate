#!/usr/bin/env bash
# Correctness under load: two clients hammer three routes, one per
# rate-limit algorithm, through the gateway with the real config.json.
# Then loadtests/check_correctness.py checks the gateway's own log.
#
#   loadtests/run_correctness.sh [gateway_workers] [duration_seconds] [users]
#
# Defaults: 4 workers, 90 s (long enough to cross a fixed-window boundary
# and to see sliding-window entries expire), 50 users split evenly
# between client_a and client_b.
#
# Output in loadtests/results/correctness/w<workers>/: Locust CSVs,
# report.txt (the checker's output).
#
# Requires Redis on localhost:6379 and ports 8000/8001 free. Resets both
# clients' rate-limit keys in Redis before and after the run.

set -euo pipefail

WORKERS="${1:-4}"
DURATION="${2:-90}"
USERS="${3:-50}"

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="$ROOT/venv/bin/python"
OUT="${LOADTEST_RESULTS:-$ROOT/loadtests/results/correctness}/w$WORKERS"

cd "$ROOT"
mkdir -p "$OUT"

PIDS=()
cleanup() {
    for pid in "${PIDS[@]:-}"; do
        [ -n "$pid" ] && kill "$pid" 2>/dev/null || true
    done
}
trap cleanup EXIT

wait_for_port() {
    for _ in $(seq 50); do
        # TCP only: a keyless HTTP probe would log a 401 and a failed login.
        nc -z 127.0.0.1 "$1" 2>/dev/null && return 0
        sleep 0.2
    done
    echo "Port $1 did not come up" >&2
    exit 1
}

reset_limits() {
    for client in client_a client_b; do
        for key in $(redis-cli --scan --pattern "rate_limit:*:api:$client"); do
            redis-cli DEL "$key" > /dev/null
        done
    done
}

DB_DIR="$(mktemp -d)"
DB="$DB_DIR/correctness.db"

reset_limits

"$PY" -m uvicorn backend.main:app --port 8001 --log-level warning \
    --no-access-log &
PIDS+=($!)
wait_for_port 8001

RATE_LIMIT_CONFIG=config.json LOG_DB_PATH="$DB" \
    "$PY" -m uvicorn gateway.main:app --port 8000 --log-level warning \
    --no-access-log --workers "$WORKERS" &
GATEWAY_PID=$!
PIDS+=($GATEWAY_PID)
wait_for_port 8000

echo "=== correctness: $WORKERS gateway worker(s), $USERS users, ${DURATION}s"
"$PY" -m locust -f loadtests/locustfile.py ClientAUser ClientBUser --headless \
    --host http://127.0.0.1:8000 -u "$USERS" -r "$USERS" -t "${DURATION}s" \
    --csv "$OUT/locust" --only-summary 2>&1 | tee "$OUT/locust_summary.txt"

# SIGTERM: every worker flushes its log queue before exiting.
kill -TERM "$GATEWAY_PID"
wait "$GATEWAY_PID" 2>/dev/null || true

status=0
"$PY" loadtests/check_correctness.py "$DB" "$OUT/locust_stats.csv" config.json \
    | tee "$OUT/report.txt" || status=$?

reset_limits
rm -rf "$DB_DIR"
exit $status
