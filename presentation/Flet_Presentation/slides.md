---
theme: none
title: "Python + Flet: One Codebase, Every Platform"
info: |
  A tech spotlight on building cross-platform apps with Python and Flet,
  using the flet-techspotlight repo (a live US payments heatmap) as the
  running example. Content: presentation.save/outline/outline.md.
canvasWidth: 1920
aspectRatio: 16/9
fonts:
  sans: IBM Plex Sans
  mono: JetBrains Mono
  weights: "400,600,700"
transition: fade
drawings:
  persist: false
class: dark row title nonum
---

<div class="title-text">
  <p class="eyebrow">Tech Spotlight · Python · Flet</p>
  <h3><b>Cross-platform </b>GUI applications with Python and Flet</h3>
  <p class="folder">Doug Farrell · dfarrell@rectanglehealth.com</p>
</div>

<div class="title-art">
  <img src="/python-flet-presentation.png" alt="A cartoon snake in a Python cap paints the same Flet app onto a Mac, a browser, an Android phone, an iPhone and a Windows laptop, under the words Python + Flet." />
</div>

<!--
Put this up while people arrive. Talk length: about 40 minutes plus 10 minutes of Q&A.

DEMO CHECKLIST (before the talk)
- docker compose up --build -d
    web app:  http://127.0.0.1:8550
    API docs: http://127.0.0.1:8000/docs
    slides:   http://127.0.0.1:3030
- Warm the data, INSIDE the container (never from the host while it runs):
    docker compose exec backend python backend/app/main.py --backfill 60
- Desktop app running: cd frontend/app && uv run flet run
- iOS Simulator and Android emulator booted, fresh builds installed.
- Editor open on main.py, settings.py and heatmap.py, font enlarged.
- Practice the right-click / long-press details popup on each platform.
-->

---
class: dark center nonum
---

<p class="eyebrow">Tech Spotlight · Python · Flet</p>

<h1>One Codebase,<br>Every Platform</h1>

<p class="lede">Everything you'll see today was written in Python, with no JavaScript, Swift, Kotlin or Dart.</p>

<div class="metrics" style="max-width:1500px">
  <div class="metric" style="--i:1"><p class="val">5 platforms</p><p class="lbl">iOS, Android, web, Windows and macOS from one app</p></div>
  <div class="metric" style="--i:2"><p class="val">1 language</p><p class="lbl">Python for the UI, the logic and the tests</p></div>
  <div class="metric bad" style="--i:3"><p class="val">≈3,150 lines</p><p class="lbl">of Python: the entire app, map and charts included</p></div>
</div>

<p class="folder">Doug Farrell · dfarrell@rectanglehealth.com</p>

<!--
(1 min) Introduce yourself and the repo. The line to land: "Everything you'll see today was written in Python, with no JavaScript, Swift, Kotlin or Dart."

The ≈3,150 lines are all of frontend/app/*.py (wc -l), comments and blank lines included.
-->

---
class: between
---

<div class="head">
  <p class="eyebrow">The problem</p>
  <h2>"We just want an app" often means five stacks</h2>
</div>

<div class="cards five lightcards">
  <div class="card" style="--i:1"><p class="num small">Web</p><p class="what">React + TypeScript</p></div>
  <div class="card" style="--i:2"><p class="num small">iOS</p><p class="what">Swift + SwiftUI</p></div>
  <div class="card" style="--i:3"><p class="num small">Android</p><p class="what">Kotlin + Compose</p></div>
  <div class="card" style="--i:4"><p class="num small">Windows</p><p class="what">C#, or Electron</p></div>
  <div class="card" style="--i:5"><p class="num small">macOS</p><p class="what">Swift, or Electron</p></div>
</div>

<p class="lede">Python developers already have the data, the APIs and the domain code, but no UI story beyond notebooks and web frameworks.</p>

<h3>What if one language covered them all?</h3>

<!--
(3 min) Five platforms usually means five toolchains, five skill sets, five sets of bugs.

Python teams have everything except the UI: the data, the APIs, the domain logic. Their UI options stop at notebooks and web frameworks.

End on the question: what if one language covered them all?
-->

---
class: dark row
---

<div style="flex:1; display:flex; flex-direction:column; gap:32px">
  <div class="head">
    <p class="eyebrow">What Flet is</p>
    <h2>Python drives a Flutter UI</h2>
  </div>
  <p>Your Python code builds a tree of controls. Flet renders it with <b>Flutter's</b> engine: Material and Cupertino controls, animation, dark mode, gestures, and the same pixels on every platform.</p>
  <div class="cards two">
    <div class="card" style="--i:1"><p class="num small good">flet run</p><p class="what">While you develop</p><p class="why">Your Python process drives a Flutter client: a desktop window or a browser tab.</p></div>
    <div class="card" style="--i:2"><p class="num small">flet build</p><p class="what">When you ship</p><p class="why">Python is embedded in the app: a real .app, .apk, .ipa or .exe, or a web bundle.</p></div>
  </div>
  <p class="footnote">Flet 1.x features used here: <code>ft.run(main)</code>, async event handlers, <code>page.run_task</code>, services such as <code>BrowserContextMenu</code>, and the <code>flet-map</code> and <code>flet-charts</code> extensions.</p>
</div>

<div style="width:640px; display:flex; flex-direction:column; justify-content:center">
  <div class="stack">
    <div class="layer ghost" style="height:96px; --i:1"><p>your Python code</p><p class="sz">controls</p></div>
    <div class="layer thin" style="height:96px; --i:2"><p>Flet</p><p class="sz">Python ↔ Flutter</p></div>
    <div class="layer base" style="height:96px; --i:3"><p>Flutter engine</p><p class="sz">pixels</p></div>
    <div class="layer big" style="height:150px; --i:4"><p>iOS · Android · web<br>Windows · macOS · Linux</p><p class="sz">targets</p></div>
  </div>
</div>

<!--
(4 min) Flet is a Python framework that drives a Flutter UI. Your code builds a tree of controls; Flet renders it with Flutter.

Two modes:
- Developing (flet run): your Python process talks to a Flutter client, a desktop window or a browser.
- Shipping (flet build): Python is embedded in the app itself. You get a real .app, .apk, .ipa or .exe, or a web bundle.

From Flutter you get Material and Cupertino controls, animation, themes with dark mode, gestures, and the same pixels everywhere.

Flet 1.x features this app uses: ft.run(main), async event handlers, page.run_task, services such as BrowserContextMenu, and the flet-map and flet-charts extension packages.
-->

---
class: between
---

<div class="head">
  <p class="eyebrow">flet build</p>
  <h2>From Python files to a native app</h2>
</div>

<div class="diagram">

```mermaid {scale: 1.08}
flowchart TB
  subgraph source [" "]
    direction LR
    src["<b>frontend/app</b><br/>main.py + modules<br/>assets/ · pyproject.toml"]
    cmd(["<b>flet build</b><br/>ipa · apk · web · macos · windows"])
    src --> cmd
  end
  subgraph build ["inside flet build"]
    direction LR
    s1["<b>1 · Flutter project</b><br/>from Flet's template<br/>cached in build/flutter"]
    s2["<b>2 · Icons + splash</b><br/>generated from<br/>assets/icon.png"]
    s3["<b>3 · serious_python</b><br/>target-platform deps<br/>app bundled as an asset"]
    s4["<b>4 · flutter build</b><br/>Xcode · Gradle<br/>Visual Studio"]
    s1 --> s2 --> s3 --> s4
  end
  out["<b>.ipa · .apk · web · .app · .exe</b><br/>in build/&lt;target&gt;"]
  source --> build --> out

  classDef py fill:#fbfaf6,stroke:#d9d2c1,stroke-width:2px,color:#1c2433
  classDef run fill:#b8560f,stroke:#b8560f,color:#f4f1ea
  classDef step fill:#182840,stroke:#0f1b2d,color:#f4f1ea
  classDef ship fill:#1f6fb2,stroke:#1f6fb2,color:#f4f1ea
  classDef bare fill:none,stroke:none
  class src py
  class cmd run
  class s1,s2,s3,s4 step
  class out ship
  class source bare
```

</div>

<p class="footnote">One command per platform. Flet fetches the Flutter SDK on the first build; Xcode, Gradle or Visual Studio still does the final step.</p>

<!--
(2 min) What flet build actually does, so the five builds later aren't magic.

1. It creates a Flutter project from Flet's template, in build/flutter. It's cached and reused; flet clean forces a fresh one.
2. It generates icons and splash screens from assets/icon.png for every platform.
3. serious_python packages the Python app: it installs the dependencies for the TARGET platform (from pypi.org and pypi.flet.dev, which hosts mobile builds of packages with native code), optionally compiles to .pyc, and adds the app to the Flutter project as an asset. The Python runtime is embedded in the app.
4. flutter build runs the platform's own toolchain: Xcode for iOS and macOS, Gradle for Android.

Flet installs Flutter itself on the first build if it isn't on PATH. Outputs land in build/<target>.
-->

---
class: dark
---

<div class="head">
  <p class="eyebrow">Ummmmm...</p>
  <h2>But Doug, why use Python and Flet instead of working directly with Dart and Flutter?</h2>
</div>

<div class="cols">
  <div>
    <v-clicks>
        <Check :i="1">Dart uses Flutter directly for the GUI control and rendering</Check>
        <Check :i="2">There'd be no Python/Flet -> Flutter translation layer</Check>
        <Check :i="3">Possibly faster rendering and update speed without the translation layer</Check>
    </v-clicks>
  </div>
</div>

<!--
(2 min, with the next slide)

Questions:
- Direct access to Flutter by using Dart
-->

---
class: dark
---

<div class="head">
  <p class="eyebrow">Ummmmm Response</p>
  <h2>Good question, let's talk about it</h2>
</div>

<div class="cols">
  <div>
    <v-clicks>
        <Check :i="1">Dart has become practically <b>domain specific</b> to use with Flutter</Check>
        <Check :i="2">Python has a much larger, more general purpose ecosystem of libraries</Check>
        <Check :i="3">Python is consistently one of the top languages worldwide across industries</Check>
        <Check :i="4">Python has mature, battle-tested frameworks for web APIs, async workflows, databases and cloud infrastructure</Check>
    </v-clicks>
  </div>
  <v-click at="+0">
      <div class="cards two lightcards" style="flex:0 0 760px; align-content:start">
        <div class="card" style="--i:5"><p class="num good">≈850</p><p class="what">Machine Learning</p></div>
        <div class="card" style="--i:6"><p class="num good">≈600</p><p class="what">Data Analysis</p></div>
        <div class="card" style="--i:7"><p class="num good">≈600</p><p class="what">Visualization</p></div>
        <div class="card" style="--i:8"><p class="num good">≈950</p><p class="what">Web Frameworks</p></div>
        <div class="card" style="--i:9"><p class="num good">≈340</p><p class="what">Database and ORM</p></div>
      </div>
  </v-click>
</div>

---
class: alt
---

<div class="head">
  <p class="eyebrow">Meet the demo app</p>
  <h2>A live US payments heatmap</h2>
</div>

<div class="cols">
  <div>
    <Check :i="1">A US map of payment activity, colored by <b>3-digit zip area</b>, refreshed every 5 seconds</Check>
    <Check :i="2"><b>Click</b> a state to zoom in to its zip codes</Check>
    <Check :i="3"><b>Right-click</b> an area (long-press on touch screens) for its rank, a summary and a distribution chart</Check>
    <Check :i="4">A side panel of KPIs, a time-series chart and the top merchants</Check>
  </div>
  <div class="cards two lightcards" style="flex:0 0 760px; align-content:start">
    <div class="card" style="--i:5"><p class="num">≈890</p><p class="what">3-digit zip areas</p></div>
    <div class="card" style="--i:6"><p class="num good">5 s</p><p class="what">refresh interval</p></div>
    <div class="card" style="--i:7"><p class="num">70–100</p><p class="what">synthetic payments a second</p></div>
    <div class="card" style="--i:8"><p class="num good">40,000</p><p class="what">medical merchants</p></div>
  </div>
</div>

<!--
(5 min, with the next slide) LIVE DEMO: the web version at http://127.0.0.1:8550.

Show:
- The country view: about 890 3-digit zip areas, refreshed every 5 seconds.
- Click a state: it zooms in to that state's zip codes.
- Right-click an area (long-press on touch screens): the details sheet with its rank, a summary and a distribution chart.
- The side panel: KPIs, a time-series chart, top merchants.

The data: a FastAPI backend inserts 70–100 synthetic payments every second across 40,000 medical merchants. Activity follows a 9–5 bell curve in each merchant's time zone, so you can watch the wave move across the country.
-->

---
class: dark between
---

<div class="head">
  <p class="eyebrow">Architecture</p>
  <h2>The app never opens the database</h2>
</div>

<div class="flow">
  <div class="node" style="--i:1"><p class="what">Generator task</p><p class="why">70–100 payments every second, 9–5 in each time zone</p></div>
  <div class="arrow"><span class="glyph">→</span><span class="note">writes</span></div>
  <div class="node" style="--i:2"><p class="what">SQLite (WAL)</p><p class="why">readers never block the writer</p></div>
  <div class="arrow"><span class="glyph">←</span><span class="note">reads</span></div>
  <div class="node" style="--i:3"><p class="what">FastAPI /api/v1</p><p class="why">read-only, responses cached 5 s</p></div>
  <div class="arrow"><span class="glyph">←</span><span class="note">HTTP poll<br>every 5 s</span></div>
  <div class="node app" style="--i:4"><p class="what">Flet app</p><p class="why">desktop · web · iOS · Android</p></div>
</div>

<p class="lede">It is a pure HTTP client. That is what lets the same code run on a phone.</p>

<p class="footnote">Details: backend/docs/architecture.md and frontend/docs/architecture.md</p>

<!--
The key point: the Flet app never opens the database. It is a pure HTTP client, which is what lets the exact same code run on a phone.

Backend: the generator runs as a periodic asyncio task inside the FastAPI process and writes to SQLite in WAL mode, so the API's read-only connection can read while it writes. API responses are cached for 5 s, which matches the app's poll interval.
-->

---
class: dark
---

<div class="head">
  <p class="eyebrow">Hello, Flet · frontend/app/main.py</p>
  <h2>The whole entry point</h2>
</div>

<div class="cols">
  <pre class="code" style="flex:0 0 1000px"><span class="ok">async def</span> main(page: ft.Page) -&gt; <span class="ok">None</span>:
    app = HeatmapApp(page)
    app.build()
    <span class="ok">if</span> page.web:
        <span class="ok">await</span> ft.BrowserContextMenu().disable()
    page.update()
    task = page.run_task(app.refresher.run)
    <span class="c">...</span>
<span class="blank"></span>
<span class="ok">if</span> __name__ == <span class="bad">"__main__"</span>:
    ft.run(main)</pre>
  <div>
    <div class="card" style="--i:1"><p class="what"><code>page.web</code> and <code>page.platform</code></p><p class="why">the only places where platforms differ</p></div>
    <div class="card" style="--i:2"><p class="what">Polling is an <code>asyncio</code> task</p><p class="why">refresh.py, with backoff and pause</p></div>
    <div class="card" style="--i:3"><p class="what">Handlers are plain Python</p><p class="why">the map wires on_tap, on_secondary_tap and on_long_press, so right-click and long-press share one handler</p></div>
  </div>
</div>

<!--
(4 min) This is the whole entry point, from frontend/app/main.py.

Call out:
- page.web and page.platform are the only places where platforms differ. On the web, we disable the browser's own context menu so right-click opens our details popup instead.
- Background polling is just an asyncio task (refresh.py), with backoff when the API is down and a pause button.
- Event handlers are ordinary Python functions. In heatmap.py the map wires on_tap, on_secondary_tap and on_long_press, so right-click on desktop and long-press on a phone go to the same handler.
-->

---
class: between
---

<div class="head">
  <p class="eyebrow">Structure</p>
  <h2>Keep Flet at the edges</h2>
</div>

<div class="cols">
  <div>
    <h3>Flet-free: plain, unit-testable</h3>
    <div class="chips">
      <span class="chip" style="--i:1">models</span><span class="chip" style="--i:2">settings</span><span class="chip" style="--i:3">geometry</span><span class="chip" style="--i:4">colors</span><span class="chip" style="--i:5">app_state</span><span class="chip" style="--i:6">refresh</span><span class="chip" style="--i:7">stats</span>
    </div>
    <h3>Uses Flet</h3>
    <div class="chips">
      <span class="chip light" style="--i:8">heatmap: map, layers, legend</span><span class="chip light" style="--i:9">panel: KPIs, charts</span><span class="chip light" style="--i:10">zip_stats: details sheet</span><span class="chip light" style="--i:11">main: wiring</span>
    </div>
  </div>
  <pre class="code" style="flex:0 0 860px"><span class="label">settings.py: every platform difference</span>
<span class="ok">def</span> api_base_url(platform, env=<span class="ok">None</span>):
    env = os.environ <span class="ok">if</span> env <span class="ok">is None else</span> env
    override = env.get(ENV_VAR, <span class="bad">""</span>).strip()
    <span class="ok">if</span> override:
        <span class="ok">return</span> override.rstrip(<span class="bad">"/"</span>)
    <span class="ok">if</span> platform == <span class="bad">"android"</span>:
        <span class="ok">return</span> ANDROID_EMULATOR_URL  <span class="c"># 10.0.2.2</span>
    <span class="ok">return</span> LOCAL_URL                 <span class="c"># 127.0.0.1</span></pre>
</div>

<p class="footnote">Outlines ship gzipped in assets/geo/, so the app starts fast and works offline. The app stays self-contained: flet build pip-installs [project].dependencies, so it can't use workspace path dependencies.</p>

<!--
(5 min) The structure is what makes cross-platform easy.

- Keep Flet at the edges. models, settings, geometry, colors, app_state, refresh and stats don't import Flet: plain, fast, unit-testable Python.
- Only four modules touch Flet: heatmap.py (the map, layers, legend), panel.py (KPIs and charts), zip_stats.py (the details sheet) and main.py (wiring).
- Every platform difference lives in one small function, settings.py's api_base_url(): the Android emulator reaches the Mac at 10.0.2.2, everything else uses 127.0.0.1, and HEATMAP_API_URL overrides both.
- Bundled assets: simplified US outlines ship gzipped in assets/geo/.
- The frontend stays self-contained: flet build pip-installs [project].dependencies, so it can't use workspace path dependencies. Shared backend code stays out of the app.
-->

---
class: alt
---

<div class="head">
  <p class="eyebrow">Extensions</p>
  <h2>Maps and charts are one dependency away</h2>
</div>

<div class="cols">
  <div class="cards two lightcards" style="align-content:start">
    <div class="card" style="--i:1"><p class="num small">flet-map</p><p class="what">Polygon layers for states, 3-digit areas and zip codes</p><p class="why">Labels and camera fitting. Layers toggle visibility instead of being rebuilt.</p></div>
    <div class="card" style="--i:2"><p class="num small good">flet-charts</p><p class="what">Bar and line charts</p><p class="why">In the side panel and in the details sheet.</p></div>
  </div>
  <pre class="code" style="flex:0 0 640px"><span class="label">frontend/app/pyproject.toml</span>
dependencies = [
    <span class="bad">"flet&gt;=1.1.4"</span>,
    <span class="ok">"flet-charts==1.1.4"</span>,
    <span class="ok">"flet-map==1.1.4"</span>,
    <span class="bad">"httpx&gt;=0.29.0"</span>,
]</pre>
</div>

<p class="footnote">flet build brings in each extension's Flutter side automatically.</p>

<!--
(3 min) Extensions are separate packages.

- flet-map: polygon layers for states, 3-digit areas and zip codes, with labels and camera fitting. We toggle layer visibility instead of rebuilding layers.
- flet-charts: the bar and line charts in the panel and the details sheet.

Adding one means adding a dependency in pyproject.toml; flet build brings in its Flutter side automatically.
-->

---
class: dark between
---

<div class="head">
  <p class="eyebrow">Performance lessons</p>
  <h2>Update only what changed</h2>
</div>

<div class="cards four">
  <div class="card" style="--i:1"><p class="num small">30–80 ms</p><p class="what">for one page.update()</p><p class="why">Flet diffs every point of every map polygon under the control you update.</p></div>
  <div class="card" style="--i:2"><p class="num small">auto-update</p><p class="what">is on by default</p><p class="why">Flet updates the whole page after any handler that doesn't. Map handlers call ft.context.disable_auto_update().</p></div>
  <div class="card" style="--i:3"><p class="num good">≈890</p><p class="what">areas, not ≈33,500 zip codes</p><p class="why">in the country view. Zip codes load only for the selected state or zoomed-in view.</p></div>
  <div class="card" style="--i:4"><p class="num good">5 s</p><p class="what">server cache</p><p class="why">matches the poll interval, so every client shares one query.</p></div>
</div>

<pre class="code"><span class="ok">def</span> push(self, *extra, panel=<span class="ok">True</span>):
    self.map.flush()             <span class="c"># just the markers that changed</span>
    <span class="ok">...</span>
    self.page.update(*controls)  <span class="c"># never the whole page</span></pre>

<!--
(5 min) The most useful slide for anyone who goes on to build a real Flet app.

- page.update() is expensive when the page holds thousands of map points: Flet diffs everything under the control you update. 30–80 ms for this page.
- Auto-update: Flet updates the whole page after any event handler that doesn't call update() itself. The map handlers call ft.context.disable_auto_update().
- Send only what changed: HeatmapApp.push() and HeatmapView.flush() update just the controls that changed.
- Geometry budget: about 890 merged 3-digit areas instead of tens of thousands of zip codes in the country view. Topology-preserving simplification (backend/tools/topology.py) so neighbors never overlap. Zip-code polygons load only for the selected state or the zoomed-in view.
- Cache on the server: API responses are cached for 5 s, matching the poll interval.
-->

---
class: between
---

<div class="head">
  <p class="eyebrow">One codebase, five builds</p>
  <h2>Same code, every target</h2>
</div>

<pre class="code">cd frontend/app
uv run flet run            <span class="c"># desktop</span>
uv run flet run --web      <span class="c"># web</span>
uv run flet build macos    <span class="c"># also: ios, apk, web, windows</span></pre>

<div class="chips">
  <span class="chip" style="--i:1">macOS</span><span class="chip" style="--i:2">Windows</span><span class="chip" style="--i:3">Web</span><span class="chip" style="--i:4">iOS</span><span class="chip" style="--i:5">Android</span><span class="chip light" style="--i:6">Linux too</span>
</div>

<p class="lede"><code>[tool.flet]</code> in frontend/app/pyproject.toml holds the product name, the org and the icon. One <code>assets/icon.png</code> serves every platform.</p>

<!--
(5 min, with the next slide) LIVE DEMO: the same app on the desktop, the iOS Simulator and the Android emulator. Have them running before the talk: builds take minutes.

[tool.flet] in frontend/app/pyproject.toml holds the product name, the org and the icon. One assets/icon.png serves every platform.
-->

---
class: orange
---

<div class="head">
  <p class="eyebrow">The honest slide</p>
  <h2>Packaging details worth knowing</h2>
</div>

<div class="cards two lightcards">
  <div class="card" style="--i:1"><p class="num small">Python 3.12–3.14</p><p class="what">is all flet 1.1.4 can bundle</p><p class="why">The workspace runs 3.15, so frontend/app declares requires-python &gt;=3.14 on purpose.</p></div>
  <div class="card" style="--i:2"><p class="num small">Xcode 27</p><p class="what">refuses the template's iOS 13.0 / macOS 11.0</p><p class="why">Patch the generated build output; the README has the exact steps.</p></div>
  <div class="card" style="--i:3"><p class="num small">≈150 MB APK</p><p class="what">so build output stays out of git</p><p class="why">Attach release builds to GitHub releases instead.</p></div>
  <div class="card" style="--i:4"><p class="num small">Input differs</p><p class="what">right-click is a long-press on touch screens</p><p class="why">And on the web, the browser's own context menu must be disabled.</p></div>
</div>

<!--
The honest slide: none of these are hard, but each one cost time the first time.

- Python version: flet 1.1.4 can bundle only Python 3.12–3.14. The workspace runs 3.15, so frontend/app declares >=3.14 on purpose.
- Xcode 27: flet's template hardcodes iOS 13.0 / macOS 11.0, which Xcode 27 refuses. The patches go in the generated build output (see the README).
- Build artifacts: APKs aren't committed; attach them to GitHub releases.
- Input differs by platform: right-click needs a long-press on touch screens, and the browser's own context menu must be disabled on the web.
-->

---
class: alt
---

<div class="head">
  <p class="eyebrow">Testing a Flet app</p>
  <h2>Test the logic without the UI, and the UI without a backend</h2>
</div>

<div class="metrics">
  <div class="metric" style="--i:1"><p class="val">Unit tests</p><p class="lbl">test_logic.py covers the Flet-free modules in milliseconds</p></div>
  <div class="metric" style="--i:2"><p class="val">UI tests</p><p class="lbl">flet test runs the real app in a Flutter test host and drives it with find_by_key, find_by_text_containing and tap</p></div>
  <div class="metric bad" style="--i:3"><p class="val">Contract tests</p><p class="lbl">the backend writes real API responses to fixtures/api/ and fails when they go stale</p></div>
</div>

<div class="cols">
  <div>
    <Check :i="4"><b>No backend needed:</b> stub_api.py serves the JSON fixtures, and the app reads HEATMAP_API_URL</Check>
    <Check :i="5"><b>No silent drift:</b> frontend and backend share one checked-in JSON contract</Check>
  </div>
  <div>
    <Check :i="6"><b>CI runs all of it</b> on Ubuntu under xvfb</Check>
    <Check :i="7"><b>Same tools as the rest:</b> pytest, plain asserts, async tests</Check>
  </div>
</div>

<!--
(3 min)
- Unit tests (frontend/tests/test_logic.py) cover the Flet-free modules in milliseconds.
- UI tests (frontend/tests/test_app_ui.py) run with flet test, which starts the real app inside a Flutter test host (device mode). Tests drive the widget tree with find_by_key, find_by_text_containing and tap.
- No backend needed: stub_api.py serves JSON fixtures, and the app reads HEATMAP_API_URL.
- Contract tests: the backend writes the real API responses to frontend/tests/fixtures/api/ and fails when they go stale, so frontend and backend can't silently drift apart.
- CI runs all of it on Ubuntu under xvfb.
-->

---
class: between
---

<div class="head">
  <p class="eyebrow">When to choose Flet</p>
  <h2>A great fit, with known trade-offs</h2>
</div>

<div class="cards lightcards">
  <div class="card" style="--i:1">
    <p class="num small good">Good fit</p>
    <p class="what">Internal tools, dashboards and data apps</p>
    <p class="what">Python teams that need a real UI on several platforms</p>
    <p class="what">Prototypes that may become products</p>
  </div>
  <div class="card" style="--i:2">
    <p class="num small">Think twice</p>
    <p class="what">Deep native SDK integration</p>
    <p class="what">Very large, pixel-perfect consumer apps</p>
    <p class="what">Teams already fluent in Flutter or React Native</p>
  </div>
  <div class="card" style="--i:3">
    <p class="num small">Trade-offs</p>
    <p class="what">Larger apps: they embed Python</p>
    <p class="what">The bundled Python lags behind upstream</p>
    <p class="what">A young 1.x API: pin versions, as this repo does</p>
  </div>
</div>

<!--
(2 min)
- Good fit: internal tools, dashboards and data apps; Python teams that need a real UI on several platforms; prototypes that may become products.
- Think twice: apps that need deep native SDK integration; very large, pixel-perfect consumer apps; teams already fluent in Flutter or React Native.
- Trade-offs: the app is larger because it embeds Python; the bundled Python version lags behind upstream; the 1.x API is young, so pin versions (this repo pins flet-map==1.1.4 and flet-charts==1.1.4).
-->

---
class: dark row nonum
---

<div style="flex:1; display:flex; flex-direction:column; justify-content:center; gap:40px">
  <div class="head">
    <p class="eyebrow fix">Wrap-up</p>
    <h1>Questions?</h1>
  </div>
  <div class="checks one">
    <Check :i="1"><b>One Python codebase</b>, five platforms</Check>
    <Check :i="2"><b>Keep Flet at the edges</b></Check>
    <Check :i="3"><b>Update only what changed</b></Check>
    <Check :i="4"><b>Test the logic</b> without the UI</Check>
  </div>
  <p class="folder">flet.dev · github.com/writeson/flet-techspotlight · README.md and the two architecture docs</p>
</div>

<div style="width:760px; display:flex; align-items:center">
  <img src="/python-flet-presentation.png" alt="The Python + Flet title illustration" style="width:100%; border-radius:20px" />
</div>

<!--
(10 min Q&A) Recap: one Python codebase, five platforms. Keep Flet at the edges. Update only what changed. Test the logic without the UI.

If the network or the emulators fail: README screenshots and a pre-recorded screen capture.

QUESTIONS TO PREPARE FOR
- How big are the built apps, and how fast do they start?
- Can it call native APIs such as the camera, GPS or notifications? (Flet services and extensions cover some; custom Flutter packages cover the rest.)
- How does it compare with Kivy, BeeWare, PySide or a web app wrapped in a shell?
- Is it ready for production, and who maintains it?
- Can the app work offline? (Assets are bundled; data needs a cache.)
- App store review: does Apple accept embedded Python? (Yes, these are ordinary compiled app bundles.)
-->
