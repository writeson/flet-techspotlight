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

Every data endpoint is read-only and cached in memory for
``CACHE_SECONDS`` per (endpoint, parameters), so any number of clients
polling together cost about one query per cache period.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Hashable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from heatmap_shared.db import db_path
from pydantic import AfterValidator
from sqlalchemy.ext.asyncio import AsyncEngine

import queries

from generator import (
    POLL_SECONDS,
    RETENTION_HOURS,
    PaymentGenerator,
    check_schema,
    create_engine_for,
    prepare_database,
)
from queries import create_read_engine, database_summary
from schemas import (
    Activity,
    Dashboard,
    GeneratorHealth,
    Health,
    Kpis,
    KpisResponse,
    MinutePoint,
    StateActivity,
    StateInfo,
    States,
    Timeseries,
    TopMerchant,
    TopMerchants,
)

logger = logging.getLogger("heatmap-api")

API_PREFIX = "/api/v1"

#: How long a response is reused for identical requests.
CACHE_SECONDS = 5.0
#: The per-minute series on the dashboard always covers this many minutes.
DASHBOARD_MINUTES = 60


class ResponseCache:
    """A small in-memory cache of computed responses, keyed by request.

    Concurrent requests for the same key share one computation, so a burst
    of clients still runs each query once.
    """

    def __init__(self, ttl: float, clock: Callable[[], float] = time.monotonic):
        self.ttl = ttl
        self.clock = clock
        self._entries: dict[Hashable, tuple[float, Any]] = {}
        self._locks: dict[Hashable, asyncio.Lock] = {}

    async def get(self, key: Hashable, compute: Callable[[], Awaitable[Any]]) -> Any:
        if self.ttl <= 0:
            return await compute()
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            entry = self._entries.get(key)
            if entry is not None and entry[0] > self.clock():
                return entry[1]
            value = await compute()
            self._entries[key] = (self.clock() + self.ttl, value)
            # Drop expired entries so the cache can't grow without bound.
            now = self.clock()
            for stale in [
                k for k, (expires, _) in self._entries.items() if expires <= now
            ]:
                self._entries.pop(stale, None)
                self._locks.pop(stale, None)
            return value


@dataclass
class Backend:
    """What the lifespan sets up, kept on ``app.state.backend``."""

    read_engine: AsyncEngine
    generator: PaymentGenerator | None = None
    task: asyncio.Task[None] | None = None
    cache: ResponseCache = field(default_factory=lambda: ResponseCache(CACHE_SECONDS))
    clock: Callable[[], float] = time.time
    state_abbrs: frozenset[str] = frozenset()

    async def valid_state(self, state: str | None) -> str | None:
        """Normalize ``state`` and check it against ``us_states``.

        :raises HTTPException: 422 for an unknown abbreviation.
        """
        if state is None or state == "":
            return None
        state = state.upper()
        if state not in self.state_abbrs:
            # Reference data may have been loaded after startup.
            self.state_abbrs = frozenset(
                row.abbr for row in await queries.list_states(self.read_engine)
            )
        if state not in self.state_abbrs:
            raise HTTPException(
                status_code=422,
                detail=[
                    {
                        "type": "value_error",
                        "loc": ["query", "state"],
                        "msg": f"unknown state {state!r}",
                        "input": state,
                    }
                ],
            )
        return state


def get_backend(request: Request) -> Backend:
    """The engines and generator task the lifespan set up."""
    return request.app.state.backend


BackendDep = Annotated[Backend, Depends(get_backend)]

router = APIRouter(prefix=API_PREFIX, tags=["heatmap"])


def _check_window(value: int) -> int:
    if value not in queries.WINDOWS:
        allowed = ", ".join(str(w) for w in queries.WINDOWS)
        raise ValueError(f"window must be one of {allowed}")
    return value


# An int checked against the allowed values, not Literal[300, 900, 3600]:
# query strings arrive as text, and Pydantic won't coerce "900" to an int
# literal.
Window = Annotated[
    int,
    AfterValidator(_check_window),
    Query(
        description="Time window in seconds: 300 (5 min), 900 (15 min) or 3600 (1 h)",
        json_schema_extra={"enum": list(queries.WINDOWS)},
    ),
]
StateParam = Annotated[
    str | None,
    Query(description="Two-letter state abbreviation; omit for the whole US"),
]
MetricParam = Annotated[
    Literal["count", "volume"],
    Query(description="Order top lists by payment count or by dollar volume"),
]
BrandParam = Annotated[
    str | None, Query(description="Only merchants of this brand, e.g. Aspen Dental")
]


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
        as_of=backend.clock(),
        schema_revision=summary.schema_revision,
        merchants=summary.merchants,
        latest_payment_at=summary.latest_payment_at,
        generator=generator_health,
    )


def _activity(rows: list[queries.ActivityRow]) -> list[StateActivity]:
    return [StateActivity(**asdict(row)) for row in rows]


def _merchants(rows: list[queries.MerchantRow]) -> list[TopMerchant]:
    return [TopMerchant(**asdict(row)) for row in rows]


def _points(rows: list[queries.MinuteRow]) -> list[MinutePoint]:
    return [MinutePoint(**asdict(row)) for row in rows]


@router.get("/states")
async def states(backend: BackendDep) -> States:
    """The 50 states and DC."""

    async def compute() -> States:
        rows = await queries.list_states(backend.read_engine)
        return States(
            as_of=backend.clock(), states=[StateInfo(**asdict(r)) for r in rows]
        )

    return await backend.cache.get(("states",), compute)


@router.get("/activity/states")
async def activity_states(backend: BackendDep, window: Window = 900) -> Activity:
    """Payment count and volume per state in the window."""

    async def compute() -> Activity:
        now = backend.clock()
        rows = await queries.state_activity(backend.read_engine, int(now) - window)
        return Activity(as_of=now, window=window, states=_activity(rows))

    return await backend.cache.get(("activity", window), compute)


@router.get("/kpis")
async def kpis(
    backend: BackendDep, window: Window = 900, state: StateParam = None
) -> KpisResponse:
    """Totals in the window for one state or the US."""
    state = await backend.valid_state(state)

    async def compute() -> KpisResponse:
        now = backend.clock()
        row = await queries.kpis(backend.read_engine, int(now) - window, window, state)
        return KpisResponse(as_of=now, window=window, state=state, **asdict(row))

    return await backend.cache.get(("kpis", window, state), compute)


@router.get("/timeseries")
async def timeseries(
    backend: BackendDep,
    minutes: Annotated[int, Query(ge=1, le=1440)] = DASHBOARD_MINUTES,
    state: StateParam = None,
) -> Timeseries:
    """Per-minute totals, oldest first, including empty minutes."""
    state = await backend.valid_state(state)

    async def compute() -> Timeseries:
        now = backend.clock()
        rows = await queries.timeseries(backend.read_engine, int(now), minutes, state)
        return Timeseries(as_of=now, minutes=minutes, state=state, points=_points(rows))

    return await backend.cache.get(("timeseries", minutes, state), compute)


@router.get("/merchants/top")
async def merchants_top(
    backend: BackendDep,
    window: Window = 900,
    state: StateParam = None,
    n: Annotated[int, Query(ge=1, le=100)] = 10,
    brand: BrandParam = None,
    metric: MetricParam = "count",
) -> TopMerchants:
    """The busiest merchants in the window."""
    state = await backend.valid_state(state)

    async def compute() -> TopMerchants:
        now = backend.clock()
        rows = await queries.top_merchants(
            backend.read_engine,
            int(now) - window,
            state=state,
            n=n,
            brand=brand,
            metric=metric,
        )
        return TopMerchants(
            as_of=now,
            window=window,
            state=state,
            brand=brand,
            merchants=_merchants(rows),
        )

    return await backend.cache.get(
        ("merchants", window, state, n, brand, metric), compute
    )


@router.get("/dashboard")
async def dashboard(
    backend: BackendDep,
    window: Window = 900,
    state: StateParam = None,
    top: Annotated[int, Query(ge=1, le=50)] = 10,
    brand: BrandParam = None,
    metric: MetricParam = "count",
) -> Dashboard:
    """Everything one app refresh needs, in one round trip.

    ``states`` always covers the whole country, so the map stays colored;
    ``kpis``, ``timeseries`` and ``top_merchants`` follow ``state``.
    """
    state = await backend.valid_state(state)

    async def compute() -> Dashboard:
        now = backend.clock()
        since = int(now) - window
        engine = backend.read_engine
        activity = await queries.state_activity(engine, since)
        totals = await queries.kpis(engine, since, window, state)
        series = await queries.timeseries(engine, int(now), DASHBOARD_MINUTES, state)
        merchants = await queries.top_merchants(
            engine, since, state=state, n=top, brand=brand, metric=metric
        )
        return Dashboard(
            as_of=now,
            window=window,
            state=state,
            metric=metric,
            latest_payment_at=await queries.latest_payment_at(engine),
            states=_activity(activity),
            kpis=Kpis(**asdict(totals)),
            timeseries=_points(series),
            top_merchants=_merchants(merchants),
        )

    return await backend.cache.get(
        ("dashboard", window, state, top, brand, metric), compute
    )


def create_app(
    *,
    path: Path | None = None,
    generate: bool = True,
    seed: int | None = None,
    retention_hours: float = RETENTION_HOURS,
    interval: float = POLL_SECONDS,
    cache_seconds: float = CACHE_SECONDS,
    clock: Callable[[], float] = time.time,
    cors_origins: list[str] | None = None,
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
    :param cache_seconds: How long responses are reused; 0 disables caching.
    :param clock: Source of "now" for the time windows (tests freeze it).
    :param cors_origins: Browser origins allowed to call the API (only a
        static web build needs this); none by default.
    """

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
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
        backend = Backend(
            read_engine=create_read_engine(database),
            generator=generator,
            cache=ResponseCache(cache_seconds),
            clock=clock,
        )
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
    if cors_origins:
        app.add_middleware(
            CORSMiddleware, allow_origins=cors_origins, allow_methods=["GET"]
        )
    app.include_router(router)
    return app


#: For ``uvicorn api:app``, with the defaults.
app = create_app()
