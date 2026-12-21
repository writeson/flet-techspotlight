"""The payments generator: batch sizes, amounts, weighting and inserts."""

from __future__ import annotations

import asyncio
import math
import random
import sqlite3
from datetime import datetime, timedelta, timezone

import generator
import pytest
from sqlalchemy.exc import IntegrityError


@pytest.fixture
def world(merchant_db):
    connection = sqlite3.connect(merchant_db)
    try:
        return generator.load_world(connection)
    finally:
        connection.close()


def test_batch_size_stays_in_range_all_day(world):
    rng = random.Random(0)
    start = datetime(2026, 6, 1, tzinfo=timezone.utc)
    sizes = [
        generator.batch_size(
            rng, world.zone_population, start + timedelta(minutes=15 * i)
        )
        for i in range(96 * 3)
    ]
    assert all(generator.BATCH_MIN <= size <= generator.BATCH_MAX for size in sizes)
    # Busier in the US afternoon (18:00 UTC) than overnight (08:00 UTC).
    assert generator.national_activity(
        world.zone_population, start.replace(hour=18)
    ) > generator.national_activity(world.zone_population, start.replace(hour=8))


def test_amount_distribution():
    rng = random.Random(0)
    amounts = [generator.draw_amount_cents(rng) for _ in range(100_000)]
    assert all(isinstance(a, int) for a in amounts)
    assert min(amounts) >= generator.AMOUNT_MIN_CENTS
    assert max(amounts) <= generator.AMOUNT_MAX_CENTS
    assert 1000 <= sum(amounts) / len(amounts) <= 5000
    assert sum(1000 <= a <= 5000 for a in amounts) / len(amounts) >= 0.80
    assert max(amounts) > 100_000  # the long tail is reachable


def test_dense_merchants_get_more_payments():
    # Same activity and time zone; density 0.5 vs 90 000 per sq mi, relative
    # to a median of 900.
    sparse = generator.MerchantInfo(
        1, "82190", "WY", "Wyoming", "MT", base_weight=(0.5 / 900) ** generator.BETA
    )
    dense = generator.MerchantInfo(
        2, "10002", "NY", "New York", "MT", base_weight=(90_000 / 900) ** generator.BETA
    )
    world = generator.World([sparse, dense], {"MT": 1})
    rows = generator.build_batch(world, random.Random(0), size=5000)
    counts = {1: 0, 2: 0}
    for row in rows:
        counts[row["merchant_id"]] += 1
    assert counts[2] > 50 * counts[1]


def test_batch_rows_match_their_merchant(world):
    now = datetime(2026, 6, 1, 18, tzinfo=timezone.utc)
    rows = generator.build_batch(world, random.Random(0), now=now)
    by_id = {m.id: m for m in world.merchants}
    end = int(now.timestamp())
    assert generator.BATCH_MIN <= len(rows) <= generator.BATCH_MAX
    for row in rows:
        merchant = by_id[row["merchant_id"]]
        assert (row["zipcode"], row["state"], row["state_name"]) == (
            merchant.zipcode,
            merchant.state,
            merchant.state_name,
        )
        assert end - generator.POLL_SECONDS <= row["created_at"] <= end


def test_same_seed_same_batch(world):
    now = datetime(2026, 6, 1, 18, tzinfo=timezone.utc)
    first = generator.build_batch(world, random.Random(5), now=now)
    assert first == generator.build_batch(world, random.Random(5), now=now)


def test_run_once_inserts_a_consistent_batch(merchant_db):
    asyncio.run(generator.run(merchant_db, once=True, seed=3))
    connection = sqlite3.connect(merchant_db)
    try:
        count, mismatched = connection.execute(
            "SELECT COUNT(*), SUM(p.zipcode != m.zipcode OR p.state != m.state) "
            "FROM payments AS p JOIN merchants AS m ON m.id = p.merchant_id"
        ).fetchone()
        assert generator.BATCH_MIN <= count <= generator.BATCH_MAX
        assert mismatched == 0
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    finally:
        connection.close()


def test_foreign_keys_are_enforced(merchant_db):
    async def insert_orphan():
        engine = generator.create_engine_for(merchant_db)
        try:
            await generator.insert_payments(
                engine,
                [
                    {
                        "created_at": 1,
                        "amount_cents": 1000,
                        "zipcode": "10001",
                        "state": "NY",
                        "state_name": "New York",
                        "merchant_id": 999_999,
                    }
                ],
            )
        finally:
            await engine.dispose()

    with pytest.raises(IntegrityError):
        asyncio.run(insert_orphan())


def test_retention_deletes_only_old_rows(merchant_db):
    connection = sqlite3.connect(merchant_db)
    connection.executemany(
        "INSERT INTO payments (created_at, amount_cents, zipcode, state, state_name, "
        "merchant_id) VALUES (?, 1000, '10001', 'NY', 'New York', 1)",
        [(100,), (200,), (300,)],
    )
    connection.commit()
    connection.close()

    async def purge():
        engine = generator.create_engine_for(merchant_db)
        try:
            return await generator.delete_old_payments(engine, cutoff=250)
        finally:
            await engine.dispose()

    assert asyncio.run(purge()) == 2
    connection = sqlite3.connect(merchant_db)
    try:
        assert connection.execute("SELECT created_at FROM payments").fetchall() == [
            (300,)
        ]
    finally:
        connection.close()


def test_startup_refuses_missing_schema_or_merchants(tmp_path, reference_db):
    missing = tmp_path / "missing.db"
    with pytest.raises(generator.DatabaseNotReady, match="alembic upgrade head"):
        generator.prepare_database(missing)
    unmigrated = tmp_path / "unmigrated.db"
    sqlite3.connect(unmigrated).close()
    with pytest.raises(generator.DatabaseNotReady, match="alembic upgrade head"):
        generator.prepare_database(unmigrated)
    with pytest.raises(generator.DatabaseNotReady, match="init_merchants.py"):
        generator.prepare_database(reference_db)


def test_created_at_spreads_evenly_over_the_loop_interval(world):
    """Timestamps go back up to the interval, evenly, from the exact time:
    back-to-back batches leave no gap and pile nothing on their boundary."""
    now = datetime(2026, 6, 1, 18, 0, 0, 500_000, tzinfo=timezone.utc)
    rows = generator.build_batch(
        world, random.Random(1), now=now, size=20_000, spread=4
    )
    end = now.timestamp()
    stamps = [row["created_at"] for row in rows]
    assert all(end - 4 - 1 < s <= end for s in stamps)
    # (end - 4, end] spans parts of 5 whole seconds: half of the first and
    # the last, all of the three between.
    counts = {s: stamps.count(s) for s in set(stamps)}
    first = int(end - 4)
    assert sorted(counts) == [first + i for i in range(5)]
    for second, expected in zip(sorted(counts), (0.5, 1, 1, 1, 0.5)):
        assert counts[second] == pytest.approx(5000 * expected, rel=0.1)


def test_backfill_fills_the_window_like_the_generator(merchant_db):
    now = datetime(2026, 6, 1, 18, 0, 0, tzinfo=timezone.utc)
    end = int(now.timestamp())
    total = asyncio.run(generator.backfill(merchant_db, 5, seed=2, now=now))
    connection = sqlite3.connect(merchant_db)
    try:
        count, first, last = connection.execute(
            "SELECT COUNT(*), MIN(created_at), MAX(created_at) FROM payments"
        ).fetchone()
        # 5 minutes but the last interval (the generator's next batch),
        # one batch per interval.
        skip = math.ceil(generator.POLL_SECONDS)
        batches = round((300 - skip) / generator.POLL_SECONDS)
        assert count == total
        assert batches * generator.BATCH_MIN <= count <= batches * generator.BATCH_MAX
        assert end - 300 <= first < end - 295 and end - skip - 5 < last < end - skip
        # Every 10 s gets its share: no batch-shaped gaps.
        per_slot = dict(
            connection.execute(
                "SELECT (created_at - ?) / 10, COUNT(*) FROM payments GROUP BY 1",
                (end - 300,),
            ).fetchall()
        )
        assert sorted(per_slot) == list(range(math.ceil((300 - skip) / 10)))
    finally:
        connection.close()
    # Again: the window is full, so nothing more.
    assert asyncio.run(generator.backfill(merchant_db, 5, seed=2, now=now)) == 0


def test_find_gaps():
    present = set(range(100, 110)) | {111} | set(range(115, 120))
    # 110 alone is chance; 112-114 is a gap; so are both ends.
    assert generator.find_gaps(present, 95, 125) == [
        (95, 100), (112, 115), (120, 125)
    ]  # fmt: skip
    assert generator.find_gaps(set(range(0, 10)), 0, 10) == []


def test_backfill_fills_only_the_gaps(merchant_db):
    now = datetime(2026, 6, 1, 18, 0, 0, tzinfo=timezone.utc)
    end = int(now.timestamp())
    # The generator ran for the middle minute only.
    middle = generator.build_batch(
        generator.prepare_database(merchant_db), random.Random(9),
        now=datetime.fromtimestamp(end - 120, timezone.utc), size=6000, spread=60,
    )  # fmt: skip
    asyncio.run(_insert(merchant_db, middle))
    total = asyncio.run(generator.backfill(merchant_db, 5, seed=4, now=now))
    connection = sqlite3.connect(merchant_db)
    try:
        in_middle = connection.execute(
            "SELECT COUNT(*) FROM payments WHERE created_at BETWEEN ? AND ?",
            (end - 180, end - 121),
        ).fetchone()[0]
        assert in_middle == len(middle)  # untouched
        per_slot = dict(
            connection.execute(
                "SELECT (created_at - ?) / 10, COUNT(*) FROM payments GROUP BY 1",
                (end - 300,),
            ).fetchall()
        )
        skip = math.ceil(generator.POLL_SECONDS)
        # Both sides filled.
        assert sorted(per_slot) == list(range(math.ceil((300 - skip) / 10)))
        # 4 of the 5 minutes, less the last interval: one batch per interval.
        batches = round((240 - skip) / generator.POLL_SECONDS)
        assert batches * generator.BATCH_MIN <= total <= batches * generator.BATCH_MAX
    finally:
        connection.close()


async def _insert(path, rows):
    engine = generator.create_engine_for(path)
    try:
        await generator.insert_payments(engine, rows)
    finally:
        await engine.dispose()


def test_merchant_weights_are_reused_within_a_minute(world):
    noon = datetime(2026, 6, 1, 17, 0, 5, tzinfo=timezone.utc)
    first = generator._cumulative_weights(world, noon)
    # A second later the zone factors are the same: the same list.
    assert generator._cumulative_weights(world, noon + timedelta(seconds=1)) is first
    later = generator._cumulative_weights(world, noon + timedelta(minutes=30))
    assert later is not first and later != first
    assert len(later) == len(world.merchants)


def test_retention_purge_runs_every_five_minutes_of_batches(merchant_db, monkeypatch):
    world = generator.prepare_database(merchant_db)
    purges: list[int] = []

    async def fake_purge(engine, cutoff):
        purges.append(cutoff)
        return 0

    monkeypatch.setattr(generator, "delete_old_payments", fake_purge)

    async def scenario(interval: float, batches: int) -> int:
        purges.clear()
        engine = generator.create_engine_for(merchant_db)
        try:
            task = generator.PaymentGenerator(engine, world, seed=1, interval=interval)
            for number in range(1, batches + 1):
                await task.run_batch(number)
        finally:
            await engine.dispose()
        return len(purges)

    every = round(generator.RETENTION_EVERY_SECONDS / generator.POLL_SECONDS)
    assert asyncio.run(scenario(generator.POLL_SECONDS, every - 1)) == 0
    assert asyncio.run(scenario(generator.POLL_SECONDS, every)) == 1
    # A slower generator purges after fewer batches: still every 5 minutes.
    assert asyncio.run(scenario(60.0, 5)) == 1
