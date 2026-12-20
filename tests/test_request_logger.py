"""
Tests for the SQLite request logger.

Every test uses its own database file under pytest's tmp_path, so the real
gateway_logs.db is never touched.
"""

import aiosqlite
import pytest

from gateway.request_logger import init_db, log_request, resolve_db_path


@pytest.fixture
def db_path(tmp_path):
    # tmp_path is a fresh, empty directory per test, deleted by pytest later.
    return tmp_path / "test_logs.db"


async def fetch_all(db_path, sql, params=()):
    async with aiosqlite.connect(db_path) as db:
        async with db.execute(sql, params) as cursor:
            return await cursor.fetchall()


async def column_names(db_path):
    rows = await fetch_all(db_path, "PRAGMA table_info(request_logs)")
    return [row[1] for row in rows]


# --- Schema ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_init_creates_table_with_expected_columns(db_path):
    await init_db(db_path)

    assert await column_names(db_path) == [
        "id", "timestamp", "client_id", "method", "path",
        "status_code", "allowed", "latency_ms", "policy",
    ]


@pytest.mark.asyncio
async def test_init_creates_indexes(db_path):
    await init_db(db_path)

    rows = await fetch_all(db_path, "PRAGMA index_list(request_logs)")
    index_names = {row[1] for row in rows}

    assert {
        "idx_request_logs_timestamp",
        "idx_request_logs_client_time",
    } <= index_names


@pytest.mark.asyncio
async def test_init_enables_wal_mode(db_path):
    await init_db(db_path)

    # WAL mode is stored in the file, so a fresh connection still sees it.
    assert await fetch_all(db_path, "PRAGMA journal_mode") == [("wal",)]


@pytest.mark.asyncio
async def test_init_is_safe_to_run_repeatedly(db_path):
    await init_db(db_path)
    await log_request("api:client_a", "GET", "/x", 200, True, 1.0,
                      db_path=db_path)

    await init_db(db_path)   # gateway restart

    rows = await fetch_all(db_path, "SELECT COUNT(*) FROM request_logs")
    assert rows == [(1,)]


# --- Migration ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_old_database_is_upgraded_without_losing_rows(db_path):
    # Build a database exactly like the pre-Phase-3 schema (no policy).
    async with aiosqlite.connect(db_path) as db:
        await db.execute("""
            CREATE TABLE request_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                client_id TEXT NOT NULL,
                method TEXT NOT NULL,
                path TEXT NOT NULL,
                status_code INTEGER NOT NULL,
                allowed INTEGER,
                latency_ms REAL NOT NULL
            )
        """)
        await db.execute("""
            INSERT INTO request_logs
            (timestamp, client_id, method, path, status_code, allowed,
             latency_ms)
            VALUES ('2026-12-01T00:00:00+00:00', 'api:client_a', 'GET',
                    '/products', 200, 1, 3.5)
        """)
        await db.commit()

    await init_db(db_path)

    assert "policy" in await column_names(db_path)

    rows = await fetch_all(
        db_path,
        "SELECT client_id, path, status_code, policy FROM request_logs"
    )
    assert rows == [("api:client_a", "/products", 200, None)]


# --- Writing rows ------------------------------------------------------------


@pytest.mark.asyncio
async def test_logged_request_is_persisted_with_all_fields(db_path):
    await init_db(db_path)

    await log_request(
        client_id="api:client_a",
        method="POST",
        path="/login",
        status_code=429,
        allowed=False,
        latency_ms=2.5,
        policy="route:/login",
        db_path=db_path,
    )

    rows = await fetch_all(db_path, """
        SELECT client_id, method, path, status_code, allowed,
               latency_ms, policy, timestamp
        FROM request_logs
    """)

    assert len(rows) == 1
    client_id, method, path, status, allowed, latency, policy, ts = rows[0]

    assert (client_id, method, path, status) == (
        "api:client_a", "POST", "/login", 429
    )
    assert allowed == 0              # SQLite stores booleans as 0 / 1
    assert latency == 2.5
    assert policy == "route:/login"
    assert ts.endswith("+00:00")     # UTC, with explicit offset


@pytest.mark.asyncio
async def test_auth_failure_stores_null_allowed_and_policy(db_path):
    # A 401 never reaches the rate limiter, so neither value exists.
    await init_db(db_path)

    await log_request("ip:203.0.113.7", "GET", "/products", 401, None, 0.4,
                      db_path=db_path)

    rows = await fetch_all(
        db_path, "SELECT status_code, allowed, policy FROM request_logs"
    )
    assert rows == [(401, None, None)]


# --- Choosing the database file ----------------------------------------------


def test_explicit_path_wins_over_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("LOG_DB_PATH", str(tmp_path / "from_env.db"))

    assert resolve_db_path(tmp_path / "explicit.db") == tmp_path / "explicit.db"


def test_environment_variable_is_used_when_no_path_given(monkeypatch, tmp_path):
    monkeypatch.setenv("LOG_DB_PATH", str(tmp_path / "from_env.db"))

    assert resolve_db_path() == tmp_path / "from_env.db"


def test_default_path_is_project_root(monkeypatch):
    monkeypatch.delenv("LOG_DB_PATH", raising=False)

    path = resolve_db_path()

    assert path.name == "gateway_logs.db"
    assert (path.parent / "gateway").is_dir()   # i.e. the project root
