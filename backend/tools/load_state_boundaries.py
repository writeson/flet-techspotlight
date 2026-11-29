"""Load US state boundary polygons into the heatmap database for spatial queries.

Reads the Census 2020 cartographic boundary shapefile for states
(``database/data_src/cb_2020_us_state_500k/``) and writes one row per state
to the ``us_state_boundaries`` table of the shared heatmap database:

- ``geom`` — native SpatiaLite MULTIPOLYGON geometry (SRID 4269, NAD83
  lon/lat degrees) with a ``SpatialIndex`` R*Tree, used by the app's
  spatial queries (``ST_Contains`` + index prefilter),
- ``geom_wkt`` — the same geometry as WKT text, so the app can still run
  its pure-Python point-in-polygon fallback on machines without
  SpatiaLite,
- ``centroid_lon``/``centroid_lat`` — geometric centroid, for labels,
- ``min_lon``/``max_lon``/``min_lat``/``max_lat`` — bounding box.

Requires ``libspatialite`` (``brew install libspatialite``); the extension
is loaded by absolute Homebrew path when the bare ``mod_spatialite`` name
is not on the default search path.

Usage (from the repo root):

    uv run --project backend/tools python backend/tools/load_state_boundaries.py
"""

from __future__ import annotations

import argparse
import glob
import os
import sqlite3
from pathlib import Path

import geopandas as gpd
from shapely.geometry import MultiPolygon

REPO_ROOT = Path(__file__).resolve().parents[2]
DB_PATH = Path(
    os.environ.get("HEATMAP_DATA_DB", str(REPO_ROOT / "database" / "heatmap_data.db"))
)
SHAPEFILE_PATH = REPO_ROOT / "database" / "data_src" / "cb_2020_us_state_500k" / "cb_2020_us_state_500k.shp"

SRID = 4269  # NAD83, longitude/latitude degrees -- matches the shapefile


def load_spatialite(connection: sqlite3.Connection) -> str:
    """Load the SpatiaLite extension into a SQLite connection.

    :param connection: Open SQLite connection with extension loading enabled.
    :returns: The extension module path or name that was loaded.
    :raises sqlite3.Error: When no usable SpatiaLite extension is found.
    """
    try:
        connection.load_extension("mod_spatialite")
        return "mod_spatialite"
    except sqlite3.Error:
        pass
    for candidate in sorted(glob.glob("/opt/homebrew/lib/mod_spatialite*.dylib")):
        try:
            connection.load_extension(candidate)
            return candidate
        except sqlite3.Error:
            continue
    raise sqlite3.Error("no loadable SpatiaLite extension found")


def _init_spatial_metadata(connection: sqlite3.Connection) -> None:
    """Initialise SpatiaLite metadata tables when they do not exist yet."""
    has_metadata = connection.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
        "AND name='geometry_columns'"
    ).fetchone()[0]
    if not has_metadata:
        connection.execute("SELECT InitSpatialMetaData(1)")


def load_boundaries(db_path: Path, shapefile_path: Path) -> int:
    """Replace the state boundary table with the shapefile's contents.

    :param db_path: Path to the SQLite database.
    :param shapefile_path: Path to the state boundary ``.shp`` file.
    :returns: The number of state rows loaded.
    """
    gdf = gpd.read_file(shapefile_path)

    connection = sqlite3.connect(db_path)
    try:
        connection.enable_load_extension(True)
        load_spatialite(connection)
        _init_spatial_metadata(connection)

        connection.executescript("""
            DROP TABLE IF EXISTS us_state_boundaries;
            DROP TABLE IF EXISTS us_state_boundaries_rtree;
            DROP TRIGGER IF EXISTS us_state_boundaries_ai;
            DROP TRIGGER IF EXISTS us_state_boundaries_ad;
            DROP TRIGGER IF EXISTS us_state_boundaries_au;
            DROP TABLE IF EXISTS idx_us_state_boundaries_geom;
            DROP TABLE IF EXISTS idx_us_state_boundaries_geom_node;
            DROP TABLE IF EXISTS idx_us_state_boundaries_geom_parent;
            DROP TABLE IF EXISTS idx_us_state_boundaries_geom_rowid;
            DELETE FROM geometry_columns WHERE f_table_name = 'us_state_boundaries';

            CREATE TABLE us_state_boundaries (
                id INTEGER PRIMARY KEY,        -- integer form of state_fips
                state_fips TEXT NOT NULL UNIQUE,
                state_abbr TEXT NOT NULL,
                state_name TEXT NOT NULL,
                geom_wkt TEXT NOT NULL,
                centroid_lon REAL NOT NULL,
                centroid_lat REAL NOT NULL,
                min_lon REAL NOT NULL,
                max_lon REAL NOT NULL,
                min_lat REAL NOT NULL,
                max_lat REAL NOT NULL
            );
            SELECT AddGeometryColumn(
                'us_state_boundaries', 'geom', 4269, 'MULTIPOLYGON', 'XY'
            );
            SELECT CreateSpatialIndex('us_state_boundaries', 'geom');
        """)

        rows = []
        for _, f in gdf.iterrows():
            state_fips = str(f["STATEFP"])
            # The geometry column is registered MULTIPOLYGON; single-polygon
            # states must be promoted to match.
            geometry = f.geometry
            if geometry.geom_type == "Polygon":
                geometry = MultiPolygon([geometry])
            wkt = geometry.wkt
            centroid = geometry.centroid
            min_lon, min_lat, max_lon, max_lat = geometry.bounds
            rows.append(
                (
                    int(state_fips),
                    state_fips,
                    str(f["STUSPS"]),
                    str(f["NAME"]),
                    wkt,
                    centroid.x,
                    centroid.y,
                    min_lon,
                    max_lon,
                    min_lat,
                    max_lat,
                )
            )

        connection.executemany(
            "INSERT INTO us_state_boundaries "
            "(id, state_fips, state_abbr, state_name, geom, geom_wkt, "
            " centroid_lon, centroid_lat, min_lon, max_lon, min_lat, max_lat) "
            "VALUES (?, ?, ?, ?, GeomFromText(?, ?), ?, ?, ?, ?, ?, ?, ?)",
            [row[:4] + (row[4], SRID) + row[4:] for row in rows],
        )
        connection.commit()
        count = connection.execute(
            "SELECT COUNT(*) FROM us_state_boundaries"
        ).fetchone()[0]
        indexed = connection.execute(
            "SELECT COUNT(*) FROM idx_us_state_boundaries_geom"
        ).fetchone()[0]
        if indexed != count:
            raise sqlite3.Error(
                f"SpatialIndex has {indexed} entries for {count} state rows"
            )
        return count
    finally:
        connection.close()


def main() -> None:
    """Load the state shapefile into the database and print a summary."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DB_PATH, help="database path")
    parser.add_argument(
        "--shapefile", type=Path, default=SHAPEFILE_PATH, help="state boundary .shp"
    )
    args = parser.parse_args()

    count = load_boundaries(args.db, args.shapefile)
    print(f"loaded {count} state boundaries into {args.db}")


if __name__ == "__main__":
    main()
