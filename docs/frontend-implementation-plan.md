# Frontend Implementation Plan: The Payments Heatmap App

Status: **implemented** (phases 1–7 and most of 9), with phase 0 checked
on desktop and in the Flet test host only, and the simulator builds of
phase 8 still to do. See
[Implementation notes](#implementation-notes) for what changed from the
plan and what hasn't been verified yet. Open questions 2–4 and 6–12 were
implemented with their recommended defaults.

This plan turns `frontend/app` from the starter counter screen into the
semi-realtime US payments heatmap described in `docs/database-design.md`. It
builds on the backend work in `docs/backend-implementation-plan.md`, which is
implemented: merchants, 10-second batches of 500–2000 payments, Alembic
migrations and 24-hour retention.

The app must run as **iOS and Android builds in the simulators** on the
developer's Mac (Q1), which can't read the database file directly. So this
plan also adds a **read-only REST API to the backend application**, served
over **plain HTTP on the Mac's localhost** (Q16). The app gets all its data
from that API on every platform (Q14). Everything runs on one Mac; real
phones and other networks are out of scope.

## Goals

- Show a **US map colored by payment activity**: each state's polygon is
  filled on a **light yellow (low) to dark red (high)** color scale. Selecting a state
  highlights its polygon outline (Q13). Nothing on the map is drawn as
  circles, and there is no zip-code drill-down on the map.
- **Update live** every 20 s (Q5). The generator inserts a batch every 10 s.
- Let the user **filter**: pick a state from the dropdown or by tapping the
  map, switch the metric (payment count or dollar volume), and change the
  time window.
- Show **summary numbers and a trend**: payments and volume in the window,
  payments per second, a per-minute line chart, top states and top merchants.
- **Run everywhere from one Python codebase**: the iOS simulator, the
  Android emulator, desktop and web, built with Flet's own extensions
  rather than embedded web views.

## Current state

- `frontend/app/main.py` (60 lines) is the Flet starter: a counter with a
  floating action button, a **State filter** `Dropdown` filled from
  `us_states`, and a one-line payments summary. It loads once and never
  refreshes.
- `frontend/app/database.py` reads the SQLite file directly with aiosqlite:
  `open_db()`, `load_payments_summary(state_abbr)`,
  `load_state_abbreviations()`, and the SpatiaLite point lookups
  `find_state_at` and `find_zcta_at`. A mobile build can't use any of it:
  the app runs inside the simulator's sandbox, not the repo, and the
  mobile builds have no SpatiaLite.
- `backend/app/main.py` is the payments generator only. There is no
  server, and no network API.
- `frontend/tests/test_main.py` holds the single counter test. Tests run in
  host mode (`flet test --tests-dir .`) against the real database file.
- **Dependencies**: `flet>=1.1.4` and `aiosqlite`. `frontend/tests` must
  mirror the app's runtime dependencies (see `AGENTS.md`).
- **Geometry in the database**: `us_state_boundaries` holds 56 SpatiaLite
  MULTIPOLYGONs at 1:500k, about 5 MB in total, plus centroid columns. It
  isn't in git: `database/` is fully git-ignored.

## Architecture

```
 everything on one Mac
┌──────────────────────────────┐                  ┌──────────────────────────────────┐
│ Flet app (frontend/app)      │   HTTP / JSON    │ backend/app (one asyncio process)│
│  desktop, web, iOS simulator │ ───────────────▶ │  ├─ payments generator (10 s)    │
│  → http://127.0.0.1:8000     │   every 20 s     │  └─ REST API (FastAPI + uvicorn) │
│  Android emulator            │ ◀─────────────── │     on 127.0.0.1:8000            │
│  → http://10.0.2.2:8000      │                  │          │ read-only              │
│  bundled assets/geo/*.json   │                  │          ▼                        │
└──────────────────────────────┘                  │  database/heatmap_data.db (WAL)   │
                                                  └──────────────────────────────────┘
```

- **The app never opens the database, on any platform** (Q14).
  `database.py` is replaced by `api_client.py`, and `aiosqlite` leaves the
  app's dependencies. Desktop and web use the same API as the simulators,
  so there is one data path to build and test.
- **The backend owns all SQL.** The aggregate queries this plan needs live
  in the backend, next to the schema and its migrations.
- **State geometry ships inside the app** as a bundled asset, so the map
  draws instantly and offline. The API returns only numbers.

## REST API (backend application)

### Hosting

- The API is a **FastAPI** app served by **uvicorn**, running **in the same
  asyncio process as the generator**. The app's lifespan (`backend/app/api.py`)
  starts the generator as a periodic asyncio task and cancels it at
  shutdown, so one command (`backend/app/main.py`) runs the whole backend,
  and `uvicorn api:app` or FastAPI's test client behave the same way. It
  must run with one worker: each worker would start its own generator.
  *(Implemented, with `/api/v1/health`.)*
- New flags:
  - `--host` (default `127.0.0.1`) and `--port` (default `8000`). The
    default host is all the simulators need (see
    [Plain HTTP for the simulators](#plain-http-for-the-simulators)), so
    the API is never reachable from the network.
  - `--no-api` runs the generator alone, as today.
  - `--api-only` serves the API without generating, for example against a
    copy of the database or in tests.
- At startup the server logs the URLs to use: `http://127.0.0.1:8000` for
  desktop, web and the iOS simulator, and `http://10.0.2.2:8000` for the
  Android emulator.
- The API checks the schema revision at startup, like the generator does
  (`require_schema_head`).

### Reading the database

- The API only reads. It opens SQLite in **read-only mode**
  (`file:...?mode=ro`) through its own SQLAlchemy async engine, with
  `busy_timeout=5000`. WAL lets it read while the generator writes.
- **One query per refresh, however many clients.** Responses are cached in
  memory per `(endpoint, parameters)` for 5 s, so desktop, web and both
  simulators running at once cost about the same as one client.
- Query code lives in `backend/app/queries.py`, separate from the route
  handlers, so it can be tested on its own.

### Endpoints

All endpoints are `GET` and return JSON, under a versioned prefix `/api/v1`.
Amounts are integer cents and timestamps are Unix epoch seconds, as in the
database. Every response includes `as_of`, the server time the data was
read. FastAPI publishes the OpenAPI description at `/docs` and
`/openapi.json`.

| Endpoint | Parameters | Returns |
|---|---|---|
| `/api/v1/health` | none | `status`, `schema_revision`, `merchants`, `latest_payment_at` (lets the app show "generator stopped") |
| `/api/v1/states` | none | `[{fips, abbr, name}]`, the 50 states and DC |
| `/api/v1/dashboard` | `window` (seconds), `state` (optional), `top` (default 10), `zip_states` (added later) | Everything one refresh needs, in one round trip: per-state activity, KPIs, the per-minute series, top states and top merchants |
| `/api/v1/activity/states` | `window` | `[{state, count, sum_cents}]` |
| `/api/v1/kpis` | `window`, `state` | `count`, `sum_cents`, `per_second` |
| `/api/v1/timeseries` | `minutes` (default 60), `state` | `[{minute, count, sum_cents}]` |
| `/api/v1/merchants/top` | `window`, `state`, `n`, `brand` (optional, e.g. `Aspen Dental`) | `[{id, name, brand, specialty, city, state, count, sum_cents}]` |

- **The app's refresh uses only `/dashboard`.** It is one request every
  20 s, which keeps each refresh to a single round trip. The single-purpose endpoints exist for
  scripts, other clients and debugging, and share the same query code.
- **Per-state activity always covers every state**, even when a state is
  selected, so the map stays colored while the panel numbers filter to
  the selection.
- **Validation.** `window` must be one of 300, 900 or 3600 (Q4), and
  `state` one of the abbreviations in `us_states`. Anything else is a 422
  with FastAPI's standard error body.
- **Response models** are Pydantic classes in `backend/app/schemas.py`. They
  define the OpenAPI schema, and the app's client parses the same JSON
  shapes.
- **No authentication** (Q15). The API is read-only, serves synthetic demo
  data, and listens only on the Mac's localhost.
- **CORS** is off by default. `flet run --web` makes its requests from the
  Python server, not the browser, so it doesn't need CORS. A static web
  build (`flet build web`, Python running in the browser) would, so
  `--cors-origin` can allow it.

### Plain HTTP for the simulators

The API is plain `http://` (Q16), with no certificates and no tunnel. That
works because every client runs on the same Mac:

| Client | API address | Why it works |
|---|---|---|
| Desktop (`flet run`), web (`flet run --web`) | `http://127.0.0.1:8000` | Same machine as the backend |
| iOS simulator | `http://127.0.0.1:8000` | The simulator shares the Mac's network, including its localhost |
| Android emulator | `http://10.0.2.2:8000` | The emulator's built-in alias for the Mac's localhost |

- **Platform HTTP rules.** iOS (App Transport Security) and Android 9+
  (cleartext traffic) block plain HTTP by default, but those rules are
  enforced by each platform's own networking libraries. The Flet app makes
  its requests from Python (`httpx` over Python's sockets), which those
  rules most likely don't cover, so no exceptions should be needed. **The
  Phase 0 spike confirms this.** If either platform does block it, the
  build adds the narrowest opt-out:
  - iOS: `NSAppTransportSecurity` → `NSAllowsLocalNetworking` in
    `Info.plist`, which allows HTTP to `localhost` only, through `flet
    build`'s `Info.plist` settings.
  - Android: a network security config allowing cleartext to `10.0.2.2`
    only.
- **No local-network permission prompt.** `localhost` and `10.0.2.2` both
  stay on the Mac, so iOS doesn't ask for local-network access and the
  backend never listens on the Wi-Fi.
- **Real phones are out of scope.** They would need the backend on the
  network (`--host 0.0.0.0`) and the Mac's network address, and probably
  the opt-outs above. Nothing in this design prevents adding that later.

### Dependencies

- `backend/app` adds `fastapi` and `uvicorn`. `backend/tests` adds `httpx2`
  for FastAPI's test client (Starlette's preferred client). Pin each to a
  release at least two weeks old, then run `uv lock`.
- Add an Alembic migration `0005` for an index serving the time-window
  aggregates, and bump `SCHEMA_HEAD`. *(Implemented as a covering index;
  see [Implementation notes](#implementation-notes).)*

## Key technology decisions (app)

### Map: `flet-map` 1.1.4

`flet-map` is Flet's official map extension. It wraps Flutter's
`flutter_map`, and its 1.1.4 release pins `flet==1.1.4`, matching this repo.
The plan uses these parts of it:

| Need | flet-map API |
|---|---|
| Map canvas, camera, zoom limits | `Map(layers=..., initial_camera_fit=..., min_zoom, max_zoom, bgcolor)` |
| State coloring and the selected outline | `PolygonLayer` of `PolygonMarker(coordinates, color, border_color, border_stroke_width, label)`, one per state |
| State labels | `MarkerLayer` of `Marker(content=...)` |
| Optional base map | `TileLayer(url_template=...)` plus `SimpleAttribution` |
| Interaction | `on_tap` (`MapTapEvent` gives lat/lon), `move_to`, `zoom_to`, `center_on` |

`CircleLayer` is not used.

**Base map: none by default.** The map draws only the state polygons on a
plain background. That needs no tile server (the map draws offline, and
tests stay network-free per `AGENTS.md`), avoids tile-server usage
policies, and looks clean for a heatmap. A `TileLayer` can be switched on
later (Q2).

### Charts: `flet-charts` 1.1.4

`LineChart` shows payments per minute, and `BarChart` shows the top states
or merchants. It also pins `flet==1.1.4`.

### Color scale: light yellow (low) to dark red (high)

- **Palette.** The 9-step ColorBrewer *YlOrRd* scheme, in its own order
  (it replaced a reversed *RdYlBu*, blue to red):

  | step | 1 (low) | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 (high) |
  |---|---|---|---|---|---|---|---|---|---|
  | color | `#ffffcc` | `#ffeda0` | `#fed976` | `#feb24c` | `#fd8d3c` | `#fc4e2a` | `#e31a1c` | `#bd0026` | `#800026` |

  YlOrRd is a single-direction (sequential) scheme ordered by lightness,
  so "more" always reads as "darker", and it stays readable for the common
  forms of color blindness, unlike a full rainbow. Its lowest step is
  almost white: in light mode the quietest states rely on their gray
  outline to stand out from the page. The legend and tooltips also give
  the numbers, so the map never depends on color alone.
- **Labels** on the state polygons are black or white, whichever contrasts
  more with the fill (`colors.needs_white_text`): white on steps 7–9.
- **Log scale.** State values span more than 50× (California versus
  Wyoming), so the nine steps are equal widths in log space, between the
  smallest and largest nonzero state values in the current window.
  Otherwise a few large states would be dark red and every other state
  pale yellow.
- **The scale always spans all states.** Selecting a state doesn't rescale
  the colors, so a state's color means the same thing whether or not it is
  selected.
- **No payments** gets a neutral gray fill (`#bdbdbd` in light mode,
  `#424242` in dark), not the lowest yellow.
- **The legend** shows the step boundaries in the current metric's units
  ("120 – 400 payments", "$12k – $38k").
- **Both themes use the same fill colors.** Borders and labels change per
  theme: dark gray borders on light backgrounds, light gray on dark.
- `colors.py` holds the palette and the bucketing. It doesn't import Flet,
  so it is unit-tested directly.

### Selected state: a highlighted outline

Selecting a state (Q13) keeps its fill color and highlights its **polygon
outline**: a thick border (4 px versus 1 px) in a contrasting color, black
in light mode and white in dark mode, drawn on top of the neighboring
states. The other states stay as they are. The camera fits the state's
bounding box, and the side panel's numbers, chart and top lists filter to
it. There is no zip-code layer.

### Geometry: a bundled, simplified state asset

Drawing the full 1:500k outlines (about 5 MB) on every update would be
slow, and the mobile builds have no SpatiaLite. So:

- A new tool, `backend/tools/export_map_geometry.py`, reads
  `cb_2020_us_state_500k` with geopandas (already a `backend/tools`
  dependency). It simplifies the outlines (Douglas-Peucker, about 0.01°
  tolerance, checked visually) and writes
  `frontend/app/assets/geo/us_states.json`: per state, the FIPS code,
  abbreviation, name, centroid, bounding box and simplified rings. Target
  size: under 400 KB.
- **The asset is committed to git** (Q9). It is derived from public-domain
  Census data, and committing it means a fresh clone, CI and every mobile
  build can draw the map without the git-ignored source files.
- **Tap-to-select works on every platform.** It runs a point-in-polygon
  test in pure Python (ray casting) against the 56 simplified state shapes
  already in memory, about 30 lines with no new dependency. `find_state_at`
  and `find_zcta_at` (SpatiaLite) are no longer needed.

### Live updates: polling the API

The app polls; nothing is pushed. One background task (`page.run_task`)
runs every `REFRESH_SECONDS = 20` (Q5). Each run:

1. Requests `/api/v1/dashboard` for the current filter.
2. Updates only the controls whose values changed (polygon colors,
   numbers, chart points), then calls `page.update()` once.
3. Skips a cycle if the previous refresh is still running, rather than
   stacking requests.

Filter changes (state, metric, window) trigger an immediate refresh instead
of waiting for the next tick.

The header shows "Live · updated 14:32:05" and a pause/resume button.
Pausing stops the refresh task, which is handy when presenting.

**Network problems.** A failed request keeps the last data on screen and
changes the header to "Offline · last updated 14:31:45". Retries back off
from 5 s up to 60 s, then return to the normal cycle once a request
succeeds. If `/health` reports that `latest_payment_at` is more than a
minute old, the header says "Generator stopped".

### Server address

Every client runs on the same Mac, so the address is fixed per platform and
there is no settings screen. `settings.py` picks it from `page.platform`:

- Android: `http://10.0.2.2:8000` (the emulator's alias for the Mac).
- Everything else, including iOS: `http://127.0.0.1:8000` (not
  `localhost`; see [Implementation notes](#implementation-notes)).
- The `HEATMAP_API_URL` environment variable overrides it on desktop and
  web, for tests and for a backend on another port.

If the backend isn't running, the app shows "Offline" and keeps retrying
(see Network problems above), and the empty state says to start
`backend/app/main.py`.

## Screen design

```
┌──────────────────────────────────────────────────────────────────────┐
│ US Payments Heatmap            ● Live · updated 14:32:05   [⏸] [☀/☾] │
├───────────────────────────────────────────────┬──────────────────────┤
│                                               │ State   [All states▾]│
│                                               │ Metric  (Count|$)    │
│              MAP (flet-map)                   │ Window  (5m|15m|1h)  │
│   state polygons, yellow (low) → red (high);  │──────────────────────│
│   the selected state has a thick outline      │ 128,430 payments     │
│                                               │ $6.52M volume        │
│                                               │ 142 payments/s       │
│ ┌ low ■■■■■■■■■ high ┐          [AK] [HI] [US] │──────────────────────│
│   yellow ────── red                           │ per-minute LineChart │
│                                               │──────────────────────│
│                                               │ Top states / Top     │
│                                               │ merchants (BarChart) │
└───────────────────────────────────────────────┴──────────────────────┘
```

- **Responsive layout.** `ResponsiveRow`: on tablets, desktop and wide web
  windows, the map takes 8 of 12 columns beside the side panel. On
  phone-sized screens and narrow windows, the map fills the top of the screen and the panel
  scrolls below it. A phone-sized screen in landscape uses the
  side-by-side layout.
- **Legend.** Nine swatches from light yellow to dark red with the step boundaries in
  the current metric's units, plus a gray "no payments" swatch.
- **Alaska, Hawaii and territories.** The map is geographic, so it opens
  fitted to the contiguous US. Quick-jump chips (AK, HI, US) move the camera
  (Q7).
- **Theme.** Light and dark modes using Material 3 with a seed color. The
  fill scale is the same in both, and borders and labels change per theme
  (see [Color scale](#color-scale-light-yellow-low-to-dark-red-high)).
- **Touch targets.** Chips, toggles and buttons are at least 48 dp, for
  the mobile layouts.
- **The counter and floating action button are removed** (Q6).

## Interaction design

| Action | Result |
|---|---|
| Pick a state in the dropdown, or click (tap) a state on the map | The state's polygon outline is highlighted, the camera fits the state and shows its zip codes, and the panel numbers, chart and top lists filter to it |
| Tap outside any state, press **US**, or pick "All states" | The outline highlight clears, the camera returns to the contiguous US, and the panel shows national numbers |
| Change the metric (Count or $) | Polygon colors, legend and charts switch metric |
| Change the window (5m / 15m / 1h) | All numbers and colors recompute for the new window |
| Hover a state (desktop and web) | A tooltip shows the state name, payment count and volume in the window |
| Tap a state (iOS and Android) | Selects it as above; the panel's first tile shows the state name with its count and volume, standing in for hover tooltips |
| Right-click (long-press on touch screens) a zip code or 3-digit area drawn on the map | A bottom sheet shows where it ranks among its peers (a zip code among its state's, a 3-digit area among the country's), their median, middle half, max and share with no payments, and a log-binned bar chart; it updates with each refresh |

## App modules

The flat module layout stays (`AGENTS.md`: no packages without updating ty's
`root` and the tests' `pythonpath`):

```
frontend/app/
  main.py          # ft.run(main): builds the page, wires state + refresh
  api_client.py    # httpx.AsyncClient wrapper: typed calls to /api/v1, timeouts, retries
  models.py        # dataclasses the UI uses (StateActivity, Kpis, Point, TopMerchant, ...)
  settings.py      # API base URL per platform (localhost or 10.0.2.2), env override
  geometry.py      # loads assets/geo/us_states.json; point-in-polygon; bboxes
  colors.py        # yellow-to-red palette, log-scale bucketing, legend stops
  heatmap.py       # builds and updates the flet-map Map and its state polygon layer
  panel.py         # side panel: filters, KPI tiles, charts, top lists
  app_state.py     # dataclass: selected state, metric, window, paused, last update
  refresh.py       # the polling task: request → diff → page.update(); backoff
  stats.py         # zip-code distribution: quartiles, rank, log bins; axis ticks
  zip_stats.py     # the zip-code distribution bottom sheet
  assets/geo/us_states.json
```

`database.py` is deleted. The pure-logic modules (`models`, `settings`,
`geometry`, `colors`, `app_state`) don't import Flet, so they can be
unit-tested quickly. `api_client.py` parses JSON into `models.py`
dataclasses, so the UI never sees raw JSON. It must stay self-contained (no
`heatmap-shared` import), because `flet build` packaging can't resolve
workspace dependencies.

## Dependencies and build

- `frontend/app`: add `flet-map==1.1.4`, `flet-charts==1.1.4` and `httpx`,
  and remove `aiosqlite`. **Mirror the same list in `frontend/tests`**,
  then run `uv lock` at the root and `uv sync --all-packages`. Flet itself
  depends on httpx on non-web platforms, but the app declares it because
  it imports it directly.
- Flet extensions include Flutter code. `flet build` picks them up from
  the dependencies, but adding them changes the generated Flutter project.
  **Reapply the Xcode 27 deployment-target patches** (README) after the
  first build.
- **Simulator builds.** The iOS simulator build (see the README's
  "iOS simulator" section) and `flet build apk` installed on the Android
  emulator. The Android build needs the `INTERNET` permission, even for
  `10.0.2.2`. HTTP opt-outs are added only if Phase 0 shows they are
  needed. The geometry asset is bundled automatically from `assets/`.
- Your cached Flet desktop client is the "desktop-full" variant, which
  should include the official extensions under `flet run`. Phase 0 checks
  this before anything depends on it.
- Keep flet, flet-map and flet-charts on the same version. Upgrade them
  together, and never to the `1.2.0.dev` pre-releases.

## Testing

- **API tests** (`backend/tests/test_api.py`): FastAPI's test client
  against the existing fixture database (migrations plus the 14-ZCTA
  fixture plus generated merchants and payments). They check every
  endpoint's numbers against direct SQL, parameter validation (422s), the
  5 s cache, the schema-revision check, and that the API never writes.
- **Contract fixtures.** A backend test saves a real `/dashboard` and
  `/health` response to `frontend/tests/fixtures/api/*.json`, and fails if
  the committed copies are out of date. The frontend tests parse those
  files, so a change to the API's JSON breaks the frontend tests rather
  than the running app.
- **App unit tests** (no Flet host needed): color bucketing and the log
  scale (the lowest value is step 1, the highest step 9, zero is gray),
  point-in-polygon on the real asset (a known point in Ohio returns OH; a
  point in the Gulf returns None), `api_client` parsing the contract
  fixtures, the per-platform API address, and backoff timing.
- **UI tests** (host mode, `flet_app` fixture): the app points
  `HEATMAP_API_URL` at a small stub server that the test starts on a free
  local port and that serves the contract fixtures. No backend process or
  real database is needed. Controls are found by `key`:
  - the app loads and shows the fixture's KPI numbers;
  - picking "OH" in the state filter highlights its outline, keeps its
    fill color, and changes the panel numbers;
  - the metric toggle changes the legend units;
  - stopping the stub server shows "Offline", and restarting it recovers;
  - pause stops the "updated" timestamp from advancing.

  The existing counter test is removed along with the counter.
- **Map rendering in CI.** The CI `frontend-tests` job runs under `xvfb`
  with no tile layer, so there is no network use beyond the local stub
  server. If the map extension can't render in the CI host, map tests are
  marked to skip there, and the data and panel tests still run.
- **Manual checklist** per phase: the iOS simulator, the Android emulator,
  desktop (`flet run`) and web (`flet run --web`); narrow and wide layouts;
  light and dark mode; the generator running versus stopped; and the
  backend not running.

## Implementation phases

Each phase ends in a runnable app and its own commit.

0. **Spike (one day).** In a scratch branch, add flet-map and flet-charts.
   Render the 56 simplified state polygons, recolor them every second, and
   toggle a thick outline on one. Run it under `flet run` (desktop),
   `flet run --web`, the `flet test` host, the iOS simulator and the
   Android emulator. Confirm both simulator builds reach a plain-HTTP test
   endpoint on the Mac (`localhost` from iOS, `10.0.2.2` from Android) with
   default transport settings, and add the narrow opt-outs if not.
   Deliverable: go/no-go on flet-map, the simplification tolerance, and the
   HTTP settings.
1. **Geometry export.** `export_map_geometry.py`, the committed state asset,
   and `geometry.py` with point-in-polygon and its tests.
2. **REST API.** FastAPI and uvicorn in `backend/app`, the new flags,
   `queries.py`,
   `schemas.py`, the endpoints, the cache, migration `0005` (composite
   index), the API tests and contract fixtures, and timing with an hour of
   generator data.
3. **App shell.** Remove the counter and `database.py`; add `api_client`,
   the per-platform API address, the responsive layout, header, app state,
   the refresh task with pause and backoff, and theme switching.
4. **State heatmap.** The state polygon layer, the yellow-to-red scale, the
   legend, hover tooltips, and live recoloring.
5. **Selection.** Tap and dropdown selection, the highlighted outline,
   camera moves, panel filtering, and the AK/HI/US chips.
6. **Side panel.** KPI tiles, the per-minute `LineChart`, and the top states
   `BarChart`.
7. **Merchants.** A top merchants list, an "Aspen Dental only" filter
   (`brand` on `/merchants/top`), and merchant counts in tooltips (Q8).
8. **Simulator builds.** `[tool.flet]` app name, bundle ID and icon (Q10),
   the iOS simulator and Android emulator builds, any HTTP opt-outs from
   Phase 0, and the manual checklist in both simulators.
9. **Polish and documentation.** Empty and error states, accessibility
   (contrast, keyboard focus, labels not tied only to color), README
   screenshots and instructions for running the backend and the two
   simulators, and updates to `AGENTS.md` (new modules,
   dependencies, the asset tool, the API) and `docs/database-design.md`.

## Implementation notes

What was built differs from the plan above in these ways, each for a
reason found while building it:

- **Zip codes, added after the first build.** This replaces "there is no
  zip-code layer" above. The map starts on the states view and switches
  to zip codes on its own when a state is selected or the map is zoomed in
  (an earlier **Map** toggle between the two was removed). With zip codes
  showing:
  - Each zip code is its own `PolygonMarker` in a zip layer drawn above
    the states. No circles. Zip codes without payments (or without a
    rate) are transparent, and the states underneath show their
    state-level color at 35% opacity (`STATE_FADE`), so the map is never
    mostly empty. The selected state is the exception: under its zip
    codes it is a plain backdrop (white, or black in dark mode;
    `SELECTED_BACKDROP_*` in `colors.py`), so its zip codes without
    payments read as empty instead of taking the state's color.
  - Only zip codes with merchants are drawn, since payments only ever
    happen there. `init_merchants.py` now puts at least one practice in
    every populated ZCTA (40,000 merchants), so that is all 33,499.
    `export_map_geometry.py` writes `assets/geo/us_zips.json.gz` (gzipped, about 1.7 MB) from
    `cb_2020_us_zcta520_500k` and the `merchants` table (rerun it after
    reloading merchants). To keep 33,499 polygons drawable, each is
    simplified in proportion to its size (15% of its larger side, at least
    0.004°), keeping the coverage's topology: each border between two zip
    codes is simplified once, with the smaller one's tolerance, and both
    use it (`backend/tools/coverage.py`), so neighbors don't overlap.
    Simplifying each zip code on its own, as the first version did, left
    6.3% of the area overlapping and 5,584 zip codes more than a quarter
    covered by a neighbor. Holes (usually a zip code inside another) are
    cut into the ring with a zero-width slit, since flet-map can't draw
    holes: 322k points, 8.7 MB (1.7 MB gzipped, as it ships). Shapes
    are rough when zoomed in.
  - **Only the zip codes in view are drawn.** All 33,499 at once made
    every update take over a second in the test host and broke the UI
    tests, and read as specks at country scale. Now the zip layer is empty
    when zoomed out (the map shows solid state colors, the "per state"
    legend and a "Zoom in or pick a state to see zip codes" hint). It
    fills with the zip codes in view when a state is selected (always) or
    the zoom reaches `ZIP_MIN_ZOOM` (5.5, about one large state on
    screen), at most `MAX_VISIBLE_ZIPS` (4,000; a selected state's own
    zip codes if its view holds more). The view is recomputed 0.3 s after
    the camera stops (`on_position_change`) and directly after a camera
    move the app makes. Polygons are built the first time a zip code comes
    into view. `geometry.bbox_for_camera` turns the camera into the
    visible area, the inverse of `camera_for_bbox`.
  - A 1° grid (`geometry.ZipIndex`) finds the zip code under the pointer
    and the zip codes in view.
  - With 40,000 merchants, joining every payment to its merchant in SQL
    took 0.5–0.9 s per query. The API now reads per-merchant totals once
    per request (`queries.window_totals`, pinned to
    `idx_payments_window` with `INDEXED BY`, because SQLite otherwise
    scans the whole table through `idx_payments_merchant_id`) and sums
    states, zip codes, KPIs and top merchants in Python from a cached
    merchant directory. Responses are gzipped (the zip list is up to
    ~2 MB of JSON, ~300 KB compressed). A dashboard takes 0.3–0.6 s.
  - The color scale spans every zip code in the country; the legend says
    "per zip code". The hover card shows the zip code, its city and state.
  - Tapping still selects the state. The panel's bar chart shows the top
    states, or the selected state's top zip codes, colored on the same
    scale as the map.
  - `/api/v1/dashboard` gained a `zips` list (zip code, state, count,
    volume, for the whole country), and `/api/v1/activity/zips` returns
    the same on its own. Switching views doesn't refetch.
- **Performance pass (after zip codes and per-capita rates).** Measured
  by driving the desktop app with a script that timed Flet's patches:
  - **Zip codes only for the states drawn.** `/api/v1/dashboard` takes
    `zip_states` (comma-separated) and returns zip rows only for those
    states, none when it is omitted; `/api/v1/activity/zips` still has them
    all. The color scale still spans every zip code in the country, so the
    response adds `zip_scales`: `{low, high, capped}` for count, volume and
    both per-100k rates, worked out by the API the same way as
    `ColorScale.from_values` (`MIN_POPULATION`, `PER_CAPITA` and
    `CAP_QUANTILE` are duplicated in `api.py` and must match the app). The
    app asks for `HeatmapView.zip_states_needed` (the selected state, else
    the states of the zip codes in view) and refreshes at once when the
    camera brings in a state the data doesn't cover. A states-view poll
    went from 1.6 MB of JSON (240 KB gzipped) to 9 KB; California's, 116 KB.
  - **A selected state draws only its own zip codes**, not the neighbors'
    inside its bounding box: California's view went from 2,847 polygons to
    1,795.
  - **No whole-page updates on the hot paths.** Flet diffs every point of
    every marker under a control it updates, so `page.update()` cost
    30-80 ms. Worse, Flet updates the whole page after every event whose
    handler doesn't call `update()` itself, and a camera animation fires
    about 50 `on_position_change` events: selecting a state spent 1.8 s,
    and deselecting 3.9 s, in those updates. The map's camera, hover and
    resize handlers now call `ft.context.disable_auto_update()`, and the
    app sends targeted updates (`HeatmapApp.push`): the panel, the status
    line, and `HeatmapView.flush`, which sends the markers whose colors
    changed (their whole layer above `MAX_MARKER_UPDATES`, 300) plus any
    control that changed shape. The legend is rebuilt only when its scale
    changes. Now selecting a state takes 0.19 s, deselecting 0.1 s, and a
    refresh with zip codes showing 10 ms instead of 79 ms.
- **Zip-code distribution popup.** Tapping a drawn zip code opens a
  bottom sheet (`zip_stats.py`, key `zip_stats`) for that zip code's state;
  a tap anywhere else still selects the state under it. It compares the
  zip code with the others in its state, for the current metric and
  measure. Zip codes with an outline but no payments count as 0 for
  totals; for rates, zip codes too small to rate are left out.
  - **Where it stands first:** "Busier than 72% of Colorado's zip codes ·
    #82 of 522" (equal values share a rank), or "No payments, like 375 of
    Colorado's 522 zip codes".
  - **Median-based numbers:** zip codes, median, middle half (25th-75th
    percentile), max and the share with no payments. The values are
    heavily skewed (payments follow practice size and zip-code density: a
    few busy zip codes, many quiet ones), so the mean and standard
    deviation would mislead and aren't shown.
  - **A log-binned bar chart:** a "none" bar for zeros, then bins growing
    1-2-5-10 (`stats.log_bins`; whole powers of ten beyond 12 bins),
    empty ones kept so the bars read as one scale. Each bar is labeled
    with its lower edge and its tooltip gives the range. The tapped zip
    code's bar is red and the median's outlined. On a linear axis the busy
    few squeezed everyone else into the leftmost tenth.
  - A first version drew a normal curve over an equal-width histogram;
    it fit this data badly (half a bell squashed against 0) and was
    dropped.
  - Every refresh recomputes it while it is open, sending only the
    sheet's controls. The statistics are in `stats.py`, which doesn't
    import Flet. fl_chart draws a custom axis label only on a tick, and
    ticks fall on multiples of the label spacing, so the y axis uses
    `stats.axis_ticks`.
- **3-digit zip areas in the country view; right-click for details.**
  The states view showed one color per state, hiding where in a state
  the payments are. Zoomed out, the map now draws the zip codes merged by
  their first three digits (about 890 areas, roughly the USPS sectional
  centers; `us_zip3.json.gz`, about 26,000 points, from
  `export_map_geometry.py`), each on a scale over every area, with the
  state borders and abbreviations in a layer above them. The dashboard
  adds `prefixes` (every area's count, volume and population, always the
  whole country), so the app computes the areas' scale like the states'.
  A left click (tap) now always selects the state under it, zooming in
  to its zip codes; the details popup moved to a right-click
  (`on_secondary_tap`) or, on touch screens, a long press
  (`on_long_press`), and also covers 3-digit areas, compared with every
  area in the country (a state has too few for a useful chart). On the
  web the browser's context menu is disabled so the right-click reaches
  the map.
- **Per-capita rates.** A **Measure** toggle in the panel (key
  `per_capita`): **Total** (the default) or **Per 100k residents**.
  - Populations are 2020 census counts from `zcta_density`: a zip code's
    own, and a state's as the sum of its ZCTAs (within 0.1% of the
    official count). The API adds `population` to every `states` and
    `zips` row and to `kpis` (the selected state, or the US); the backend
    reads them once and keeps them.
  - Rate = value / population × 100,000, for count and for volume. Areas
    under `MIN_POPULATION` (1,000) residents get no rate and stay gray.
  - Rate scales cap at the 99th percentile (`CAP_QUANTILE`); values above
    it take the top color and the legend's top reads "N+". Total scales
    are unchanged (log, min to max).
  - The bar chart ranks by the rate, the hover card adds the rate and
    population, and the KPIs add a per-100k line. Switching doesn't
    refetch.
  - The generator places merchants by `population × sqrt(density)`, so
    even per capita, dense states (NY, DC, CA) run warmer than rural ones.

- **Covering index instead of `(created_at, state)`.** Measured on a copy
  of the database with an hour of generator data (about 405 000 payments),
  `(created_at, state)` was no faster than the existing `created_at` index
  for the per-state aggregate (0.18 s → 0.20 s), because SQLite still read
  every row for `amount_cents`. Migration `0005` instead adds
  `idx_payments_window ON payments(created_at, state, amount_cents,
  merchant_id)`, which answers the aggregates from the index alone (0.10 s
  nationally, 0.08 s → 0.01 s for one state), and drops the now-redundant
  `idx_payments_created_at`.
- **`127.0.0.1`, not `localhost`.** On the development Mac, Docker Desktop
  listens on port 8000 over IPv6, and `localhost` resolves to `::1` first,
  so requests to `http://localhost:8000` reached Docker (404) instead of
  the backend, which binds IPv4 `127.0.0.1`. The app and the startup log
  use `http://127.0.0.1:8000`; the iOS Simulator shares the Mac's network,
  so the same address works there.
- **`window` validation.** `Literal[300, 900, 3600]` rejects every query
  string value (Pydantic won't coerce `"900"` to an int literal), so
  `window` is an `int` checked against the allowed values. Errors are still
  422s with FastAPI's error body, and OpenAPI lists the allowed values.
- **"Generator stopped"** is judged from `/dashboard`'s
  `latest_payment_at` (more than 60 s before `as_of`), so a refresh stays a
  single request; `/health` isn't polled.
- **Layout.** A `ResponsiveRow` can't give the map a bounded height in
  both layouts, so `main.py` switches between a side-by-side row (width
  ≥ 900 px, or landscape ≥ 600 px) and a scrolling column (map at half the
  screen height) on `page.on_resize`.
- **Selected outline** is a second `PolygonLayer` drawn above the state
  layer, so neighboring borders never cover it.
- **Hover tooltips** are a card overlaid on the map (state name, count,
  volume), updated only when the pointer crosses into another state.
- **Camera.** flet-map can't fit bounds after it starts, so `geometry.py`
  computes a Web Mercator center and zoom for a bounding box and the map's
  measured size (`on_size_change`), and the app calls `move_to`.
- **Geometry asset.** 51 shapes (50 states and DC), 142 polygons, about
  18 000 points, 315 KB. Islands under 0.01 square degrees are dropped, as
  are the Aleutians west of 180°, which would otherwise stretch Alaska's
  box around the globe. Holes are dropped (none matter at this scale).
- **Pause** also holds filter changes: while paused nothing is requested,
  and resuming refreshes at once with the current filters.
- **UI tests run in device mode.** In flet 1.1.4, `flet test` always runs
  the app inside the provisioned Flutter host, and that host can't run host
  mode, so tests drive the app only through the widget tree. They check
  the visible numbers, status text, legend units and the stub server's
  request log. They can't inspect polygon colors or the outline, and
  full-app screenshots work only on Android and iOS, so the map's look is
  checked by hand.
- **`[tool.flet]`.** The product name is "US Payments Heatmap". The org
  (`com.mycompany`) and therefore the bundle ID are unchanged until Q10 is
  settled.

**Verified:** backend tests (66, including every endpoint against direct
SQL, 422s, the cache, read-only access, CORS and the contract fixtures);
frontend unit tests (31) and UI tests (6) in the macOS Flet test host
(flet-map and flet-charts render there); and `flet run` on macOS against
the real backend (its `/dashboard` requests succeed as states are picked;
no screen capture was taken).

**Not verified yet:** `flet run --web`; the iOS Simulator and Android
emulator builds (phase 8), including whether either blocks plain HTTP
from Python; a visual check of the map on each platform; and CI's Linux
`xvfb` run with the new extensions.

## Risks

| Risk | Mitigation |
|---|---|
| flet-map doesn't run under `flet run`, the test host or in a simulator | Phase 0 spike. Fall back to drawing the simplified polygons with `ft.canvas` and Flet's own paths, in an equirectangular projection, which needs no extension. |
| A simulator blocks plain HTTP | Checked in Phase 0; the narrow opt-outs (`localhost` on iOS, `10.0.2.2` on Android) fix it. |
| The backend isn't running, or the emulator can't reach it | The startup log prints both addresses; the app shows "Offline" with retries and an empty state naming the command to run. |
| Aggregate queries exceed the refresh budget once there are hours of data | Composite index (migration `0005`); the 5 s response cache; a shorter default window; rollup table fallback (Q11). |

## Clarification questions

Please answer inline. The **recommended default** is what this plan assumes.

### Answered

1. **Target platforms for the demo.** *Answered:* iOS and Android in the
   simulators on the developer's Mac (no real devices), plus desktop and
   web, all getting their data from the backend's REST API.
5. **Refresh rate.** *Answered:* 20 s.
13. **Selected state.** *Answered:* the state's polygon outline is
    highlighted. There is no zip-code drill-down on the map.
14. **One data path.** *Answered:* desktop and web also use the API;
    `database.py` is removed.
15. **API access.** *Answered:* no access key; this is a demo app.
16. **HTTP or HTTPS.** *Answered:* plain HTTP. Everything runs on one Mac:
    the iOS simulator uses `localhost`, and the Android emulator uses
    `10.0.2.2`.

### Open

2. **Base map.** A plain background with state shapes only (offline,
   cleaner), or a street-map `TileLayer` underneath (needs network, plus
   attribution)? *Default: no tiles.*
3. **Default metric.** Payment count or dollar volume? *Default: count,
   with a toggle.*
4. **Time windows.** Are 5 min, 15 min and 1 h the right choices, and which
   is the default? *Default: 15 min.*
6. **Starter counter.** OK to remove the counter, the floating action
   button and the counter test? *Default: yes.*
7. **Alaska, Hawaii and territories.** Are quick-jump chips enough, or do
   you want classic insets (AK and HI drawn near the lower 48)? Insets
   aren't geographic, so they'd need the `ft.canvas` approach rather than
   flet-map. Show territories at all? *Default: chips; no territories,
   matching the backend.*
8. **Merchant features.** How far should the UI go with merchants? A top
   merchants list only, or also an Aspen Dental highlight or filter?
   *Default: list, plus an "Aspen Dental only" filter chip.*
9. **Committing the geometry asset.** OK to commit the simplified
   `us_states.json` (about 400 KB, derived from public-domain Census data)
   so fresh clones, CI and mobile builds can draw the map? *Default: yes.*
10. **Branding and look.** Any required colors, logo or app name? The
    `[tool.flet]` metadata still says "com.mycompany" and "Flet", and the
    mobile builds need a bundle ID. *Default: neutral Material 3 theme,
    product name "US Payments Heatmap".*
11. **Rollups.** If live aggregate queries prove too slow, is it OK for the
    backend to maintain a per-minute rollup table for the API to read?
    *Default: yes, only if Phase 2 measurements call for it.*
12. **Presentation features.** Should there be a full-screen or kiosk mode,
    or an auto-tour that cycles through states for an unattended display?
    *Default: no; pause/resume only.*
