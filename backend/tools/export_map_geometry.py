"""Export simplified state and zip-code outlines for the Flet app's map.

Reads the Census 2020 cartographic boundary shapefiles and writes two
assets the app bundles: it draws the polygons from them and runs its
point-in-polygon tests against them, with no database and no GIS library on
the phone.

- ``frontend/app/assets/geo/us_states.json``: the 50 states and DC, from
  ``database/data_src/cb_2020_us_state_500k/``.
- ``frontend/app/assets/geo/us_zips.json.gz``: the zip codes (ZCTAs) that have
  merchants, from ``database/data_src/cb_2020_us_zcta520_500k/``. Payments
  only ever happen at a merchant's zip code, so these are the only zip
  codes the map can color; with the default merchants that is every
  populated ZCTA (about 33,500). The list comes from the ``merchants``
  table, so rerun this after reloading merchants.

  So many polygons must stay light enough for flet-map on a phone, so zip
  codes are simplified in proportion to their size
  (``ZIP_RELATIVE_TOLERANCE`` of the larger bounding-box side, at least
  ``ZIP_TOLERANCE``). The simplification keeps the coverage's topology
  (``coverage.simplify_coverage``): each border between two zip codes is
  simplified once, with the smaller zip code's tolerance, and both use it,
  so neighbors never overlap or leave gaps between them. Simplifying each
  zip code on its own redraws every shared border twice and the two
  versions cross. Shapes are rough up close but read well as a heatmap.

  flet-map can't draw holes, so a zip code with a hole (usually another
  zip code inside it) is written as one ring with a zero-width cut to each
  hole (``coverage.keyhole_ring``). The hole then stays empty when drawn
  and when the app tests a point against the ring.

The outputs are committed to git, so this only needs rerunning when the
source data, the merchants or the simplification change. The states
file's layout::

    {
      "source": "cb_2020_us_state_500k", "tolerance": 0.01,
      "states": [
        {"fips": "06", "abbr": "CA", "name": "California",
         "centroid": [lon, lat], "bbox": [west, south, east, north],
         "polygons": [[[lon, lat], ...], ...]},   # outer rings only
        ...
      ]
    }

The zip codes file's layout::

    {
      "source": "cb_2020_us_zcta520_500k", "tolerance": 0.004,
      "zips": [
        {"zip": "11226", "state": "NY", "city": "Brooklyn",
         "bbox": [west, south, east, north],
         "polygons": [[[lon, lat], ...], ...]},   # one ring per part, holes cut in
        ...
      ]
    }

``state`` and ``city`` are those of the zip code's merchants. Coordinates
are longitude/latitude degrees (NAD83, which matches WGS84 at
map scale), rounded to 3 decimals (about 100 m). Small islands are dropped,
as are the Aleutian islands west of the 180° meridian, which would
otherwise stretch Alaska's bounding box around the globe.

Usage (from the repo root):

    uv run --project backend/tools python backend/tools/export_map_geometry.py
    uv run --project backend/tools python backend/tools/export_map_geometry.py --only zips
"""

from __future__ import annotations

import argparse
import gzip
import json
import sqlite3
from pathlib import Path

import geopandas as gpd
import numpy as np
import shapely
from coverage import keyhole_ring, simplify_coverage
from heatmap_shared.db import db_path
from shapely.geometry import MultiPolygon, Polygon, box

REPO_ROOT = Path(__file__).resolve().parents[2]
SHAPEFILE_PATH = (
    REPO_ROOT
    / "database"
    / "data_src"
    / "cb_2020_us_state_500k"
    / "cb_2020_us_state_500k.shp"
)
ZCTA_SHAPEFILE_PATH = (
    REPO_ROOT
    / "database"
    / "data_src"
    / "cb_2020_us_zcta520_500k"
    / "cb_2020_us_zcta520_500k.shp"
)
ASSET_DIR = REPO_ROOT / "frontend" / "app" / "assets" / "geo"
OUTPUT_PATH = ASSET_DIR / "us_states.json"
#: Gzipped: the plain JSON is about 8.7 MB, over the repo's 3,000 KB
#: large-file limit; compressed it is about 1.7 MB.
ZIPS_OUTPUT_PATH = ASSET_DIR / "us_zips.json.gz"

#: Douglas-Peucker tolerance in degrees.
TOLERANCE = 0.01
#: Drop islands smaller than this, in square degrees (about 100 km² at mid latitudes), but
#: always keep a state's largest part.
MIN_PART_AREA = 0.01
#: Decimal places kept in coordinates.
PRECISION = 3
#: The smallest zip-code tolerance (about 400 m), for small urban zip codes.
ZIP_TOLERANCE = 0.004
#: Otherwise this fraction of the zip code's larger bounding-box side. A
#: border shared by two zip codes uses the smaller zip code's tolerance.
ZIP_RELATIVE_TOLERANCE = 0.15
#: Drop a zip code's islands smaller than this (about 5 km²) or than 5% of
#: its largest part, but always keep the largest part.
ZIP_MIN_PART_AREA = 0.0005
ZIP_MIN_PART_SHARE = 0.05
#: Territories have FIPS codes 60 and up.
MAX_STATE_FIPS = 60


def _parts(
    geometry: Polygon | MultiPolygon, min_area: float = MIN_PART_AREA
) -> list[Polygon]:
    parts = list(geometry.geoms) if isinstance(geometry, MultiPolygon) else [geometry]
    parts.sort(key=lambda part: part.area, reverse=True)
    return [parts[0]] + [p for p in parts[1:] if p.area >= min_area]


def _bbox(shape: Polygon | MultiPolygon) -> list[float]:
    return [round(value, PRECISION) for value in shape.bounds]


def _ring(polygon: Polygon) -> list[list[float]]:
    return [
        [round(x, PRECISION), round(y, PRECISION)] for x, y in polygon.exterior.coords
    ]


def _rounded_ring(
    ring: list[tuple[float, float]], precision: int = PRECISION
) -> list[list[float]]:
    """Round to ``precision`` decimals and drop the repeats that leaves;
    empty when the ring collapses to fewer than 3 points."""
    rounded: list[list[float]] = []
    for x, y in ring:
        point = [round(x, precision), round(y, precision)]
        if not rounded or point != rounded[-1]:
            rounded.append(point)
    return rounded if len(rounded) >= 4 else []


def export_states(shapefile_path: Path, tolerance: float = TOLERANCE) -> dict:
    """Build the asset's content from the shapefile.

    :param shapefile_path: The state boundary ``.shp`` file.
    :param tolerance: Simplification tolerance in degrees.
    :returns: The JSON-ready document.
    """
    gdf = gpd.read_file(shapefile_path)
    gdf = gdf[gdf["STATEFP"].astype(int) < MAX_STATE_FIPS]
    # Keep the western hemisphere only (the Aleutians cross 180°).
    gdf["geometry"] = gdf.geometry.intersection(box(-180, -90, 0, 90))
    states = []
    for row in gdf.sort_values("STUSPS").itertuples():
        simplified = row.geometry.simplify(tolerance, preserve_topology=True)
        parts = [p for p in _parts(simplified) if not p.is_empty]
        shape = MultiPolygon(parts)
        largest = parts[0]
        label = largest.centroid
        if not largest.contains(label):
            label = largest.representative_point()
        west, south, east, north = shape.bounds
        states.append(
            {
                "fips": row.STATEFP,
                "abbr": row.STUSPS,
                "name": row.NAME,
                "centroid": [round(label.x, PRECISION), round(label.y, PRECISION)],
                "bbox": [
                    round(west, PRECISION),
                    round(south, PRECISION),
                    round(east, PRECISION),
                    round(north, PRECISION),
                ],
                "polygons": [_ring(part) for part in parts],
            }
        )
    return {
        "source": shapefile_path.stem,
        "tolerance": tolerance,
        "states": states,
    }


def merchant_zips(database: Path) -> dict[str, tuple[str, str]]:
    """Zip code → (state, city) of its merchants (the first, by id)."""
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    try:
        rows = connection.execute(
            "SELECT zipcode, state, city FROM merchants ORDER BY id"
        ).fetchall()
    finally:
        connection.close()
    found: dict[str, tuple[str, str]] = {}
    for zipcode, state, city in rows:
        found.setdefault(zipcode, (state, city))
    return found


def _zip_parts(geometry: Polygon | MultiPolygon) -> MultiPolygon:
    """The largest part and big islands, holes included.

    Dropping a part leaves a gap but can't make zip codes overlap, so the
    result is still a coverage.
    """
    parts = list(geometry.geoms) if isinstance(geometry, MultiPolygon) else [geometry]
    parts.sort(key=lambda part: part.area, reverse=True)
    floor = max(ZIP_MIN_PART_AREA, ZIP_MIN_PART_SHARE * parts[0].area)
    return MultiPolygon([parts[0]] + [p for p in parts[1:] if p.area >= floor])


def _fill_empty_holes(shapes: list[MultiPolygon]) -> list[MultiPolygon]:
    """Fill the holes that hold none of these zip codes.

    Such a hole is a zip code without merchants (or not a zip code at all),
    which the map never draws, so cutting it out only costs points. Filling
    it can't overlap another of these zip codes, so the result is still a
    coverage. Holes that do hold one stay, so it isn't drawn over.
    """
    inside = shapely.STRtree([shape.representative_point() for shape in shapes])
    filled = []
    for shape in shapes:
        parts = []
        for part in shape.geoms:
            holes = [
                hole
                for hole in part.interiors
                if len(inside.query(Polygon(hole), predicate="contains"))
            ]
            parts.append(Polygon(part.exterior, holes))
        filled.append(MultiPolygon(parts))
    return filled


def simplify_zips(
    geometries: list[Polygon | MultiPolygon], tolerance: float = ZIP_TOLERANCE
) -> list[Polygon | MultiPolygon]:
    """Simplify the zip codes in proportion to their size, keeping shared
    borders shared (see ``coverage.simplify_coverage``)."""
    base = np.array(_fill_empty_holes([_zip_parts(g) for g in geometries]))
    bounds = shapely.bounds(base)
    size = np.maximum(bounds[:, 2] - bounds[:, 0], bounds[:, 3] - bounds[:, 1])
    tolerances = np.maximum(tolerance, ZIP_RELATIVE_TOLERANCE * size)
    return list(simplify_coverage(list(base), tolerances))


def export_zips(
    shapefile_path: Path,
    zips: dict[str, tuple[str, str]],
    tolerance: float = ZIP_TOLERANCE,
) -> dict:
    """Build the zip-code asset for the given zip codes.

    :param shapefile_path: The ZCTA boundary ``.shp`` file.
    :param zips: Zip code → (state, city), from :func:`merchant_zips`.
    :param tolerance: The smallest simplification tolerance, in degrees.
    :returns: The JSON-ready document. Zip codes without a ZCTA polygon
        are left out.
    """
    gdf = gpd.read_file(shapefile_path)
    gdf = gdf[gdf["ZCTA5CE20"].isin(zips)].sort_values("ZCTA5CE20")
    entries = []
    for code, shape in zip(
        gdf["ZCTA5CE20"], simplify_zips(list(gdf.geometry), tolerance), strict=True
    ):
        parts = [
            p
            for p in (shape.geoms if isinstance(shape, MultiPolygon) else [shape])
            if not p.is_empty
        ]
        if not parts:
            continue
        rings = [r for r in (_rounded_ring(keyhole_ring(p)) for p in parts) if r]
        if not rings:
            # A zip code a building or two across rounds away to nothing at
            # PRECISION (about 100 m): keep one more decimal for it.
            rings = [
                r
                for r in (_rounded_ring(keyhole_ring(p), PRECISION + 1) for p in parts)
                if r
            ]
        if not rings:
            continue
        state, city = zips[code]
        entries.append(
            {
                "zip": code,
                "state": state,
                "city": city,
                "bbox": _bbox(MultiPolygon(parts)),
                "polygons": rings,
            }
        )
    return {"source": shapefile_path.stem, "tolerance": tolerance, "zips": entries}


def _write(document: dict, output: Path, key: str) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    # Compact separators: the file ships inside every app build.
    text = json.dumps(document, separators=(",", ":")) + "\n"
    if output.suffix == ".gz":
        # mtime=0 keeps the bytes the same when the content is.
        output.write_bytes(gzip.compress(text.encode(), compresslevel=9, mtime=0))
    else:
        output.write_text(text)
    points = sum(len(r) for item in document[key] for r in item["polygons"])
    print(
        f"wrote {len(document[key])} {key}, {points} points, "
        f"{output.stat().st_size / 1024:.0f} KB to {output}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--only", choices=("states", "zips"), help="export just one of the assets"
    )
    parser.add_argument("--shapefile", type=Path, default=SHAPEFILE_PATH)
    parser.add_argument("--output", type=Path, default=OUTPUT_PATH)
    parser.add_argument("--tolerance", type=float, default=TOLERANCE)
    parser.add_argument("--zcta-shapefile", type=Path, default=ZCTA_SHAPEFILE_PATH)
    parser.add_argument("--zips-output", type=Path, default=ZIPS_OUTPUT_PATH)
    parser.add_argument("--zip-tolerance", type=float, default=ZIP_TOLERANCE)
    parser.add_argument(
        "--database", type=Path, default=None, help="where to read merchants from"
    )
    args = parser.parse_args()
    if args.only != "zips":
        _write(export_states(args.shapefile, args.tolerance), args.output, "states")
    if args.only != "states":
        zips = merchant_zips(args.database or db_path())
        document = export_zips(args.zcta_shapefile, zips, args.zip_tolerance)
        _write(document, args.zips_output, "zips")


if __name__ == "__main__":
    main()
