"""Export simplified state outlines for the Flet app's map.

Reads the Census 2020 cartographic boundary shapefile for states
(``database/data_src/cb_2020_us_state_500k/``), keeps the 50 states and DC,
simplifies the outlines and writes ``frontend/app/assets/geo/us_states.json``.
The app bundles that file: it draws the polygons from it and runs its
tap-to-select point-in-polygon test against it, with no database and no
GIS library on the phone.

The output is committed to git, so this only needs rerunning when the
source data or the simplification changes. Its layout::

    {
      "source": "cb_2020_us_state_500k", "tolerance": 0.01,
      "states": [
        {"fips": "06", "abbr": "CA", "name": "California",
         "centroid": [lon, lat], "bbox": [west, south, east, north],
         "polygons": [[[lon, lat], ...], ...]},   # outer rings only
        ...
      ]
    }

Coordinates are longitude/latitude degrees (NAD83, which matches WGS84 at
map scale), rounded to 3 decimals (about 100 m). Small islands are dropped,
as are the Aleutian islands west of the 180° meridian, which would
otherwise stretch Alaska's bounding box around the globe.

Usage (from the repo root):

    uv run --project backend/tools python backend/tools/export_map_geometry.py
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import geopandas as gpd
from shapely.geometry import MultiPolygon, Polygon, box

REPO_ROOT = Path(__file__).resolve().parents[2]
SHAPEFILE_PATH = (
    REPO_ROOT
    / "database"
    / "data_src"
    / "cb_2020_us_state_500k"
    / "cb_2020_us_state_500k.shp"
)
OUTPUT_PATH = REPO_ROOT / "frontend" / "app" / "assets" / "geo" / "us_states.json"

#: Douglas-Peucker tolerance in degrees.
TOLERANCE = 0.01
#: Drop islands smaller than this, in square degrees (about 100 km² at mid latitudes), but
#: always keep a state's largest part.
MIN_PART_AREA = 0.01
#: Decimal places kept in coordinates.
PRECISION = 3
#: Territories have FIPS codes 60 and up.
MAX_STATE_FIPS = 60


def _parts(geometry: Polygon | MultiPolygon) -> list[Polygon]:
    parts = list(geometry.geoms) if isinstance(geometry, MultiPolygon) else [geometry]
    parts.sort(key=lambda part: part.area, reverse=True)
    return [parts[0]] + [p for p in parts[1:] if p.area >= MIN_PART_AREA]


def _ring(polygon: Polygon) -> list[list[float]]:
    return [
        [round(x, PRECISION), round(y, PRECISION)] for x, y in polygon.exterior.coords
    ]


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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--shapefile", type=Path, default=SHAPEFILE_PATH)
    parser.add_argument("--output", type=Path, default=OUTPUT_PATH)
    parser.add_argument("--tolerance", type=float, default=TOLERANCE)
    args = parser.parse_args()
    document = export_states(args.shapefile, args.tolerance)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    # Compact separators: the file ships inside every app build.
    args.output.write_text(json.dumps(document, separators=(",", ":")) + "\n")
    points = sum(len(r) for s in document["states"] for r in s["polygons"])
    print(
        f"wrote {len(document['states'])} states, {points} points, "
        f"{args.output.stat().st_size / 1024:.0f} KB to {args.output}"
    )


if __name__ == "__main__":
    main()
