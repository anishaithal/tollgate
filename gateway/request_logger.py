import os
from datetime import datetime, timezone
from pathlib import Path

import aiosqlite


DEFAULT_DB_PATH = (
    Path(__file__).resolve().parent.parent
    / "gateway_logs.db"
)

LOG_DB_PATH_ENV = "LOG_DB_PATH"


def resolve_db_path(db_path: str | Path | None = None) -> Path:
    """
    Where the log database lives, in order of priority:
    an explicit argument (tests), the LOG_DB_PATH environment variable,
    then gateway_logs.db in the project root.
    """
    if db_path is not None:
        return Path(db_path)

    return Path(os.getenv(LOG_DB_PATH_ENV) or DEFAULT_DB_PATH)


async def init_db(db_path: str | Path | None = None):
    """
    Create the table and indexes if missing, and upgrade older databases
    in place. Safe to run on every startup.
    """
    async with aiosqlite.connect(resolve_db_path(db_path)) as db:

        await db.execute("PRAGMA journal_mode=WAL")

        await db.execute("PRAGMA busy_timeout=5000")

        await db.execute("""
            CREATE TABLE IF NOT EXISTS request_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                client_id TEXT NOT NULL,
                method TEXT NOT NULL,
                path TEXT NOT NULL,
                status_code INTEGER NOT NULL,
                allowed INTEGER,
                latency_ms REAL NOT NULL,
                policy TEXT
            )
        """)

        # Migration: databases created before the policy column existed.
        # CREATE TABLE IF NOT EXISTS does not add columns to an old table.
        async with db.execute("PRAGMA table_info(request_logs)") as cursor:
            columns = {row[1] for row in await cursor.fetchall()}

        if "policy" not in columns:
            await db.execute(
                "ALTER TABLE request_logs ADD COLUMN policy TEXT"
            )

        # "Recent traffic" and "what did client X do recently" queries.
        await db.execute("""
            CREATE INDEX IF NOT EXISTS idx_request_logs_timestamp
            ON request_logs (timestamp)
        """)

        await db.execute("""
            CREATE INDEX IF NOT EXISTS idx_request_logs_client_time
            ON request_logs (client_id, timestamp)
        """)

        await db.commit()


async def log_request(
    client_id: str,
    method: str,
    path: str,
    status_code: int,
    allowed: bool | None,
    latency_ms: float,
    policy: str | None = None,
    db_path: str | Path | None = None
):

    timestamp = datetime.now(timezone.utc).isoformat()

    async with aiosqlite.connect(resolve_db_path(db_path)) as db:
        await db.execute("PRAGMA busy_timeout=5000")

        await db.execute("""
            INSERT INTO request_logs (
                timestamp,
                client_id,
                method,
                path,
                status_code,
                allowed,
                latency_ms,
                policy
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            timestamp,
            client_id,
            method,
            path,
            status_code,
            allowed,
            latency_ms,
            policy
        ))

        await db.commit()
