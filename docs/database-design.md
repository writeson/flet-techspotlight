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
2. ``us_states`` — the 56 FIPS codes (50 states, DC, and the territories
   AS/GU/MP/PR/VI) with their two-character abbreviations and names.
3. ``v_payments_state`` — a view joining each payment to its dominant-state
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

## Backend Application

The backend application runs continuously to populate the the payments table with data. It does this in this manner:

1) The backend application is an Python asyncio application
2) The application use SqlModel (https://github.com/fastapi/sqlmodel) to interact with the database
3) The application updates the payments table every 5 seconds
4) When it runs it creates a batch of payment objects/records. That update will follow this pattern:
   1) Each record will have an Unix Epoch timestamps that ranges randomly over the entire 5 second window
   2) The payment amount will range randomly from 100 to 10000
   3) The payment records will gather around the 9:00 to 5:00 timerange using a bell curve. The 9:00 to 5:00 timerange will be plus/minus centered on the current time so the distribution follows the clock time across the united states
   4) The payment records generated with be weighted to generate more of them in more populous states and zip codes

## Project Layout and Running the System

The repository is a uv workspace of four member projects, each with its own
virtual environment (`.venv`) and one shared root `uv.lock`:

- `backend/app` — the generator described above
- `backend/tools` — census reference-data loaders and the data verifier
- `frontend/app` — the Flet application
- `frontend/tests` — the Flet application's pytest suite
- `shared` — the `heatmap-shared` package: database location resolution
  (`HEATMAP_DATA_DB` override) and SpatiaLite extension loading, shared by
  the backend members. The frontend keeps its own copy of this logic in
  `frontend/app/database.py`: flet's packaging pip-installs
  `[project].dependencies` and cannot resolve workspace path dependencies

See `README.md` ("Project layout" and "Heatmap data") for the commands to
install, run, and test each part.
