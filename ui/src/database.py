"""Shared access to the payments heatmap SQLite database for the Flet app.

Single source of the database location on the app side: the file lives at
``<repo-root>/data/heatmap_data.db`` — the same file written by the asyncio
service in ``backend/tools/main.py`` (see ``docs/database-design.md``). WAL
journaling (persistent, enabled by the writer) plus a busy timeout keeps
concurrent read/write access from the two processes safe.

State-level filtering goes through the ``v_payments_state`` view, which maps
each payment's zipcode to a state via ``zcta_state_mapping`` (the dominant
state for multi-state ZCTAs) and falls back to the payment's own ``state``
column when its zipcode has no ZCTA mapping.

Spatial lookups go through ``us_state_boundaries`` (state polygons loaded
from the Census 2020 shapefile by ``backend/tools/load_state_boundaries.py``).
When the SpatiaLite extension is available (``brew install libspatialite``),
queries use native ``ST_Contains`` with the ``SpatialIndex`` R*Tree; the
pure-Python fallback uses each row's WKT and bounding box with the
``point_in_state_wkt`` UDF registered in :func:`open_db`.
"""

from __future__ import annotations

import os
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite

REPO_ROOT = Path(__file__).resolve().parents[2]


def _db_path() -> Path:
    """Resolve the database location, honouring ``HEATMAP_DATA_DB``."""
    env = os.environ.get("HEATMAP_DATA_DB")
    return Path(env) if env else REPO_ROOT / "data" / "heatmap_data.db"


DB_PATH = _db_path()


def _parse_wkt_polygons(wkt: str) -> list[list[list[tuple[float, float]]]]:
    """Parse a WKT ``POLYGON``/``MULTIPOLYGON`` into rings of coordinates.

    :param wkt: WKT text starting with the geometry keyword.
    :returns: Polygons, each a list of rings (exterior first, then holes),
        each ring a list of ``(lon, lat)`` tuples.
    """
    is_multi = "MULTIPOLYGON" in wkt.upper()
    ring_depth = 2 if is_multi else 1
    polygon_close_depth = 1 if is_multi else 0

    polygons: list[list[list[tuple[float, float]]]] = []
    polygon: list[list[tuple[float, float]]] = []
    ring: list[tuple[float, float]] = []
    coords: list[float] = []
    depth = 0
    for token in wkt.replace("(", " ( ").replace(")", " ) ").replace(",", " , ").split():
        if token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
            if len(coords) >= 2:
                ring.append((coords[0], coords[1]))
                coords = []
            if depth == ring_depth:
                polygon.append(ring)
                ring = []
            elif depth == polygon_close_depth:
                if ring:
                    polygon.append(ring)
                    ring = []
                if polygon:
                    polygons.append(polygon)
                    polygon = []
        elif token == ",":
            if len(coords) >= 2:
                ring.append((coords[0], coords[1]))
                coords = []
        elif depth == ring_depth + 1:
            coords.append(float(token))
    return polygons


def _point_in_ring(lon: float, lat: float, ring: list[tuple[float, float]]) -> bool:
    """Even-odd ray-cast test of one point against one closed ring."""
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > lat) != (yj > lat):
            crossing = (xj - xi) * (lat - yi) / (yj - yi) + xi
            if lon < crossing:
                inside = not inside
        j = i
    return inside


def _point_in_state_wkt(lon: float, lat: float, wkt: str) -> int:
    """SQLite UDF: 1 when ``(lon, lat)`` falls inside the WKT geometry.

    Even-odd across each polygon's rings handles holes; a point inside any
    polygon of a multipolygon is inside the geometry.
    """
    for polygon in _parse_wkt_polygons(wkt):
        crossings = sum(_point_in_ring(lon, lat, ring) for ring in polygon)
        if crossings % 2 == 1:
            return 1
    return 0


@asynccontextmanager
async def open_db() -> AsyncIterator[aiosqlite.Connection]:
    """Open the shared database with concurrency-friendly pragmas.

    Registers the ``point_in_state_wkt`` UDF used by the spatial queries.

    :returns: An async context manager yielding an open ``aiosqlite``
        connection; the connection is closed on exit.
    """
    db = await aiosqlite.connect(DB_PATH)
    try:
        await db.execute("PRAGMA busy_timeout=5000")
        await db.create_function(
            "point_in_state_wkt", 3, _point_in_state_wkt, deterministic=True
        )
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
        return "no heatmap data yet — run backend/tools/main.py"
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
                count, total_cents = await cursor.fetchone()
    except aiosqlite.Error:
        return "heatmap data unavailable"
    if not count:
        scope = f" for {state_abbr.upper()}" if state_abbr else ""
        return f"payments table is empty{scope} — run backend/tools/main.py"
    scope = f" in {state_abbr.upper()}" if state_abbr else ""
    return f"{count:,} payments{scope} in the last hour · ${total_cents / 100:,.2f}"


async def _load_spatialite(db: aiosqlite.Connection) -> bool:
    """Best-effort load of the SpatiaLite extension into one connection.

    :param db: Open ``aiosqlite`` connection.
    :returns: True when the extension is loaded and spatial functions are
        usable; False when the interpreter or library is missing (the WKT
        fallback path handles that case).
    """
    try:
        await db.enable_load_extension(True)
    except (AttributeError, aiosqlite.Error):
        return False
    for module in ("mod_spatialite", "/opt/homebrew/lib/mod_spatialite.dylib"):
        try:
            await db.load_extension(module)
            return True
        except aiosqlite.Error:
            continue
    return False


async def find_state_at(lon: float, lat: float) -> dict[str, str] | None:
    """Locate the state whose polygon contains a point.

    Uses SpatiaLite's ``SpatialIndex`` + ``ST_Contains`` when the extension
    is loadable; otherwise falls back to bbox prefilter plus the exact
    ``point_in_state_wkt`` UDF over each state's WKT.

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
            if await _load_spatialite(db):
                query = (
                    "SELECT state_fips, state_abbr, state_name "
                    "FROM us_state_boundaries WHERE ROWID IN ("
                    "SELECT ROWID FROM SpatialIndex "
                    "WHERE f_table_name = 'us_state_boundaries' "
                    "AND f_geometry_column = 'geom' "
                    "AND search_frame = ST_Point(?, ?)) "
                    "AND ST_Contains(geom, ST_Point(?, ?)) = 1 LIMIT 1"
                )
                params: tuple = (lon, lat, lon, lat)
            else:
                query = (
                    "SELECT state_fips, state_abbr, state_name "
                    "FROM us_state_boundaries "
                    "WHERE min_lon <= ? AND max_lon >= ? "
                    "AND min_lat <= ? AND max_lat >= ? "
                    "AND point_in_state_wkt(?, ?, geom_wkt) LIMIT 1"
                )
                params = (lon, lon, lat, lat, lon, lat)
            async with db.execute(query, params) as cursor:
                row = await cursor.fetchone()
    except aiosqlite.Error:
        return None
    if row is None:
        return None
    return {"state_fips": row[0], "state_abbr": row[1], "state_name": row[2]}
