"""The FastAPI app, its periodic generator task, and the command line."""

from __future__ import annotations

import asyncio
import sqlite3
import time
from typing import Any, cast

import api
import generator
import main
import pytest
import queries
from fastapi.testclient import TestClient
from heatmap_shared.schema import SCHEMA_HEAD
from sqlalchemy import text
from sqlalchemy.exc import OperationalError


def payment_count(path) -> int:
    connection = sqlite3.connect(path)
    try:
        return connection.execute("SELECT COUNT(*) FROM payments").fetchone()[0]
    finally:
        connection.close()


def wait_for_batch(client: TestClient, timeout: float = 10.0) -> dict:
    """Poll /health until the generator task has inserted a batch."""
    deadline = time.monotonic() + timeout
    while True:
        body = client.get("/api/v1/health").json()
        if body["generator"]["batches"] >= 1 or time.monotonic() > deadline:
            return body
        time.sleep(0.05)


def test_app_runs_the_generator_as_a_periodic_task(merchant_db):
    app = api.create_app(path=merchant_db, seed=1)
    with TestClient(app) as client:
        body = wait_for_batch(client)
        assert body["status"] == "ok"
        assert body["schema_revision"] == SCHEMA_HEAD
        assert body["merchants"] == 200
        assert body["latest_payment_at"] is not None
        status = body["generator"]
        assert status["enabled"] and status["running"]
        assert status["batches"] >= 1
        assert status["interval_seconds"] == generator.POLL_SECONDS
        assert generator.BATCH_MIN <= status["last_batch_size"] <= generator.BATCH_MAX
        task = app.state.backend.task
    # Leaving the client runs the shutdown: the task is cancelled.
    assert task.done()
    final = app.state.backend.generator.status
    assert final.running is False
    # Another batch may have landed after /health answered (one a second).
    assert payment_count(merchant_db) == final.payments >= status["payments"]


def test_api_only_does_not_generate(merchant_db):
    app = api.create_app(path=merchant_db, generate=False)
    with TestClient(app) as client:
        body = client.get("/api/v1/health").json()
    assert body["status"] == "ok"
    assert body["generator"]["enabled"] is False
    assert body["latest_payment_at"] is None
    assert payment_count(merchant_db) == 0


def test_openapi_lists_health(merchant_db):
    with TestClient(api.create_app(path=merchant_db, generate=False)) as client:
        schema = client.get("/openapi.json").json()
    assert "/api/v1/health" in schema["paths"]


def test_startup_refuses_an_unready_database(tmp_path, reference_db):
    unmigrated = tmp_path / "unmigrated.db"
    sqlite3.connect(unmigrated).close()
    with pytest.raises(generator.DatabaseNotReady, match="alembic upgrade head"):
        with TestClient(api.create_app(path=unmigrated, generate=False)):
            pass
    # The generator also needs merchants; the API alone does not.
    with pytest.raises(generator.DatabaseNotReady, match="init_merchants.py"):
        with TestClient(api.create_app(path=reference_db)):
            pass
    with TestClient(api.create_app(path=reference_db, generate=False)) as client:
        assert client.get("/api/v1/health").json()["merchants"] == 0


def test_read_engine_cannot_write(merchant_db):
    async def try_write():
        engine = queries.create_read_engine(merchant_db)
        try:
            async with engine.begin() as connection:
                await connection.execute(text("DELETE FROM merchants"))
        finally:
            await engine.dispose()

    with pytest.raises(OperationalError, match="readonly"):
        asyncio.run(try_write())


def test_periodic_task_survives_a_failed_batch(merchant_db):
    world = generator.prepare_database(merchant_db)

    async def scenario():
        engine = generator.create_engine_for(merchant_db)
        task_generator = generator.PaymentGenerator(
            engine, world, seed=1, interval=0.01
        )
        real_run_batch = task_generator.run_batch
        calls = 0

        async def flaky_run_batch(batch_number):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise sqlite3.OperationalError("database is locked")
            return await real_run_batch(batch_number)

        task_generator.run_batch = flaky_run_batch
        task = asyncio.create_task(task_generator.run_forever())
        try:
            for _ in range(500):
                await asyncio.sleep(0.01)
                if task_generator.status.batches >= 2:
                    break
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await engine.dispose()
        return task_generator.status

    status = asyncio.run(scenario())
    assert status.batches >= 2
    assert status.last_error == "OperationalError: database is locked"
    assert status.consecutive_errors == 0
    assert status.running is False


def test_periodic_task_skips_the_slots_an_overrunning_batch_missed(caplog):
    """A batch that runs past its slot skips the slots it missed: the next
    batch starts on the next free slot of the fixed grid, never back to
    back to catch up."""
    interval = 0.05
    # run_batch is replaced below, so the generator needs no engine or world.
    task_generator = generator.PaymentGenerator(
        cast(Any, None), cast(Any, None), interval=interval
    )
    starts: list[float] = []

    async def slow_run_batch(batch_number):
        starts.append(asyncio.get_running_loop().time())
        await asyncio.sleep(interval * 3.5)  # overruns into the 4th slot
        return 1

    task_generator.run_batch = slow_run_batch

    async def scenario():
        task = asyncio.create_task(task_generator.run_forever())
        try:
            for _ in range(200):
                await asyncio.sleep(0.01)
                if len(starts) >= 3:
                    break
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    with caplog.at_level("WARNING", logger=generator.logger.name):
        asyncio.run(scenario())

    assert len(starts) >= 3
    assert "batch overran its slot; skipping" in caplog.text
    gaps = [later - earlier for earlier, later in zip(starts, starts[1:])]
    for gap in gaps:
        # Not back to back: the batch takes 3.5 slots, the next one starts
        # on a slot boundary after it (4 slots later, given some jitter).
        assert gap >= interval * 3.5
        slots = gap / interval
        assert abs(slots - round(slots)) < 0.4, gaps
    # Cancelling may cut the last batch short; every other one finished.
    assert task_generator.status.batches >= len(starts) - 1


def test_cli_once_inserts_one_batch(merchant_db, monkeypatch):
    monkeypatch.setenv("HEATMAP_DATA_DB", str(merchant_db))
    main.main(["--once", "--seed", "2"])
    assert generator.BATCH_MIN <= payment_count(merchant_db) <= generator.BATCH_MAX


def test_cli_exits_with_instructions(tmp_path, monkeypatch):
    monkeypatch.setenv("HEATMAP_DATA_DB", str(tmp_path / "missing.db"))
    with pytest.raises(SystemExit, match="alembic upgrade head"):
        main.main([])
    with pytest.raises(SystemExit):
        main.main(["--once", "--api-only"])  # mutually exclusive


def test_cli_backfill_refuses_while_a_backend_runs(merchant_db, monkeypatch):
    monkeypatch.setenv("HEATMAP_DATA_DB", str(merchant_db))
    monkeypatch.setattr(main, "in_container", lambda: False)
    monkeypatch.setattr(main, "backend_running", lambda port: True)
    with pytest.raises(SystemExit, match="docker compose exec backend"):
        main.main(["--backfill", "5"])
    assert payment_count(merchant_db) == 0
    # Inside the container, the same backend is no reason to stop.
    monkeypatch.setattr(main, "in_container", lambda: True)
    main.main(["--backfill", "1", "--seed", "1"])
    assert payment_count(merchant_db) > 0


def test_backend_running_is_false_on_a_free_port():
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    assert not main.backend_running(port)
