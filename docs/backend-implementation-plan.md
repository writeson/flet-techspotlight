# Backend Implementation Plan: Merchants and Density-Weighted Payments

Status: **implemented** (2026-12-16). Every clarification question was
answered or left at its default. [Implementation notes](#implementation-notes)
lists where the code differs from the design below.

This plan updates the payments generator (`backend/app/main.py`) and the
reference-data tooling (`backend/tools/`) to:

1. Run the batch loop every **10 seconds** (currently 5).
2. Insert **500–2000 payments** per batch (currently a fixed 25).
3. Add a **`merchants` table of 4000 medical merchants** generated with
   [Faker](https://pypi.org/project/Faker/), including many **Aspen Dental**
   locations concentrated in high-density areas across the country. Each
   Aspen Dental name ends with its city, for example
   "Aspen Dental - San Francisco".
4. **Link every payment to a merchant** (`payments.merchant_id`).
5. **Weight payment locations toward high-density zip codes.**
6. **Widen payment amounts** to 1000–200000 cents, skewed so most payments,
   and the average, fall between 1000 and 5000 cents.
7. **Manage the schema with Alembic migrations**, so the database can be
   created and upgraded in place as the project changes.

The questions in [Clarification questions](#clarification-questions) need
answers before implementation starts. Where a question has a recommended
default, this plan is written assuming that default.

## Current state

- `backend/app/main.py` loops on a fixed grid of `POLL_SECONDS = 5.0`. Each
  batch builds `BATCH_SIZE = 25` `Payment` rows.
- Locations come from a hardcoded `STATES` dict: 51 entries, each with a
  population in millions, a dominant time zone and 2–3 metro zip codes.
  Weights are `population × time-zone bell curve ÷ zip rank`.
- `payments` columns: `id`, `created_at`, `amount_cents`, `zipcode`,
  `state`, `state_name`. Indexed on `zipcode` and `created_at`.
- The frontend reads `payments` directly for the one-hour summary, and reads
  `v_payments_state` (payments joined to `zcta_state_mapping` on `zipcode`)
  for state filtering.
- **Reference data in the database**: `zcta_population` and
  `zcta_state_mapping` hold the 2020 population of all 33,791 ZCTAs (Census
  zip code areas). `zcta_boundaries` holds each ZCTA's polygon and centroid.
  **No land area is stored**, so population density cannot be computed from
  the database yet.
- **Land area exists in the source files**: `ALAND20` (square meters) in
  `database/data_src/cb_2020_us_zcta520_500k/*.dbf`, and
  `AREALAND_ZCTA5_20` in `tab20_zcta520_county20_natl.txt`.
- Payment amounts are uniform from 100 to 10000 cents.
- There is no migrations framework. The generator calls
  `SQLModel.metadata.create_all` at startup (`backend/app/main.py`), which
  creates missing tables but never alters existing ones.
  `init_reference_tables.py` drops and recreates `us_states`,
  `zcta_state_mapping` and the `v_payments_state` view with raw SQL. No
  script in the repo creates or loads `zcta_population`; it was imported
  once from `database/data_src/dexter_2631286119_extract.csv`, and
  `verify_zcta_population.py` documents the cleaning rules that import
  applied.

## Design

### 1. Population density reference data

Add land area and density to the ZCTA reference data, so merchant placement
and payment weighting can use them.

- Extend `backend/tools/init_reference_tables.py` to also read
  `AREALAND_ZCTA5_20` from `database/data_src/tab20_zcta520_county20_natl.txt`.
  It is pipe-delimited, with one row per ZCTA/county piece, and the ZCTA-level
  area repeats on each piece, so take one value per ZCTA. Today
  `zcta_state_mapping` is built from the prepared
  `zcta_state_mapping_2020.csv` and does not read land area. Store the
  result in a new table `zcta_density`, created by an Alembic migration
  (section 6) and filled by the loader:

  | column | type | notes |
  |---|---|---|
  | `zcta5` | TEXT PK | joins to `zcta_state_mapping.zcta5` |
  | `land_area_sq_mi` | REAL | `AREALAND_ZCTA5_20 / 2_589_988.11` |
  | `population` | INTEGER | from the dominant `zcta_state_mapping` row |
  | `density_per_sq_mi` | REAL | `population / land_area_sq_mi`; 0 when area is 0 |
  | `state_fips` | TEXT | the dominant state |
  | `city` | TEXT | the postal name (`zcta_population.zip_name`), else the cleaned `place_name`; for merchant city names |
  | `centroid_lon`, `centroid_lat` | REAL | copied from `zcta_boundaries` when loaded, else NULL |

- Exclude ZCTAs with zero population or zero land area (about 160 have no
  population). Exclude territories unless Q8 says otherwise.
- `verify_zcta_population.py` gains checks: the row count matches
  populated ZCTAs, density is positive, and the population total matches
  `zcta_state_mapping`.

### 2. Merchant model and table

Create `merchants` with a SQLModel `Merchant` model:

| column | type | notes |
|---|---|---|
| `id` | INTEGER PK | |
| `name` | TEXT UNIQUE | e.g. "Aspen Dental - Plano", "Whitfield Family Dentistry" |
| `brand` | TEXT NULL | `"Aspen Dental"` for chain locations, NULL for independents |
| `specialty` | TEXT | dental, pediatrics, dermatology, ... |
| `street_address` | TEXT | from Faker |
| `city` | TEXT | the ZCTA's `zcta_density.city`, so city and zip agree |
| `state` | TEXT | two-character abbreviation |
| `state_name` | TEXT | |
| `zipcode` | TEXT | a ZCTA from `zcta_density`; indexed |
| `activity_weight` | REAL | a relative practice size; see section 5 |
| `created_at` | INTEGER | Unix epoch |

**Where the model lives.** Both the merchant loader (`backend/tools`) and the
generator (`backend/app`) need `Merchant`. Recommendation: put `Payment`,
`Merchant` and the census table models (`UsState`, `ZctaStateMapping`,
`ZctaPopulation`, `ZctaDensity`) in a new
`shared/src/heatmap_shared/models.py`, add `sqlmodel` to
`shared`'s dependencies, and declare `heatmap-shared` as a dependency of
`backend/app` and `backend/tools`. Neither member declares it today, which
already risks failing in CI's per-member sync. The frontend keeps its raw SQL
and is unaffected. (Q6)

### 3. Merchant generation (Faker)

A new loader, `backend/tools/init_merchants.py`, runs once, after the
migrations and the other reference loaders:

```bash
cd backend/tools
uv run python init_merchants.py --count 4000 --aspen 600 --seed 42
```

- **Repeatable output.** It uses `Faker("en_US")` with a fixed seed, and
  `random.Random(seed)` for all sampling, so the same seed gives the same
  4000 merchants.
- **Idempotent.** By default it refuses to run when `merchants` already has
  rows. `--replace` deletes and regenerates, which also requires clearing
  `payments` (see section 6).
- **Medical names.** Faker has no medical provider, so the loader adds a small
  custom `Provider` with templates combined with Faker's names and words:
  - `"{last_name} Family Dentistry"`, `"{last_name} & {last_name} Orthodontics"`
  - `"{place} Pediatrics"`, `"{place} Dermatology Associates"`
  - `"{last_name} Eye Care"`, `"{place} Urgent Care"`, `"{last_name} Physical Therapy"`
  - `"{adjective} Smiles Dental"`, `"{place} Women's Health"`,
    `"{last_name} Chiropractic"`, `"{place} Family Medicine"`

  `{place}` is the ZCTA's city, or a Faker nature word such as "Cedar",
  "Riverside" or "Summit" when there is no city name. Each specialty has a
  weight, with dental the largest. Names must be unique (the column is
  `UNIQUE`). With 4000 merchants, templates built on common last names and
  city names will collide, so on a collision the loader retries with a new
  template and name, up to a fixed number of attempts, before failing.
- **Aspen Dental locations** (Q1, Q3):
  - Count: `--aspen N`, recommended 600 of the 4000 (15%).
  - Placement is "primarily high density, across the country". ZCTAs at or
    above the 75th percentile of density are eligible. Each state gets
    locations in proportion to its population living in those ZCTAs, with at
    least one per state (Q3). Within a state, a ZCTA's chance of being picked
    is proportional to `population × sqrt(density)`, without replacement.
  - The name is `"Aspen Dental - {city}"`, where `{city}` is the ZCTA's
    `city`, for example "Aspen Dental - San Francisco", and `brand`
    is `"Aspen Dental"`. Dense cities will get several locations, so the
    second and later locations in the same city add the zip code:
    "Aspen Dental - San Francisco 94110". This keeps names unique and
    readable.
- **Independent merchants** (the other 3400) are placed by sampling ZCTAs
  nationally with weight `population × density^α`. α = 0.5 is the default
  (Q4). Several merchants may share a ZCTA.
- **Street addresses** come from Faker's `street_address()`. They are
  plausible but fictitious. City, state and zip always come from the chosen
  ZCTA, never from Faker, so the address and the map agree.

### 4. Payment model changes

- Add `merchant_id: int = Field(foreign_key="merchants.id", index=True)` to
  `Payment`.
- **Keep** the denormalized `zipcode`, `state` and `state_name` columns,
  copied from the merchant. `v_payments_state`, the frontend summary query
  and `idx_payments_zipcode` all depend on them, so none of them change.
- Add a view `v_payments_merchant` (payments joined to merchants) for future
  heatmap and merchant drill-down UI. An Alembic migration creates it
  (section 6).
- SQLite does not enforce foreign keys unless `PRAGMA foreign_keys=ON` is
  set per connection. The generator enables it, and the frontend
  (read-only) does not need it.

### 5. Generator changes (`backend/app/main.py`)

- `POLL_SECONDS = 10.0` and `WINDOW_SECONDS = 10.0`. The fixed-grid
  scheduler and the overrun skipping stay as they are.
- **Batch size**: replace `BATCH_SIZE = 25` with `BATCH_MIN = 500` and
  `BATCH_MAX = 2000`. Recommended (Q5): follow the time of day,
  `size = BATCH_MIN + (BATCH_MAX − BATCH_MIN) × national_activity`.
  `national_activity` is the population-weighted mean of the per-zone
  bell-curve factors, normalized to 0..1, plus a small random spread (±10%)
  clamped to the range. The alternative is uniform random in
  `[500, 2000]`.
- **Loading merchants at startup.** The generator reads all merchants once,
  with their zone (from their state) and their density. It exits with a
  clear message if `merchants` is empty: "run backend/tools/init_merchants.py
  first".
- **Choosing merchants for each batch** replaces `_build_location_weights`:

  ```
  weight(merchant) = activity_weight × density_factor(zcta) × zone_activity(zone, now)
  density_factor   = (density / median_density) ** β   # β = 0.5 default (Q4)
  ```

  `random.choices(merchants, cum_weights=..., k=size)` picks the merchants.
  The cumulative weights are rebuilt once per batch, which is cheap at
  4000 merchants (well under a millisecond). Because Aspen Dental locations sit in denser ZCTAs, they
  naturally get a large share of volume.
- **`activity_weight`** is assigned at merchant creation: lognormal, so most
  practices are small and a few are busy. It may be scaled per specialty
  (Q7).
- **The `STATES` dict** shrinks to the per-state time zone only. Population
  and zip codes now come from the database. The zone stays a single dominant
  zone per state, as today.
- **Amounts** range from `AMOUNT_MIN_CENTS = 1000` to
  `AMOUNT_MAX_CENTS = 200000`, skewed so most payments are small and a few
  are large, which is how medical payments look (copays versus procedures):

  ```
  with probability 0.98:  lognormal, median 2500 cents, sigma 0.6     # everyday payments
  with probability 0.02:  log-uniform between 5000 and 200000 cents   # large procedures
  redraw any value outside [1000, 200000]
  ```

  A one-million-draw simulation gives a **mean of about 4200 cents**, a
  median of about 2650, **about 85% of payments between 1000 and 5000**,
  under 1% above 50000, and values up to the 200000 maximum. The four
  numbers (median, sigma, tail share, tail floor) are module constants and
  easy to tune. Amounts are the same for every specialty unless Q7 asks for
  per-specialty ranges.
- **Inserts** switch from `session.add_all` of ORM objects to one Core
  `insert(Payment)` executed with the list of rows (an executemany) per
  batch. At 2000 rows every 10 seconds,
  ORM object overhead is wasted work, and a single executemany keeps the
  write transaction short for the frontend reader.
- `--once` keeps its current behavior, and gains `--seed` for repeatable
  test runs.

### 6. Schema migrations (Alembic)

`payments` needs a new column now, and the schema will keep changing.
`create_all` can't alter existing tables, so this work adds
[Alembic](https://alembic.sqlalchemy.org/) to create and upgrade the schema.

**Where it goes: a new `backend/migrations/` workspace member.**

```
backend/migrations/
├── pyproject.toml        # name "heatmap-migrations"; deps: alembic, sqlmodel, heatmap-shared
├── alembic.ini           # script_location = %(here)s; no URL (env.py resolves it)
├── env.py                # resolves the DB path, sets target_metadata
├── script.py.mako
└── versions/
    ├── 0001_baseline.py
    ├── 0002_zcta_density.py
    ├── 0003_merchants.py
    └── 0004_payments_merchant_id.py
```

Why there and not elsewhere:

- **Not in `backend/app`.** The generator is a long-running runtime process.
  Keeping Alembic out of it keeps its dependencies small and makes schema
  changes an explicit step, not a side effect of starting the generator.
- **Not in `backend/tools`.** The tools member carries geopandas and pandas,
  which are heavy and irrelevant to migrations. A separate member lets CI
  sync only `alembic` + `sqlmodel` to test migrations.
- **Not in `shared`.** `shared` is also installed into the frontend, which
  only reads the database and must never run migrations.
- **Next to its consumers.** Both backend members write the schema; the
  models it targets live in `shared/src/heatmap_shared/models.py`
  (section 2).

How it works:

- **Database URL.** `env.py` builds `sqlite:///<path>` from
  `heatmap_shared.db.db_path()`, so `HEATMAP_DATA_DB` and the repo-root
  lookup work exactly as they do for the apps. Migrations use the
  synchronous `sqlite3` driver; aiosqlite isn't needed here.
- **Autogenerate.** `target_metadata = SQLModel.metadata`, imported from
  `heatmap_shared.models`, so `alembic revision --autogenerate` diffs the
  models against the database.
- **SQLite batch mode.** SQLite's `ALTER TABLE` can't add constraints or
  change columns, so `env.py` sets `render_as_batch=True`. Alembic then
  copies the table, applies the change and swaps it in.
- **Tables Alembic manages (Q13):** every non-SpatiaLite table and view:
  - application tables: `payments` and `merchants`;
  - census reference tables: `us_states`, `zcta_state_mapping`,
    `zcta_population` and `zcta_density`, with their indexes;
  - views: `v_payments_state` and `v_payments_merchant`. Views are written
    as `op.execute("CREATE VIEW ...")` in migrations, because autogenerate
    doesn't detect views.
- **Tables Alembic ignores:** the SpatiaLite tables (`zcta_boundaries`,
  `us_state_boundaries`), SpatiaLite's own metadata (`spatial_ref_sys*`,
  `geometry_columns*`, `views_geometry_columns*`, `virts_geometry_columns*`,
  `vector_layers*`, `spatialite_history`, `sql_statements_log`,
  `data_licenses`, `ElementaryGeometries`, `KNN2`, `SpatialIndex`), the
  `idx_*_geom*` R-tree tables, their triggers, and `sqlite_sequence`.
  Geometry needs SpatiaLite's `AddGeometryColumn` and `CreateSpatialIndex`,
  which Alembic doesn't model, so `load_zcta_boundaries.py` and
  `load_state_boundaries.py` keep creating their tables. An
  `include_object` hook in `env.py` skips these names so autogenerate never
  proposes dropping them. The hook uses an explicit allowlist of managed
  tables, so any new SpatiaLite object is ignored by default.
- **Loaders fill, migrations define.** The census loaders stop running
  `DROP`/`CREATE`. Each one checks that the schema is at the head revision
  (exiting with "run `alembic upgrade head` in backend/migrations"
  otherwise), then replaces its table's rows with `DELETE` then `INSERT` in
  one transaction, so a failed load leaves the old data in place:
  - `init_reference_tables.py` fills `us_states`, `zcta_state_mapping` and
    `zcta_density`, and no longer touches `v_payments_state`.
  - A new `init_zcta_population.py` fills `zcta_population` from
    `dexter_2631286119_extract.csv`, applying the cleaning rules that
    `verify_zcta_population.py` checks (zip_name/state2 split, leading
    zeros kept, commas stripped, latin-1 place names, the four corrected
    truncated rows, and the 2020-census backfill). Today a fresh database
    can't get this table at all; with this loader it can be rebuilt from
    source. `verify_zcta_population.py` is the acceptance test: it must pass
    against the newly loaded table.
- **Views before data.** SQLite resolves a view's tables when the view is
  queried, not when it is created, so the migrations can create
  `v_payments_state` before the loaders run.

The first migrations:

1. **`0001_baseline`**: the current non-SpatiaLite schema exactly as it
   exists today: `payments` (as `create_all` builds it, with
   `idx_payments_zipcode` and `idx_payments_created_at`), `us_states`,
   `zcta_state_mapping` (with `idx_zcta_state_mapping_state`),
   `zcta_population`, and `v_payments_state`.
2. **`0002_zcta_density`**: the `zcta_density` table.
3. **`0003_merchants`**: the `merchants` table and its indexes.
4. **`0004_payments_merchant_id`**: deletes existing `payments` rows (Q9),
   then in batch mode adds `merchant_id INTEGER NOT NULL` with its foreign
   key and index, and creates `v_payments_merchant`. Its `downgrade()`
   reverses this.

**Existing databases.** The current database already matches `0001`. It is
marked as such once with `alembic stamp 0001`, then upgraded normally.
Before stamping, build an empty database with `alembic upgrade 0001` and
compare its `sqlite3 .schema` output with the real database's for the
managed tables, to confirm the baseline is exact. A new database runs
`alembic upgrade head` before any loader.

```bash
cd backend/migrations
uv run alembic upgrade head                      # create or upgrade
uv run alembic stamp 0001                        # once, for a pre-Alembic database
uv run alembic revision --autogenerate -m "..."  # after changing a model
```

**Generator startup.** `main.py` stops calling `create_all`. Instead it
compares the database's `alembic_version` with the head revision and exits
with "run `alembic upgrade head` in backend/migrations" if they differ. The
head revision id is kept as a constant in `heatmap_shared` and checked by a
test, so the generator doesn't need Alembic installed. This replaces the
`reset_payments.py` script from earlier drafts: dropping the old payments is
now migration `0004`.

### 7. Data volume and retention

At an average of about 1250 rows per 10 seconds, that is about **125
rows/s, 10.8 M rows/day, roughly 1 GB/day** of table and index data. That is
fine for a demo session, but not for leaving the generator running. Options
(Q10):

- **Retention in the generator (recommended)**: every N batches, delete
  rows older than `RETENTION_HOURS` (default 24), in chunks to keep write
  locks short.
- Or none, documented as "clear `payments` by hand when it gets large".

The frontend's one-hour summary will scan about 450 k rows. It is covered
by `idx_payments_created_at`, so this should be fine. Re-check the timing
after implementation.

### 8. Dependencies

- `faker` goes into `backend/tools` (`[project].dependencies`) only. The
  generator never needs it. Pin it to a release that is at least a couple of
  weeks old, then `uv lock` at the root.
- `sqlmodel` goes into `shared` if the models move there (Q6).
- `heatmap-shared` goes into `backend/app`, `backend/tools` and
  `backend/migrations`.
- `alembic` goes into the new `backend/migrations` member only. Add the
  member to `[tool.uv.workspace].members` and `[tool.ty]` roots in the root
  `pyproject.toml`, and add `alembic.**` to ty's
  `allowed-unresolved-imports`.

### 9. Tests and verification

- **New `backend/tests/` workspace member (Q11)**, with pytest unit tests
  that need no census data. They cover:
  - name generation is medical and repeatable for a given seed;
  - Aspen Dental placement: count, at least one per state, and a mean
    density above the national median;
  - Aspen Dental names follow "Aspen Dental - {city}", and all names are
    unique;
  - batch size stays in `[500, 2000]`;
  - amounts: over 100 000 seeded draws, every value is in
    `[1000, 200000]`, the mean is between 1000 and 5000, and at least 80%
    fall between 1000 and 5000;
  - with a fixed seed, more payment weight lands on dense ZCTAs;
  - every payment's `zipcode`, `state` and `merchant_id` are consistent;
  - migrations: `alembic upgrade head` on an empty database succeeds,
    `alembic check` then reports no differences from the models,
    downgrading to `base` and upgrading again succeeds, and the head
    revision matches the constant the generator checks.

  The tests use a tiny fixture ZCTA table in a temporary SQLite database, set
  through `HEATMAP_DATA_DB`, and build its schema with
  `alembic upgrade head`.
- CI's `backend` job adds `pytest` for `backend/tests`. Byte-compiling stays
  as it is.
- `verify_zcta_population.py` (or a new `verify_merchants.py`) gets
  data-level checks against the real database. It runs locally only, because
  CI has no census data.
- Manual check: run the generator for 60 s and confirm 6 batches, sizes
  in range, and that the top 10 ZCTAs by payment count are dense urban ZCTAs.

### 10. Documentation updates

- `docs/database-design.md`: the `merchants` and `zcta_density` tables, the
  `merchant_id` link, the new batch parameters, the amount distribution, the
  weighting formulas, and which tables Alembic owns versus the loaders.
- `README.md` and `AGENTS.md`: the new setup order
  (`alembic upgrade head` → boundaries → `init_reference_tables` →
  `init_merchants`), `alembic stamp 0001` for existing databases, how to add
  a migration, `backend/tests`, retention, and the faker and alembic
  dependencies.
- `CLAUDE.md` quick reference: the migration and backend test commands.

## Implementation order

1. Shared models (`Payment`, `UsState`, `ZctaStateMapping`,
   `ZctaPopulation`, all matching today's schema) and dependency wiring;
   `uv lock`.
2. `backend/migrations` member with `env.py`, the `include_object` allowlist
   and `0001_baseline`; confirm the baseline matches, then stamp the
   existing database.
3. Convert `init_reference_tables.py` to fill-only, and add
   `init_zcta_population.py`; `verify_zcta_population.py` must pass on a
   database rebuilt from scratch.
4. Density data: migration `0002_zcta_density`, then extend
   `init_reference_tables.py` to fill it, plus its checks.
5. `Merchant` model, migration `0003_merchants`, and `init_merchants.py`
   with the medical name provider and Aspen Dental placement.
6. `Payment.merchant_id`, migration `0004_payments_merchant_id` (with
   `v_payments_merchant`), and the generator's startup revision check.
7. Generator: 10 s interval, batch sizing, merchant-weighted sampling, the
   new amount distribution, Core bulk insert, retention.
8. `backend/tests` plus CI.
9. Documentation.

Each step can be committed and verified on its own.

## Implementation notes

Where the implementation differs from, or adds to, the design above:

- **`zcta_density.city`** replaces the planned `place_name` column. It holds
  the ZCTA's postal name (`zcta_population.zip_name`, e.g. "Plano"), falling
  back to the census place name with its type suffix removed ("Leeds city,
  AL" becomes "Leeds"). The postal name is what an address uses, and the
  place name is sometimes a neighboring city. 706 ZCTAs have neither and
  get no merchants. The source gives "New York" as the postal name for all
  five NYC boroughs, so Brooklyn locations read "Aspen Dental - New York
  11226".
- **`init_reference_tables.py` calls `init_zcta_population.py`**, so one
  command fills all four census tables in dependency order (mapping →
  population → density) in a single transaction. `zcta_density.city` needs
  `zcta_population`, and the population backfill needs the mapping, so a
  separate step would have to run in the middle.
  `init_zcta_population.py` still runs on its own to reload just that
  table. Run the boundary loaders before `init_reference_tables.py` so
  `zcta_density` gets centroids.
- **Rebuild verified.** On a copy of the real database, the new loaders
  rebuilt `us_states`, `zcta_state_mapping` and `zcta_population`
  byte-for-byte identical to the hand-imported originals, and
  `verify_zcta_population.py` passes all 15 checks (12 existing, 3 new for
  `zcta_density`).
- **`PRAGMA legacy_alter_table=ON`** in `env.py`: modern SQLite rechecks
  every trigger when batch mode renames the rebuilt table, and fails on the
  SpatiaLite functions in SpatiaLite's triggers.
- **Unique names.** With 4000 merchants, urgent care's templates ran out of
  unique names, so it gained "{place} Immediate Care", "{last} Walk-In
  Clinic" and "{adjective} {nature} Urgent Care". Aspen Dental locations
  get `activity_weight` × 1.5 (chain locations are busier).
- **`SCHEMA_HEAD`** lives in `shared/src/heatmap_shared/schema.py`, with
  `require_schema_head()`, used by the generator and every loader.
- **The existing database** was backed up to
  `database/heatmap_data.pre-alembic-2026-12-16.db`, stamped `0001`,
  upgraded to `0004`, and loaded. A 60 s generator run produced 7 batches
  (one at the start plus one every 10 s). The top 10 ZCTAs by payment count
  were all dense New York City and Los Angeles ZCTAs.

## Clarification questions

Please answer inline. The **recommended default** is what this plan assumes
if a question is left unanswered.

1. **Aspen Dental count.** How many of the 4000 merchants should be Aspen
   Dental locations? *Default: 600 (15%).*
2. **Aspen Dental naming.** *Answered:* each name ends with its city, such
   as "Aspen Dental - Plano", with the zip code added when a city has more
   than one location. Still open: Aspen Dental is a real brand. Is it
   acceptable in this demo's synthetic data, given the payments attributed
   to it are fabricated? *Default: yes, internal demo only.*
3. **"Across the country."** Must every state (and DC) have at least one
   Aspen Dental location, or only the states with dense areas?
   *Default: at least one per state, the rest proportional to dense
   population.*
4. **Density versus population.** "Higher density population zipcodes" could
   mean people per square mile, which favors small urban ZCTAs such as
   Manhattan's, or total population, which favors large suburban ZCTAs. Is a
   blend acceptable: population × density^0.5? *Default: yes, α = β = 0.5,
   as constants that are easy to tune.*
5. **Batch size.** Should the 500–2000 range follow the time of day (smallest
   overnight, largest when the US is mid-business-day), or be uniform random
   each batch? *Default: follow the time of day.*
6. **Merchant creation and model location.** Should merchants come from a
   one-time loader in `backend/tools`, with the models moved to `shared`? Or
   should the generator create them itself on first run, putting faker in
   `backend/app`? *Default: one-time loader, shared models.*
7. **Per-specialty behavior.** Should specialties change payment amounts
   (for example orthodontics higher than urgent-care copays) or practice
   size? *Default: every specialty uses the same 1000–200000 cent
   distribution from section 5; only `activity_weight` varies.*
8. **Territories.** The ZCTA data includes Puerto Rico and other
   territories. Should merchants be placed there, or only in the 50 states
   plus DC? *Default: 50 states plus DC, matching today's generator.*
9. **Existing payments.** Is it OK for migration `0004` to delete the
   existing 375 `payments` rows, which have no merchant? *Default: yes.*
10. **Retention.** At about 1 GB/day of growth, should the generator delete
    old payments, and if so after how long? *Default: delete rows older
    than 24 h.*
11. **Backend tests.** Should this work add a `backend/tests` workspace
    member and a CI test step? There is no backend test suite today.
    *Default: yes.*
12. **"Customers" versus "merchants."** *Answered:* merchants only; there is
    no separate payer or patient entity.
13. **Alembic scope.** *Answered:* Alembic owns every non-SpatiaLite table
    and view, including the census reference tables. The loaders only fill
    them (section 6).
14. **Amount units.** *Answered:* amounts are whole-number cents, so the
    range is $10.00–$2,000.00 and the typical payment is $10–$50.
