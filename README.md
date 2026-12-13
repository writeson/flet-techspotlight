# FletTechspotlight app

![FletTechspotlight app](docs/images/flet-techspotlight.png)

## Project layout

A uv workspace with four member projects plus a shared library. The root
`uv.lock` pins the whole workspace; run `uv sync --project <member>` inside
a member directory to create its environment:

- `frontend/app` — the Flet app; `flet run` and `flet build` are executed here
  (build output lands in `frontend/app/build/`)
- `frontend/tests` — pytest suite for the app (`cd frontend/tests && uv run flet test
  --tests-dir .`; the runner provisions the Flutter host and executes the
  suite in host mode, where the app runs in-process against the real
  database — plain `uv run pytest` defaults to device mode, which needs
  the app window to stay open)
- `backend/app` — payments heatmap data generator
- `backend/tools` — census reference-data loaders (`load_state_boundaries.py`,
  `load_zcta_boundaries.py`) and the `verify_zcta_population.py` checker
- `shared` — the `heatmap-shared` package: database location resolution
  (`HEATMAP_DATA_DB` override) and SpatiaLite extension loading, shared by
  the backend members. `frontend/app` keeps its own copy of this logic in
  `database.py` because flet's packaging pip-installs `[project].dependencies`
  and cannot resolve workspace path dependencies

The pytest run renders a Flutter test host into `frontend/tests/build/`
(git-ignored). It needs the same macOS deployment-target patch as
`frontend/app/build/flutter/macos/` (see below) — reapply it to
`frontend/tests/build/flutter/macos/` whenever a dependency change re-renders
the host.

## Run the app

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

## Heatmap data

A background asyncio service populates the SQLite database that will feed
the Flet app's US payment heatmap (design: `docs/database-design.md`).

- **Database**: `database/heatmap_data.db` (git-ignored, created on first
  use), SQLite in WAL mode so the two processes can use it concurrently.
- **Schema**: a `payments` table (SQLModel) with `created_at` Unix epoch
  timestamps, `amount_cents` integer amounts, and `zipcode` / `state` /
  `state_name` location columns.
- **Generator**: `backend/app/main.py` inserts a batch of payments every
  5 seconds. Amounts range from 100 to 10000 cents; timestamps spread
  across the just-elapsed 5-second window; locations are weighted by
  state population and zip rank, shaped by a bell curve over 9-5 local
  business hours in each state's time zone, so the wave of activity
  follows the clock across the United States.
- **Flet side**: `frontend/app/database.py` reads the same file; the app shows
  a one-line payment summary until the heatmap UI lands. State-level
  filtering goes through the `v_payments_state` view (payments joined to
  the `zcta_state_mapping` table), and spatial point-in-state queries go
  through the `us_state_boundaries` table.

```bash
cd backend/app
uv sync

# Create the database, insert one batch, then exit
uv run python main.py --once

# ...or run the generator continuously
uv run python main.py
```

Override the database location for either side with the `HEATMAP_DATA_DB`
environment variable. Without the database, the app shows
"no heatmap data yet — run backend/app/main.py".

## Reference data and SpatiaLite

The database also carries reference tables for state filtering and spatial
queries (schema details in `docs/database-design.md`):

- `zcta_population` — 2020 census population per ZCTA, from
  `database/data_src/dexter_2631286119_extract.csv` plus a backfill from
  `zcta_population_2020.csv`
- `zcta_state_mapping` / `us_states` — ZCTA-to-state mapping and FIPS
  lookup tables used by the `v_payments_state` filter view
- `us_state_boundaries` — state polygons (SpatiaLite MULTIPOLYGON,
  SRID 4269) with a `SpatialIndex` R*Tree, loaded from the Census 2020
  shapefile in `database/data_src/cb_2020_us_state_500k/`
- `zcta_boundaries` — the same for all 33,791 ZCTAs, loaded from
  `database/data_src/cb_2020_us_zcta520_500k/` (grows the database to
  ~130 MB)

**SpatiaLite dependency**: the spatial queries (`find_state_at`) use the
SpatiaLite SQLite extension — required for those queries, so install it
with Homebrew:

```bash
brew install libspatialite
```

The rest of the app (payments summary, state filtering) works without it;
only the spatial point lookups need the extension.

After a database reset, or to enable state-filtered queries on a fresh
database, rebuild the reference tables from the source files:

```bash
cd backend/tools
uv sync
uv run python init_reference_tables.py   # us_states, zcta_state_mapping, v_payments_state
uv run python load_state_boundaries.py
uv run python load_zcta_boundaries.py

# Verify the imported data
uv run python verify_zcta_population.py
```
(all loaders default to `database/heatmap_data.db`; pass `--db` or set
`HEATMAP_DATA_DB` to target a different database.)

## CI

`.github/workflows/ci.yml` runs on every push to `main` and pull request:

- **lint** — `pre-commit run --all-files` (file hygiene, `ruff` lint/format,
  `ty` type check)
- **backend** — syncs `backend/app` and `backend/tools`, byte-compiles the
  generator sources
- **frontend-tests** — runs the Flet integration suite via
  `flet test --tests-dir .` on Ubuntu under `xvfb` (the test host
  auto-downloads the Flutter SDK it needs)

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
cd backend/tools
uv sync

# One-time: install the git hook
uv run pre-commit install

# Run against every tracked file (also done automatically on each commit)
uv run pre-commit run --all-files
```

Hooks auto-fix most findings (whitespace, EOF newlines, ruff lint/format);
re-stage and re-commit if the first attempt reports modified files.

## Build the app

### Android

```bash
cd frontend/app && flet build apk -v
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
xcrun simctl install booted frontend/app/build/ios-simulator/flet-techspotlight.app
xcrun simctl launch booted com.mycompany.flet-techspotlight

# 4. (Optional) capture a screenshot to verify what the device is showing
xcrun simctl io booted screenshot /tmp/sim.png
```

#### DeviceHub replaces the Simulator app (Xcode 26+)

There is no `Simulator.app` in Xcode 26 or later — don't go looking for it
or assume a broken Xcode install. Apple replaced it with **DeviceHub**,
shipped inside the Xcode bundle at
`Xcode.app/Contents/Applications/DeviceHub.app` (alongside Instruments,
FileMerge, etc., which all moved there too).

Notes from working with it:

- `simctl` drives simulators fine on its own — build, install, launch, and
  screenshots all work headlessly, with no GUI app running.
- To get the phone window on screen, open DeviceHub:

  ```bash
  open -a "$(xcode-select -p)/Applications/DeviceHub.app"
  ```

- DeviceHub does not reliably auto-open a device window on launch, even
  with a booted simulator present. Opening it manually is the dependable
  path; use it to pick the simulator and display its screen.
- `open -a Simulator` fails by design on this Xcode version — that is the
  new layout, not damage. Reinstalling Xcode will not bring Simulator.app
  back.

#### Deployment target patch (required for Xcode 27+)

The flet build template (v1.0.4) hardcodes an iOS deployment target of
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

The flet build template (v1.0.4) hardcodes a macOS deployment target of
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
