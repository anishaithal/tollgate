import aiosqlite
from pathlib import Path
from datetime import datetime, timezone

DB_PATH = (
    Path(__file__).resolve().parent.parent
    / "gateway_logs.db"
)


async def init_db():

    async with aiosqlite.connect(DB_PATH) as db:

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
                latency_ms REAL NOT NULL
            )
        """)

        await db.commit()
        
async def log_request(
    client_id: str,
    method: str,
    path: str,
    status_code: int,
    allowed: bool | None,
    latency_ms: float
):

    timestamp = datetime.now(timezone.utc).isoformat()

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout=5000")

        await db.execute("""
            INSERT INTO request_logs (
                timestamp,
                client_id,
                method,
                path,
                status_code,
                allowed,
                latency_ms
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            timestamp,
            client_id,
            method,
            path,
            status_code,
            allowed,
            latency_ms
        ))

        await db.commit()