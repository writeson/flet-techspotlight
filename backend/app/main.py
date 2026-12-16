"""Asyncio service that populates the shared payments heatmap database.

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
- ``created_at`` is a Unix epoch timestamp spread randomly across the
  just-elapsed ``WINDOW_SECONDS`` window.
- ``amount_cents`` runs from 1000 to 200000 and is skewed small: mostly
  lognormal around 2500 cents, with a small log-uniform tail of large
  procedures. About 85% of payments, and the mean, fall between 1000 and
  5000 cents.

Rows older than ``RETENTION_HOURS`` are deleted every
``RETENTION_EVERY_BATCHES`` batches, so the table does not grow without
bound.

The database must be at the latest Alembic migration (``backend/migrations``)
and have merchants loaded; the generator exits with instructions otherwise.

Usage (from the repo root):

    cd backend/app
    uv run python main.py --once             # single batch, then exit
    uv run python main.py                    # run until Ctrl-C
    uv run python main.py --once --seed 7    # repeatable batch
"""

from __future__ import annotations

import argparse
import asyncio
import itertools
import logging
import math
import random
import sqlite3
import statistics
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from heatmap_shared.db import db_path
from heatmap_shared.models import Payment
from heatmap_shared.schema import SchemaVersionError, require_schema_head
from sqlalchemy import event, insert, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

logger = logging.getLogger("heatmap-generator")

POLL_SECONDS = 10.0
WINDOW_SECONDS = 10.0  # created_at values spread across this window

BATCH_MIN = 500
BATCH_MAX = 2000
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
RETENTION_EVERY_BATCHES = 30  # every 5 minutes at 10 s per batch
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


def build_batch(
    world: World,
    rng: random.Random,
    *,
    now: datetime | None = None,
    size: int | None = None,
) -> list[dict]:
    """Generate one batch of payment rows.

    :param world: Merchants and zone populations.
    :param rng: Random source (seed it for repeatable batches).
    :param now: Base moment for the window and the time-of-day weights;
        defaults to now.
    :param size: Number of rows; defaults to ``batch_size``.
    :returns: Rows as dicts in ``payments`` column names, without ``id``.
    """
    now = now or datetime.now(timezone.utc)
    size = batch_size(rng, world.zone_population, now) if size is None else size
    end = int(now.timestamp())
    start = end - int(WINDOW_SECONDS)
    zone_factor = {zone: _zone_activity(zone, now) for zone in _ZONES}
    cumulative = list(
        itertools.accumulate(
            m.base_weight * zone_factor[m.zone] for m in world.merchants
        )
    )
    chosen = rng.choices(world.merchants, cum_weights=cumulative, k=size)
    return [
        {
            "created_at": rng.randint(start, end),
            "amount_cents": draw_amount_cents(rng),
            "zipcode": merchant.zipcode,
            "state": merchant.state,
            "state_name": merchant.state_name,
            "merchant_id": merchant.id,
        }
        for merchant in chosen
    ]


def prepare_database(path: Path) -> World:
    """Check the schema, switch to WAL and load the merchants.

    WAL is a persistent database-level setting, so setting it once at
    startup is enough; the SQLAlchemy connections then inherit it.

    :raises SystemExit: With instructions when the database is missing, not
        at the schema head, or has no merchants.
    """
    if not path.exists():
        sys.exit(
            f"no database at {path}: create it with `uv run alembic upgrade head` "
            "in backend/migrations, then load the reference data and merchants"
        )
    connection = sqlite3.connect(path)
    try:
        require_schema_head(connection)
        connection.execute("PRAGMA journal_mode=WAL")
        world = load_world(connection)
    except SchemaVersionError as error:
        sys.exit(str(error))
    finally:
        connection.close()
    if not world.merchants:
        sys.exit("merchants is empty: run backend/tools/init_merchants.py first")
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


async def run(
    *,
    once: bool = False,
    seed: int | None = None,
    retention_hours: float = RETENTION_HOURS,
    path: Path | None = None,
) -> None:
    """Drive the poll loop that populates the payments table.

    Batches run on a fixed ``POLL_SECONDS`` grid measured on the event
    loop's monotonic clock, so the time spent inserting does not push later
    batches back. A batch that overruns its slot skips the missed slots
    rather than firing several batches back to back.

    :param once: Insert a single batch and return instead of polling.
    :param seed: Seed for repeatable batches; random when None.
    :param retention_hours: Delete payments older than this; 0 keeps all.
    :param path: Database path; defaults to the shared resolution.
    """
    path = path or db_path()
    world = prepare_database(path)
    logger.info("loaded %d merchants", len(world.merchants))
    rng = random.Random(seed)
    engine = create_engine_for(path)
    loop = asyncio.get_running_loop()
    next_run = loop.time()
    try:
        for batch_number in itertools.count(1):
            batch = build_batch(world, rng)
            await insert_payments(engine, batch)
            total_cents = sum(row["amount_cents"] for row in batch)
            logger.info(
                "inserted %d payments ($%.2f, average $%.2f)",
                len(batch),
                total_cents / 100,
                total_cents / 100 / len(batch),
            )
            if retention_hours > 0 and batch_number % RETENTION_EVERY_BATCHES == 0:
                cutoff = int(time.time() - retention_hours * 3600)
                deleted = await delete_old_payments(engine, cutoff)
                if deleted:
                    logger.info(
                        "deleted %d payments older than %gh", deleted, retention_hours
                    )
            if once:
                return
            next_run += POLL_SECONDS
            now = loop.time()
            if next_run <= now:
                skipped = math.floor((now - next_run) / POLL_SECONDS) + 1
                logger.warning("batch overran its slot; skipping %d slot(s)", skipped)
                next_run += skipped * POLL_SECONDS
            await asyncio.sleep(next_run - now)
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--once", action="store_true", help="insert a single batch, then exit"
    )
    parser.add_argument(
        "--seed", type=int, default=None, help="seed for repeatable batches"
    )
    parser.add_argument(
        "--retention-hours",
        type=float,
        default=RETENTION_HOURS,
        help=f"delete payments older than this (default {RETENTION_HOURS:g}; 0 keeps all)",
    )
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    try:
        asyncio.run(
            run(once=args.once, seed=args.seed, retention_hours=args.retention_hours)
        )
    except KeyboardInterrupt:
        logger.info("stopped")


if __name__ == "__main__":
    main()
