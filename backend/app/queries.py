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


# --- Aggregates for the dashboard ------------------------------------------
#
# Every query below filters payments by ``created_at >= since`` and is
# answered from the covering index ``idx_payments_window`` (migration 0005).

#: The time windows the API accepts, in seconds (5 min, 15 min, 1 h).
WINDOWS: tuple[int, ...] = (300, 900, 3600)

#: Ordering for top lists: by payment count or by dollar volume.
METRIC_COLUMNS = {"count": "count", "volume": "sum_cents"}


@dataclass(frozen=True)
class StateRow:
    fips: str
    abbr: str
    name: str


@dataclass(frozen=True)
class ActivityRow:
    state: str
    count: int
    sum_cents: int


@dataclass(frozen=True)
class KpiRow:
    count: int
    sum_cents: int
    per_second: float


@dataclass(frozen=True)
class MinuteRow:
    minute: int  # epoch seconds at the start of the minute
    count: int
    sum_cents: int


@dataclass(frozen=True)
class MerchantRow:
    id: int
    name: str
    brand: str | None
    specialty: str
    city: str
    state: str
    count: int
    sum_cents: int


async def list_states(engine: AsyncEngine) -> list[StateRow]:
    """The 50 states and DC (territory FIPS codes start at 60)."""
    async with engine.connect() as connection:
        result = await connection.execute(
            text(
                "SELECT state_fips, state_abbr, state_name FROM us_states "
                "WHERE CAST(state_fips AS INTEGER) < 60 ORDER BY state_abbr"
            )
        )
        return [StateRow(*row) for row in result]


async def state_activity(engine: AsyncEngine, since: int) -> list[ActivityRow]:
    """Payment count and volume per state since ``since``, busiest first."""
    async with engine.connect() as connection:
        result = await connection.execute(
            text(
                "SELECT state, COUNT(*) AS count, SUM(amount_cents) AS sum_cents "
                "FROM payments WHERE created_at >= :since "
                "GROUP BY state ORDER BY count DESC, state"
            ),
            {"since": since},
        )
        return [ActivityRow(*row) for row in result]


def _state_filter(state: str | None) -> str:
    return " AND state = :state" if state else ""


async def kpis(
    engine: AsyncEngine, since: int, window: int, state: str | None
) -> KpiRow:
    """Totals since ``since``, for one state or the whole country."""
    async with engine.connect() as connection:
        row = (
            await connection.execute(
                text(
                    "SELECT COUNT(*), COALESCE(SUM(amount_cents), 0) FROM payments "
                    "WHERE created_at >= :since" + _state_filter(state)
                ),
                {"since": since, "state": state},
            )
        ).one()
    return KpiRow(count=row[0], sum_cents=row[1], per_second=row[0] / window)


async def timeseries(
    engine: AsyncEngine, now: int, minutes: int, state: str | None
) -> list[MinuteRow]:
    """Per-minute totals for the last ``minutes`` minutes, oldest first.

    The current, partial minute is the last point. Minutes without payments
    are included as zeros, so the series is always ``minutes`` long.
    """
    last = now // 60
    first = last - minutes + 1
    async with engine.connect() as connection:
        result = await connection.execute(
            text(
                "SELECT created_at / 60 AS minute, COUNT(*), SUM(amount_cents) "
                "FROM payments WHERE created_at >= :since" + _state_filter(state) + " "
                "GROUP BY minute"
            ),
            {"since": first * 60, "state": state},
        )
        found = {minute: (count, total) for minute, count, total in result}
    return [
        MinuteRow(minute * 60, *found.get(minute, (0, 0)))
        for minute in range(first, last + 1)
    ]


async def top_merchants(
    engine: AsyncEngine,
    since: int,
    *,
    state: str | None,
    n: int,
    brand: str | None = None,
    metric: str = "count",
) -> list[MerchantRow]:
    """The ``n`` merchants with the most payments (or volume) since ``since``."""
    order = METRIC_COLUMNS[metric]
    conditions = "p.created_at >= :since"
    if state:
        conditions += " AND p.state = :state"
    if brand:
        conditions += " AND m.brand = :brand"
    async with engine.connect() as connection:
        result = await connection.execute(
            text(
                "SELECT m.id, m.name, m.brand, m.specialty, m.city, m.state, "
                "COUNT(*) AS count, SUM(p.amount_cents) AS sum_cents "
                "FROM payments AS p JOIN merchants AS m ON m.id = p.merchant_id "
                f"WHERE {conditions} "
                f"GROUP BY p.merchant_id ORDER BY {order} DESC, m.id LIMIT :n"
            ),
            {"since": since, "state": state, "brand": brand, "n": n},
        )
        return [MerchantRow(*row) for row in result]


async def latest_payment_at(engine: AsyncEngine) -> int | None:
    """``created_at`` of the newest payment."""
    async with engine.connect() as connection:
        return await connection.scalar(text("SELECT MAX(created_at) FROM payments"))
