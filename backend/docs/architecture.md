# Backend architecture

The backend is one Python process: a FastAPI app served by uvicorn, with
the payments generator running inside it as a periodic asyncio task. It
owns a single SQLite database, writes synthetic payments into it, and
serves read-only aggregates of them over a REST API to the Flet app
([frontend architecture](../../frontend/docs/architecture.md)).

Related documents: [database design](../../docs/database-design.md) (schema
and generator specification) and the original
[backend implementation plan](../../docs/backend-implementation-plan.md).

## Contents

- [Overview](#overview)
- [Projects and modules](#projects-and-modules)
- [Process and startup](#process-and-startup)
- [The database](#the-database)
- [The payments generator](#the-payments-generator)
- [The REST API](#the-rest-api)
- [Backfill](#backfill)
- [Reference data and tools](#reference-data-and-tools)
- [Running in Docker](#running-in-docker)
- [Testing](#testing)
- [Design decisions and constraints](#design-decisions-and-constraints)

## Overview

```mermaid
flowchart LR
    subgraph proc["backend process (backend/app/main.py)"]
        gen["PaymentGenerator.run_forever<br/>(asyncio task, every 1 s)"]
        api["FastAPI app<br/>/api/v1/*"]
        cache["ResponseCache<br/>(5 s per request)"]
        api --> cache
    end
    db[("database/heatmap_data.db<br/>SQLite, WAL mode")]
    gen -- "write engine<br/>INSERT batches, DELETE old" --> db
    cache -- "read engine<br/>mode=ro" --> db
    app["Flet app"] -- "GET /api/v1/dashboard<br/>every 5 s" --> api
    tools["backend/tools<br/>census loaders, merchants"] -- "one-off loads" --> db
    mig["backend/migrations<br/>Alembic"] -- "schema" --> db
```

- **One writer, many readers.** The generator is the only process that
  writes payments; the API reads through a separate engine that opens the
  file read-only. SQLite's WAL mode lets the reads run while a batch is
  being written.
- **Everything the app sees comes through the API.** The app never opens
  the database; that is also why it can run on phones and in a browser.

## Projects and modules

The backend spans four uv workspace members plus the shared library:

| Member | What it holds |
|---|---|
| `backend/app` | The running backend. `main.py` (command line), `api.py` (FastAPI app, routes, cache, lifespan), `generator.py` (batch building, the periodic task, retention, backfill), `queries.py` (the API's read-only SQL), `schemas.py` (Pydantic response models: the JSON contract) |
| `backend/migrations` | Alembic: `env.py`, `versions/0001`…`0005` |
| `backend/tools` | Census reference-data loaders, the merchant generator, the map geometry exporter, the dependency audit |
| `backend/tests` | pytest suite for all of the above |
| `shared` | `heatmap_shared`: `db.py` (database location), `models.py` (SQLModel models for every Alembic-managed table), `schema.py` (`SCHEMA_HEAD` and the startup check), `spatialite.py` (extension loading) |

`backend/app` is a script directory with flat modules (`import queries`,
not a package). `shared` is the only installable package, and only the
backend members depend on it.

## Process and startup

`main.py` picks a mode:

| Command | What runs |
|---|---|
| `main.py` | API and generator (the default) |
| `main.py --api-only` | API only, nothing written |
| `main.py --no-api` | generator only, no HTTP server |
| `main.py --once` | one batch, then exit |
| `main.py --backfill MINUTES` | fill gaps in the last `MINUTES`, then exit ([Backfill](#backfill)) |

Other options: `--host`/`--port` (default `127.0.0.1:8000`), `--seed` for
repeatable batches, `--retention-hours` (default 24, 0 keeps everything)
and `--cors-origin` (only a static web build needs it).

For the default mode, `main.py` checks the database first (for a plain
error message instead of a startup traceback), then hands
`create_app()` to uvicorn with **one worker**. The app's **lifespan** does
the real setup:

1. `prepare_database()`: checks the schema revision against
   `SCHEMA_HEAD`, switches the file to WAL mode, and loads the merchants
   and per-time-zone populations into memory (the generator's `World`).
2. Creates the write engine and the `PaymentGenerator`, and the read-only
   engine for the API.
3. Starts `generator.run_forever()` as an asyncio task.
4. On shutdown: cancels the task (an insert in progress rolls back) and
   disposes of both engines.

The database location comes from `heatmap_shared.db.db_path()`:
`HEATMAP_DATA_DB` if set, otherwise `<repo root>/database/heatmap_data.db`
(the repo root is found by walking up to `uv.lock` or `.git`).

## The database

SQLite, at `database/heatmap_data.db` (git-ignored; a fresh clone has no
database and must build one: see the README). Full schema:
[database design](../../docs/database-design.md).

| Table | Rows | Role |
|---|---|---|
| `payments` | ~6–8 M (24 h at 70–100/s) | `created_at` (Unix seconds), `amount_cents`, `zipcode`, `state`, `state_name`, `merchant_id` |
| `merchants` | 40,000 | synthetic medical practices, at least one in every populated zip code; 600 Aspen Dental locations; `activity_weight` (practice size) |
| `zcta_population`, `zcta_density` | ~33,500 (33,499 populated) | 2020 census population, land area, density per zip code (ZCTA) |
| `zcta_state_mapping`, `us_states` | | zip-to-state mapping, state names and FIPS codes |
| `us_state_boundaries`, `zcta_boundaries` | 56 / 33,791 | SpatiaLite polygons with spatial indexes (states include DC and the territories) |

- **Schema management.** Alembic migrations in `backend/migrations` own
  every table except the SpatiaLite ones, which the boundary loaders own.
  The SQLModel models in `shared` describe the same schema; `backend/tests`
  fails if the models, the migrations and `SCHEMA_HEAD` disagree. The
  backend refuses to start against a database that isn't at
  `SCHEMA_HEAD`.
- **Indexes.** `idx_payments_window` (`created_at, state, amount_cents,
  merchant_id`, migration 0005) covers the API's time-window aggregate, so
  it never touches the table itself. `queries.window_totals` forces it with
  `INDEXED BY`, because SQLite otherwise prefers the `merchant_id` index
  for the `GROUP BY` and scans 24 hours of rows.
- **Connections.** The writer sets `PRAGMA foreign_keys=ON` per
  connection; the reader opens `file:...?mode=ro` with
  `busy_timeout=5000`.

## The payments generator

`generator.py`, `PaymentGenerator.run_forever()`:

```mermaid
sequenceDiagram
    participant Loop as run_forever (asyncio task)
    participant Build as build_batch
    participant DB as SQLite (write engine)
    loop every 1 s on a fixed grid
        Loop->>Build: world, rng, now, spread = interval
        Build-->>Loop: 70-100 payment rows
        Loop->>DB: INSERT (one executemany, one transaction)
        opt every 300th batch (5 min)
            Loop->>DB: DELETE payments older than 24 h, 50,000 rows per transaction
        end
    end
```

**Each batch** (`build_batch`):

- **Size**: 70–100 rows a second, following national
  business-hours activity: smallest overnight, largest mid-day across the
  US, with ±10% random spread.
- **Merchant**: chosen with weight `activity_weight × density_factor ×
  zone_activity`. `density_factor` is `(zip density / median density)^0.5`.
  `zone_activity` is a bell curve over 9–5 local time (peak 1 pm, σ 2.5 h,
  5% floor) in the merchant's state's time zone, so the wave of activity
  follows the clock across the country. Each payment copies its
  merchant's zip code and state.
- **Amount**: whole cents, 1000–200000: 98% lognormal around 2500 (σ 0.6),
  2% log-uniform tail from 5000, redrawn when out of range. About 85% fall
  between $10 and $50.
- **Timestamp**: the current time minus a random offset of up to the loop
  interval, drawn per payment from the unrounded time, then truncated to
  whole seconds. Consecutive batches cover back-to-back stretches with no
  gap, overlap or pile-up at the boundaries, so payments look independent
  of the loop.

**Scheduling.** Batches run on a fixed grid measured on the event loop's
monotonic clock, so insert time doesn't push later batches back. A batch
that overruns its slot skips the missed slots instead of firing several
back to back. A failed batch is logged and recorded (`/health` shows
`last_error` and `consecutive_errors`), and the next slot runs as usual.
Batches are small and run every second, so totals grow smoothly and each
of the app's 5-second refreshes finds new payments. Merchant weights
depend on the zone factors, which change once a minute, so a batch reuses
the previous one's 40,000 cumulative weights (`_cumulative_weights`).
Each batch is logged at DEBUG; INFO gets a one-line summary a minute.

**Retention.** Every 5 minutes' worth of batches (`RETENTION_EVERY_SECONDS`;
the 300th at one a second) deletes payments older than
`--retention-hours` (24) in chunks of 50,000 rows, each its own
transaction, to keep write locks short. Normally that is a few minutes'
worth of rows. After the backend has been stopped for a long time, the
first purge can delete millions of rows and holds up the generator for
several minutes; `--backfill` fills the hole afterwards.

## The REST API

`api.py` (routes, cache), `queries.py` (SQL), `schemas.py` (response
models). All routes are `GET`, under `/api/v1`, read-only. OpenAPI docs
are at `/docs`.

| Endpoint | Returns |
|---|---|
| `/health` | status, schema revision, merchant count, newest payment, generator status (batches, payments, last batch, last error) |
| `/states` | state names and abbreviations |
| `/dashboard` | everything one app refresh needs (below) |
| `/activity/states`, `/activity/zips` | per-state / per-zip totals for a window |
| `/kpis`, `/timeseries`, `/merchants/top` | the dashboard's parts on their own |

Common parameters: `window` (300, 900 or 3600 seconds), `state` (an
abbreviation, checked against `us_states`; unknown ones get a 422),
`metric` (`count` or `volume`), `top`, `brand`.

**`/dashboard`** is the endpoint the app polls. In one round trip:

- `states`: count, volume and population for every state, always the
  whole country so the map stays colored;
- `prefixes`: count, volume and population for every 3-digit zip area
  (zip codes grouped by their first three digits, about 890 rows, about
  60 KB before gzip), also always the whole country: the map's country
  view colors them, and the app works out their color scale itself.
  Populations are the sum over each prefix's census ZCTAs;
- `zips`: rows only for the states in `zip_states` (the ones the map
  draws). All of them would be tens of thousands of rows (1.6 MB);
- `zip_scales`: the color-scale range (low, high, capped) over **every**
  zip code in the country, for count, volume and both per-100k rates, so
  the app colors the zip codes it has on the national scale.
  `PER_CAPITA`, `MIN_POPULATION` and `CAP_QUANTILE` here must match the
  app's `models.py`/`colors.py`;
- `kpis`, `timeseries` (per minute, last 60 minutes) and `top_merchants`,
  following `state`;
- `as_of`, `latest_payment_at`.

**How a dashboard is computed.** One query reads per-merchant totals for
the window from the covering index (`queries.window_totals`). States, 3-digit areas, zip
codes, KPIs and top merchants are then summed in Python from those totals
and the merchant directory (read once and cached on the `Backend`, reread
if an unknown merchant shows up). Census populations are likewise read
once. With 40,000 merchants this is much cheaper than SQL joins per
aggregate.

**Caching.** `ResponseCache` keeps each computed response for 5 seconds,
keyed by endpoint and parameters. Concurrent requests for the same key
share one computation (a per-key lock), so any number of polling clients
cost about one query per key every 5 seconds. Expired entries are dropped
on each write.

**Middleware.** GZip for responses over 1 KB (zip lists compress several
times). CORS only when `--cors-origin` is given.

**The contract.** `schemas.py` is the JSON contract the app parses.
`backend/tests/test_api_endpoints.py` writes real responses (fixed seed,
frozen clock) to `frontend/tests/fixtures/api/` and fails when they are
stale, so a contract change shows up in both test suites. Regenerate with
`UPDATE_API_FIXTURES=1 uv run pytest test_api_endpoints.py`.

## Backfill

`main.py --backfill MINUTES` (`generator.backfill`) inserts the payments
the generator would have made over the last `MINUTES` wherever it made
none, then exits:

1. Reads the distinct seconds that already have payments in the window.
2. `find_gaps`: every run of 2 or more empty seconds is a gap (at 70–100
   payments a second, a lone empty second is chance). The last second
   (one loop interval) is left out: a running generator's next batch is about to fill them.
3. Fills each gap with one batch per second (the loop interval), each built for its own
   moment (`build_batch(now=moment)`), so batch size and merchant mix
   follow the time of day as if the generator had been running.

It never doubles anything up, so it is safe to rerun or to run beside the
generator. On the host it refuses to run while a backend answers on its
port (see [Running in Docker](#running-in-docker)).

## Reference data and tools

`backend/tools`, run once to build a database (order and commands: the
README):

- `load_state_boundaries.py`, `load_zcta_boundaries.py`: Census 2020
  shapefiles into SpatiaLite tables with spatial indexes.
- `init_reference_tables.py` (and `init_zcta_population.py`): zip-to-state
  mapping, populations, land area and density.
- `init_merchants.py`: the 40,000 merchants (`--replace` regenerates them,
  which deletes every payment).
- `export_map_geometry.py`: writes the app's bundled outlines,
  `frontend/app/assets/geo/us_states.json`, `us_zips.json.gz` (only the
  merchants' zip codes; rerun after reloading merchants) and
  `us_zip3.json.gz` (those zip codes unioned by 3-digit prefix, each area
  assigned to the state most of its zip codes are in and named after its
  most populous zip code's city; `--only prefixes` rebuilds just this one).
  `coverage.py` simplifies shared borders once, so neighboring zip codes
  and areas never overlap.
- `verify_zcta_population.py`: data checks against the real database.
- `audit_dependencies.sh`: pip-audit over every project's locked
  dependencies (a pre-commit hook when dependencies change).

The census source files live in `database/data_src/` (git-ignored).
SpatiaLite (`brew install libspatialite`) is needed only for the spatial
lookups; everything else works without it.

## Running in Docker

`docker-compose.yml` runs the backend (target `backend` of the root
`Dockerfile`) with `./database` mounted at `/data`. Its entrypoint runs
`alembic upgrade head`, then `main.py --host 0.0.0.0`. The health check
calls `/api/v1/health`. The API is published on `127.0.0.1:8000`, so every
client (desktop, simulators, emulator) works against it unchanged.

**Never write the mounted database from the host while the container
runs.** SQLite's file locks and WAL's shared memory don't work across
Docker Desktop's file sharing, so a host writer beside the container
corrupts the file. Run one-off writers inside the container:

```bash
docker compose exec backend python backend/app/main.py --backfill 60
```

## Testing

`cd backend/tests && uv run pytest` (no census data or real database
needed):

- `conftest.py` builds a temporary database with the real migrations and
  a 14-zip-code fixture data set.
- Generator: batch sizes, merchant weighting, timestamps, retention,
  backfill and gap finding, the periodic task surviving a failed batch.
- API: every endpoint against direct SQL, 422s, the cache, read-only
  access, CORS, the command line (including the backfill guard), and the
  contract fixtures.
- Migrations: upgrade from empty, `alembic check` clean, `SCHEMA_HEAD` in
  step.

`-p no:asyncio` is set because pytest-asyncio is in the shared `.venv` but
not this member's own sync; tests call `asyncio.run` themselves. CI runs
this suite and byte-compiles the backend; it has no census files, so the
data-level checks (`verify_zcta_population.py`) run locally only.

## Design decisions and constraints

- **One uvicorn worker.** The generator runs inside the API process, so
  every extra worker would insert its own batches.
- **The API can't write.** Its engine opens the file with `mode=ro`.
- **Aggregate in Python, not SQL.** One indexed scan per window, then
  in-memory sums over 40,000 merchants, cached for 5 seconds.
- **Only the zip codes the map draws.** `zip_states` plus server-side
  `zip_scales` keep polls small while the colors stay on a national
  scale.
- **Schema changes go through Alembic.** Loaders only `DELETE` and
  `INSERT`. A new migration needs `SCHEMA_HEAD` bumped; `heatmap-shared`
  installs non-editable, so reinstall it after editing the models
  (`uv sync --all-packages --reinstall-package heatmap-shared`).
- **Python 3.15** for every backend member.
