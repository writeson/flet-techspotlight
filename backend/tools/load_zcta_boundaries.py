"""Load ZCTA boundary polygons into the heatmap database for spatial queries.

Reads the Census 2020 cartographic boundary shapefile for ZCTAs
(``database/data_src/cb_2020_us_zcta520_500k/``) and writes one row per
ZCTA to the ``zcta_boundaries`` table of the shared heatmap database:

- ``geom`` — native SpatiaLite MULTIPOLYGON geometry (SRID 4269, NAD83
  lon/lat degrees) with a ``SpatialIndex`` R*Tree, used by the app's
  spatial queries (``ST_Contains`` + index prefilter),
- ``centroid_lon``/``centroid_lat`` — geometric centroid, for labels and
  map placement.

Single-polygon ZCTAs are promoted to MULTIPOLYGON to match the registered
column type. Requires ``libspatialite`` (``brew install libspatialite``);
the extension is loaded by absolute Homebrew path when the bare
``mod_spatialite`` name is not on the default search path.

Usage (from the repo root):

    uv run --project backend/tools python backend/tools/load_zcta_boundaries.py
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
SHAPEFILE_PATH = (
    REPO_ROOT
    / "database"
    / "data_src"
    / "cb_2020_us_zcta520_500k"
    / "cb_2020_us_zcta520_500k.shp"
)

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
    """Replace the ZCTA boundary table with the shapefile's contents.

    :param db_path: Path to the SQLite database.
    :param shapefile_path: Path to the ZCTA boundary ``.shp`` file.
    :returns: The number of ZCTA rows loaded.
    """
    gdf = gpd.read_file(shapefile_path)

    connection = sqlite3.connect(db_path)
    try:
        connection.enable_load_extension(True)
        load_spatialite(connection)
        _init_spatial_metadata(connection)

        connection.executescript("""
            DROP TABLE IF EXISTS zcta_boundaries;
            DROP TABLE IF EXISTS idx_zcta_boundaries_geom;
            DROP TABLE IF EXISTS idx_zcta_boundaries_geom_node;
            DROP TABLE IF EXISTS idx_zcta_boundaries_geom_parent;
            DROP TABLE IF EXISTS idx_zcta_boundaries_geom_rowid;
            DELETE FROM geometry_columns WHERE f_table_name = 'zcta_boundaries';

            CREATE TABLE zcta_boundaries (
                id INTEGER PRIMARY KEY,        -- integer form of zcta5
                zcta5 TEXT NOT NULL UNIQUE,
                centroid_lon REAL NOT NULL,
                centroid_lat REAL NOT NULL
            );
            SELECT AddGeometryColumn(
                'zcta_boundaries', 'geom', 4269, 'MULTIPOLYGON', 'XY'
            );
            SELECT CreateSpatialIndex('zcta_boundaries', 'geom');
        """)

        rows = []
        for _, f in gdf.iterrows():
            zcta5 = str(f["ZCTA5CE20"])
            # The geometry column is registered MULTIPOLYGON; single-polygon
            # ZCTAs must be promoted to match.
            geometry = f.geometry
            if geometry.geom_type == "Polygon":
                geometry = MultiPolygon([geometry])
            centroid = geometry.centroid
            rows.append(
                (
                    int(zcta5),
                    zcta5,
                    geometry.wkt,
                    centroid.x,
                    centroid.y,
                )
            )

        connection.executemany(
            "INSERT INTO zcta_boundaries "
            "(id, zcta5, geom, centroid_lon, centroid_lat) "
            "VALUES (?, ?, GeomFromText(?, ?), ?, ?)",
            [row[:2] + (row[2], SRID) + row[3:] for row in rows],
        )
        connection.commit()
        count = connection.execute("SELECT COUNT(*) FROM zcta_boundaries").fetchone()[0]
        indexed = connection.execute(
            "SELECT COUNT(*) FROM idx_zcta_boundaries_geom"
        ).fetchone()[0]
        if indexed != count:
            raise sqlite3.Error(
                f"SpatialIndex has {indexed} entries for {count} ZCTA rows"
            )
        return count
    finally:
        connection.close()


def main() -> None:
    """Load the ZCTA shapefile into the database and print a summary."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DB_PATH, help="database path")
    parser.add_argument(
        "--shapefile", type=Path, default=SHAPEFILE_PATH, help="ZCTA boundary .shp"
    )
    args = parser.parse_args()

    count = load_boundaries(args.db, args.shapefile)
    print(f"loaded {count} ZCTA boundaries into {args.db}")


if __name__ == "__main__":
    main()
