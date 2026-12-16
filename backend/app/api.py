"""The FastAPI application: the REST API, with the payments generator
running as a periodic task inside the same process.

The app's lifespan checks the database, starts
``PaymentGenerator.run_forever`` as an asyncio task, and on shutdown
cancels it and closes the database engines. Run it with ``main.py`` (see
its ``--help``), or directly with uvicorn:

    cd backend/app
    uv run uvicorn api:app

Use **one worker only**: every worker process would start its own
generator and insert its own batches.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Request
from heatmap_shared.db import db_path
from sqlalchemy.ext.asyncio import AsyncEngine

from generator import (
    POLL_SECONDS,
    RETENTION_HOURS,
    PaymentGenerator,
    check_schema,
    create_engine_for,
    prepare_database,
)
from queries import create_read_engine, database_summary
from schemas import GeneratorHealth, Health

logger = logging.getLogger("heatmap-api")

API_PREFIX = "/api/v1"


@dataclass
class Backend:
    """What the lifespan sets up, kept on ``app.state.backend``."""

    read_engine: AsyncEngine
    generator: PaymentGenerator | None = None
    task: asyncio.Task[None] | None = None


def get_backend(request: Request) -> Backend:
    """The engines and generator task the lifespan set up."""
    return request.app.state.backend


BackendDep = Annotated[Backend, Depends(get_backend)]

router = APIRouter(prefix=API_PREFIX, tags=["heatmap"])


@router.get("/health")
async def health(backend: BackendDep) -> Health:
    """Report the database and the generator task."""
    summary = await database_summary(backend.read_engine)
    generator = backend.generator
    if generator is None:
        generator_health = GeneratorHealth(
            enabled=False,
            running=False,
            interval_seconds=None,
            batches=0,
            payments=0,
            last_batch_at=None,
            last_batch_size=None,
            last_error=None,
            consecutive_errors=0,
        )
        ok = True
    else:
        status = generator.status
        generator_health = GeneratorHealth(
            enabled=True, interval_seconds=generator.interval, **asdict(status)
        )
        ok = status.running and status.consecutive_errors == 0
    return Health(
        status="ok" if ok else "degraded",
        as_of=time.time(),
        schema_revision=summary.schema_revision,
        merchants=summary.merchants,
        latest_payment_at=summary.latest_payment_at,
        generator=generator_health,
    )


def create_app(
    *,
    path: Path | None = None,
    generate: bool = True,
    seed: int | None = None,
    retention_hours: float = RETENTION_HOURS,
    interval: float = POLL_SECONDS,
) -> FastAPI:
    """Build the FastAPI app.

    Nothing touches the database until the app starts.

    :param path: Database path; defaults to the shared resolution
        (``HEATMAP_DATA_DB`` or ``database/heatmap_data.db``).
    :param generate: Run the payments generator as a periodic task. False
        serves the API only, for example against a copy of the database.
    :param seed: Seed for repeatable batches; random when None.
    :param retention_hours: Delete payments older than this; 0 keeps all.
    :param interval: Seconds between batches.
    """

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        database = path or db_path()
        write_engine: AsyncEngine | None = None
        if generate:
            world = prepare_database(database)
            logger.info("loaded %d merchants", len(world.merchants))
            write_engine = create_engine_for(database)
            generator = PaymentGenerator(
                write_engine,
                world,
                seed=seed,
                retention_hours=retention_hours,
                interval=interval,
            )
        else:
            check_schema(database)
            generator = None
        backend = Backend(read_engine=create_read_engine(database), generator=generator)
        if generator is not None:
            backend.task = asyncio.create_task(
                generator.run_forever(), name="payments-generator"
            )
        app.state.backend = backend
        try:
            yield
        finally:
            if backend.task is not None:
                backend.task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await backend.task
                logger.info("generator stopped")
            await backend.read_engine.dispose()
            if write_engine is not None:
                await write_engine.dispose()

    app = FastAPI(
        title="Payments heatmap API",
        version="0.1.0",
        description="Read-only data for the flet-techspotlight payments "
        "heatmap. The same process runs the payments generator.",
        lifespan=lifespan,
    )
    app.include_router(router)
    return app


#: For ``uvicorn api:app``, with the defaults.
app = create_app()
