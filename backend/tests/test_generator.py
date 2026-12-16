"""The payments generator: batch sizes, amounts, weighting and inserts."""

from __future__ import annotations

import asyncio
import random
import sqlite3
from datetime import datetime, timedelta, timezone

import main
import pytest
from init_merchants import generate_merchants, insert_merchants, load_states, load_zctas
from sqlalchemy.exc import IntegrityError


@pytest.fixture
def merchant_db(reference_db):
    connection = sqlite3.connect(reference_db)
    rows = generate_merchants(
        load_zctas(connection), load_states(connection), count=200, aspen=30, seed=1
    )
    insert_merchants(connection, rows, replace=False)
    connection.commit()
    connection.close()
    return reference_db


@pytest.fixture
def world(merchant_db):
    connection = sqlite3.connect(merchant_db)
    try:
        return main.load_world(connection)
    finally:
        connection.close()


def test_batch_size_stays_in_range_all_day(world):
    rng = random.Random(0)
    start = datetime(2026, 6, 1, tzinfo=timezone.utc)
    sizes = [
        main.batch_size(rng, world.zone_population, start + timedelta(minutes=15 * i))
        for i in range(96 * 3)
    ]
    assert all(main.BATCH_MIN <= size <= main.BATCH_MAX for size in sizes)
    # Busier in the US afternoon (18:00 UTC) than overnight (08:00 UTC).
    assert main.national_activity(
        world.zone_population, start.replace(hour=18)
    ) > main.national_activity(world.zone_population, start.replace(hour=8))


def test_amount_distribution():
    rng = random.Random(0)
    amounts = [main.draw_amount_cents(rng) for _ in range(100_000)]
    assert all(isinstance(a, int) for a in amounts)
    assert min(amounts) >= main.AMOUNT_MIN_CENTS
    assert max(amounts) <= main.AMOUNT_MAX_CENTS
    assert 1000 <= sum(amounts) / len(amounts) <= 5000
    assert sum(1000 <= a <= 5000 for a in amounts) / len(amounts) >= 0.80
    assert max(amounts) > 100_000  # the long tail is reachable


def test_dense_merchants_get_more_payments():
    # Same activity and time zone; density 0.5 vs 90 000 per sq mi, relative
    # to a median of 900.
    sparse = main.MerchantInfo(
        1, "82190", "WY", "Wyoming", "MT", base_weight=(0.5 / 900) ** main.BETA
    )
    dense = main.MerchantInfo(
        2, "10002", "NY", "New York", "MT", base_weight=(90_000 / 900) ** main.BETA
    )
    world = main.World([sparse, dense], {"MT": 1})
    rows = main.build_batch(world, random.Random(0), size=5000)
    counts = {1: 0, 2: 0}
    for row in rows:
        counts[row["merchant_id"]] += 1
    assert counts[2] > 50 * counts[1]


def test_batch_rows_match_their_merchant(world):
    now = datetime(2026, 6, 1, 18, tzinfo=timezone.utc)
    rows = main.build_batch(world, random.Random(0), now=now)
    by_id = {m.id: m for m in world.merchants}
    end = int(now.timestamp())
    assert main.BATCH_MIN <= len(rows) <= main.BATCH_MAX
    for row in rows:
        merchant = by_id[row["merchant_id"]]
        assert (row["zipcode"], row["state"], row["state_name"]) == (
            merchant.zipcode,
            merchant.state,
            merchant.state_name,
        )
        assert end - main.WINDOW_SECONDS <= row["created_at"] <= end


def test_same_seed_same_batch(world):
    now = datetime(2026, 6, 1, 18, tzinfo=timezone.utc)
    first = main.build_batch(world, random.Random(5), now=now)
    assert first == main.build_batch(world, random.Random(5), now=now)


def test_run_once_inserts_a_consistent_batch(merchant_db):
    asyncio.run(main.run(once=True, seed=3, path=merchant_db))
    connection = sqlite3.connect(merchant_db)
    try:
        count, mismatched = connection.execute(
            "SELECT COUNT(*), SUM(p.zipcode != m.zipcode OR p.state != m.state) "
            "FROM payments AS p JOIN merchants AS m ON m.id = p.merchant_id"
        ).fetchone()
        assert main.BATCH_MIN <= count <= main.BATCH_MAX
        assert mismatched == 0
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    finally:
        connection.close()


def test_foreign_keys_are_enforced(merchant_db):
    async def insert_orphan():
        engine = main.create_engine_for(merchant_db)
        try:
            await main.insert_payments(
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
        engine = main.create_engine_for(merchant_db)
        try:
            return await main.delete_old_payments(engine, cutoff=250)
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
    with pytest.raises(SystemExit, match="alembic upgrade head"):
        main.prepare_database(missing)
    unmigrated = tmp_path / "unmigrated.db"
    sqlite3.connect(unmigrated).close()
    with pytest.raises(SystemExit, match="alembic upgrade head"):
        main.prepare_database(unmigrated)
    with pytest.raises(SystemExit, match="init_merchants.py"):
        main.prepare_database(reference_db)
