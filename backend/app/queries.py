"""Read-only SQL for the REST API, kept apart from the route handlers so it
can be tested on its own."""

from __future__ import annotations

from dataclasses import dataclass, field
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
# Payments are read once per request as totals per merchant
# (``window_totals``), from the covering index ``idx_payments_window``
# (migration 0005). States, zip codes, KPIs and top merchants are then
# summed in Python from those totals and the merchant directory: with
# tens of thousands of merchants that is much cheaper than joining every
# payment to its merchant in SQL.

#: The time windows the API accepts, in seconds (5 min, 15 min, 1 h).
WINDOWS: tuple[int, ...] = (300, 900, 3600)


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
class ZipActivityRow:
    zipcode: str
    state: str
    count: int
    sum_cents: int


@dataclass(frozen=True)
class PrefixActivityRow:
    """A 3-digit zip-code area: every zip code starting with ``prefix``."""

    prefix: str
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


@dataclass(frozen=True)
class Populations:
    """2020 census residents, from ``zcta_density`` (populated ZCTAs).

    A state's population is the sum over the ZCTAs assigned to it, within
    0.1% of the official 2020 count.
    """

    by_state: dict[str, int]
    by_zip: dict[str, int]
    #: Per 3-digit zip-code area: the sum over its zip codes.
    by_prefix: dict[str, int] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return sum(self.by_state.values())


async def populations(engine: AsyncEngine) -> Populations:
    """Residents per state (50 states and DC) and per zip code."""
    async with engine.connect() as connection:
        states = await connection.execute(
            text(
                "SELECT s.state_abbr, SUM(d.population) FROM zcta_density AS d "
                "JOIN us_states AS s ON s.state_fips = d.state_fips "
                "WHERE CAST(s.state_fips AS INTEGER) < 60 GROUP BY s.state_abbr"
            )
        )
        by_state = {abbr: int(total or 0) for abbr, total in states}
        zips = await connection.execute(
            text("SELECT zcta5, population FROM zcta_density")
        )
        by_zip = {zcta: int(population or 0) for zcta, population in zips}
    by_prefix: dict[str, int] = {}
    for zcta, population in by_zip.items():
        by_prefix[zcta[:3]] = by_prefix.get(zcta[:3], 0) + population
    return Populations(by_state, by_zip, by_prefix)


def _state_filter(state: str | None) -> str:
    return " AND state = :state" if state else ""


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


@dataclass(frozen=True)
class MerchantRef:
    """What the aggregates need to know about a merchant (reference data)."""

    id: int
    name: str
    brand: str | None
    specialty: str
    city: str
    state: str
    zipcode: str


async def merchant_directory(engine: AsyncEngine) -> dict[int, MerchantRef]:
    """Every merchant, by id."""
    async with engine.connect() as connection:
        result = await connection.execute(
            text(
                "SELECT id, name, brand, specialty, city, state, zipcode "
                "FROM merchants"
            )
        )
        return {row[0]: MerchantRef(*row) for row in result}


@dataclass(frozen=True)
class WindowTotals:
    """Payment count and volume per merchant in one time window."""

    window: int
    #: merchant id → (count, sum_cents)
    by_merchant: dict[int, tuple[int, int]]
    directory: dict[int, MerchantRef]

    def _rows(self, state: str | None = None):
        for merchant_id, (count, cents) in self.by_merchant.items():
            merchant = self.directory[merchant_id]
            if state is None or merchant.state == state:
                yield merchant, count, cents

    def states(self) -> list[ActivityRow]:
        """Per state, busiest first."""
        totals: dict[str, list[int]] = {}
        for merchant, count, cents in self._rows():
            entry = totals.setdefault(merchant.state, [0, 0])
            entry[0] += count
            entry[1] += cents
        rows = [ActivityRow(state, c, s) for state, (c, s) in totals.items()]
        return sorted(rows, key=lambda r: (-r.count, r.state))

    def zips(self) -> list[ZipActivityRow]:
        """Per zip code, busiest first."""
        totals: dict[str, list] = {}
        for merchant, count, cents in self._rows():
            entry = totals.setdefault(merchant.zipcode, [merchant.state, 0, 0])
            entry[1] += count
            entry[2] += cents
        rows = [ZipActivityRow(zipcode, *entry) for zipcode, entry in totals.items()]
        return sorted(rows, key=lambda r: (-r.count, r.zipcode))

    def prefixes(self) -> list[PrefixActivityRow]:
        """Per 3-digit zip-code area, busiest first."""
        totals: dict[str, list[int]] = {}
        for merchant, count, cents in self._rows():
            entry = totals.setdefault(merchant.zipcode[:3], [0, 0])
            entry[0] += count
            entry[1] += cents
        rows = [PrefixActivityRow(prefix, c, s) for prefix, (c, s) in totals.items()]
        return sorted(rows, key=lambda r: (-r.count, r.prefix))

    def kpis(self, state: str | None) -> KpiRow:
        """Totals for one state or the whole country."""
        count = cents = 0
        for _, c, s in self._rows(state):
            count += c
            cents += s
        return KpiRow(count=count, sum_cents=cents, per_second=count / self.window)

    def top_merchants(
        self,
        *,
        state: str | None,
        n: int,
        brand: str | None = None,
        metric: str = "count",
    ) -> list[MerchantRow]:
        """The ``n`` merchants with the most payments (or volume)."""
        rows = [
            (merchant, count, cents)
            for merchant, count, cents in self._rows(state)
            if brand is None or merchant.brand == brand
        ]
        if metric == "count":
            rows.sort(key=lambda r: (-r[1], r[0].id))
        else:
            rows.sort(key=lambda r: (-r[2], r[0].id))
        return [
            MerchantRow(
                m.id, m.name, m.brand, m.specialty, m.city, m.state, count, cents
            )
            for m, count, cents in rows[:n]
        ]


async def window_totals(
    engine: AsyncEngine, since: int, window: int, directory: dict[int, MerchantRef]
) -> WindowTotals:
    """Per-merchant totals since ``since``.

    ``INDEXED BY`` keeps SQLite on the time-window index: left alone it
    prefers ``idx_payments_merchant_id`` for the GROUP BY and scans the
    whole table, which grows with up to 24 hours of payments.
    """
    async with engine.connect() as connection:
        result = await connection.execute(
            text(
                "SELECT merchant_id, COUNT(*), SUM(amount_cents) "
                "FROM payments INDEXED BY idx_payments_window "
                "WHERE created_at >= :since GROUP BY merchant_id"
            ),
            {"since": since},
        )
        by_merchant = {row[0]: (row[1], row[2]) for row in result}
    return WindowTotals(window, by_merchant, directory)


async def latest_payment_at(engine: AsyncEngine) -> int | None:
    """``created_at`` of the newest payment."""
    async with engine.connect() as connection:
        return await connection.scalar(text("SELECT MAX(created_at) FROM payments"))
