#!/usr/bin/env bash
# Runs the three load-test scenarios one after another and saves results.
#
#   loadtests/run_all.sh [users] [duration_seconds] [gateway_workers]
#
# gateway_workers (default 1) is passed to uvicorn --workers. Each worker
# is a separate process with its own HTTP client, Redis connection and log
# writer; rate limits stay shared because they live in Redis, and every
# worker writes to the same SQLite log file.
#
# Scenarios:
#   baseline          Locust -> backend directly
#   gateway_allowed   Locust -> gateway -> backend, limits too high to hit
#   gateway_enforced  Locust -> gateway with the real config.json limits
#
# Output per scenario in loadtests/results/<scenario>/: Locust CSVs and
# outcomes.txt (status-code counts from the gateway's own request log).
#
# Requires Redis on localhost:6379 and ports 8000/8001 free. Resets the
# load-test client's rate-limit keys in Redis before each gateway run.

set -euo pipefail

USERS="${1:-50}"
DURATION="${2:-60}"
WORKERS="${3:-1}"

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="$ROOT/venv/bin/python"
RESULTS="${LOADTEST_RESULTS:-$ROOT/loadtests/results}"
CLIENT_NAME="client_a"   # the client whose key the locustfile uses

cd "$ROOT"
mkdir -p "$RESULTS"

PIDS=()
cleanup() {
    for pid in "${PIDS[@]:-}"; do
        [ -n "$pid" ] && kill "$pid" 2>/dev/null || true
    done
}
trap cleanup EXIT

wait_for_port() {
    for _ in $(seq 50); do
        # TCP check only: an HTTP probe without an API key would be logged
        # as a 401 and count as a failed login for 127.0.0.1.
        nc -z 127.0.0.1 "$1" 2>/dev/null && return 0
        sleep 0.2
    done
    echo "Port $1 did not come up" >&2
    exit 1
}

reset_client_limits() {
    for key in $(redis-cli --scan --pattern "rate_limit:*:api:$CLIENT_NAME"); do
        redis-cli DEL "$key" > /dev/null
    done
}

start_backend() {
    "$PY" -m uvicorn backend.main:app --port 8001 --log-level warning \
        --no-access-log &
    PIDS+=($!)
    wait_for_port 8001
}

# $1 = policy config file, $2 = log database
start_gateway() {
    RATE_LIMIT_CONFIG="$1" LOG_DB_PATH="$2" \
        "$PY" -m uvicorn gateway.main:app --port 8000 --log-level warning \
        --no-access-log --workers "$WORKERS" > /dev/null &
    GATEWAY_PID=$!
    PIDS+=($GATEWAY_PID)
    wait_for_port 8000
}

stop_gateway() {
    # SIGTERM = graceful shutdown, so the log writer flushes its queue.
    # With --workers, uvicorn's supervisor passes it on to every worker
    # and waits for them, so each worker's writer flushes too.
    kill -TERM "$GATEWAY_PID"
    wait "$GATEWAY_PID" 2>/dev/null || true
}

# $1 = scenario name, $2 = user class, $3 = host
run_locust() {
    mkdir -p "$RESULTS/$1"
    "$PY" -m locust -f loadtests/locustfile.py "$2" --headless \
        --host "$3" -u "$USERS" -r "$USERS" -t "${DURATION}s" \
        --csv "$RESULTS/$1/locust" --only-summary 2>&1 \
        | tee "$RESULTS/$1/locust_summary.txt"
}

# $1 = scenario name, $2 = log database
record_outcomes() {
    {
        echo "status_code|count"
        sqlite3 "$2" "SELECT status_code, COUNT(*) FROM request_logs
                      GROUP BY status_code ORDER BY status_code"
        echo "first|last request"
        sqlite3 "$2" "SELECT MIN(timestamp), MAX(timestamp) FROM request_logs"
    } > "$RESULTS/$1/outcomes.txt"
    cat "$RESULTS/$1/outcomes.txt"
}

{
    echo "date: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
    echo "users: $USERS, duration: ${DURATION}s, spawn rate: $USERS/s"
    echo "machine: $(sysctl -n machdep.cpu.brand_string 2>/dev/null || uname -m)," \
         "$(sysctl -n hw.ncpu 2>/dev/null) logical CPUs," \
         "$(( $(sysctl -n hw.memsize 2>/dev/null || echo 0) / 1073741824 )) GB RAM"
    echo "os: $(uname -sr)"
    echo "python: $("$PY" -V 2>&1), $("$PY" -m locust --version 2>&1 | cut -d' ' -f1-2)"
    echo "redis: $(redis-cli INFO server | grep redis_version | tr -d '\r')"
    echo "servers: gateway $WORKERS uvicorn worker(s), backend 1 worker;" \
         "Locust, gateway, backend and Redis all on this one machine"
} | tee "$RESULTS/environment.txt"

start_backend

echo "=== baseline"
run_locust baseline BackendUser http://127.0.0.1:8001

TMP_DB_DIR="$(mktemp -d)"

echo "=== gateway_allowed"
reset_client_limits
start_gateway loadtests/config.load.json "$TMP_DB_DIR/allowed.db"
run_locust gateway_allowed GatewayUser http://127.0.0.1:8000
stop_gateway
record_outcomes gateway_allowed "$TMP_DB_DIR/allowed.db"

echo "=== gateway_enforced"
reset_client_limits
start_gateway config.json "$TMP_DB_DIR/enforced.db"
run_locust gateway_enforced GatewayUser http://127.0.0.1:8000
stop_gateway
record_outcomes gateway_enforced "$TMP_DB_DIR/enforced.db"

reset_client_limits
rm -rf "$TMP_DB_DIR"
