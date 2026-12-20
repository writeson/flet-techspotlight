# Flet Tech Spotlight Database Design #

The flet tech spotlight application is a demonstration application to show how to use Python to create GUI applications that are both powerful and cross-platform.

There are two parts to the system:

1) The primary Flet application (using Flet version 1.0.4) that displays a semi-realtime heatmap of payment information graphically by state and by zip code on a United States map.
2) A background asyncio Python application to runs continuously to populate a Sqlite database with payment information used to populate the Flet displayed heat-map.

## Database Table

1) Use sqlite for the database that supports WAL and asynchronous access between two applications
   1) Database stored in repository database/heatmap_data.db file
2) Create a table named "payments" with the following properties
   1) Created_at timestamps are recorded as Unix Epoch values
   2) Payment amount information is stored as integers (cents)
   3) Payment location information is stored in this manner:
      1) By zipcode
      2) By two-character state abreviation
      3) By full name state name
   4) Every payment belongs to a merchant (``merchant_id``, a foreign key to
      ``merchants.id``). The location columns are copied from the merchant.
3) The schema is managed by Alembic migrations in ``backend/migrations``
   (see [Schema migrations](#schema-migrations)).

## Merchants

``merchants`` holds the synthetic medical practices that receive payments,
generated once by ``backend/tools/init_merchants.py`` with
[Faker](https://pypi.org/project/Faker/) (40,000 by default, repeatable for a
given ``--seed``). One independent practice goes in every populated ZCTA
(about 33,500) so every zip code can have payments; ZCTAs without a city
name borrow the nearest one in their state. ``--no-every-zcta`` restores
purely weighted placement.

1. Columns: ``id``, ``name`` (unique), ``brand`` (``"Aspen Dental"`` for chain
   locations, NULL for independents), ``specialty`` (dental, pediatrics,
   urgent care, ...), ``street_address`` (from Faker), ``city``, ``state``,
   ``state_name``, ``zipcode`` (a ZCTA from ``zcta_density``),
   ``activity_weight`` (relative practice size) and ``created_at``.
2. **Aspen Dental** (600 by default) is placed in ZCTAs at or above the
   national 75th percentile of density. Every state and DC gets at least
   one location, and the rest follow each state's population living in
   those dense ZCTAs; within a state a ZCTA is picked with weight
   ``population × sqrt(density)``, without replacement. Names are
   "Aspen Dental - {city}", plus the zip code for a second location in the
   same city ("Aspen Dental - San Francisco 94110").
3. **Independent practices** are placed by sampling ZCTAs nationally with
   weight ``population × density^0.5``. Names combine Faker last names,
   the city or a nature word, and specialty templates ("Whitfield Family
   Dentistry", "Plano Pediatrics").
4. City, state and zip always come from the ZCTA; only the street address
   is from Faker. ``activity_weight`` is lognormal (most practices small, a
   few busy), scaled per specialty, and 1.5× for Aspen Dental.
5. ``v_payments_merchant`` joins each payment to its merchant's name, brand,
   specialty and city.

## State Lookup and ZCTA Mapping

In addition to ``payments``, the database holds reference data for
state-level filtering of payments by zipcode:

1. ``zcta_state_mapping`` — one row per (ZCTA, state) pair, built from the
   Census 2020 ZCTA-to-county relationship file
   (``database/data_src/tab20_zcta520_county20_natl.txt``) merged with the
   2020 ZCTA populations (``zcta_population_2020.csv``):
   1) ``zcta5`` — the 5-digit ZCTA (join key for ``payments.zipcode``)
   2) ``population`` — total 2020 ZCTA population
   3) ``state_fips`` — 2-digit state FIPS the ZCTA's area falls in
   4) ``pct_area`` — share of the ZCTA's land area in that state
   5) ``is_dominant`` — 1 for the largest-area state of the ZCTA
   Multi-state ZCTAs have one row per state; the dominant-state row is the
   single-state interpretation used for filtering.
2. ``zcta_population`` — 2020 population per (state, ZCTA), with the
   ZCTA's postal name (``zip_name``) and principal census place
   (``place_name``), from the Dexter extract
   (``database/data_src/dexter_2631286119_extract.csv``) plus a backfill from
   ``zcta_state_mapping`` for the 739 ZCTAs the extract doesn't list.
3. ``zcta_density`` — for every populated ZCTA in the 50 states and DC: land
   area in square miles (``AREALAND_ZCTA5_20`` from the relationship file),
   population and dominant state (from ``zcta_state_mapping``), people per
   square mile, a city name (the postal name, else the cleaned census
   place name) and, when ``zcta_boundaries`` is loaded, the centroid.
4. ``us_states`` — the 56 FIPS codes (50 states, DC, and the territories
   AS/GU/MP/PR/VI) with their two-character abbreviations and names.
5. ``v_payments_state`` — a view joining each payment to its dominant-state
   mapping. ``state_abbr``/``state_name`` come from the zipcode mapping when
   available and fall back to the payment's own ``state``/``state_name``
   columns otherwise. State-level filters should query this view, e.g.
   ``SELECT ... FROM v_payments_state WHERE UPPER(state_abbr) = 'AL'``.

## State Boundaries and Spatial Queries

State polygon geometry from the Census 2020 cartographic boundary shapefile
(``database/data_src/cb_2020_us_state_500k/``) is loaded into the database by
``backend/tools/load_state_boundaries.py``:

1. ``us_state_boundaries`` — one row per state (all 56, including DC and the
   territories), keyed by integer FIPS and carrying a native SpatiaLite
   MULTIPOLYGON geometry (SRID 4269, NAD83 lon/lat degrees) indexed by a
   ``SpatialIndex`` R*Tree, plus a centroid for labels.
2. Requires ``libspatialite`` (``brew install libspatialite``). The UI layer
   loads the extension per connection and exposes
   ``database.find_state_at(lon, lat)`` — "which state is this point in?" —
   using ``SpatialIndex`` prefiltering + ``ST_Contains``; spatial queries
   return no result when the extension is missing.
3. ``zcta_boundaries`` — one row per ZCTA (all 33,791), keyed by integer
   ZCTA and carrying the same SpatiaLite MULTIPOLYGON geometry +
   ``SpatialIndex`` R*Tree and a centroid; loaded from
   ``database/data_src/cb_2020_us_zcta520_500k/`` by
   ``backend/tools/load_zcta_boundaries.py``. ``database.find_zcta_at(lon,
   lat)`` resolves the containing ZCTA the same way.
4. Note that points within ~0.002 degrees of a coastline can fall just
   outside the simplified 1:500k polygons.

## Schema migrations

Alembic (``backend/migrations``) creates and upgrades the schema; the SQLModel
models in ``shared/src/heatmap_shared/models.py`` describe it, and
``alembic check`` (run by ``backend/tests``) fails when they disagree.

1. Alembic manages every non-SpatiaLite table and view: ``payments``,
   ``merchants``, ``us_states``, ``zcta_state_mapping``, ``zcta_population``,
   ``zcta_density``, ``v_payments_state`` and ``v_payments_merchant``. The
   loaders only replace these tables' rows.
2. It ignores the SpatiaLite tables (``us_state_boundaries``,
   ``zcta_boundaries``), their R-tree indexes and SpatiaLite's metadata
   tables: geometry columns need SpatiaLite functions Alembic doesn't
   model, so the boundary loaders create them.
3. Revisions: ``0001`` baseline (the schema from before Alembic), ``0002``
   ``zcta_density``, ``0003`` ``merchants``, ``0004`` ``payments.merchant_id``
   and ``v_payments_merchant`` (deletes payments that have no merchant),
   ``0005`` the covering index ``idx_payments_window`` on ``payments
   (created_at, state, amount_cents, merchant_id)`` for the API's
   time-window aggregates, replacing ``idx_payments_created_at``.
4. SQLite can't alter constraints in place, so migrations run in batch mode
   (rebuild the table), with ``PRAGMA legacy_alter_table=ON`` so the rebuild
   doesn't trip over SpatiaLite's triggers.
5. The generator, the API and the loaders check ``alembic_version`` against
   ``SCHEMA_HEAD`` (``heatmap_shared/schema.py``) at startup and refuse to
   run against any other revision.

## Backend Application

The backend application runs continuously to populate the the payments table with data. It does this in this manner:

1) The backend application is an Python asyncio application
2) The application use SqlModel (https://github.com/fastapi/sqlmodel) to interact with the database
3) The application updates the payments table every 10 seconds
4) When it runs it creates a batch of 700 to 1000 payment records (70 to 100 a second). That update will follow this pattern:
   1) The batch size follows the time of day: ``500 + 1500 × national_activity``, where ``national_activity`` is the population-weighted 9-5 bell-curve activity across the US time zones (0 to 1), plus a random ±0.1
   2) Each record's Unix epoch timestamp is the current time minus a random offset of up to the loop interval (10 seconds), drawn for each payment on its own, so payments look independent of the loop: back-to-back batches cover back-to-back stretches of time, with no gap, overlap or burst at the boundary
   3) Each record belongs to a merchant, chosen with weight ``activity_weight × (density / median density)^0.5 × zone_activity``. ``zone_activity`` is a bell curve over 9:00 to 5:00 (peak at 1pm) in the merchant's state's time zone, so the distribution follows the clock time across the united states, and denser zip codes get more payments
   4) The payment amount is whole cents from 1000 to 200000: 98% lognormal with median 2500 and sigma 0.6, 2% log-uniform from 5000 to 200000, redrawn when out of range. The mean is about 4200 cents and about 85% of payments fall between 1000 and 5000
5) Each batch is one executemany insert, with ``PRAGMA foreign_keys=ON``
6) Every 30 batches, payments older than 24 hours are deleted in chunks of 50 000 rows (``--retention-hours``; 0 keeps everything). At about 1250 rows per batch the table holds roughly 11 million rows

## Project Layout and Running the System

The repository is a uv workspace of six member projects and one shared root
`uv.lock`:

- `backend/app` — the generator described above, plus the read-only REST
  API the Flet app polls (`/api/v1`, see
  `docs/frontend-implementation-plan.md`)
- `backend/migrations` — the Alembic migrations
- `backend/tools` — census reference-data loaders, the merchant generator
  and the data verifier
- `backend/tests` — pytest suite for the generator, the API, merchants and
  migrations
- `frontend/app` — the Flet application (reads only the API, never the
  database)
- `frontend/tests` — the Flet application's pytest suite
- `shared` — the `heatmap-shared` package: database location resolution
  (`HEATMAP_DATA_DB` override), the SQLModel table models, the schema-version
  check and SpatiaLite extension loading, shared by the backend members. The
  frontend doesn't use it: flet's packaging pip-installs
  `[project].dependencies` and cannot resolve workspace path dependencies

See `README.md` ("Project layout" and "Heatmap data") for the commands to
install, run, and test each part.
