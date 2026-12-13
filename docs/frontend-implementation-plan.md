# Frontend Implementation Plan: The Payments Heatmap App

Status: **draft, awaiting answers to the questions at the end**.

This plan turns `frontend/app` from the starter counter screen into the
semi-realtime US payments heatmap described in `docs/database-design.md`. It
builds on the backend changes in `docs/backend-implementation-plan.md`
(merchants, 10-second batches, 500–2000 payments per batch). Steps that
depend on that work are marked **[needs backend plan]**.

## Goals

- Show a **US map colored by payment activity**: states colored from low to
  high, and zip-code areas (ZCTAs) shown as sized circles when zoomed into a
  state.
- **Update live** as the generator inserts each batch, about every 10 s.
- Let the user **filter and drill down**: pick a state from the dropdown or
  by tapping the map, switch the metric (payment count or dollar volume),
  and change the time window.
- Show **summary numbers and a trend**: payments and volume in the window,
  payments per second, a per-minute line chart, top states and top merchants.
- Stay a **Flet showcase**: one Python codebase that runs as a desktop app
  and a web app, built with Flet's own extensions rather than embedded web
  views.

## Current state

- `frontend/app/main.py` (60 lines) is the Flet starter: a counter with a
  floating action button, a **State filter** `Dropdown` filled from
  `us_states`, and a one-line payments summary. It loads once and never
  refreshes.
- `frontend/app/database.py` already has the async data access the heatmap
  needs a start on:
  - `open_db()`: aiosqlite with `busy_timeout=5000`, reading the WAL
    database the generator writes.
  - `load_payments_summary(state_abbr)` and `load_state_abbreviations()`.
  - `find_state_at(lon, lat)` and `find_zcta_at(lon, lat)`: point lookups
    that use the SpatiaLite extension.
  - It must stay self-contained, with no `heatmap-shared` import, because
    `flet build` and `flet test` packaging can't resolve workspace
    dependencies.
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

## Key technology decisions

### Map: `flet-map` 1.1.4

`flet-map` is Flet's official map extension. It wraps Flutter's
`flutter_map`, and its 1.1.4 release pins `flet==1.1.4`, matching this repo.
The plan uses these parts of it:

| Need | flet-map API |
|---|---|
| Map canvas, camera, zoom limits | `Map(layers=..., initial_camera_fit=..., min_zoom, max_zoom, bgcolor)` |
| State shading | `PolygonLayer` of `PolygonMarker(coordinates, color, border_color, label)` |
| ZCTA activity | `CircleLayer` of `CircleMarker(coordinates, radius, color)` |
| Labels and pins | `MarkerLayer` of `Marker(content=...)` |
| Optional base map | `TileLayer(url_template=...)` plus `SimpleAttribution` |
| Interaction | `on_tap` (`MapTapEvent` gives lat/lon), `on_position_change` (zoom level), `move_to`, `zoom_to`, `center_on` |

**Base map: none by default.** The map draws only state polygons on a plain
background. That needs no network access (the demo works offline, and CI tests
stay network-free per `AGENTS.md`), avoids tile-server usage policies, and
looks clean for a heatmap. A `TileLayer` can be switched on later (Q2).

### Charts: `flet-charts` 1.1.4

`LineChart` shows payments per minute, and `BarChart` shows the top states
or merchants. It also pins `flet==1.1.4`.

### Geometry: a prebuilt, simplified asset, not the live database

Drawing the full 1:500k state outlines (about 5 MB) on every update would be
slow. Fetching them from SpatiaLite would make the app depend on the
extension at runtime. Instead:

- A new tool, `backend/tools/export_map_geometry.py`, reads
  `cb_2020_us_state_500k` with geopandas (already a `backend/tools`
  dependency). It simplifies the outlines (Douglas-Peucker, about 0.01°
  tolerance, checked visually) and writes
  `frontend/app/assets/geo/us_states.json`: per state, the FIPS code,
  abbreviation, name, centroid, bounding box and simplified rings. Target
  size: under 400 KB.
- **The asset is committed to git** (Q9). It is derived from public-domain
  Census data, and committing it means a fresh clone and CI can draw the map
  without the git-ignored source files.
- **ZCTAs are drawn as circles, never polygons.** 33k polygons is too much
  for a live-updating map. The circle position comes from the plain
  `zcta_boundaries.centroid_lon` / `centroid_lat` columns, which don't need
  SpatiaLite, joined in the payments aggregate query.
- **Tap-to-select works without SpatiaLite.** It runs a point-in-polygon
  test in pure Python (ray casting) against the 56 simplified state shapes
  already in memory. That is about 30 lines with no new dependency, and also
  works where SpatiaLite isn't installed. `find_state_at` stays as an
  optional precise fallback.

### Live updates: polling the database

There is no server to push updates, so the app polls. One background task
(`page.run_task`) runs every `REFRESH_SECONDS = 10`, matching the
generator's batch interval (Q5). Each run:

1. Runs the aggregate queries for the current filter state in one
   connection.
2. Updates only the controls whose values changed (polygon colors, circle
   sizes, numbers, chart points), then calls `page.update()` once.
3. Skips a cycle if the previous refresh is still running, rather than
   stacking refreshes.

The header shows "Live · updated 14:32:05" and a pause/resume button.
Pausing stops the refresh task, which is handy when presenting.

## Screen design

```
┌──────────────────────────────────────────────────────────────────────┐
│ US Payments Heatmap            ● Live · updated 14:32:05   [⏸] [☀/☾] │
├───────────────────────────────────────────────┬──────────────────────┤
│                                               │ State   [All states▾]│
│                                               │ Metric  (Count|$)    │
│              MAP (flet-map)                   │ Window  (5m|15m|1h)  │
│   states shaded by activity;                  │──────────────────────│
│   ZCTA circles when a state is selected       │ 128,430 payments     │
│                                               │ $6.52M volume        │
│   ┌ legend: low ▁▂▃▅▇ high ┐  [AK] [HI] [US]   │ 142 payments/s       │
│                                               │──────────────────────│
│                                               │ per-minute LineChart │
│                                               │──────────────────────│
│                                               │ Top states / Top     │
│                                               │ merchants (BarChart) │
└───────────────────────────────────────────────┴──────────────────────┘
```

- **Responsive layout.** `ResponsiveRow`: the map takes 8 of 12 columns
  beside the side panel on wide windows. On narrow screens (phone, narrow
  web), the panel moves below the map.
- **Legend.** A sequential, single-hue color scale on a **log scale**,
  because state volumes span more than 50× (California versus Wyoming). The
  legend shows the bucket edges in the current metric's units. States with
  no payments get a neutral fill, not the lowest color.
- **Alaska, Hawaii and territories.** The map is geographic, so it opens
  fitted to the contiguous US. Quick-jump chips (AK, HI, US) move the camera
  (Q7).
- **Theme.** Light and dark modes using Material 3 with a seed color. Map
  colors are defined per theme, so polygons stay readable on both
  backgrounds.
- **The counter and floating action button are removed** (Q6).

## Interaction design

| Action | Result |
|---|---|
| Pick a state in the dropdown, or tap a state on the map | The selection highlights (thicker border), the camera moves to the state's bounding box, a `CircleLayer` of that state's ZCTAs appears, and the panel numbers filter to the state |
| Tap outside any state, press **US**, or pick "All states" | Selection clears, the camera returns to the contiguous US, and ZCTA circles hide |
| Change the metric (Count or $) | Polygon colors, circle sizes, legend and chart switch metric |
| Change the window (5m / 15m / 1h) | All aggregates recompute for the new window |
| Hover a state (desktop and web) | A tooltip shows the state name, payment count and volume in the window |
| Zoom in past about level 6 with no state selected (optional) | ZCTA circles appear for the visible area. If this hurts performance, ZCTA circles appear only for a selected state. |

ZCTA circles: the radius scales with the square root of the metric, so a
circle's area tracks the value, and is capped. Only the top N ZCTAs
(default 1500) in view are drawn, to keep each update small.

## Data layer (`frontend/app/database.py`)

New async query functions, each returning plain dataclasses so the UI code
never sees SQL rows:

| Function | Query outline |
|---|---|
| `load_state_activity(window_s)` | `SELECT state, COUNT(*), SUM(amount_cents) FROM payments WHERE created_at >= ? GROUP BY state` |
| `load_zcta_activity(window_s, state_abbr, limit)` | Group by `zipcode` for one state, join `zcta_boundaries` for centroids, order by the metric, limit N |
| `load_kpis(window_s, state_abbr)` | Count, sum, and payments per second over the window |
| `load_timeseries(minutes, state_abbr)` | `GROUP BY created_at / 60` for the per-minute chart |
| `load_top_merchants(window_s, state_abbr, n)` **[needs backend plan]** | Group by `merchant_id`, join `merchants` |

Notes:

- **Use the `payments.state` column directly** for per-state grouping.
  Once the backend plan is in, it is copied from the merchant, whose zip
  code was chosen from the ZCTA data, so it is consistent. That avoids the
  `v_payments_state` LEFT JOIN on every 10-second refresh. The view stays
  in use for any ad-hoc state filtering.
- **Expected load.** Generating about 125 rows/s, a 1-hour window covers
  about 450 k rows. Add a composite index
  `idx_payments_created_at_state ON payments(created_at, state)`, owned by
  the backend generator's table setup, so the per-state aggregate is an
  index range scan. Each refresh must finish within about 1 s of the
  10 s cycle. Phase 2 measures this.
- **If it is too slow,** fall back to a backend-maintained per-minute
  rollup table, `payment_rollups (minute, state, zipcode, merchant_id,
  count, sum_cents)`, and query that instead (Q11).
- **Missing data is handled gracefully**, as today. With no database, or
  only some tables, each panel shows an empty state with the command to run
  (for example "run backend/app/main.py") instead of raising errors.
- The existing summary function is replaced by `load_kpis`.

## Module layout

The flat module layout stays (`AGENTS.md`: no packages without updating ty's
`root` and the tests' `pythonpath`):

```
frontend/app/
  main.py          # ft.run(main): builds the page, wires state + refresh
  database.py      # async queries (extended as above)
  geometry.py      # loads assets/geo/us_states.json; point-in-polygon; bboxes
  colors.py        # log-scale bucketing, per-theme palettes, legend stops
  heatmap.py       # builds and updates the flet-map Map and its layers
  panel.py         # side panel: filters, KPI tiles, charts, top lists
  app_state.py     # dataclass: selected state, metric, window, paused
  refresh.py       # the polling task: query → diff → page.update()
  assets/geo/us_states.json
```

The pure-logic modules (`geometry`, `colors`, `app_state`) don't import
Flet, so they can be unit-tested quickly.

## Dependencies and build

- Add `flet-map==1.1.4` and `flet-charts==1.1.4` to `frontend/app`
  `[project].dependencies`, and **mirror them in `frontend/tests`**. Then
  run `uv lock` at the root and `uv sync --all-packages`.
- Flet extensions include Flutter code. `flet build` picks them up from
  the dependencies, but adding them changes the generated Flutter project.
  **Reapply the Xcode 27 deployment-target patches** (README) after the
  first build.
- Your cached Flet desktop client is the "desktop-full" variant, which
  should include the official extensions under `flet run`. Phase 0 checks
  this before anything depends on it.
- Keep flet, flet-map and flet-charts on the same version. Upgrade them
  together, and never to the `1.2.0.dev` pre-releases.

## Testing

- **Fixture database.** A pytest fixture builds a small SQLite file holding
  `us_states`, a few `zcta_boundaries` centroid rows (no geometry needed)
  and a fixed set of `payments`, with `created_at` relative to "now". It
  points `HEATMAP_DATA_DB` at that file before the app imports
  `database.py`, which reads `DB_PATH` at import time. Tests no longer
  depend on the developer's real database.
- **Unit tests** (no Flet host needed): color bucketing and log scale,
  point-in-polygon on the real asset (a known point in Ohio returns OH; a
  point in the Gulf returns None), window and timeseries math, and the
  queries against the fixture database.
- **UI tests** (host mode, `flet_app` fixture), finding controls by `key`:
  - the app loads and shows the fixture's KPI numbers;
  - picking "OH" in the state filter changes the KPI numbers and shows the
    selection;
  - the metric toggle changes the legend units;
  - pause stops the "updated" timestamp from advancing.

  The existing counter test is removed along with the counter.
- **Map rendering in CI.** The CI `frontend-tests` job runs under `xvfb`
  with no tile layer, so there is no network use. If the map extension
  can't render in the CI host, map tests are marked to skip there, and the
  data and panel tests still run.
- **Manual checklist** per phase: desktop (`flet run`), web
  (`flet run --web`), narrow window, light and dark mode, and the
  generator running versus stopped.

## Implementation phases

Each phase ends in a runnable app and its own commit.

0. **Spike (half a day).** In a scratch branch, add flet-map and
   flet-charts. Render the 56 simplified polygons, recolor them every
   second, and confirm it runs under `flet run` (desktop), `flet run --web`
   and the `flet test` host. Measure the update cost. Deliverable: go/no-go
   on flet-map, the polygon simplification tolerance, and whether ZCTA
   circles can be zoom-driven or only shown for a selected state.
1. **Geometry export.** `export_map_geometry.py`, the committed asset, and
   `geometry.py` with point-in-polygon and its tests.
2. **Data layer.** New query functions, the composite index (a backend
   change), the fixture database, query tests, and timing at 1 hour of
   generator data.
3. **App shell.** Remove the counter, add the responsive layout, header,
   app state, the refresh task with pause, and theme switching.
4. **State heatmap.** The polygon layer, color scale, legend, hover
   tooltips, and live recoloring.
5. **Drill-down.** Tap and dropdown selection, camera moves, the ZCTA
   `CircleLayer`, and the AK/HI/US chips.
6. **Side panel.** KPI tiles, the per-minute `LineChart`, and the top states
   `BarChart`.
7. **Merchants [needs backend plan].** A top merchants list, a highlight for
   Aspen Dental locations (for example a merchant pin layer when zoomed in),
   and merchant counts in tooltips (Q8).
8. **Polish and documentation.** Empty and error states, accessibility
   (contrast, keyboard focus, labels not tied only to color), README
   screenshots, and updates to `AGENTS.md` (new modules, dependencies, the
   asset tool) and `docs/database-design.md`.

## Risks

| Risk | Mitigation |
|---|---|
| flet-map doesn't run under `flet run` or the test host | Phase 0 spike. Fall back to drawing the simplified polygons with `ft.canvas` and Flet's own paths, in an equirectangular projection, which needs no extension. |
| Recoloring 56 polygons and about 1500 circles every 10 s causes jank | Update only changed markers; cap the circle count; measured in Phase 0. |
| Aggregate queries exceed the refresh budget once there are hours of data | Composite index; shorter default window; rollup table fallback (Q11). |
| Packaged mobile apps have no database (the path is relative to the repo) | Out of scope unless Q1 says otherwise. Packaged apps show the empty state. |
| The database grows by about 1 GB/day, slowing reads | Backend retention, from the backend plan's Q10. |

## Clarification questions

Please answer inline. The **recommended default** is what this plan assumes.

1. **Target platforms for the demo.** Is it desktop and web run from the
   repo, reading the local database? Packaged iOS and Android builds can't
   reach `database/heatmap_data.db`. Supporting them needs a data source
   such as a small HTTP API (the repo has a FastAPI agent skill) or a
   bundled snapshot. *Default: desktop and web from the repo only.*
2. **Base map.** A plain background with state shapes only (offline,
   cleaner), or a street-map `TileLayer` underneath (needs network, plus
   attribution)? *Default: no tiles.*
3. **Default metric.** Payment count or dollar volume? *Default: count,
   with a toggle.*
4. **Time windows.** Are 5 min, 15 min and 1 h the right choices, and which
   is the default? *Default: 15 min.*
5. **Refresh rate.** Match the generator's 10 s, or refresh faster for
   smoother numbers (more read load)? *Default: 10 s.*
6. **Starter counter.** OK to remove the counter, the floating action
   button and the counter test? *Default: yes.*
7. **Alaska, Hawaii and territories.** Are quick-jump chips enough, or do
   you want classic insets (AK and HI drawn near the lower 48)? Insets
   aren't geographic, so they'd need the `ft.canvas` approach rather than
   flet-map. Show territories at all? *Default: chips; no territories,
   matching the backend plan's default.*
8. **Merchant features.** Once merchants exist, how far should the UI go?
   A top merchants list only, or also map pins and an Aspen Dental
   highlight or filter? *Default: list, plus pins only when zoomed into a
   state, plus an "Aspen Dental only" filter chip.*
9. **Committing the geometry asset.** OK to commit the simplified
   `us_states.json` (about 400 KB, derived from public-domain Census data)
   so fresh clones and CI can draw the map? *Default: yes.*
10. **Branding and look.** Any required colors, logo or app name? The
    `[tool.flet]` metadata still says "com.mycompany" and "Flet".
    *Default: neutral Material 3 theme, product name "US Payments
    Heatmap".*
11. **Rollups.** If live aggregate queries prove too slow, is it OK for the
    backend to maintain a per-minute rollup table for the frontend to read?
    *Default: yes, only if Phase 2 measurements call for it.*
12. **Presentation features.** Should there be a full-screen or kiosk mode,
    or an auto-tour that cycles through states for an unattended display?
    *Default: no; pause/resume only.*
