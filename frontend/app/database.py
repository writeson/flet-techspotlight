"""Shared access to the payments heatmap SQLite database for the Flet app.

Single source of the database location on the app side: the file lives at
``<repo-root>/database/heatmap_data.db`` — the same file written by the
asyncio service in ``backend/app/main.py`` (see ``docs/database-design.md``).
WAL
journaling (persistent, enabled by the writer) plus a busy timeout keeps
concurrent read/write access from the two processes safe.

State-level filtering goes through the ``v_payments_state`` view, which maps
each payment's zipcode to a state via ``zcta_state_mapping`` (the dominant
state for multi-state ZCTAs) and falls back to the payment's own ``state``
column when its zipcode has no ZCTA mapping.

Spatial lookups go through ``us_state_boundaries`` (state polygons loaded
from the Census 2020 shapefile by ``backend/tools/load_state_boundaries.py``)
and require the SpatiaLite extension (``brew install libspatialite``):
queries use ``SpatialIndex`` prefiltering plus ``ST_Contains``.
"""

from __future__ import annotations

import glob
import os
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite

# This module must stay self-contained: `flet build`/`flet test` packaging
# pip-installs [project].dependencies into the bundled app, which cannot
# resolve workspace path dependencies like heatmap-shared.
REPO_ROOT = Path(__file__).resolve().parents[2]
_SPATIALITE_BREW_GLOB = "/opt/homebrew/lib/mod_spatialite*.dylib"


def _db_path() -> Path:
    """Resolve the database location, honouring ``HEATMAP_DATA_DB``."""
    env = os.environ.get("HEATMAP_DATA_DB")
    return Path(env) if env else REPO_ROOT / "database" / "heatmap_data.db"


DB_PATH = _db_path()


@asynccontextmanager
async def open_db() -> AsyncGenerator[aiosqlite.Connection, None]:
    """Open the shared database with concurrency-friendly pragmas.

    :returns: An async context manager yielding an open ``aiosqlite``
        connection; the connection is closed on exit.
    """
    db = await aiosqlite.connect(DB_PATH)
    try:
        await db.execute("PRAGMA busy_timeout=5000")
        yield db
    finally:
        await db.close()


async def load_payments_summary(state_abbr: str | None = None) -> str:
    """Summarise recent payments for display, tolerating a missing DB.

    :param state_abbr: Optional two-character state abbreviation. When set,
        only payments whose zipcode maps to that state (via
        ``zcta_state_mapping``, falling back to the payment's recorded
        state) are counted, using the ``v_payments_state`` view.
    :returns: A one-line summary of the last hour of payments, or a hint
        to run the backend tool when the database does not exist yet.
    """
    if not DB_PATH.exists():
        return "no heatmap data yet — run backend/app/main.py"
    try:
        async with open_db() as db:
            if state_abbr is None:
                query = (
                    "SELECT COUNT(*), COALESCE(SUM(amount_cents), 0) "
                    "FROM payments WHERE created_at >= ?"
                )
                params: tuple = (int(time.time()) - 3600,)
            else:
                query = (
                    "SELECT COUNT(*), COALESCE(SUM(amount_cents), 0) "
                    "FROM v_payments_state "
                    "WHERE created_at >= ? AND UPPER(state_abbr) = UPPER(?)"
                )
                params = (int(time.time()) - 3600, state_abbr)
            async with db.execute(query, params) as cursor:
                row = await cursor.fetchone()
                # A COUNT(*) query always yields one row, but the type checker
                # cannot know that — narrow before unpacking.
                if row is None:
                    row = (0, 0)
                count, total_cents = row
    except aiosqlite.Error:
        return "heatmap data unavailable"
    if not count:
        scope = f" for {state_abbr.upper()}" if state_abbr else ""
        return f"payments table is empty{scope} — run backend/app/main.py"
    scope = f" in {state_abbr.upper()}" if state_abbr else ""
    return f"{count:,} payments{scope} in the last hour · ${total_cents / 100:,.2f}"


async def load_state_abbreviations() -> list[str]:
    """List state abbreviations for the state-filter dropdown.

    :returns: Abbreviations from ``us_states`` sorted alphabetically, or an
        empty list when the database does not exist or is unavailable.
    """
    if not DB_PATH.exists():
        return []
    try:
        async with open_db() as db:
            async with db.execute(
                "SELECT state_abbr FROM us_states ORDER BY state_abbr"
            ) as cursor:
                rows = await cursor.fetchall()
    except aiosqlite.Error:
        return []
    return [row[0] for row in rows]


async def _load_spatialite(db: aiosqlite.Connection) -> bool:
    """Best-effort load of the SpatiaLite extension into one connection.

    :param db: Open ``aiosqlite`` connection.
    :returns: True when the extension is loaded and spatial functions are
        usable; False when the interpreter or library is missing.
    """
    try:
        await db.enable_load_extension(True)
    except (AttributeError, aiosqlite.Error):
        return False
    for module in ("mod_spatialite", *sorted(glob.glob(_SPATIALITE_BREW_GLOB))):
        try:
            await db.load_extension(module)
            return True
        except aiosqlite.Error:
            continue
    return False


async def find_state_at(lon: float, lat: float) -> dict[str, str] | None:
    """Locate the state whose polygon contains a point.

    Uses SpatiaLite's ``SpatialIndex`` R*Tree to prefilter states by point
    and ``ST_Contains`` for the exact containment test. Requires the
    SpatiaLite extension (see ``backend/tools/load_state_boundaries.py``).

    :param lon: Longitude in NAD83 degrees.
    :param lat: Latitude in NAD83 degrees.
    :returns: ``{"state_fips": ..., "state_abbr": ..., "state_name": ...}``
        for the containing state, or None when the point is outside every
        state boundary (or the database does not exist).
    """
    if not DB_PATH.exists():
        return None
    try:
        async with open_db() as db:
            if not await _load_spatialite(db):
                return None
            async with db.execute(
                "SELECT state_fips, state_abbr, state_name "
                "FROM us_state_boundaries WHERE ROWID IN ("
                "SELECT ROWID FROM SpatialIndex "
                "WHERE f_table_name = 'us_state_boundaries' "
                "AND f_geometry_column = 'geom' "
                "AND search_frame = ST_Point(?, ?)) "
                "AND ST_Contains(geom, ST_Point(?, ?)) = 1 LIMIT 1",
                (lon, lat, lon, lat),
            ) as cursor:
                row = await cursor.fetchone()
    except aiosqlite.Error:
        return None
    if row is None:
        return None
    return {"state_fips": row[0], "state_abbr": row[1], "state_name": row[2]}


async def find_zcta_at(lon: float, lat: float) -> dict[str, str] | None:
    """Locate the ZCTA whose polygon contains a point.

    Mirrors :func:`find_state_at`: ``SpatialIndex`` R*Tree prefilter plus
    ``ST_Contains`` over ``zcta_boundaries``.

    :param lon: Longitude in NAD83 degrees.
    :param lat: Latitude in NAD83 degrees.
    :returns: ``{"zcta5": ..., "centroid_lon": ..., "centroid_lat": ...}``
        for the containing ZCTA, or None when the point is outside every
        ZCTA boundary (or the database does not exist).
    """
    if not DB_PATH.exists():
        return None
    try:
        async with open_db() as db:
            if not await _load_spatialite(db):
                return None
            async with db.execute(
                "SELECT zcta5, centroid_lon, centroid_lat "
                "FROM zcta_boundaries WHERE ROWID IN ("
                "SELECT ROWID FROM SpatialIndex "
                "WHERE f_table_name = 'zcta_boundaries' "
                "AND f_geometry_column = 'geom' "
                "AND search_frame = ST_Point(?, ?)) "
                "AND ST_Contains(geom, ST_Point(?, ?)) = 1 LIMIT 1",
                (lon, lat, lon, lat),
            ) as cursor:
                row = await cursor.fetchone()
    except aiosqlite.Error:
        return None
    if row is None:
        return None
    return {"zcta5": row[0], "centroid_lon": row[1], "centroid_lat": row[2]}
