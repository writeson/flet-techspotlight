"""The payments generator: builds batches and runs them as a periodic task.

Implements the backend half of ``docs/database-design.md``: every
``POLL_SECONDS`` seconds it inserts a batch of rows into the ``payments``
table of ``database/heatmap_data.db`` (SQLite in WAL mode), which the Flet
app in ``frontend/app`` reads for its US payment heatmap.

Each payment belongs to a merchant (``backend/tools/init_merchants.py``)
and copies its zipcode and state. Each batch follows this pattern:

- **Size** is ``BATCH_MIN``..``BATCH_MAX`` rows, following the time of day:
  smallest overnight and largest when the US is mid-business-day, with a
  small random spread.
- **Merchant** is chosen with weight
  ``activity_weight * density_factor * zone_activity``: busier practices,
  denser zip codes and time zones in business hours get more payments.
  ``zone_activity`` is a Gaussian ("bell curve") over the 9-5 window in the
  merchant's state's time zone, so the wave of activity follows the clock
  across the United States.
- ``created_at`` is the current Unix time minus a random offset of up to
  the loop interval, drawn for each payment on its own, so payments look
  independent of the loop: consecutive batches cover back-to-back stretches
  of time with no gap, overlap or burst at the batch boundary.
- ``amount_cents`` runs from 1000 to 200000 and is skewed small: mostly
  lognormal around 2500 cents, with a small log-uniform tail of large
  procedures. About 85% of payments, and the mean, fall between 1000 and
  5000 cents.

Batches are small and frequent (one a second) so the data grows
smoothly rather than in 10-second steps, and the app's 5-second refreshes
always find new payments.

Rows older than ``RETENTION_HOURS`` are deleted every
``RETENTION_EVERY_SECONDS`` (counted in batches), so the table does not
grow without bound.

``PaymentGenerator.run_forever`` is the periodic task. The FastAPI app
(``api.py``) starts it at startup and cancels it at shutdown; ``main.py
--no-api`` and ``--once`` run it without the API.

The database must be at the latest Alembic migration (``backend/migrations``)
and have merchants loaded; ``prepare_database`` raises ``DatabaseNotReady``
with instructions otherwise.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import math
import random
import sqlite3
import statistics
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from heatmap_shared.models import Payment
from heatmap_shared.schema import SchemaVersionError, require_schema_head
from sqlalchemy import event, insert, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

logger = logging.getLogger("heatmap-generator")

POLL_SECONDS = 1.0

# 70-100 payments a second at one batch per POLL_SECONDS (1 s).
BATCH_MIN = 70
BATCH_MAX = 100
BATCH_SPREAD = 0.10  # random +/- added to the time-of-day activity (0..1)

# Amounts in cents: lognormal body plus a log-uniform tail, redrawn until
# they fall in [AMOUNT_MIN_CENTS, AMOUNT_MAX_CENTS].
AMOUNT_MIN_CENTS = 1000
AMOUNT_MAX_CENTS = 200000
AMOUNT_MEDIAN_CENTS = 2500
AMOUNT_SIGMA = 0.6
AMOUNT_TAIL_SHARE = 0.02
AMOUNT_TAIL_FLOOR_CENTS = 5000

# density_factor = (density / median density) ** BETA.
BETA = 0.5

# Bell curve over the 9-5 business-hours window (peak at 1pm local).
BUSINESS_HOURS_CENTER = 13.0
BUSINESS_HOURS_SIGMA = 2.5
# Baseline keeps a trickle of records flowing outside business hours.
BASE_ACTIVITY = 0.05

RETENTION_HOURS = 24.0
RETENTION_EVERY_SECONDS = 300.0  # every 5 minutes, whatever the interval
#: Batches are logged one by one at DEBUG, and summed up at INFO this often.
LOG_EVERY_SECONDS = 60.0
RETENTION_CHUNK = 50_000  # rows per DELETE, to keep write locks short

_ZONES = {
    "ET": ZoneInfo("America/New_York"),
    "CT": ZoneInfo("America/Chicago"),
    "MT": ZoneInfo("America/Denver"),
    "PT": ZoneInfo("America/Los_Angeles"),
    "AT": ZoneInfo("America/Anchorage"),
    "HT": ZoneInfo("Pacific/Honolulu"),
}

# Dominant time zone per state (some states span two zones).
STATE_ZONES: dict[str, str] = {
    "AK": "AT", "AL": "CT", "AR": "CT", "AZ": "MT", "CA": "PT", "CO": "MT",
    "CT": "ET", "DC": "ET", "DE": "ET", "FL": "ET", "GA": "ET", "HI": "HT",
    "IA": "CT", "ID": "MT", "IL": "CT", "IN": "ET", "KS": "CT", "KY": "ET",
    "LA": "CT", "MA": "ET", "MD": "ET", "ME": "ET", "MI": "ET", "MN": "CT",
    "MO": "CT", "MS": "CT", "MT": "MT", "NC": "ET", "ND": "CT", "NE": "CT",
    "NH": "ET", "NJ": "ET", "NM": "MT", "NV": "PT", "NY": "ET", "OH": "ET",
    "OK": "CT", "OR": "PT", "PA": "ET", "RI": "ET", "SC": "ET", "SD": "CT",
    "TN": "CT", "TX": "CT", "UT": "MT", "VA": "ET", "VT": "ET", "WA": "PT",
    "WI": "CT", "WV": "ET", "WY": "MT",
}  # fmt: skip


@dataclass(frozen=True)
class MerchantInfo:
    """What the generator needs to know about one merchant.

    ``base_weight`` is ``activity_weight * density_factor``; the time-of-day
    factor is applied per batch.
    """

    id: int
    zipcode: str
    state: str
    state_name: str
    zone: str
    base_weight: float


@dataclass(frozen=True)
class World:
    """The merchants and the population per time zone, loaded at startup."""

    merchants: list[MerchantInfo]
    zone_population: dict[str, int]


def load_world(connection: sqlite3.Connection) -> World:
    """Read merchants with their density, and population per time zone.

    :param connection: Connection to a database at the schema head.
    :returns: The generator's view of the database.
    """
    densities = sorted(
        row[0]
        for row in connection.execute("SELECT density_per_sq_mi FROM zcta_density")
    )
    median_density = statistics.median(densities) if densities else 1.0
    merchants = [
        MerchantInfo(
            id=merchant_id,
            zipcode=zipcode,
            state=state,
            state_name=state_name,
            zone=STATE_ZONES.get(state, "ET"),
            base_weight=activity
            * ((density or median_density) / median_density) ** BETA,
        )
        for merchant_id, zipcode, state, state_name, activity, density in connection.execute(
            "SELECT m.id, m.zipcode, m.state, m.state_name, m.activity_weight, "
            "d.density_per_sq_mi "
            "FROM merchants AS m LEFT JOIN zcta_density AS d ON d.zcta5 = m.zipcode "
            "ORDER BY m.id"
        )
    ]
    zone_population: dict[str, int] = {}
    for abbr, population in connection.execute(
        "SELECT s.state_abbr, SUM(d.population) FROM zcta_density AS d "
        "JOIN us_states AS s ON s.state_fips = d.state_fips GROUP BY s.state_abbr"
    ):
        zone = STATE_ZONES.get(abbr)
        if zone:
            zone_population[zone] = zone_population.get(zone, 0) + population
    return World(merchants, zone_population)


def _zone_activity(zone: str, now: datetime) -> float:
    """Return the 9-5 bell-curve multiplier for a time zone right now.

    :param zone: Key into ``_ZONES``.
    :param now: The current UTC moment.
    :returns: Multiplier in ``(BASE_ACTIVITY, BASE_ACTIVITY + 1]``. It peaks
        where local time is mid-window (1pm) and decays toward the 9-5 edges.
    """
    local = now.astimezone(_ZONES[zone])
    hour = local.hour + local.minute / 60
    bell = math.exp(-0.5 * ((hour - BUSINESS_HOURS_CENTER) / BUSINESS_HOURS_SIGMA) ** 2)
    return BASE_ACTIVITY + bell


def national_activity(zone_population: dict[str, int], now: datetime) -> float:
    """Population-weighted business-hours activity across the US, 0..1."""
    total = sum(zone_population.values())
    if not total:
        return 0.5
    return (
        sum(
            population * (_zone_activity(zone, now) - BASE_ACTIVITY)
            for zone, population in zone_population.items()
        )
        / total
    )


def batch_size(
    rng: random.Random, zone_population: dict[str, int], now: datetime
) -> int:
    """Pick this batch's size from the time of day, within the batch range."""
    activity = national_activity(zone_population, now)
    activity += rng.uniform(-BATCH_SPREAD, BATCH_SPREAD)
    activity = min(1.0, max(0.0, activity))
    return round(BATCH_MIN + (BATCH_MAX - BATCH_MIN) * activity)


def draw_amount_cents(rng: random.Random) -> int:
    """Draw one payment amount, in whole cents.

    98% come from a lognormal around ``AMOUNT_MEDIAN_CENTS`` (everyday
    payments) and 2% from a log-uniform tail between
    ``AMOUNT_TAIL_FLOOR_CENTS`` and the maximum (large procedures). Values
    outside ``[AMOUNT_MIN_CENTS, AMOUNT_MAX_CENTS]`` are redrawn.
    """
    while True:
        if rng.random() < AMOUNT_TAIL_SHARE:
            value = math.exp(
                rng.uniform(
                    math.log(AMOUNT_TAIL_FLOOR_CENTS), math.log(AMOUNT_MAX_CENTS)
                )
            )
        else:
            value = rng.lognormvariate(math.log(AMOUNT_MEDIAN_CENTS), AMOUNT_SIGMA)
        if AMOUNT_MIN_CENTS <= value <= AMOUNT_MAX_CENTS:
            return int(value)


#: The last merchant weights built: (world id, zone factors, cumulative).
_weights_cache: tuple[int, tuple[float, ...], list[float]] | None = None


def _cumulative_weights(world: World, now: datetime) -> list[float]:
    """Each merchant's running total weight for ``rng.choices``.

    Zone factors change only once a minute (``_zone_activity`` reads the
    local hour and minute), so a batch a second reuses the previous
    batch's weights instead of recomputing 40,000 of them.
    """
    global _weights_cache
    factors = {zone: _zone_activity(zone, now) for zone in _ZONES}
    key = tuple(factors[zone] for zone in _ZONES)
    cached = _weights_cache
    if cached is not None and cached[0] == id(world) and cached[1] == key:
        return cached[2]
    cumulative = list(
        itertools.accumulate(m.base_weight * factors[m.zone] for m in world.merchants)
    )
    _weights_cache = (id(world), key, cumulative)
    return cumulative


def build_batch(
    world: World,
    rng: random.Random,
    *,
    now: datetime | None = None,
    size: int | None = None,
    spread: float = POLL_SECONDS,
) -> list[dict]:
    """Generate one batch of payment rows.

    :param world: Merchants and zone populations.
    :param rng: Random source (seed it for repeatable batches).
    :param now: Base moment for the window and the time-of-day weights;
        defaults to now.
    :param size: Number of rows; defaults to ``batch_size``.
    :param spread: Seconds back from ``now`` that ``created_at`` may reach:
        the loop interval, so each batch fills the time since the last one.
    :returns: Rows as dicts in ``payments`` column names, without ``id``.
    """
    now = now or datetime.now(timezone.utc)
    size = batch_size(rng, world.zone_population, now) if size is None else size
    end = now.timestamp()
    cumulative = _cumulative_weights(world, now)
    chosen = rng.choices(world.merchants, cum_weights=cumulative, k=size)
    return [
        {
            # Uniform over (end - spread, end], from the unrounded time, then
            # truncated to the column's whole seconds.
            "created_at": math.floor(end - rng.uniform(0, spread)),
            "amount_cents": draw_amount_cents(rng),
            "zipcode": merchant.zipcode,
            "state": merchant.state,
            "state_name": merchant.state_name,
            "merchant_id": merchant.id,
        }
        for merchant in chosen
    ]


class DatabaseNotReady(RuntimeError):
    """The database is missing, not at the schema head, or has no merchants.

    The message tells the user what to run.
    """


def check_schema(path: Path) -> None:
    """Check that the database exists and is at the schema head.

    :raises DatabaseNotReady: With instructions when it is not.
    """
    if not path.exists():
        raise DatabaseNotReady(
            f"no database at {path}: create it with `uv run alembic upgrade head` "
            "in backend/migrations, then load the reference data and merchants"
        )
    connection = sqlite3.connect(path)
    try:
        require_schema_head(connection)
    except SchemaVersionError as error:
        raise DatabaseNotReady(str(error)) from error
    finally:
        connection.close()


def prepare_database(path: Path) -> World:
    """Check the schema, switch to WAL and load the merchants.

    WAL is a persistent database-level setting, so setting it once at
    startup is enough; the SQLAlchemy connections then inherit it.

    :raises DatabaseNotReady: With instructions when the database is missing,
        not at the schema head, or has no merchants.
    """
    check_schema(path)
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        world = load_world(connection)
    finally:
        connection.close()
    if not world.merchants:
        raise DatabaseNotReady(
            "merchants is empty: run backend/tools/init_merchants.py first"
        )
    return world


def create_engine_for(path: Path) -> AsyncEngine:
    """Create the async engine, with foreign keys enforced per connection."""
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{path}", connect_args={"timeout": 30}
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _enable_foreign_keys(dbapi_connection, _record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return engine


async def insert_payments(engine: AsyncEngine, rows: list[dict]) -> None:
    """Insert one batch in a single short transaction (one executemany)."""
    async with engine.begin() as connection:
        await connection.execute(insert(Payment), rows)


async def delete_old_payments(engine: AsyncEngine, cutoff: int) -> int:
    """Delete payments created before ``cutoff``, in chunks.

    Each chunk is its own transaction, so the frontend's reads are never
    blocked for long.

    :returns: The number of rows deleted.
    """
    deleted = 0
    while True:
        async with engine.begin() as connection:
            result = await connection.execute(
                text(
                    "DELETE FROM payments WHERE id IN ("
                    "SELECT id FROM payments WHERE created_at < :cutoff LIMIT :chunk)"
                ),
                {"cutoff": cutoff, "chunk": RETENTION_CHUNK},
            )
        deleted += result.rowcount
        if result.rowcount < RETENTION_CHUNK:
            return deleted


@dataclass
class GeneratorStatus:
    """What the periodic task has done so far, for ``/api/v1/health``."""

    running: bool = False
    batches: int = 0
    payments: int = 0
    last_batch_at: float | None = None  # Unix epoch seconds
    last_batch_size: int | None = None
    last_error: str | None = None
    consecutive_errors: int = 0


class PaymentGenerator:
    """Inserts one batch of payments per ``interval`` seconds.

    :param engine: Write engine (``create_engine_for``).
    :param world: Merchants and zone populations (``prepare_database``).
    :param seed: Seed for repeatable batches; random when None.
    :param retention_hours: Delete payments older than this; 0 keeps all.
    :param interval: Seconds between batch starts.
    """

    def __init__(
        self,
        engine: AsyncEngine,
        world: World,
        *,
        seed: int | None = None,
        retention_hours: float = RETENTION_HOURS,
        interval: float = POLL_SECONDS,
    ) -> None:
        self.engine = engine
        self.world = world
        self.rng = random.Random(seed)
        self.retention_hours = retention_hours
        self.interval = interval
        self.status = GeneratorStatus()
        #: Payments and cents since the last INFO summary.
        self._logged = [0, 0, 0]  # batches, payments, cents

    async def run_batch(self, batch_number: int) -> int:
        """Insert one batch, plus the retention purge when it is due.

        :param batch_number: 1-based; the purge runs every
            ``RETENTION_EVERY_SECONDS`` worth of batches.
        :returns: The number of payments inserted.
        """
        batch = build_batch(self.world, self.rng, spread=self.interval)
        await insert_payments(self.engine, batch)
        total_cents = sum(row["amount_cents"] for row in batch)
        logger.debug(
            "inserted %d payments ($%.2f, average $%.2f)",
            len(batch),
            total_cents / 100,
            total_cents / 100 / len(batch),
        )
        logged = self._logged
        logged[0] += 1
        logged[1] += len(batch)
        logged[2] += total_cents
        if logged[0] >= max(1, round(LOG_EVERY_SECONDS / self.interval)):
            logger.info(
                "inserted %d payments in %d batches ($%.2f, average $%.2f)",
                logged[1],
                logged[0],
                logged[2] / 100,
                logged[2] / 100 / max(logged[1], 1),
            )
            self._logged = [0, 0, 0]
        purge_every = max(1, round(RETENTION_EVERY_SECONDS / self.interval))
        if self.retention_hours > 0 and batch_number % purge_every == 0:
            cutoff = int(time.time() - self.retention_hours * 3600)
            deleted = await delete_old_payments(self.engine, cutoff)
            if deleted:
                logger.info(
                    "deleted %d payments older than %gh",
                    deleted,
                    self.retention_hours,
                )
        return len(batch)

    async def run_forever(self) -> None:
        """The periodic task: run batches until cancelled.

        Batches run on a fixed ``interval`` grid measured on the event
        loop's monotonic clock, so the time spent inserting does not push
        later batches back. A batch that overruns its slot skips the missed
        slots rather than firing several batches back to back.

        A failed batch (for example, the database stayed locked past the
        timeout) is logged and recorded in ``status``, and the next slot
        runs as usual, so one bad moment does not stop the generator.
        Cancelling the task stops it; an insert in progress rolls back.
        """
        loop = asyncio.get_running_loop()
        next_run = loop.time()
        self.status.running = True
        try:
            for batch_number in itertools.count(1):
                try:
                    size = await self.run_batch(batch_number)
                except Exception as error:  # noqa: BLE001 - keep the task alive
                    logger.exception("batch %d failed", batch_number)
                    self.status.last_error = f"{type(error).__name__}: {error}"
                    self.status.consecutive_errors += 1
                else:
                    self.status.batches += 1
                    self.status.payments += size
                    self.status.last_batch_at = time.time()
                    self.status.last_batch_size = size
                    self.status.consecutive_errors = 0
                next_run += self.interval
                now = loop.time()
                if next_run <= now:
                    skipped = math.floor((now - next_run) / self.interval) + 1
                    logger.warning(
                        "batch overran its slot; skipping %d slot(s)", skipped
                    )
                    next_run += skipped * self.interval
                await asyncio.sleep(next_run - now)
        finally:
            self.status.running = False


async def run(
    path: Path,
    *,
    once: bool = False,
    seed: int | None = None,
    retention_hours: float = RETENTION_HOURS,
) -> None:
    """Run the generator on its own, without the API.

    :param path: Database path.
    :param once: Insert a single batch and return instead of running
        periodically.
    :param seed: Seed for repeatable batches; random when None.
    :param retention_hours: Delete payments older than this; 0 keeps all.
    :raises DatabaseNotReady: When the database can't be used.
    """
    world = prepare_database(path)
    logger.info("loaded %d merchants", len(world.merchants))
    engine = create_engine_for(path)
    generator = PaymentGenerator(
        engine, world, seed=seed, retention_hours=retention_hours
    )
    try:
        if once:
            size = await generator.run_batch(1)
            logger.info("inserted %d payments", size)
        else:
            await generator.run_forever()
    finally:
        await engine.dispose()


def find_gaps(
    seconds: set[int], start: int, end: int, *, min_seconds: int = 2
) -> list[tuple[int, int]]:
    """The empty stretches ``[a, b)`` of whole seconds in ``[start, end)``.

    :param seconds: The seconds that already have payments.
    :param min_seconds: Shorter runs of empty seconds are not gaps: at
        70-100 payments a second, a lone empty second is just chance.
    """
    gaps: list[tuple[int, int]] = []
    run_start: int | None = None
    for second in range(start, end + 1):
        empty = second < end and second not in seconds
        if empty and run_start is None:
            run_start = second
        elif not empty and run_start is not None:
            if second - run_start >= min_seconds:
                gaps.append((run_start, second))
            run_start = None
    return gaps


async def backfill(
    path: Path,
    minutes: float,
    *,
    seed: int | None = None,
    interval: float = POLL_SECONDS,
    now: datetime | None = None,
) -> int:
    """Insert the payments the generator would have made over the last
    ``minutes`` wherever it made none, then return how many were inserted.

    Every gap (``find_gaps``: a run of seconds without payments, as when the
    generator wasn't running) gets one batch per ``interval``, sized and
    weighted for its own moment of the day (``build_batch`` with that moment
    as ``now``), so it looks like the generator had been running. Seconds
    that already have payments are left alone, so running it twice, or
    while the generator runs, never doubles anything up. The last
    ``interval`` is left alone too: a running generator's next batch is
    about to fill it, and filling it first would double it.

    :param path: Database path.
    :param minutes: How far back to fill.
    :param seed: Seed for repeatable batches; random when None.
    :param interval: Seconds per batch, as in the running generator.
    :param now: The end of the window; defaults to now.
    :raises DatabaseNotReady: When the database can't be used.
    """
    world = prepare_database(path)
    rng = random.Random(seed)
    now_seconds = math.floor((now or datetime.now(timezone.utc)).timestamp())
    start = now_seconds - round(minutes * 60)
    end = now_seconds - math.ceil(interval)
    engine = create_engine_for(path)
    try:
        async with engine.connect() as connection:
            result = await connection.execute(
                text(
                    "SELECT DISTINCT created_at FROM payments "
                    "WHERE created_at >= :start AND created_at < :end"
                ),
                {"start": start, "end": end},
            )
            seconds = {row[0] for row in result}
        gaps = find_gaps(seconds, start, end)
        total = 0
        for gap_start, gap_end in gaps:
            moment = float(gap_start)
            while moment < gap_end:
                step = min(interval, gap_end - moment)
                moment += step
                rows = build_batch(
                    world,
                    rng,
                    now=datetime.fromtimestamp(moment, timezone.utc),
                    spread=step,
                )
                if step < interval:  # a short stretch: its share of a batch
                    rows = rows[: round(len(rows) * step / interval)]
                rows = [r for r in rows if gap_start <= r["created_at"] < gap_end]
                await insert_payments(engine, rows)
                total += len(rows)
            logger.info(
                "filled %s to %s: %d payments so far",
                datetime.fromtimestamp(gap_start, timezone.utc).isoformat(),
                datetime.fromtimestamp(gap_end, timezone.utc).isoformat(),
                total,
            )
        filled = sum(b - a for a, b in gaps)
        logger.info(
            "backfilled %d payments into %d gap(s), %g of the last %g minutes",
            total,
            len(gaps),
            round(filled / 60, 1),
            minutes,
        )
        return total
    finally:
        await engine.dispose()
