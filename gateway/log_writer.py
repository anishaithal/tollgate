"""
Background writer for request logs.

Request handlers call submit(), which only puts the entry on an in-memory
queue and returns immediately. One background task takes entries off the
queue and writes them to SQLite in batches over a single long-lived
connection, so a request never waits for a disk write.

Trade-off: logging is best effort. If the queue is full (the database
cannot keep up), new entries are dropped and counted instead of slowing
requests down. Entries still queued when the process is killed hard
(SIGKILL, power loss) are lost; on a normal shutdown stop() flushes them.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import aiosqlite

from gateway.request_logger import init_db, resolve_db_path


logger = logging.getLogger(__name__)

COLUMNS = (
    "timestamp", "client_id", "method", "path",
    "status_code", "allowed", "latency_ms", "policy",
)
INSERT_PREFIX = f"INSERT INTO request_logs ({', '.join(COLUMNS)}) VALUES "
ROW_PLACEHOLDERS = "(" + ", ".join("?" * len(COLUMNS)) + ")"

# A batch is one multi-row INSERT, so its values must fit SQLite's limit on
# bound parameters per statement (32,766 since SQLite 3.32).
MAX_BATCH_SIZE = 32_766 // len(COLUMNS)


def insert_sql(rows: int) -> str:
    """INSERT ... VALUES (?, ...), (?, ...), ... for `rows` rows."""
    return INSERT_PREFIX + ", ".join([ROW_PLACEHOLDERS] * rows)

# Warn on the first dropped entry, then once per this many, so a
# sustained overload does not flood the application log as well.
DROP_WARNING_EVERY = 1000

# Put on the queue by stop() to wake a writer that is waiting for entries.
_STOP = object()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class LogEntry:
    client_id: str
    method: str
    path: str
    status_code: int
    allowed: bool | None
    latency_ms: float
    policy: str | None = None
    # Taken when the entry is created (request time), not when it is written.
    timestamp: str = field(default_factory=_utc_now)

    def as_row(self) -> tuple:
        return (
            self.timestamp, self.client_id, self.method, self.path,
            self.status_code, self.allowed, self.latency_ms, self.policy,
        )


class RequestLogWriter:
    """
    batch_size is a cap, not a target: the writer takes whatever is already
    queued, up to batch_size, so at low traffic batches stay small.

    Why one multi-row INSERT per batch, not executemany: aiosqlite runs
    SQLite on its own thread, and that thread needs the GIL back after
    every statement it steps. executemany steps once per row. When the
    event loop thread is saturated with requests, each hand-back can wait
    a whole GIL switch interval (5 ms), so executemany fell from ~650,000
    rows/s to ~500 rows/s in a busy-loop benchmark; one INSERT per batch
    kept ~5,000. Under ~10k rejected requests/s across 2-4 uvicorn workers
    that difference decided whether the queue filled and entries were
    dropped. SQLite itself was never the limit.

    Why a cap of 1000: fewer, larger batches mean fewer of those hand-backs
    when the writer has fallen behind. See docs/load_test_results.md.
    """

    def __init__(
        self,
        db_path: str | Path | None = None,
        max_queue_size: int = 10_000,
        batch_size: int = 1000,
    ):
        if max_queue_size <= 0:
            raise ValueError("max_queue_size must be positive")
        if not 0 < batch_size <= MAX_BATCH_SIZE:
            raise ValueError(f"batch_size must be between 1 and {MAX_BATCH_SIZE}")

        self.db_path = resolve_db_path(db_path)
        self.batch_size = batch_size

        self._queue: asyncio.Queue = asyncio.Queue(maxsize=max_queue_size)
        self._db: aiosqlite.Connection | None = None
        self._task: asyncio.Task | None = None
        self._stopping = False

        # Counters, useful in tests and for a future /metrics endpoint.
        self.written = 0   # rows committed to the database
        self.dropped = 0   # entries rejected because the queue was full
        self.failed = 0    # entries lost because their batch failed to write

    async def start(self):
        await init_db(self.db_path)

        self._db = await aiosqlite.connect(self.db_path)
        await self._db.execute("PRAGMA busy_timeout=5000")

        self._task = asyncio.create_task(
            self._run(), name="request-log-writer"
        )

    def submit(self, entry: LogEntry) -> bool:
        """
        Queue an entry without waiting. Returns False if it was not accepted
        (queue full, or the writer is shutting down).
        """
        if self._stopping:
            return False

        try:
            self._queue.put_nowait(entry)
        except asyncio.QueueFull:
            self.dropped += 1
            if (self.dropped - 1) % DROP_WARNING_EVERY == 0:
                logger.warning(
                    "Request log queue full: dropped %d entries so far",
                    self.dropped,
                )
            return False

        return True

    async def stop(self, timeout: float = 10.0):
        """
        Stop accepting entries, write everything still queued, then close
        the connection.
        """
        if self._stopping:
            return
        self._stopping = True

        if self._task is not None:
            try:
                # Wake the writer if it is idle. If the queue is full the
                # writer is busy and sees _stopping once the queue drains.
                self._queue.put_nowait(_STOP)
            except asyncio.QueueFull:
                pass

            try:
                await asyncio.wait_for(self._task, timeout)
            except asyncio.TimeoutError:
                logger.error(
                    "Request log writer did not finish within %.1fs; "
                    "about %d queued entries were not written",
                    timeout, self._queue.qsize(),
                )

        if self._db is not None:
            await self._db.close()
            self._db = None

    async def _run(self):
        while not (self._stopping and self._queue.empty()):
            # Wait for at least one entry...
            first = await self._queue.get()
            batch = [] if first is _STOP else [first]

            # ...then take whatever else is already waiting, up to a batch.
            while len(batch) < self.batch_size:
                try:
                    item = self._queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if item is not _STOP:
                    batch.append(item)

            if batch:
                await self._write(batch)

    async def _write(self, batch: list[LogEntry]):
        """One multi-row INSERT and one commit per batch (see class docstring)."""
        values = [value for entry in batch for value in entry.as_row()]
        try:
            await self._db.execute(insert_sql(len(batch)), values)
            await self._db.commit()
            self.written += len(batch)

        except Exception:
            # Keep the writer alive: a locked or full disk should cost this
            # batch, not every log entry from now on.
            self.failed += len(batch)
            logger.exception(
                "Failed to write %d request log entries", len(batch)
            )
            try:
                await self._db.rollback()
            except Exception:
                logger.exception("Rollback after failed log write also failed")
