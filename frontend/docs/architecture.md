# Frontend architecture

The frontend is a Flet 1.x app (Python UI, rendered by Flutter) that runs
on desktop, in a browser, and on iOS and Android. It shows a live heatmap
of payments across the US, by state and by zip code, with a side panel of
KPIs and charts. It never opens the database: everything comes from the
backend's REST API ([backend architecture](../../backend/docs/architecture.md)).

Related document: the original
[frontend implementation plan](../../docs/frontend-implementation-plan.md),
which records the design decisions and measurements in detail.

## Contents

- [Overview](#overview)
- [Modules](#modules)
- [Startup and layout](#startup-and-layout)
- [Data flow: polling and refresh](#data-flow-polling-and-refresh)
- [The map](#the-map)
- [Color scales](#color-scales)
- [The side panel](#the-side-panel)
- [The details popup](#the-details-popup)
- [Rendering performance](#rendering-performance)
- [Platforms and the API address](#platforms-and-the-api-address)
- [Packaging](#packaging)
- [Testing](#testing)

## Overview

```mermaid
flowchart TB
    api["backend<br/>GET /api/v1/dashboard"]
    subgraph app["Flet app (frontend/app)"]
        refresher["Refresher<br/>5 s loop, backoff, pause"]
        client["ApiClient<br/>httpx → dataclasses"]
        state["AppState<br/>filters, last dashboard, status"]
        happ["HeatmapApp (main.py)<br/>wiring, push()"]
        map["HeatmapView (heatmap.py)<br/>3-digit areas / zip codes, legend, hover"]
        panel["Panel (panel.py)<br/>filters, KPIs, charts, top lists"]
        sheet["ZipStatsSheet (zip_stats.py)<br/>details popup"]
        assets[("assets/geo<br/>us_states.json<br/>us_zips.json.gz<br/>us_zip3.json.gz")]
    end
    refresher --> happ
    happ --> client --> api
    client --> state
    happ --> map & panel & sheet
    assets --> map
    map -- "click a state, right-click an area,<br/>camera moved" --> happ
    panel -- "filter changed" --> happ
```

- **One request per refresh.** `/api/v1/dashboard` returns everything a
  refresh needs: per-state and per-3-digit-area activity, zip codes for the states on screen,
  the national zip color scale, KPIs, the per-minute series and top
  merchants.
- **Outlines ship with the app.** State, zip-code and 3-digit area polygons are bundled
  assets, so the API sends only numbers.
- **Targeted updates.** Changes are sent to Flutter control by control,
  never as a whole-page update ([Rendering performance](#rendering-performance)).

## Modules

`frontend/app` is a flat script directory (`import heatmap`, not a
package):

| Module | Role | Uses Flet |
|---|---|---|
| `main.py` | `HeatmapApp`: builds the page, wires callbacks, refresh, `push()` | yes |
| `heatmap.py` | `HeatmapView`: the map, its layers, legend, hover card, AK/HI/US chips, camera | yes |
| `panel.py` | `Panel`: filters, KPI tiles, per-minute line chart, top states/zip codes bar chart, top merchants | yes |
| `zip_stats.py` | `ZipStatsSheet`: the details popup (bottom sheet) for a zip code or 3-digit area | yes |
| `api_client.py` | `ApiClient`: async httpx calls (5 s timeout), JSON → `models.py` | no |
| `models.py` | dataclasses for the API's JSON: `Dashboard`, `StateActivity`, `PrefixActivity`, `ZipActivity`, `ZipScales`, `Kpis`, ... | no |
| `app_state.py` | `AppState`: selected state, metric, per-capita, window, Aspen-only, paused, dark, last dashboard, online status | no |
| `refresh.py` | `Refresher` (the polling loop) and `Backoff` | no |
| `settings.py` | API address per platform, `HEATMAP_API_URL` override, refresh interval, windows | no |
| `geometry.py` | loads the outlines, point-in-polygon, `ZipIndex` (1° grid), camera fitting (Web Mercator) | no |
| `colors.py` | the 9-step palette, `ColorScale` (log steps, quantile cap), number formatting | no |
| `stats.py` | zip-code distribution: quartiles, rank, log-scale bins; chart axis ticks | no |

The modules that don't import Flet are unit-tested without a Flutter host.
The app must stay self-contained (no `heatmap-shared`): `flet build`
pip-installs `[project].dependencies` and can't resolve workspace path
dependencies. Runtime dependencies: `flet`, `flet-map`, `flet-charts`,
`httpx`.

## Startup and layout

`main.py` runs `ft.run(main)`. `HeatmapApp.__init__`:

1. Picks the API address for the platform (`settings.api_base_url`).
2. Loads the bundled outlines: 51 state shapes (`us_states.json`) and
   about 33,500 zip-code shapes (`us_zips.json.gz`, gzipped to stay under
   the repo's 3 MB file limit; only zip codes with merchants), and those
   zip codes merged into about 890 3-digit areas (`us_zip3.json.gz`,
   about 26,000 points).
3. Builds `HeatmapView`, `Panel` and `ZipStatsSheet`, the status line,
   the pause and theme buttons, and an error banner.
4. Starts the `Refresher` loop.

**Layout.** Wide windows (≥ 900 px, or landscape ≥ 600 px) put the
380 px panel beside the map; narrow ones stack them in a scrolling
column with the map at half the screen height. `page.on_resize`
re-arranges, with a full page update only when the arrangement actually
changes.

## Data flow: polling and refresh

```mermaid
sequenceDiagram
    participant R as Refresher
    participant A as HeatmapApp
    participant C as ApiClient
    participant API as backend
    participant V as HeatmapView / Panel / popup
    loop every 5 s (or at once after wake())
        R->>A: refresh()
        A->>C: dashboard(window, state, metric, top, brand,<br/>zip_states = map.zip_states_needed)
        C->>API: GET /api/v1/dashboard
        API-->>C: JSON
        C-->>A: Dashboard
        A->>V: redraw(): set_data, panel.show, popup (if open)
        A->>V: push(): send only the changed controls
        A->>A: _view_changed(): camera moved to unloaded states? wake()
    end
```

- **`Refresher`** waits 5 s after a success, or backs off after a
  failure (5, 10, 20, ... up to 60 s). `wake()` cuts the wait short, so a
  filter change refreshes at once; a wake during a refresh queues one more
  pass instead of a second request alongside it. Pause waits for
  `wake()`.
- **Stale responses are dropped.** If the filters changed while a request
  was in flight, its result is thrown away and the queued refresh runs.
- **Zip codes on demand.** The map reports `zip_states_needed` (the
  selected state, or the states of the zip codes in view). The app sends
  those as `zip_states`; when the camera brings in a state the data
  doesn't cover, it refreshes at once instead of in up to 5 s.
- **Status.** The header line reads Connecting…, Live, Paused,
  Generator stopped (no new payments for 60 s, from `latest_payment_at`)
  or Offline, with the last update time. Its dot is green when live, amber
  when paused or the generator has stopped, and red when offline. A banner
  explains a missing backend or an empty window.
- **User actions** (`select`, `set_metric`, `set_per_capita`,
  `set_window`, `set_aspen`) update `AppState`, recolor at once from the
  data on hand where they can, and `wake()` the refresher.

## The map

`heatmap.py`, `HeatmapView`. A flet-map `Map` with no tile layer: just
polygon layers, so it needs no network access beyond the API.

```mermaid
flowchart TB
    subgraph layers["Map layers, bottom to top"]
        s["state_layer: 1 marker per state polygon part<br/>(faint gray under the areas, faded under zip codes)"]
        p["prefix_layer: every 3-digit area<br/>(hidden while zip codes show)"]
        z["zip_layer: zip codes in view only"]
        o["outline_layer: state borders and abbreviations"]
        sel["selection_layer: the selected state's outline"]
    end
    subgraph overlays["Overlays"]
        legend["legend (bottom left)"]
        hover["hover card (desktop, web)"]
        chips["AK / HI / US chips"]
    end
```

- **Two levels, chosen by the camera.** Zoomed out: the 3-digit zip
  areas, all of them, on a scale over every area (computed in the app:
  the dashboard carries every area, like every state). Areas without
  payments and the land between areas (no merchants) show the states
  underneath, a faint gray. The state borders and abbreviations are a
  layer above, so they stay readable over any color. Once a state is
  selected or the zoom reaches about state level (`ZIP_MIN_ZOOM` 5.5):
  zip codes, and the area layer is hidden. About 33,500 zip codes are
  too many to draw at once, so the zip layer holds only those in view (at
  most 4,000; with a state selected, only that state's), rebuilt 0.3 s
  after the camera stops moving. Zip codes without payments are
  see-through, showing their state's color faded underneath; the selected
  state shows white (black in dark mode) under its empty zip codes.
- **Hit testing.** `AreaIndex` (`ZipIndex`, `PrefixIndex`) buckets
  bounding boxes on a 1° grid, so a pointer or tap finds its zip code or
  3-digit area without testing all of them.
- **Clicks.** A click or tap selects the state under it (or clears the
  selection off the map), which zooms in to its zip codes. A right-click
  (`on_secondary_tap`), or a long press on touch screens
  (`on_long_press`), on a drawn 3-digit area or zip code opens the
  details popup. On the web, the app disables the browser's own context
  menu (`ft.BrowserContextMenu`) so the right-click reaches the map.
- **Hover** (desktop and web): a card with the name ("112xx · New York,
  NY" for a 3-digit area: its prefix and its most populous zip code's
  city), payments and volume, the per-100k rate when that measure is on,
  and a hint (click to zoom in, right-click for details); updated only
  when the pointer crosses into another area, and hidden when the view
  switches between areas and zip codes.
- **Camera.** flet-map can't fit bounds after it starts, so `geometry.py`
  computes a Web Mercator center and zoom for a bounding box and the
  map's measured size, and the view calls `move_to`. Selecting a state
  fits it; AK, HI and US jump to those areas. Until the user moves the
  map, a resize refits it (phones report their real size after the first
  frame).
- **Overlays.** The legend shows the scale and unit and a "zoom in" hint
  in the 3-digit area view. On narrow maps (< 600 px) the AK/HI/US chips move
  to the top so they don't cover the legend.

## Color scales

`colors.py`:

- **Palette.** The nine steps of ColorBrewer's YlOrRd, light yellow to
  dark red; areas without data are gray. Labels on dark steps switch to
  white text.
- **Log steps.** `ColorScale.from_values` spaces the steps equally in log
  space between the smallest and largest nonzero values, because totals
  span more than 50×.
- **Per-capita rates** (Measure: Per 100k residents) use 2020 census
  populations sent with the activity rows. Areas under 1,000 residents
  are gray (a busy clinic in a commercial zip code would produce an absurd
  rate), and the scale's top is capped at the 99th percentile; values
  above take the top color.
- **Zip codes use a national scale.** The dashboard holds zip codes only
  for the states on screen, so their scale comes from the API's
  `zip_scales`, computed over every zip code in the country with the same
  rules (the constants must match `backend/app/api.py`).

## The side panel

`panel.py`, `Panel`:

- **Filters**: state dropdown, Metric (Count / $ Volume), Measure (Total /
  Per 100k residents), Window (5m / 15m / 1h), Aspen Dental only (filters
  the merchant list).
- **KPIs**: payments, volume, payments per second, per-100k rates and
  population, for the country or the selected state.
- **Charts** (flet-charts): payments or volume per minute over the last
  60 minutes (line), and the top states, or with a state selected its top
  zip codes (bars, colored on the map's scale, the selected one outlined).
- **Top merchants** for the window and filters.
- **Axis labels.** fl_chart draws a custom axis label only on one of its
  own ticks, and those fall on multiples of the label spacing.
  `stats.axis_ticks` picks a round step (1, 2, 2.5 or 5 × 10ⁿ) and the
  charts set it as the spacing, so every label shows.

## The details popup

`zip_stats.py`, `ZipStatsSheet`, with the statistics in `stats.py`.
Right-clicking (or long-pressing) a drawn zip code opens a bottom sheet
comparing it with the other zip codes in its state; a 3-digit area, with
every 3-digit area in the country (a state has too few areas for a
useful chart). Both follow the current metric and measure:

- **Where it stands**: "Busier than 72% of Colorado's zip codes · #82 of
  522" (equal values share a rank), or "No payments, like 375 of
  Colorado's 522 zip codes".
- **Numbers**: zip codes, median, middle half (25th–75th percentile),
  max, share with no payments.
- **Chart**: zip codes per log-scale bin: a "none" bar, then bins growing
  1-2-5-10 (`stats.log_bins`), with the clicked area's bar red and the
  median's outlined.

Payments per zip code are heavily skewed (they follow practice size and
density: many quiet zip codes, a few busy ones), so the popup uses ranks,
quartiles and log bins. A mean, a standard deviation or a normal curve
would mislead. Zip codes with an outline but no payments count as 0 for
totals; for rates, zip codes too small to rate are left out.

While open, every refresh recomputes it and sends only the sheet's
controls. The sheet is modal: the map and panel wait until it's
dismissed.

## Rendering performance

Flet sends changes to Flutter by diffing controls, and diffs every point
of every map polygon under a control it updates: a whole-page
`page.update()` costs 30–80 ms, and Flet also updates the whole page
automatically after every event handler that doesn't call `update()`
itself. A camera animation fires about 50 position events, so before
these rules selecting a state took 1.8 s and deselecting 3.9 s.

- **Map event handlers** (camera, hover, resize, tap) call
  `ft.context.disable_auto_update()`.
- **`HeatmapView` tracks what changed**: the markers whose colors changed
  and the controls that changed shape. `flush()` sends just those, or a
  whole layer when more than 300 markers changed. The legend is rebuilt
  only when its scale changes.
- **`HeatmapApp.push()`** sends the map's changes, the status line, the
  banner, the panel and, when open, the popup, each as its own update.

Now selecting a state takes about 0.19 s, deselecting 0.1 s, and a refresh
with zip codes showing about 10 ms. A states-view poll is about 9 KB of
JSON instead of 1.6 MB.

## Platforms and the API address

| Client | API address |
|---|---|
| Desktop, web, iOS Simulator | `http://127.0.0.1:8000` |
| Android emulator | `http://10.0.2.2:8000` (the emulator's alias for the host) |

`HEATMAP_API_URL` overrides both (tests use it to point at their stub).
The address is `127.0.0.1`, not `localhost`: `localhost` resolves to IPv6
`::1` first, where another server on port 8000 may answer. Without the
backend, the app shows "Offline" and keeps retrying with backoff.

## Packaging

- `[tool.flet]` in `frontend/app/pyproject.toml`: product "US Payments
  Heatmap", org `com.mycompany`.
- `flet build apk | ipa | ios-simulator | macos | linux | windows | web`
  from `frontend/app`; output in `frontend/app/build/` (git-ignored; APKs
  go to GitHub releases, not git).
- `requires-python = ">=3.14"`: `flet build` bundles Python from that
  specifier and flet 1.1.4 can bundle only 3.12–3.14, while the rest of
  the repo runs 3.15.
- Xcode 27 needs deployment-target patches in the generated Flutter
  projects (iOS 15.0, macOS 12.0); see the README.
- Docker: the `frontend` target of the root `Dockerfile` serves the app
  as a web page on port 8550, talking to the backend container.

## Testing

`cd frontend/tests && uv run flet test --tests-dir .`

- **Unit tests** (`test_logic.py`): models and fixture parsing, the API
  client, colors and scales, geometry and camera fitting, the refresher
  and backoff, the map's state (which zip codes it draws and needs,
  `flush()` sending only what changed, click and right-click routing), the statistics and
  the popup's contents. No Flutter host needed.
- **UI tests** (`test_app_ui.py`): flet 1.1.4 runs them in **device
  mode**, the app inside the provisioned Flutter test host with its own
  embedded Python, driven only through the widget tree (`find_by_key`,
  `tap`). `conftest.py` starts `stub_api.py`, a local HTTP server serving
  `fixtures/api/*.json`, and sets `HEATMAP_API_URL`, so no backend or
  database is needed. Each test starts a fresh app (about 40 s).
- **The contract.** The fixtures are real backend responses written by
  `backend/tests/test_api_endpoints.py`; that test fails when they are
  stale, so a JSON change breaks both suites until both sides agree.
- `frontend/tests/pyproject.toml` must list the same runtime dependencies
  as `frontend/app`: the test host bundles the tests project's packages.
- The map's look (colors, outlines) can't be inspected through the widget
  tree, so it is checked by hand on each platform.
