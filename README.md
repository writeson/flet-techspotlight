# FletTechspotlight app

![FletTechspotlight app](docs/images/flet-techspotlight.png)

A Flet 1.x demonstration app: a semi-realtime heatmap of synthetic medical
payments across the US. A FastAPI backend generates 70–100 payments a
second into SQLite and serves them over a REST API; the Flet app (desktop,
web, iOS, Android) polls it every 5 s and colors a map of 3-digit zip
areas and zip codes, with a side panel of KPIs and charts.

## Contents

- **Architecture**
  - [Backend architecture](backend/docs/architecture.md): the FastAPI
    process, the payments generator, the SQLite database, the REST API and
    the backfill
  - [Frontend architecture](frontend/docs/architecture.md): the Flet app's
    modules, polling and refresh, the map, color scales, the side panel,
    the details popup and rendering performance
  - Design references: [database design](docs/database-design.md),
    [backend implementation plan](docs/backend-implementation-plan.md),
    [frontend implementation plan](docs/frontend-implementation-plan.md)
- [Project layout](#project-layout)
- [Run the app](#run-the-app) ([uv](#uv), [Docker](#docker))
- [Heatmap data](#heatmap-data)
- [Reference data and SpatiaLite](#reference-data-and-spatialite)
- [CI](#ci)
- [Pre-commit hooks](#pre-commit-hooks)
- [Build the app](#build-the-app): [Android](#android), [iOS](#ios),
  [iOS simulator](#ios-simulator), [macOS](#macos), [Linux](#linux),
  [Windows](#windows), [Web](#web)
- [Presentation](#presentation)

## Project layout

A uv workspace with seven members: six script/app projects plus the
shared library. The root `uv.lock` pins the whole workspace. Run
`uv sync --all-packages` from the repo root once: it installs every
member's dependencies into the root `.venv`, which `uv run` uses from any
member directory (plain `uv sync` installs only the dependency-free root
project):

- `frontend/app` — the Flet app; `flet run` and `flet build` are executed here
  (build output lands in `frontend/app/build/`)
- `frontend/tests` — pytest suite for the app (`cd frontend/tests && uv run flet test
  --tests-dir .`): unit tests, plus UI tests that run the app in the
  provisioned Flutter test host against a stub API serving
  `fixtures/api/*.json`, so no backend or database is needed
- `backend/app` — the backend: a FastAPI app (REST API) that runs the payments
  heatmap data generator as a periodic task
- `backend/migrations` — Alembic migrations that create and upgrade the
  database schema
- `backend/tools` — census reference-data loaders (`init_reference_tables.py`,
  `init_zcta_population.py`, `load_state_boundaries.py`,
  `load_zcta_boundaries.py`), the merchant generator (`init_merchants.py`),
  the `verify_zcta_population.py` checker, `export_map_geometry.py` (writes
  the app's bundled outlines of the states, the zip codes and the 3-digit
  zip areas, simplified by `topology.py` so neighbors never overlap; rerun
  it after reloading merchants) and `audit_dependencies.sh` (pip-audit over
  every project's locked dependencies)
- `backend/tests` — pytest suite for the generator, the API, the merchant
  generator and the migrations (`cd backend/tests && uv run pytest`; add
  `--cov` for a coverage report of the backend app, tools and shared
  package, or `--cov --cov-report=html` for a browsable one in `htmlcov/`)
- `shared` — the `heatmap-shared` package: database location resolution
  (`HEATMAP_DATA_DB` override), the SQLModel table models, the schema-version
  check, and SpatiaLite extension loading, shared by the backend members.
  `frontend/app` doesn't use it (it never opens the database), and must
  stay self-contained because flet's packaging pip-installs
  `[project].dependencies` and cannot resolve workspace path dependencies

Outside the workspace:

- `Dockerfile`, `docker-compose.yml` and `docker/` — the container images
  and the stack that runs the backend, the app as a web page and the slides
  (see [Docker](#docker))
- `docs/` — the database design, the backend and frontend implementation
  plans, and images
- `presentation/Flet_Presentation/` — the Slidev deck (see
  [Presentation](#presentation))
- `presentation.save/` — earlier presentation material: the talk outline
  (`outline/outline.md`), its title illustration
  (`images/python-flet-presentation.png`) and an older impress.js deck
  (`presentation.html`)
- `database/` — git-ignored: the live SQLite database and the census source
  files in `data_src/`

The pytest run renders a Flutter test host into `frontend/tests/build/`
(git-ignored). It needs the same macOS deployment-target patch as
`frontend/app/build/flutter/macos/` (see below) — reapply it to
`frontend/tests/build/flutter/macos/` whenever a dependency change re-renders
the host.

## Run the app

The app gets all its data from the backend's REST API, so start the
backend first (see [Heatmap data](#heatmap-data) to create the database):

```bash
cd backend/app && uv run python main.py     # API on http://127.0.0.1:8000 + generator
```

| Client | API address |
|---|---|
| Desktop, web, iOS Simulator | `http://127.0.0.1:8000` |
| Android emulator | `http://10.0.2.2:8000` (the emulator's alias for the Mac) |

The app picks the address from the platform; `HEATMAP_API_URL` overrides
it (for example a backend on another port). It uses `127.0.0.1` rather
than `localhost` because `localhost` resolves to IPv6 `::1` first, where
another server on port 8000 (Docker Desktop, for example) may answer.
Without the backend, the app shows "Offline" and keeps retrying.

What you see: the country divided into its 3-digit zip areas (every zip
code sharing its first three digits, such as 100xx for Manhattan: about
890 areas, roughly the USPS sectional centers), each colored light yellow
(fewest payments) to dark red (most), on a log scale, refreshed every
5 s, with the state borders and abbreviations on top. Land with no
merchants between the areas is a faint gray. Click a state, pick it, or
zoom in to about state level, and the map switches to that area's zip
codes on their own color scale (zoom back out for the 3-digit areas).
Every populated zip code (about 33,500) has at least one merchant, so
every one can light up. Zip codes without payments in the window are
see-through, and the states underneath show their own state-level color,
faded, except the selected state, which shows white (black in dark mode)
so its empty zip codes stand out. The panel's **Measure** toggle switches from totals to rates
per 100k residents (2020 census), so populous states and zip codes stop
dominating the map. Rates leave areas under 1,000 residents gray (mostly
commercial zip codes, where a busy clinic would produce an absurd rate),
and their color scale tops out at the 99th percentile. Pick a state in the dropdown
or click (tap) it on the map to outline it, zoom in to it and filter the side panel (KPIs,
per-minute chart, top zip codes, top merchants). Switch between payment count
and dollar volume, and 5 min / 15 min / 1 h windows. AK / HI / US move the
camera; the header has pause and light/dark mode. On desktop and web,
hovering a 3-digit area or zip code shows its numbers.

Right-click a 3-digit area or a zip code (long-press on a phone or
tablet) to open a popup comparing it with its peers, for the current
metric and measure: a zip code with the rest of its state, a 3-digit area
with every 3-digit area in the country. It updates with every refresh
while open:

- where it stands: "Busier than 72% of Colorado's zip codes · #82 of 522"
  (or "No payments, like 375 of Colorado's 522 zip codes")
- the peers' median, middle half (25th–75th percentile), max, and share
  with no payments
- a bar chart of how many fall in each range, on a log scale
  (a "none" bar, then 1, 2, 5, 10, 20, …), with the clicked area's bar
  in red and the median's outlined. Payments are heavily skewed (many
  quiet zip codes, a few busy ones), so a linear scale or a bell curve
  would squeeze nearly everything against zero.

### uv

Run as a desktop app:

```bash
cd frontend/app && uv run flet run
```

Run as a web app:

```bash
cd frontend/app && uv run flet run --web
```

For more details on running the app, refer to the [Getting Started Guide](https://flet.dev/docs/).

### Docker

`docker-compose.yml` runs the backend and the app (served as a web page)
in two containers, built from the `backend` and `frontend` targets of the
root `Dockerfile`. A third container serves the Slidev presentation in
`presentation/Flet_Presentation/`, built from that folder's own `Dockerfile`:

```bash
docker compose up --build      # app: http://127.0.0.1:8550  API docs: http://127.0.0.1:8000/docs
                               # slides: http://127.0.0.1:3030 (presenter view: /presenter/)
docker compose up --build --watch   # also hot-reloads edits to the slides
docker compose down
```

- The database isn't in the images. `./database` is mounted into the
  backend container, so build it on the host first (see
  [Heatmap data](#heatmap-data)). The backend runs `alembic upgrade head`
  on it at startup.
- The API is published on `127.0.0.1:8000`, so the desktop app and the
  simulators work against the containerized backend too. Stop the host
  backend first; both would write to the same database.
- **Never write the mounted database from the host while the backend
  container runs.** SQLite's locks don't reach across Docker Desktop's file
  sharing, so two writers corrupt it. To prefill an hour of payments with
  the stack up, run the backfill inside the container:
  `docker compose exec backend python backend/app/main.py --backfill 60`
  (`main.py --backfill` refuses to run on the host while a backend answers
  on port 8000).
- `HEATMAP_API_PORT` and `HEATMAP_WEB_PORT` change the published ports.
- After the stack has been stopped for a long time, the first cleanup of
  payments older than 24 hours (5 minutes after startup) can delete
  millions of rows and pause the generator for several minutes. Fill the
  hole afterwards with the in-container `--backfill` above; it fills only
  the gaps.

## Heatmap data

A background asyncio service populates the SQLite database that will feed
the Flet app's US payment heatmap (design: `docs/database-design.md`).

- **Database**: `database/heatmap_data.db` (git-ignored), SQLite in WAL mode,
  so the API's read-only connection can read while the generator writes.
- **Schema**: managed by Alembic migrations in `backend/migrations`; the
  SQLModel models in `shared/src/heatmap_shared/models.py` describe it.
  `merchants` holds 40,000 synthetic medical practices, at least one in
  every populated zip code (600 of them Aspen
  Dental locations, named "Aspen Dental - {city}"), and every `payments` row
  links to one through `merchant_id`, copying its `zipcode` / `state` /
  `state_name`.
- **Backend**: `backend/app/main.py` serves a FastAPI app with uvicorn
  (`http://127.0.0.1:8000`, OpenAPI docs at `/docs`, `GET /api/v1/health`).
  Inside the same process the generator (`generator.py`) runs as a periodic
  asyncio task, started and stopped by the app's lifespan. It inserts a
  batch of 70–100 payments every second, sized by the time of day across
  the US, so totals grow smoothly rather than in steps. Each payment's timestamp is the current
  time minus its own random offset of up to the loop interval, so
  payments spread evenly over time with no trace of the batches. Merchants are
  chosen by practice size, zip code density, and a bell curve over 9-5
  local business hours, so the wave of activity follows the clock across
  the United States. Amounts are whole cents from 1000 to 200000, skewed so
  most payments (and the average) fall between 1000 and 5000. Payments older
  than 24 hours are deleted (`--retention-hours`, 0 keeps everything).
- **API side**: the backend also serves a read-only REST API under
  `/api/v1` (`health`, `states`, `dashboard`, `activity/states`,
  `activity/zips`, `kpis`, `timeseries`, `merchants/top`; responses cached
  5 s; OpenAPI docs at `http://127.0.0.1:8000/docs`) from the same file,
  through a `mode=ro` SQLite connection. The app polls `/dashboard`, which
  returns every state and 3-digit zip area (`prefixes`), zip-code rows
  only for the states it draws (`zip_states`), plus the country-wide zip
  color scale (`zip_scales`). The Flet app reads only the API; its state,
  zip-code and 3-digit area outlines ship with it
  (`frontend/app/assets/geo/us_states.json`, `us_zips.json.gz` and
  `us_zip3.json.gz`, from `backend/tools/export_map_geometry.py`).
- **Backfill**: `main.py --backfill MINUTES` inserts the payments the
  generator would have made over the last `MINUTES` wherever it made none
  (every run of 2+ seconds without payments, except the last second, which
  a running generator is about to fill), each batch sized for its own
  moment of the day, then exits. Safe to rerun or to run beside the
  generator: it never doubles anything up. With the Docker stack up, run
  it inside the container (see [Docker](#docker)).

The project runs on Python 3.15 (`.python-version`). The Flet app's
packaged builds bundle Python 3.14, the newest flet 1.1.4 supports, so
`frontend/app` and `frontend/tests` declare `requires-python = ">=3.14"`.

Set up a database from scratch (or after a reset), in this order:

```bash
uv sync --all-packages

# 1. Create the schema (also upgrades an existing database)
cd backend/migrations && uv run alembic upgrade head

# 2. Load the census reference data and the merchants (see below)
cd ../tools
uv run python load_state_boundaries.py
uv run python load_zcta_boundaries.py
uv run python init_reference_tables.py
uv run python init_merchants.py --count 40000 --aspen 600 --seed 42

# 3. Insert one batch, then exit...
cd ../app && uv run python main.py --once
uv run python main.py --backfill 60    # ...or prefill the last hour, then exit
# ...or run the backend: the API plus the generator, until Ctrl-C
uv run python main.py                  # binds 127.0.0.1:8000 (--host, --port)
uv run python main.py --api-only       # API without generating
uv run python main.py --no-api         # generator without the API
```

Run the backend with a single uvicorn worker (as `main.py` does): every
worker would start its own generator.

The generator and the loaders refuse to run against a database that is not
at the latest migration, and say what to run. A database created before the
migrations existed already matches the first one: mark it once with
`uv run alembic stamp 0001`, then `uv run alembic upgrade head`. That last
upgrade deletes the old payments, which have no merchant.

**Changing the schema**: edit the models in
`shared/src/heatmap_shared/models.py`, then in `backend/migrations` run
`uv sync --all-packages --reinstall-package heatmap-shared` (the shared package installs
non-editable), `uv run alembic revision --autogenerate --rev-id 0006 -m
"describe the change"`, review the generated file, and
`uv run alembic upgrade head`. Update `SCHEMA_HEAD` in
`shared/src/heatmap_shared/schema.py` to the new revision; `backend/tests`
fails until the models, the migrations and `SCHEMA_HEAD` agree. Alembic
manages every table except the SpatiaLite ones (`us_state_boundaries`,
`zcta_boundaries` and SpatiaLite's metadata), which the boundary loaders
own.

Override the database location for any process with the `HEATMAP_DATA_DB`
environment variable (Alembic also takes `-x db=<path>`). Without the
database, the app shows "no heatmap data yet — run backend/app/main.py".

## Reference data and SpatiaLite

The database also carries reference tables for state filtering, merchant
placement and spatial queries (schema details in `docs/database-design.md`):

- `zcta_population` — 2020 census population per (state, ZCTA), from
  `database/data_src/dexter_2631286119_extract.csv`, plus a backfill from
  `zcta_state_mapping` for the ZCTAs the extract doesn't list
- `zcta_state_mapping` / `us_states` — ZCTA-to-state mapping and FIPS
  lookup tables used by the `v_payments_state` filter view
- `zcta_density` — land area (from `tab20_zcta520_county20_natl.txt`) and
  people per square mile for every populated ZCTA in the 50 states and DC,
  used to place merchants and weight payments
- `us_state_boundaries` — state polygons (SpatiaLite MULTIPOLYGON,
  SRID 4269) with a `SpatialIndex` R*Tree, loaded from the Census 2020
  shapefile in `database/data_src/cb_2020_us_state_500k/`
- `zcta_boundaries` — the same for all 33,791 ZCTAs, loaded from
  `database/data_src/cb_2020_us_zcta520_500k/` (grows the database to
  ~130 MB)

**SpatiaLite dependency**: the two boundary loaders
(`load_state_boundaries.py`, `load_zcta_boundaries.py`) store their
polygons as SpatiaLite geometries with a spatial index, so they need the
SpatiaLite SQLite extension. Install it with Homebrew:

```bash
brew install libspatialite
```

Nothing else needs it: the backend, the API, the other loaders and the
app run without the extension.

The loaders, run from `backend/tools` after `alembic upgrade head`:

```bash
uv run python load_state_boundaries.py   # us_state_boundaries (SpatiaLite)
uv run python load_zcta_boundaries.py    # zcta_boundaries (SpatiaLite)
uv run python init_reference_tables.py   # us_states, zcta_state_mapping, zcta_population, zcta_density
uv run python init_merchants.py          # merchants (--replace to regenerate; deletes all payments)

# Verify the imported data
uv run python verify_zcta_population.py
```

`init_reference_tables.py` fills its tables in one transaction and can be
rerun at any time; run it after `load_zcta_boundaries.py` so `zcta_density`
gets ZCTA centroids. `init_zcta_population.py` reloads `zcta_population` on
its own. All loaders default to `database/heatmap_data.db`; pass `--db` or
set `HEATMAP_DATA_DB` to target a different database.

## CI

`.github/workflows/ci.yml` runs on every push to `main` and pull request:

- **lint** — `pre-commit run --all-files` (file hygiene, `ruff` lint/format,
  `ty` type check)
- **backend** — syncs the backend members, byte-compiles their sources, and
  runs the `backend/tests` suite (which builds its database with the real
  migrations and a small fixture data set; CI has no census files)
- **frontend-tests** — runs the Flet suite (unit and UI tests) via
  `flet test --tests-dir .` on Ubuntu under `xvfb`, with Flutter 3.47.9
  provisioned on PATH (`FLET_TEST_DISABLE_FVM=1`) and the flet toolchain
  cached at `~/.flet/cache`

## Pre-commit hooks

The repo runs file-hygiene checks plus `ruff` lint/format, Astral's
[`ty`](https://docs.astral.sh/ty/) type checking, and `pip-audit`
dependency-vulnerability scanning on every commit, via
[pre-commit](https://pre-commit.com/). `pre-commit` itself is a dev
dependency of `backend/tools`, and the hooks install their own pinned tool
versions, so no global install is needed. ty's configuration lives in the
`[tool.ty.*]` tables of the root `pyproject.toml`; run it on its own with
`uv run --project backend/tools ty check`:

```bash
uv sync --all-packages     # from the repo root

# One-time: install the git hook
uv run --project backend/tools pre-commit install

# Run against every tracked file (also done automatically on each commit)
uv run --project backend/tools pre-commit run --all-files
```

Hooks auto-fix most findings (whitespace, EOF newlines, ruff lint/format);
re-stage and re-commit if the first attempt reports modified files.

On a commit, `pip-audit` runs only when the dependencies change (the root
`uv.lock`, any `pyproject.toml`, or `backend/tools/audit_dependencies.sh`
is staged); otherwise it shows "Skipped". `pre-commit run --all-files`, as
CI runs it on every push, always audits, which also catches advisories
published for dependencies that haven't changed. It needs network access
to PyPI/OSV.

## Build the app

### Android

```bash
cd frontend/app && flet build apk -v
```

The first build installs the Android SDK and asks to accept its licenses;
answer `y` (or pipe `yes y |` into the command). The APK lands in
`frontend/app/build/apk/flet-techspotlight-app.apk` (about 150 MB). Build
output is git-ignored: attach release APKs to a GitHub release instead of
committing them.

To run it in the emulator against the backend on your Mac (the app uses
`http://10.0.2.2:8000` there):

```bash
emulator -avd <avd-name> &                     # from $ANDROID_SDK_ROOT/emulator
adb install -r frontend/app/build/apk/flet-techspotlight-app.apk
adb shell monkey -p com.mycompany.flet_techspotlight_app 1
adb exec-out screencap -p > /tmp/android.png   # optional screenshot
```

For more details on building and signing `.apk` or `.aab`, refer to the [Android Packaging Guide](https://flet.dev/docs/publish/android/).

### iOS

```bash
cd frontend/app && flet build ipa -v
```

For more details on building and signing `.ipa`, refer to the [iOS Packaging Guide](https://flet.dev/docs/publish/ios/).

### iOS simulator

Prerequisites (checked with Xcode 27.0 on macOS 27):

- **Xcode** with the iOS SDK (`xcode-select -p`, `xcodebuild -showsdks`).
- **iOS simulator runtime** — if no devices show under
  `xcrun simctl list devices available`, download it with
  `xcodebuild -downloadPlatform iOS` (multi-GB, one time).
- **CocoaPods** — required by the flet Flutter template:
  `brew install cocoapods`.

Full workflow:

```bash
# 1. Boot a simulator (device appears under `xcrun simctl list devices`)
xcrun simctl boot "iPhone 17"

# 2. Build the app bundle for the simulator
cd frontend/app && uv run flet build ios-simulator -v

# 3. Install and launch it on the booted device
xcrun simctl install booted frontend/app/build/ios-simulator/flet-techspotlight-app.app
xcrun simctl launch booted com.mycompany.flet-techspotlight-app

# 4. (Optional) capture a screenshot to verify what the device is showing
xcrun simctl io booted screenshot /tmp/sim.png
```

#### DeviceHub replaces the Simulator app (Xcode 26+)

There is no `Simulator.app` in Xcode 26 or later — don't go looking for it
or assume a broken Xcode install. Apple replaced it with **DeviceHub**,
shipped inside the Xcode bundle at
`Xcode.app/Contents/Applications/DeviceHub.app` (alongside Instruments,
FileMerge, etc., which all moved there too). Note that this is next to,
not inside, `Xcode.app/Contents/Developer`, which `xcode-select -p`
prints.

Notes from working with it:

- `simctl` drives simulators fine on its own — build, install, launch, and
  screenshots all work headlessly, with no GUI app running.
- To get the phone window on screen, open DeviceHub:

  ```bash
  open -a "$(xcode-select -p)/../Applications/DeviceHub.app"
  ```

- DeviceHub does not reliably auto-open a device window on launch, even
  with a booted simulator present. Opening it manually is the dependable
  path; use it to pick the simulator and display its screen.
- `open -a Simulator` fails by design on this Xcode version — that is the
  new layout, not damage. Reinstalling Xcode will not bring Simulator.app
  back.

#### Deployment target patch (required for Xcode 27+)

The flet build template hardcodes an iOS deployment target of
**13.0**, but Xcode 27 refuses deployment targets below **15.0**, so the
build fails with errors like:

```
The iOS deployment target "IPHONEOS_DEPLOYMENT_TARGET" is set to 13.0,
but the range of supported deployment target versions is 15.0 to 27.0.x
```

There is no config option to change this (`pyproject.toml` has no override,
and the template's `cookiecutter.json` exposes no variable), so the fix is
applied directly to the generated project in
`frontend/app/build/flutter/ios/` (which is git-ignored):

1. `Runner.xcodeproj/project.pbxproj` — replace all three occurrences of
   `IPHONEOS_DEPLOYMENT_TARGET = 13.0;` with `15.0`:

   ```bash
   sed -i '' 's/IPHONEOS_DEPLOYMENT_TARGET = 13\.0;/IPHONEOS_DEPLOYMENT_TARGET = 15.0;/g' \
     frontend/app/build/flutter/ios/Runner.xcodeproj/project.pbxproj
   ```

2. `Podfile` — raise the platform:

   ```ruby
   platform :ios, '15.0'
   ```

3. `Podfile` — inside the `post_install` block, add a floor so every pod
   target lands at 15.0 or above (pods may declare older minimums):

   ```ruby
   target.build_configurations.each do |config|
     current_min = config.build_settings['IPHONEOS_DEPLOYMENT_TARGET']
     if current_min.nil? || Gem::Version.new(current_min) < Gem::Version.new('15.0')
       config.build_settings['IPHONEOS_DEPLOYMENT_TARGET'] = '15.0'
     end
   end
   ```

**When to reapply:** the patch lives in regenerated build artifacts. Reapply
it whenever `flet build` re-renders the Flutter project — i.e. after a flet
upgrade, or when build options change in `pyproject.toml` (flet re-renders
when its template hash changes). If a build fails with the 13.0 error above,
reapplying the three edits is enough. A more durable alternative is keeping
a patched copy of the flet build template and building with
`flet build ios-simulator --template <patched-template-dir> --template-dir frontend/app/build`.

### macOS

```bash
cd frontend/app && flet build macos -v
```

For more details on building macOS package, refer to the [macOS Packaging Guide](https://flet.dev/docs/publish/macos/).

#### Deployment target patch (required for Xcode 27+)

The flet build template hardcodes a macOS deployment target of
**11.0** (and some pods declare **10.15**), but Xcode 27 refuses
deployment targets below **12.0**, so the build fails with errors like:

```
The macOS deployment target "MACOSX_DEPLOYMENT_TARGET" is set to 11.0,
but the range of supported deployment target versions is 12.0 to 27.0.x
```

There is no config option to change this (`pyproject.toml` has no
override), so the fix is applied directly to the generated project in
`frontend/app/build/flutter/macos/` (which is git-ignored):

1. `Runner.xcodeproj/project.pbxproj` — replace all occurrences of
   `MACOSX_DEPLOYMENT_TARGET = 11.0;` with `12.0`:

   ```bash
   sed -i '' 's/MACOSX_DEPLOYMENT_TARGET = [0-9.]*;/MACOSX_DEPLOYMENT_TARGET = 12.0;/g' \
     frontend/app/build/flutter/macos/Runner.xcodeproj/project.pbxproj
   ```

2. `Podfile` — raise the platform:

   ```ruby
   platform :osx, '12.0'
   ```

3. `Podfile` — inside the `post_install` block, add a floor so every pod
   target lands at 12.0 or above (pods may declare older minimums):

   ```ruby
   target.build_configurations.each do |config|
     current_min = config.build_settings['MACOSX_DEPLOYMENT_TARGET']
     if current_min.nil? || Gem::Version.new(current_min) < Gem::Version.new('12.0')
       config.build_settings['MACOSX_DEPLOYMENT_TARGET'] = '12.0'
     end
   end
   ```

**When to reapply:** same as the iOS patch above — reapply it whenever
flet re-renders the Flutter project (flet upgrade, or a build-option
change in `pyproject.toml`, such as editing `[tool.flet.app] path`).
If a build fails with the 11.0 error above, reapplying the three edits
is enough.

### Linux

```bash
cd frontend/app && flet build linux -v
```

For more details on building Linux package, refer to the [Linux Packaging Guide](https://flet.dev/docs/publish/linux/).

### Windows

```bash
cd frontend/app && flet build windows -v
```

For more details on building Windows package, refer to the [Windows Packaging Guide](https://flet.dev/docs/publish/windows/).

### Web

```bash
cd frontend/app && flet build web -v
```

For more details on building Web app, refer to the [Web Packaging Guide](https://flet.dev/docs/publish/web/).

## Presentation

`presentation/Flet_Presentation/` is a [Slidev](https://sli.dev/) deck for a
talk on building cross-platform apps with Python and Flet, using this repo
as the example. Its outline is `presentation.save/outline/outline.md`.
`slides.md` is still Slidev's starter content, ready to be replaced.

Run it with the Docker stack (http://127.0.0.1:3030, presenter view at
`/presenter/`; see [Docker](#docker)), or on the host with Node.js 20.19
or newer:

```bash
cd presentation/Flet_Presentation
npm install
npm run dev       # http://localhost:3030
npm run build     # static site in dist/
npm run export    # PDF; needs playwright-chromium (npm i -D playwright-chromium)
```
