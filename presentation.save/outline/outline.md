# Python + Flet: One Codebase, Every Platform

A presentation outline for a tech spotlight on building cross-platform apps
with Python and [Flet](https://flet.dev), using this repository, a live
US payments heatmap, as the running example.

- **Length:** about 40 minutes plus 10 minutes of Q&A.
- **Audience:** developers who know Python. No Flutter or mobile experience
  is needed.
- **Title image:** `shared/images/python-flet-presentation.png`.
- **Takeaway:** one Python codebase becomes a desktop, web, iOS and Android
  app. Most of the code is plain Python that you can unit-test. The hard
  parts are performance habits and packaging details, not the UI code.

---

## 1. Title (1 min)

- Python + Flet, with the illustration on screen.
- Speaker, date, and the repo URL as a QR code.
- One line: "Everything you'll see today was written in Python, with no
  JavaScript, Swift, Kotlin or Dart."

## 2. The problem (3 min)

- A team that "just wants an app" usually needs about five stacks: React for
  the web, Swift for iOS, Kotlin for Android, and Electron or native code for
  the desktop.
- Python developers already have the data, the APIs and the domain code, but
  no UI story beyond notebooks and web frameworks.
- Show the five platforms side by side as five logos, then ask: what if one
  language covered them all?

## 3. What Flet is (4 min)

- A Python framework that drives a **Flutter** UI. Your Python code builds a
  tree of controls, and Flet renders it with Flutter's engine.
- How it works:
  - **Desktop and web while you develop:** your Python process talks to a
    Flutter client.
  - **Packaged apps (`flet build`):** Python is embedded in the app itself.
    You get a real `.app`, `.apk`, `.ipa` or `.exe`, or a web bundle.
- What you get from Flutter: Material and Cupertino controls, animation,
  themes with dark mode, gestures, and the same pixels on every platform.
- Flet 1.x features used here: `ft.run(main)`, async event handlers,
  `page.run_task`, services such as `BrowserContextMenu`, and extension
  packages (`flet-map`, `flet-charts`).

## 4. Meet the demo app (5 min)

- **Live demo:** the web version (`docker compose up --build`, then
  http://127.0.0.1:8550).
- What it shows:
  - A US map of payment activity, colored by **3-digit zip area** (about 890
    areas), refreshed every 5 seconds.
  - Click a state to zoom in to its zip codes.
  - Right-click an area (long-press on touch screens) to open a details
    sheet: its rank, a summary and a distribution chart.
  - A side panel of KPIs, a time-series chart and the top merchants.
- The data:
  - A FastAPI backend inserts 70–100 synthetic payments every second across
    40,000 medical merchants.
  - Activity follows a 9–5 bell curve in each merchant's time zone.
- Architecture slide (from `backend/docs/architecture.md` and
  `frontend/docs/architecture.md`):

  ```text
  generator task ─▶ SQLite (WAL) ◀─ read-only FastAPI /api/v1 ◀─ HTTP poll every 5 s ─ Flet app
                                                                     (desktop · web · iOS · Android)
  ```

- Key point: **the app never opens the database**. It is a pure HTTP client,
  which is what lets the same code run on a phone.

## 5. Hello, Flet: the entry point (4 min)

- `frontend/app/main.py` is the whole entry point:

  ```python
  async def main(page: ft.Page) -> None:
      app = HeatmapApp(page)
      app.build()
      if page.web:
          await ft.BrowserContextMenu().disable()
      page.update()
      task = page.run_task(app.refresher.run)
      ...

  if __name__ == "__main__":
      ft.run(main)
  ```

- Points to call out:
  - `page.web` and `page.platform` are the only places where platforms
    differ.
  - Background polling is just an `asyncio` task (`refresh.py`), with
    backoff and pause.
  - Event handlers are ordinary Python functions. The map wires `on_tap`,
    `on_secondary_tap` and `on_long_press` (in `heatmap.py`), so right-click
    and long-press share one handler.

## 6. Structure that makes cross-platform easy (5 min)

- **Keep Flet at the edges.** These modules don't import Flet: `models`,
  `settings`, `geometry`, `colors`, `app_state`, `refresh` and `stats`. They
  are plain, fast, unit-testable Python.
- Modules that use Flet:
  - `heatmap.py`: the map, layers and legend.
  - `panel.py`: KPIs and charts.
  - `zip_stats.py`: the details sheet.
  - `main.py`: wiring.
- **Platform differences live in one small function**, `settings.py`'s
  `api_base_url()`:
  - The Android emulator reaches the Mac at `10.0.2.2`.
  - Everything else uses `127.0.0.1`.
  - `HEATMAP_API_URL` overrides both.
- **Bundled assets:** simplified US outlines ship gzipped in `assets/geo/`,
  so the app works offline and starts fast.
- **The frontend stays self-contained:** `flet build` pip-installs
  `[project].dependencies`, so it can't use workspace path dependencies.
  Shared backend code stays out of the app.

## 7. Extensions: maps and charts (3 min)

- `flet-map`:
  - Polygon layers for states, 3-digit areas and zip codes, with labels and
    camera fitting.
  - Visibility toggles instead of rebuilding layers.
- `flet-charts`: bar and line charts in the panel and the details sheet.
- Adding an extension means adding a dependency in `pyproject.toml`.
  `flet build` brings in its Flutter side automatically.

## 8. Performance lessons (5 min)

The most useful slide for anyone who goes on to build a real Flet app.

- **`page.update()` is expensive** when the page holds thousands of map
  points: Flet diffs everything under the control you update (30–80 ms for
  this page).
- **Auto-update:** Flet updates the whole page after any event handler that
  doesn't call `update()` itself. The map handlers call
  `ft.context.disable_auto_update()`.
- **Send only what changed:** `HeatmapApp.push()` and `HeatmapView.flush()`
  update just the controls that changed.
- **Geometry budget:**
  - About 890 merged 3-digit areas instead of tens of thousands of zip codes
    in the country view.
  - Topology-preserving simplification, so neighbors never overlap
    (`backend/tools/coverage.py`).
  - Zip-code polygons load only for the selected state or the zoomed-in
    view.
- **Cache on the server:** API responses are cached for 5 s, which matches
  the poll interval.

## 9. One codebase, five builds (5 min)

- **Live demo:** the same app on the desktop, the iOS Simulator and the
  Android emulator. Have them running before the talk; builds take minutes.

  ```bash
  cd frontend/app
  uv run flet run            # desktop
  uv run flet run --web      # web
  uv run flet build macos    # also: ios, apk, web, windows
  ```

- `[tool.flet]` in `frontend/app/pyproject.toml` holds the product name, the
  org and the icon. One `assets/icon.png` serves every platform.
- Packaging details to know about (the honest slide):
  - **Python version:** flet 1.1.4 can bundle only Python 3.12–3.14. The
    workspace runs 3.15, so `frontend/app` declares `>=3.14` on purpose.
  - **Xcode 27:** flet's template hardcodes iOS 13.0 / macOS 11.0, which
    Xcode 27 refuses. The patches go in the generated build output (see the
    README).
  - **Build artifacts:** APKs aren't committed; attach them to GitHub
    releases instead.
  - **Input differs by platform:** right-click needs a long-press on touch
    screens, and the browser's own context menu must be disabled on the web.

## 10. Testing a Flet app (3 min)

- **Unit tests** (`frontend/tests/test_logic.py`) cover the Flet-free
  modules in milliseconds.
- **UI tests** (`frontend/tests/test_app_ui.py`):
  - Run with `flet test`, which starts the real app inside a Flutter test
    host (device mode).
  - Tests drive the widget tree with `find_by_key`, `find_by_text_containing`
    and `tap`.
- **No backend needed:** `stub_api.py` serves JSON fixtures, and the app
  reads `HEATMAP_API_URL`.
- **Contract tests:** the backend writes the real API responses to
  `frontend/tests/fixtures/api/` and fails when they go stale. Frontend and
  backend can't silently drift apart.
- CI runs all of it on Ubuntu under `xvfb`.

## 11. When to choose Flet (2 min)

- **Good fit:**
  - Internal tools, dashboards and data apps.
  - Python teams that need a real UI on several platforms.
  - Prototypes that may become products.
- **Think twice:**
  - Apps that need deep native SDK integration.
  - Very large, pixel-perfect consumer apps.
  - Teams already fluent in Flutter or React Native.
- **Trade-offs:**
  - The app is larger because it embeds Python.
  - The Python version lags behind upstream Python.
  - The 1.x API is young: pin versions, as this repo does with
    `flet-map==1.1.4`.

## 12. Wrap-up and Q&A (10 min)

- Recap:
  - One Python codebase, five platforms.
  - Keep Flet at the edges.
  - Update only what changed.
  - Test logic without the UI.
- Links: flet.dev, the repo, `README.md` and the two architecture docs.
- Backup demo if the network or emulators fail: README screenshots and a
  pre-recorded screen capture.

---

## Demo checklist

- [ ] `docker compose up --build -d`, with the web app at
      http://127.0.0.1:8550 and the API docs at http://127.0.0.1:8000/docs.
- [ ] Data is warm: `docker compose exec backend python backend/app/main.py --backfill 60`.
      Run it inside the container, never from the host while the container
      runs.
- [ ] Desktop app running (`cd frontend/app && uv run flet run`).
- [ ] iOS Simulator and Android emulator booted, with fresh builds installed.
- [ ] The editor is open on `main.py`, `settings.py` and `heatmap.py`, with
      the font enlarged.
- [ ] Practice the right-click and long-press details popup on each
      platform.

## Questions to prepare for

- How big are the built apps, and how fast do they start?
- Can it call native APIs such as the camera, GPS or notifications? (Flet
  services and extensions cover some; custom Flutter packages cover the
  rest.)
- How does it compare with Kivy, BeeWare, PySide or a web app wrapped in a
  shell?
- Is it ready for production, and who maintains it?
- Can the app work offline? (Assets are bundled; data needs a cache.)
- App store review: does Apple accept embedded Python? (Yes, these are
  ordinary compiled app bundles.)
