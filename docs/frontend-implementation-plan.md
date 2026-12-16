# Frontend Implementation Plan: The Payments Heatmap App

Status: **draft, awaiting answers to the open questions at the end**.

This plan turns `frontend/app` from the starter counter screen into the
semi-realtime US payments heatmap described in `docs/database-design.md`. It
builds on the backend work in `docs/backend-implementation-plan.md`, which is
implemented: merchants, 10-second batches of 500–2000 payments, Alembic
migrations and 24-hour retention.

The app must run as **packaged iOS and Android builds** (Q1), which can't
read the database file on the developer's machine. So this plan also adds a
**read-only REST API to the backend application**, and the app gets all its
data from that API.

## Goals

- Show a **US map colored by payment activity**: each state's polygon is
  filled on a **blue (low) to red (high)** color scale. When the user zooms
  into a state, its zip-code areas (ZCTAs) are drawn as polygons on the same
  scale. Nothing on the map is drawn as circles.
- **Update live** every 20 s (Q5). The generator inserts a batch every 10 s.
- Let the user **filter and drill down**: pick a state from the dropdown or
  by tapping the map, switch the metric (payment count or dollar volume),
  and change the time window.
- Show **summary numbers and a trend**: payments and volume in the window,
  payments per second, a per-minute line chart, top states and top merchants.
- **Run everywhere from one Python codebase**: iOS, Android, desktop and
  web, built with Flet's own extensions rather than embedded web views.

## Current state

- `frontend/app/main.py` (60 lines) is the Flet starter: a counter with a
  floating action button, a **State filter** `Dropdown` filled from
  `us_states`, and a one-line payments summary. It loads once and never
  refreshes.
- `frontend/app/database.py` reads the SQLite file directly with aiosqlite:
  `open_db()`, `load_payments_summary(state_abbr)`,
  `load_state_abbreviations()`, and the SpatiaLite point lookups
  `find_state_at` and `find_zcta_at`. A packaged mobile app can't use any
  of it: the file is on the developer's machine, and the mobile builds
  have no SpatiaLite.
- `backend/app/main.py` is the payments generator only. There is no
  server, and no network API.
- `frontend/tests/test_main.py` holds the single counter test. Tests run in
  host mode (`flet test --tests-dir .`) against the real database file.
- **Dependencies**: `flet>=1.1.4` and `aiosqlite`. `frontend/tests` must
  mirror the app's runtime dependencies (see `AGENTS.md`).
- **Geometry in the database**:
  - `us_state_boundaries`: 56 SpatiaLite MULTIPOLYGONs at 1:500k, about
    5 MB in total, plus centroid columns.
  - `zcta_boundaries`: 33,791 polygons, about 97 MB, plus plain
    `centroid_lon` / `centroid_lat` columns.
  - Neither is in git: `database/` is fully git-ignored.

## Architecture

```
 iOS / Android / desktop / web                 developer machine (or a server)
┌──────────────────────────────┐   HTTP/JSON   ┌──────────────────────────────────┐
│ Flet app (frontend/app)      │ ────────────▶ │ backend/app (one asyncio process)│
│  api_client.py (httpx)       │   every 20 s  │  ├─ payments generator (10 s)    │
│  bundled assets/geo/*.json   │ ◀──────────── │  └─ REST API (FastAPI + uvicorn) │
│  colors, geometry, UI        │               │          │ read-only              │
└──────────────────────────────┘               │          ▼                        │
                                               │  database/heatmap_data.db (WAL)   │
                                               └──────────────────────────────────┘
```

- **The app no longer opens the database.** `database.py` is replaced by
  `api_client.py`, and `aiosqlite` leaves the app's dependencies. Desktop
  and web use the API too, so there is one data path to build and test
  (Q14).
- **The backend owns all SQL.** The aggregate queries this plan needs move
  into the backend, next to the schema and its migrations.
- **State geometry ships inside the app** as a bundled asset, so the map
  draws instantly and offline. The API returns only numbers, plus ZCTA
  shapes for the state being viewed.

## REST API (backend application)

### Hosting

- The API is a **FastAPI** app served by **uvicorn**, running **in the same
  asyncio process as the generator**. `backend/app/main.py` starts the
  generator loop and `uvicorn.Server.serve()` together with
  `asyncio.gather`, so one command runs the whole backend.
- New flags:
  - `--host` (default `127.0.0.1`) and `--port` (default `8000`). Use
    `--host 0.0.0.0` so a phone on the same network can reach it.
  - `--no-api` runs the generator alone, as today.
  - `--api-only` serves the API without generating, for example against a
    copy of the database or in tests.
- At startup the server logs the URLs a device can use, such as
  `http://192.168.1.20:8000`. The iOS simulator can use `localhost`, and
  the Android emulator `10.0.2.2`.
- The API checks the schema revision at startup, like the generator does
  (`require_schema_head`).

### Reading the database

- The API only reads. It opens SQLite in **read-only mode**
  (`file:...?mode=ro`) through its own SQLAlchemy async engine, with
  `busy_timeout=5000`. WAL lets it read while the generator writes.
- **One query per refresh, however many devices.** Responses are cached in
  memory per `(endpoint, parameters)` for 5 s. Ten phones polling every
  20 s cost about the same as one.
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
| `/api/v1/dashboard` | `window` (seconds), `state` (optional), `top` (default 10) | Everything one refresh needs, in one round trip: per-state activity, KPIs, the per-minute series, top states and top merchants |
| `/api/v1/activity/states` | `window` | `[{state, count, sum_cents}]` |
| `/api/v1/activity/zctas` | `window`, `state` (required) | `[{zcta5, count, sum_cents}]` for one state |
| `/api/v1/kpis` | `window`, `state` | `count`, `sum_cents`, `per_second` |
| `/api/v1/timeseries` | `minutes` (default 60), `state` | `[{minute, count, sum_cents}]` |
| `/api/v1/merchants/top` | `window`, `state`, `n`, `brand` (optional, e.g. `Aspen Dental`) | `[{id, name, brand, specialty, city, state, count, sum_cents}]` |
| `/api/v1/geometry/zctas/{state}` | none | Simplified ZCTA polygons for one state (see [Geometry](#geometry-bundled-state-shapes-on-demand-zcta-shapes)); served with an `ETag` and a long cache lifetime |

- **The app's refresh uses `/dashboard`.** It is one request every 20 s,
  which matters on a phone. The single-purpose endpoints serve drill-down
  (`/activity/zctas` when a state is selected) and debugging.
- **Validation.** `window` must be one of 300, 900 or 3600 (Q4), and
  `state` one of the abbreviations in `us_states`. Anything else is a 422
  with FastAPI's standard error body.
- **Response models** are Pydantic classes in `backend/app/schemas.py`. They
  define the OpenAPI schema, and the app's client parses the same JSON
  shapes.

### Security and transport

- **No authentication by default.** The API is read-only and serves
  synthetic data. Binding to `127.0.0.1` keeps it private unless
  `--host 0.0.0.0` is given. An optional shared key
  (`HEATMAP_API_KEY`, sent in an `X-API-Key` header) is available for
  demos on shared networks (Q15).
- **CORS** is off by default. `flet run --web` makes its requests from the
  Python server, not the browser, so it doesn't need CORS. A static web
  build (`flet build web`, Python running in the browser) would, so
  `--cors-origin` can allow it.
- **Plain HTTP and the mobile platforms.** iOS (App Transport Security) and
  Android 9+ (cleartext traffic) block plain `http://` by default.
  Recommended for a LAN demo (Q16): allow local-network HTTP in the build
  settings. That means iOS `NSAppTransportSecurity` →
  `NSAllowsLocalNetworking`, plus `NSLocalNetworkUsageDescription` for the
  local network permission prompt, and Android cleartext traffic.
  `flet build` passes iOS `Info.plist` keys through its configuration;
  how it sets Android's cleartext attribute must be confirmed in the
  Phase 0 spike. The fallback is to serve HTTPS, for example through a
  tunnel such as `cloudflared`, and leave the default platform rules on.

### Dependencies

- `backend/app` adds `fastapi` and `uvicorn`. `backend/tests` adds `httpx`
  for FastAPI's test client. Pin each to a release at least two weeks old,
  then run `uv lock`.
- Add an Alembic migration `0005` for the composite index
  `idx_payments_created_at_state ON payments(created_at, state)`, and bump
  `SCHEMA_HEAD`. The per-state aggregate then reads an index range.

## Key technology decisions (app)

### Map: `flet-map` 1.1.4

`flet-map` is Flet's official map extension. It wraps Flutter's
`flutter_map`, and its 1.1.4 release pins `flet==1.1.4`, matching this repo.
The plan uses these parts of it:

| Need | flet-map API |
|---|---|
| Map canvas, camera, zoom limits | `Map(layers=..., initial_camera_fit=..., min_zoom, max_zoom, bgcolor)` |
| State coloring | `PolygonLayer` of `PolygonMarker(coordinates, color, border_color, label)`, one per state |
| ZCTA coloring (drill-down) | A second `PolygonLayer`, with the selected state's ZCTA polygons |
| Labels and pins | `MarkerLayer` of `Marker(content=...)` |
| Optional base map | `TileLayer(url_template=...)` plus `SimpleAttribution` |
| Interaction | `on_tap` (`MapTapEvent` gives lat/lon), `on_position_change` (zoom level), `move_to`, `zoom_to`, `center_on` |

`CircleLayer` is not used.

**Base map: none by default.** The map draws only polygons on a plain
background. That needs no tile server (the map draws offline, and tests
stay network-free per `AGENTS.md`), avoids tile-server usage policies, and
looks clean for a heatmap. A `TileLayer` can be switched on later (Q2).

### Charts: `flet-charts` 1.1.4

`LineChart` shows payments per minute, and `BarChart` shows the top states
or merchants. It also pins `flet==1.1.4`.

### Color scale: blue (low) to red (high)

- **Palette.** A 9-step scale from blue to red: the ColorBrewer *RdYlBu*
  scheme reversed, with its near-white middle step removed so no state
  blends into the background:

  | step | 1 (low) | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 (high) |
  |---|---|---|---|---|---|---|---|---|---|
  | color | `#313695` | `#4575b4` | `#74add1` | `#abd9e9` | `#fee090` | `#fdae61` | `#f46d43` | `#d73027` | `#a50026` |

  RdYlBu is ordered by lightness as well as hue and stays readable for the
  common forms of color blindness, unlike a full rainbow. The legend and
  tooltips also give the numbers, so the map never depends on color alone.
- **Log scale.** State values span more than 50× (California versus
  Wyoming), so the nine steps are equal widths in log space, between the
  smallest and largest nonzero values in the current view. Otherwise a few
  large states would be red and every other state blue.
- **No payments** gets a neutral gray fill (`#bdbdbd` in light mode,
  `#424242` in dark), not the lowest blue.
- **The scale is relative to the view.** For the whole country it spans
  the states; for a selected state it spans that state's ZCTAs. The legend
  shows the step boundaries in the current metric's units ("12 – 40
  payments", "$1.2k – $3.8k").
- **Both themes use the same fill colors.** Borders and labels change per
  theme: dark gray borders on light backgrounds, light gray on dark.
- `colors.py` holds the palette and the bucketing. It doesn't import Flet,
  so it is unit-tested directly.

### Geometry: bundled state shapes, on-demand ZCTA shapes

Drawing the full 1:500k outlines (about 5 MB for states) on every update
would be slow, and phones have no SpatiaLite. So:

- **State shapes are a bundled asset.** A new tool,
  `backend/tools/export_map_geometry.py`, reads `cb_2020_us_state_500k`
  with geopandas (already a `backend/tools` dependency). It simplifies the
  outlines (Douglas-Peucker, about 0.01° tolerance, checked visually) and
  writes `frontend/app/assets/geo/us_states.json`: per state, the FIPS
  code, abbreviation, name, centroid, bounding box and simplified rings.
  Target size: under 400 KB. **The asset is committed to git** (Q9). It is
  derived from public-domain Census data, and committing it means a fresh
  clone, CI and every mobile build can draw the map without the
  git-ignored source files.
- **ZCTA shapes come from the API, one state at a time.** The same tool
  writes one simplified file per state, with a coarser tolerance of about
  0.005°, to `backend/app/geo/zcta/{STATE}.json`. These are generated
  locally and git-ignored, like the database. Texas, the largest, has about
  1,900 ZCTAs; the target is under 1 MB per state file. The API serves them
  at `/api/v1/geometry/zctas/{state}` with an `ETag`, and the app caches
  each state's file after the first download.
- **Only the selected state's ZCTAs are drawn**, never the whole country.
  Each refresh recolors the existing polygons; it doesn't rebuild them.
- **Fallback if per-state ZCTA polygons are too slow** (measured in Phase 0,
  especially on a phone): draw **3-digit zip areas** (ZIP3, the first three
  digits of the zip code) instead. They are unions of ZCTAs, with 900 or so
  nationwide and 20–100 per state, so each state is a much lighter drawing
  that is still colored polygons.
- **Tap-to-select works on every platform.** It runs a point-in-polygon test
  in pure Python (ray casting) against the 56 simplified state shapes
  already in memory, about 30 lines with no new dependency. Inside a
  selected state, the same test runs against its ZCTA shapes.
  `find_state_at` and `find_zcta_at` (SpatiaLite) are no longer needed.

### Live updates: polling the API

The app polls; nothing is pushed. One background task (`page.run_task`)
runs every `REFRESH_SECONDS = 20` (Q5). Each run:

1. Requests `/api/v1/dashboard` for the current filter, plus
   `/api/v1/activity/zctas` when a state is selected.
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

### Server address (settings)

A packaged app has no environment variables, so the server address is a
setting:

- On first launch, or when the server can't be reached, a **Settings**
  dialog asks for the server URL, prefilled with a sensible default for the
  platform: `http://localhost:8000` on desktop, web and the iOS simulator,
  and `http://10.0.2.2:8000` on the Android emulator. It has a **Test
  connection** button that calls `/api/v1/health`.
- The URL is saved with Flet's client storage (shared preferences on the
  device), so it is asked for once.
- On desktop, the `HEATMAP_API_URL` environment variable overrides the
  saved value, for scripts and tests.
- A gear icon in the header reopens the dialog.

## Screen design

```
┌──────────────────────────────────────────────────────────────────────┐
│ US Payments Heatmap       ● Live · updated 14:32:05  [⏸] [☀/☾] [⚙]  │
├───────────────────────────────────────────────┬──────────────────────┤
│                                               │ State   [All states▾]│
│                                               │ Metric  (Count|$)    │
│              MAP (flet-map)                   │ Window  (5m|15m|1h)  │
│   state polygons, blue (low) → red (high);    │──────────────────────│
│   the selected state's ZCTA polygons          │ 128,430 payments     │
│                                               │ $6.52M volume        │
│                                               │ 142 payments/s       │
│ ┌ low ■■■■■■■■■ high ┐          [AK] [HI] [US] │──────────────────────│
│   blue ──────── red                           │ per-minute LineChart │
│                                               │──────────────────────│
│                                               │ Top states / Top     │
│                                               │ merchants (BarChart) │
└───────────────────────────────────────────────┴──────────────────────┘
```

- **Responsive layout.** `ResponsiveRow`: on tablets, desktop and wide web
  windows, the map takes 8 of 12 columns beside the side panel. On phones
  and narrow windows, the map fills the top of the screen and the panel
  scrolls below it. Phones in landscape use the side-by-side layout.
- **Legend.** Nine swatches from blue to red with the step boundaries in
  the current metric's units, plus a gray "no payments" swatch.
- **Alaska, Hawaii and territories.** The map is geographic, so it opens
  fitted to the contiguous US. Quick-jump chips (AK, HI, US) move the camera
  (Q7).
- **Theme.** Light and dark modes using Material 3 with a seed color. The
  fill scale is the same in both, and borders and labels change per theme
  (see [Color scale](#color-scale-blue-low-to-red-high)).
- **Touch targets.** Chips, toggles and buttons are at least 48 dp, for
  phones.
- **The counter and floating action button are removed** (Q6).

## Interaction design

| Action | Result |
|---|---|
| Pick a state in the dropdown, or tap a state on the map | The selection highlights (thicker border), the camera moves to the state's bounding box, the state's ZCTA polygons appear colored on their own blue-to-red scale, and the panel numbers filter to the state |
| Tap outside any state, press **US**, or pick "All states" | Selection clears, the camera returns to the contiguous US, and the ZCTA polygons hide |
| Change the metric (Count or $) | Polygon colors, legend and charts switch metric |
| Change the window (5m / 15m / 1h) | All numbers and colors recompute for the new window |
| Hover a state or ZCTA (desktop and web) | A tooltip shows the name, payment count and volume in the window |
| Tap a ZCTA in a selected state (all platforms) | A card at the bottom of the map shows the zip code, its city, count and volume. On phones this stands in for hover tooltips. |
| Tap the gear icon | The Settings dialog opens (server URL, test connection) |

## App modules

The flat module layout stays (`AGENTS.md`: no packages without updating ty's
`root` and the tests' `pythonpath`):

```
frontend/app/
  main.py          # ft.run(main): builds the page, wires state + refresh
  api_client.py    # httpx.AsyncClient wrapper: typed calls to /api/v1, timeouts, retries
  models.py        # dataclasses the UI uses (StateActivity, Kpis, Point, TopMerchant, ...)
  settings.py      # server URL: client storage, env override, platform defaults
  geometry.py      # loads assets/geo/us_states.json; point-in-polygon; bboxes
  colors.py        # blue-to-red palette, log-scale bucketing, legend stops
  heatmap.py       # builds and updates the flet-map Map and its polygon layers
  panel.py         # side panel: filters, KPI tiles, charts, top lists
  app_state.py     # dataclass: selected state, metric, window, paused, last update
  refresh.py       # the polling task: request → diff → page.update(); backoff
  assets/geo/us_states.json
```

`database.py` is deleted. The pure-logic modules (`models`, `geometry`,
`colors`, `app_state`) don't import Flet, so they can be unit-tested
quickly. `api_client.py` parses JSON into `models.py` dataclasses, so the
UI never sees raw JSON. It must stay self-contained (no `heatmap-shared`
import), because `flet build` packaging can't resolve workspace
dependencies.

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
- **Mobile builds.** `flet build ipa` and `flet build apk`, with the
  local-network transport settings from
  [Security and transport](#security-and-transport) in `[tool.flet]`.
  The geometry asset is bundled automatically from `assets/`.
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
- **Contract fixtures.** A backend test saves a real `/dashboard`,
  `/activity/zctas` and `/health` response to
  `frontend/tests/fixtures/api/*.json`, and fails if the committed copies
  are out of date. The frontend tests parse those files, so a change to the
  API's JSON breaks the frontend tests rather than the running app.
- **App unit tests** (no Flet host needed): color bucketing and the log
  scale (the lowest value is step 1, the highest step 9, zero is gray),
  point-in-polygon on the real asset (a known point in Ohio returns OH; a
  point in the Gulf returns None), `api_client` parsing the contract
  fixtures, and backoff timing.
- **UI tests** (host mode, `flet_app` fixture): the app points
  `HEATMAP_API_URL` at a small stub server that the test starts on a free
  local port and that serves the contract fixtures. No backend process and
  no real database are needed. Controls are found by `key`:
  - the app loads and shows the fixture's KPI numbers;
  - picking "OH" in the state filter changes the numbers and shows the
    selection;
  - the metric toggle changes the legend units;
  - stopping the stub server shows "Offline", and restarting it recovers;
  - pause stops the "updated" timestamp from advancing.

  The existing counter test is removed along with the counter.
- **Map rendering in CI.** The CI `frontend-tests` job runs under `xvfb`
  with no tile layer, so there is no network use beyond the local stub
  server. If the map extension can't render in the CI host, map tests are
  marked to skip there, and the data and panel tests still run.
- **Manual checklist** per phase: iOS (simulator and a device), Android
  (emulator and a device), desktop (`flet run`), web (`flet run --web`),
  narrow and wide layouts, light and dark mode, the generator running
  versus stopped, and the server unreachable.

## Implementation phases

Each phase ends in a runnable app and its own commit.

0. **Spike (one day).** In a scratch branch, add flet-map and flet-charts.
   Render the 56 simplified state polygons, recolor them every second, and
   draw Texas's ZCTA polygons. Run it under `flet run` (desktop),
   `flet run --web`, the `flet test` host, the iOS simulator and the
   Android emulator. Also confirm that an Android build can reach a plain
   `http://` server on the LAN, and how `flet build` sets that. Deliverable:
   go/no-go on flet-map, the simplification tolerances, ZCTA versus ZIP3
   drill-down, and the transport settings.
1. **Geometry export.** `export_map_geometry.py`, the committed state asset,
   the per-state ZCTA files, and `geometry.py` with point-in-polygon and
   its tests.
2. **REST API.** FastAPI and uvicorn in `backend/app`, the new flags,
   `queries.py`, `schemas.py`, the endpoints, the cache, migration `0005`
   (composite index), the API tests and contract fixtures, and timing with
   an hour of generator data.
3. **App shell.** Remove the counter and `database.py`; add `api_client`,
   settings, the responsive layout, header, app state, the refresh task
   with pause and backoff, and theme switching.
4. **State heatmap.** The state polygon layer, the blue-to-red scale, the
   legend, hover tooltips, and live recoloring.
5. **Drill-down.** Tap and dropdown selection, camera moves, ZCTA polygons
   (or ZIP3, per Phase 0) with their own scale, the bottom detail card, and
   the AK/HI/US chips.
6. **Side panel.** KPI tiles, the per-minute `LineChart`, and the top states
   `BarChart`.
7. **Merchants.** A top merchants list, an "Aspen Dental only" filter
   (`brand` on `/merchants/top`), and merchant counts in tooltips (Q8).
8. **Mobile builds.** `[tool.flet]` transport and permission settings, app
   name and icon (Q10), `flet build ipa` and `flet build apk`, and the
   manual checklist on devices.
9. **Polish and documentation.** Empty and error states, accessibility
   (contrast, keyboard focus, labels not tied only to color), README
   screenshots and instructions for running the backend and connecting a
   phone, and updates to `AGENTS.md` (new modules, dependencies, the asset
   tool, the API) and `docs/database-design.md`.

## Risks

| Risk | Mitigation |
|---|---|
| flet-map doesn't run under `flet run`, the test host or on a device | Phase 0 spike. Fall back to drawing the simplified polygons with `ft.canvas` and Flet's own paths, in an equirectangular projection, which needs no extension. |
| A state's ZCTA polygons (up to about 1,900) are slow to draw or recolor, especially on a phone | Coarser simplification; recolor without rebuilding; fall back to ZIP3 polygons. Measured in Phase 0. |
| The phone can't reach the server (wrong address, different network, platform transport rules) | The Settings dialog with **Test connection**; the server logs the addresses to use; the README covers the iOS and Android transport settings; HTTPS through a tunnel as a fallback. |
| Mobile networks are slow or drop out | One `/dashboard` request per refresh; ZCTA shapes cached after the first download; last data stays on screen with an "Offline" header and backoff. |
| Aggregate queries exceed the refresh budget once there are hours of data | Composite index (migration `0005`); the 5 s response cache; a shorter default window; rollup table fallback (Q11). |
| Exposing the API on a network | Read-only, synthetic data, bound to localhost by default, optional API key (Q15). |

## Clarification questions

Please answer inline. The **recommended default** is what this plan assumes.

### Answered

1. **Target platforms for the demo.** *Answered:* packaged iOS and Android
   builds, which get their data from the backend's REST API. Desktop and
   web keep working through the same API.
5. **Refresh rate.** *Answered:* 20 s.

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
   merchants list only, or also map pins and an Aspen Dental highlight or
   filter? *Default: list, plus an "Aspen Dental only" filter chip; no
   pins.*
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
13. **Drill-down without circles.** With circles gone, what should a
    selected state show? ZCTA polygons on the same blue-to-red scale, or
    only the state's color and the side panel numbers? *Default: ZCTA
    polygons, falling back to ZIP3 areas if Phase 0 shows they are too
    slow.*
14. **One data path.** Should desktop and web also use the API, or keep
    reading the database directly (two data paths to maintain and test)?
    *Default: the API everywhere; `database.py` is removed.*
15. **API access.** Is an open, read-only API on the local network
    acceptable for the demo, or do you want the API key on by default?
    *Default: open, bound to localhost unless `--host 0.0.0.0` is given;
    the key is optional.*
16. **HTTP or HTTPS for devices.** Allow plain HTTP on the local network in
    the iOS and Android build settings, or always serve HTTPS (through a
    tunnel or a reverse proxy with a certificate)? *Default: plain HTTP on
    the local network for the demo.*
