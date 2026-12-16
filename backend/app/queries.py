"""Read-only SQL for the REST API, kept apart from the route handlers so it
can be tested on its own."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

READ_BUSY_TIMEOUT_MS = 5000


def create_read_engine(path: Path) -> AsyncEngine:
    """Create a read-only async engine for the API.

    SQLite opens the file with ``mode=ro``, so the API can never write,
    and WAL lets it read while the generator writes.
    """
    engine = create_async_engine(
        f"sqlite+aiosqlite:///file:{path.resolve()}?mode=ro&uri=true"
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _set_busy_timeout(dbapi_connection, _record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute(f"PRAGMA busy_timeout={READ_BUSY_TIMEOUT_MS}")
        cursor.close()

    return engine


@dataclass(frozen=True)
class DatabaseSummary:
    """The database facts ``/api/v1/health`` reports."""

    schema_revision: str | None
    merchants: int
    latest_payment_at: int | None


async def database_summary(engine: AsyncEngine) -> DatabaseSummary:
    """Read the schema revision, merchant count and newest payment time."""
    async with engine.connect() as connection:
        revision = await connection.scalar(
            text("SELECT version_num FROM alembic_version")
        )
        merchants = await connection.scalar(text("SELECT COUNT(*) FROM merchants"))
        latest = await connection.scalar(text("SELECT MAX(created_at) FROM payments"))
    return DatabaseSummary(revision, merchants or 0, latest)
