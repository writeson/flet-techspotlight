"""Shared database configuration for the flet-techspotlight projects.

All four uv projects (backend/app, backend/tools, frontend/app,
frontend/tests) operate on the same SQLite database at
``database/heatmap_data.db`` relative to the repository root. The
``HEATMAP_DATA_DB`` environment variable overrides the location for any
process that needs a different database.
"""

from __future__ import annotations

import os
from pathlib import Path


def _find_repo_root() -> Path | None:
    """Walk up from the current directory looking for the repository root.

    The workspace ``uv.lock`` (only ever at the repo root) and ``.git``
    (working clone) both serve as markers.

    :returns: The repository root, or None when no marker is found (e.g.
        inside a packaged app bundle, where the database simply does not
        exist).
    """
    for candidate in (Path.cwd(), *Path.cwd().parents):
        if (candidate / "uv.lock").exists() or (candidate / ".git").exists():
            return candidate
    return None


def db_path() -> Path:
    """Resolve the heatmap SQLite database location.

    :returns: ``$HEATMAP_DATA_DB`` when set, otherwise
        ``<repo-root>/database/heatmap_data.db``. Without a repository root
        (e.g. a packaged app), the path is resolved against the current
        directory.
    """
    env = os.environ.get("HEATMAP_DATA_DB")
    if env:
        return Path(env)
    root = _find_repo_root()
    return (root or Path.cwd()) / "database" / "heatmap_data.db"


DB_PATH = db_path()
