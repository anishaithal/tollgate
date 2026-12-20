"""
Tests for the queued, batching request log writer.

Each test uses its own database under tmp_path; the real gateway_logs.db
is never touched.
"""

import asyncio
import logging

import aiosqlite
import pytest
import pytest_asyncio

from gateway.log_writer import MAX_BATCH_SIZE, LogEntry, RequestLogWriter


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "writer_logs.db"


def make_entry(n: int = 0, **overrides) -> LogEntry:
    fields = dict(
        client_id=f"api:client_{n}",
        method="GET",
        path="/products",
        status_code=200,
        allowed=True,
        latency_ms=1.5,
        policy="route:/products",
    )
    fields.update(overrides)
    return LogEntry(**fields)


async def fetch_all(db_path, sql, params=()):
    async with aiosqlite.connect(db_path) as db:
        async with db.execute(sql, params) as cursor:
            return await cursor.fetchall()


async def row_count(db_path) -> int:
    rows = await fetch_all(db_path, "SELECT COUNT(*) FROM request_logs")
    return rows[0][0]


async def wait_until(condition, timeout: float = 2.0):
    """Poll until condition() is true; fail the test if it never is."""
    deadline = asyncio.get_running_loop().time() + timeout
    while not condition():
        if asyncio.get_running_loop().time() > deadline:
            pytest.fail("condition not met before timeout")
        await asyncio.sleep(0.01)


@pytest_asyncio.fixture
async def writer(db_path):
    """A started writer that is always stopped, even if the test fails."""
    w = RequestLogWriter(db_path)
    await w.start()
    yield w
    await w.stop()


# --- Basic writing -----------------------------------------------------------


@pytest.mark.asyncio
async def test_submitted_entry_is_written_with_all_fields(writer, db_path):
    entry = make_entry(
        7, method="POST", path="/login", status_code=429,
        allowed=False, latency_ms=3.25, policy="route:/login",
    )
    assert writer.submit(entry) is True

    await wait_until(lambda: writer.written == 1)

    rows = await fetch_all(db_path, """
        SELECT timestamp, client_id, method, path, status_code,
               allowed, latency_ms, policy
        FROM request_logs
    """)
    assert rows == [(
        entry.timestamp, "api:client_7", "POST", "/login", 429,
        0, 3.25, "route:/login",
    )]


@pytest.mark.asyncio
async def test_none_values_are_stored_as_null(writer, db_path):
    writer.submit(make_entry(status_code=401, allowed=None, policy=None))

    await wait_until(lambda: writer.written == 1)

    rows = await fetch_all(db_path, "SELECT allowed, policy FROM request_logs")
    assert rows == [(None, None)]


@pytest.mark.asyncio
async def test_timestamp_is_taken_when_entry_is_created():
    entry = make_entry()
    # Written later, but the time reflects when the request happened.
    assert entry.timestamp.endswith("+00:00")
    assert make_entry().timestamp >= entry.timestamp


# --- Batching ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_backlog_is_written_in_batches_of_at_most_batch_size(db_path):
    w = RequestLogWriter(db_path, batch_size=100)

    batch_sizes = []
    original_write = w._write

    async def recording_write(batch):
        batch_sizes.append(len(batch))
        await original_write(batch)

    w._write = recording_write

    # Queue 250 entries before the writer runs, so they form a backlog.
    for n in range(250):
        assert w.submit(make_entry(n))

    await w.start()
    await w.stop()

    assert batch_sizes == [100, 100, 50]
    assert await row_count(db_path) == 250
    assert w.written == 250


@pytest.mark.asyncio
async def test_largest_batch_writes_every_row_in_order(db_path):
    # A batch is one multi-row INSERT; the biggest allowed one must fit
    # SQLite's bound-parameter limit and keep each row's values together.
    w = RequestLogWriter(db_path, batch_size=MAX_BATCH_SIZE)
    for n in range(MAX_BATCH_SIZE):
        assert w.submit(make_entry(n, status_code=200 + n % 300, latency_ms=n / 4))

    await w.start()
    await w.stop()

    assert w.written == MAX_BATCH_SIZE
    rows = await fetch_all(
        db_path,
        "SELECT client_id, status_code, latency_ms FROM request_logs ORDER BY id",
    )
    assert rows == [
        (f"api:client_{n}", 200 + n % 300, n / 4) for n in range(MAX_BATCH_SIZE)
    ]


# --- Back-pressure: full queue ----------------------------------------------


@pytest.mark.asyncio
async def test_full_queue_drops_and_counts_new_entries(db_path):
    # Not started yet, so nothing drains the queue.
    w = RequestLogWriter(db_path, max_queue_size=5)

    accepted = [w.submit(make_entry(n)) for n in range(8)]

    assert accepted == [True] * 5 + [False] * 3
    assert w.dropped == 3

    await w.start()
    await w.stop()

    # The first five were kept; the overflow was dropped, not queued.
    assert await row_count(db_path) == 5
    clients = await fetch_all(
        db_path, "SELECT client_id FROM request_logs ORDER BY id"
    )
    assert [c for (c,) in clients] == [f"api:client_{n}" for n in range(5)]


@pytest.mark.asyncio
async def test_dropping_logs_a_warning_without_flooding(db_path, caplog):
    w = RequestLogWriter(db_path, max_queue_size=1)
    w.submit(make_entry())

    with caplog.at_level(logging.WARNING, logger="gateway.log_writer"):
        for _ in range(50):
            w.submit(make_entry())

    warnings = [r for r in caplog.records if "queue full" in r.getMessage()]
    assert len(warnings) == 1
    assert w.dropped == 50


# --- Shutdown ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_stop_flushes_everything_still_queued(db_path):
    w = RequestLogWriter(db_path)
    await w.start()

    for n in range(1000):
        w.submit(make_entry(n))

    await w.stop()

    assert await row_count(db_path) == 1000
    assert (w.written, w.dropped, w.failed) == (1000, 0, 0)


@pytest.mark.asyncio
async def test_stop_with_a_full_queue_still_flushes(db_path):
    # The STOP marker cannot be queued when the queue is full; the writer
    # must still drain the queue and exit.
    w = RequestLogWriter(db_path, max_queue_size=10, batch_size=3)
    for n in range(10):
        w.submit(make_entry(n))

    await w.start()
    await w.stop()

    assert await row_count(db_path) == 10


@pytest.mark.asyncio
async def test_entries_after_stop_are_rejected(db_path):
    w = RequestLogWriter(db_path)
    await w.start()
    await w.stop()

    assert w.submit(make_entry()) is False
    assert w.dropped == 0  # rejected because of shutdown, not overload


@pytest.mark.asyncio
async def test_stop_is_safe_to_call_twice(db_path):
    w = RequestLogWriter(db_path)
    await w.start()
    w.submit(make_entry())

    await w.stop()
    await w.stop()

    assert await row_count(db_path) == 1


@pytest.mark.asyncio
async def test_idle_writer_stops_promptly(db_path):
    w = RequestLogWriter(db_path)
    await w.start()

    # Waiting on an empty queue must not block shutdown.
    await asyncio.wait_for(w.stop(), timeout=1.0)


# --- Failure handling --------------------------------------------------------


@pytest.mark.asyncio
async def test_failed_batch_is_dropped_and_writer_keeps_going(
    writer, db_path, caplog
):
    real_execute = writer._db.execute
    calls = 0

    async def fail_first_time(sql, values):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise aiosqlite.OperationalError("database is locked")
        return await real_execute(sql, values)

    writer._db.execute = fail_first_time

    with caplog.at_level(logging.ERROR, logger="gateway.log_writer"):
        writer.submit(make_entry(1))
        await wait_until(lambda: writer.failed == 1)

    writer.submit(make_entry(2))
    await wait_until(lambda: writer.written == 1)

    clients = await fetch_all(db_path, "SELECT client_id FROM request_logs")
    assert clients == [("api:client_2",)]
    assert any(
        "Failed to write 1 request log entries" in r.getMessage()
        for r in caplog.records
    )


# --- Configuration -----------------------------------------------------------


@pytest.mark.parametrize("kwargs", [
    {"max_queue_size": 0},
    {"max_queue_size": -1},
    {"batch_size": 0},
    {"batch_size": 4096},   # 4096 rows x 8 values > SQLite's 32,766 limit
])
def test_invalid_settings_are_rejected(db_path, kwargs):
    with pytest.raises(ValueError):
        RequestLogWriter(db_path, **kwargs)
