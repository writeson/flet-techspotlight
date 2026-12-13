# CLAUDE.md

This file guides Claude Code when it works in this repository.

The canonical, hand-maintained agent playbook for flet-techspotlight is
`AGENTS.md`. It is imported below so there is a single source of truth.
Update `AGENTS.md`, not this file, when conventions change.

@AGENTS.md

## Claude Code notes

- **Subdirectory rules.** There are none yet: `AGENTS.md` above covers the
  whole repository. If a directory later gets its own `AGENTS.md`, add a
  `CLAUDE.md` next to it that imports it (`@AGENTS.md`), so Claude Code loads
  it when working on files there.
- **Quick reference** (full details are in `AGENTS.md` above):
  - Sync the workspace: `uv sync --all-packages` from the repo root (one root `uv.lock`;
    run `uv lock` after changing any member's dependencies).
  - Run the app: `cd frontend/app && uv run flet run` (add `--web` for web).
  - Run the generator: `cd backend/app && uv run python main.py --once`
    (omit `--once` to run continuously).
  - UI tests (host mode): `cd frontend/tests && uv run flet test --tests-dir .`
  - Lint/format/type check: `uv run --project backend/tools pre-commit run --all-files`
  - Type check only: `uv run --project backend/tools ty check`
- **Do not commit** `database/` (fully git-ignored: the live SQLite
  database plus census source files) or anything under the git-ignored
  `build/` directories.
- After editing `shared/src/heatmap_shared/`, run `uv sync --all-packages` (it installs
  non-editable).
- Commit only when asked. Follow `.github/PULL_REQUEST_TEMPLATE.md` for PRs.
