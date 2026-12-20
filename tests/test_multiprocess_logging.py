"""
Request logging when several gateway worker processes share one SQLite file.

`uvicorn --workers N` starts N separate processes. Each one runs the app's
lifespan, so each calls init_db() and opens its own RequestLogWriter on the
same database file at the same moment. Threads would not reproduce this
(they share one process and the GIL), so these tests start real processes.

A Barrier makes every process reach the critical call together, which is
what happens when uvicorn boots its workers.
"""

import asyncio
import multiprocessing as mp
import sqlite3

import pytest

from gateway.log_writer import LogEntry, RequestLogWriter
from gateway.request_logger import init_db


WORKERS = 4
TIMEOUT = 60

# "spawn" starts a clean interpreter, like uvicorn does for its workers,
# instead of forking a copy of pytest's process.
CTX = mp.get_context("spawn")


# --- code run inside the child processes (must be importable top-level) ---

def _init_in_process(db_path, barrier, results):
    try:
        barrier.wait()
        asyncio.run(init_db(db_path))
        results.put(("ok", None))
    except Exception as exc:
        results.put(("error", f"{type(exc).__name__}: {exc}"))


async def _write_entries(db_path, worker, count, barrier):
    writer = RequestLogWriter(db_path, batch_size=50)
    await writer.start()

    # Every process starts writing at the same time.
    await asyncio.to_thread(barrier.wait)

    for i in range(count):
        writer.submit(LogEntry(
            client_id=f"api:worker{worker}", method="GET",
            path=f"/item/{i}", status_code=200, allowed=True,
            latency_ms=1.0, policy="default",
        ))
        if i % 50 == 0:
            await asyncio.sleep(0)   # let the writer task run, like real traffic

    await writer.stop()
    return writer.written, writer.dropped, writer.failed


def _write_in_process(db_path, worker, count, barrier, results):
    try:
        written, dropped, failed = asyncio.run(
            _write_entries(db_path, worker, count, barrier)
        )
        results.put(("ok", (worker, written, dropped, failed)))
    except Exception as exc:
        results.put(("error", f"{type(exc).__name__}: {exc}"))


# --- helpers ---

def _run_processes(target, args_for_worker):
    # The timeout stops one crashed worker from leaving the rest waiting forever.
    barrier = CTX.Barrier(WORKERS, timeout=TIMEOUT / 2)
    results = CTX.Queue()

    processes = [
        CTX.Process(target=target, args=(*args_for_worker(n), barrier, results))
        for n in range(WORKERS)
    ]
    for p in processes:
        p.start()

    try:
        return [results.get(timeout=TIMEOUT) for _ in processes]
    finally:
        for p in processes:
            p.join(5)
            if p.is_alive():
                p.kill()


def _create_old_schema(db_path):
    """A database from before the policy column existed (rollback journal)."""
    with sqlite3.connect(db_path) as db:
        db.execute("""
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


# Known bug, fixed in the next step: init_db switches to WAL before setting
# busy_timeout, so a worker that loses the race for the lock fails at once
# with "database is locked" instead of waiting. Not strict, because a run
# where no two workers collide passes by luck.
STARTUP_RACE = pytest.mark.xfail(
    reason="init_db sets journal_mode=WAL before busy_timeout",
    strict=False,
)


def _errors(outcomes):
    return [detail for status, detail in outcomes if status == "error"]


# --- tests ---

@STARTUP_RACE
@pytest.mark.parametrize("attempt", range(5))
def test_workers_can_initialise_a_new_database_together(tmp_path, attempt):
    db_path = str(tmp_path / "logs.db")

    outcomes = _run_processes(_init_in_process, lambda n: (db_path,))

    assert _errors(outcomes) == []
    with sqlite3.connect(db_path) as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


@STARTUP_RACE
@pytest.mark.parametrize("attempt", range(5))
def test_workers_can_migrate_an_old_database_together(tmp_path, attempt):
    db_path = str(tmp_path / "logs.db")
    _create_old_schema(db_path)

    outcomes = _run_processes(_init_in_process, lambda n: (db_path,))

    assert _errors(outcomes) == []
    with sqlite3.connect(db_path) as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(request_logs)")}
    assert "policy" in columns


def test_every_entry_from_every_worker_is_written(tmp_path):
    db_path = str(tmp_path / "logs.db")
    per_worker = 5_000
    # Create the schema up front so this test measures concurrent writes
    # only; concurrent start-up has its own tests above.
    asyncio.run(init_db(db_path))

    outcomes = _run_processes(
        _write_in_process, lambda n: (db_path, n, per_worker)
    )

    assert _errors(outcomes) == []
    for _, (worker, written, dropped, failed) in outcomes:
        assert (written, dropped, failed) == (per_worker, 0, 0), f"worker {worker}"

    with sqlite3.connect(db_path) as db:
        counts = dict(db.execute(
            "SELECT client_id, COUNT(*) FROM request_logs GROUP BY client_id"
        ))
    assert counts == {f"api:worker{n}": per_worker for n in range(WORKERS)}
