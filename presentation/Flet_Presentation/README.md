# Python + Flet: One Codebase, Every Platform

A [Slidev](https://sli.dev/) deck for a tech spotlight on building
cross-platform apps with Python and Flet, using this repo (a live US
payments heatmap) as the running example.

- `slides.md` — the slides. Each slide's speaker notes are the HTML comment
  at its end, including the demo checklist (slide 1) and likely audience
  questions (last slide).
- `styles/index.css` — the look: cream and navy slides, IBM Plex Sans and
  JetBrains Mono, cards, metric strips and code panels. A slide's `class:`
  frontmatter picks its variant: `dark`, `alt`, `orange`, `art` (full-bleed
  image), plus `center`, `between`, `row` and `nonum` (no page number).
- `components/Check.vue` — a checklist item; `slide-bottom.vue` — the page
  number.
- `public/python-flet-presentation.png` — the title illustration.

Content source: `presentation.save/outline/outline.md`. Styling source:
`presentation.save/presentation.html`.

Run it:

```bash
npm install
npm run dev       # http://localhost:3030, presenter view at /presenter/
npm run build     # static site in dist/
npm run export    # PDF; needs playwright-chromium (npm i -D playwright-chromium)
```

Or with the repo's Docker stack: `docker compose up --build` serves it at
http://127.0.0.1:3030 (`--watch` hot-reloads edits).
