"""State outlines for the map, from the bundled ``assets/geo/us_states.json``.

The asset is produced by ``backend/tools/export_map_geometry.py`` and
committed. Coordinates are ``[longitude, latitude]`` degrees. This module
also does the tap-to-select test (ray casting, no GIS library) and works
out camera positions, since flet-map can't fit bounds after it starts.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from functools import cache
from pathlib import Path

ASSET_PATH = Path(__file__).resolve().parent / "assets" / "geo" / "us_states.json"

#: (west, south, east, north) of the contiguous US.
CONTIGUOUS_US: tuple[float, float, float, float] = (-124.8, 24.4, -66.9, 49.4)

Ring = tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class StateShape:
    fips: str
    abbr: str
    name: str
    centroid: tuple[float, float]  # (lon, lat)
    bbox: tuple[float, float, float, float]  # (west, south, east, north)
    polygons: tuple[Ring, ...]  # outer rings, largest first

    def contains(self, lon: float, lat: float) -> bool:
        west, south, east, north = self.bbox
        if not (west <= lon <= east and south <= lat <= north):
            return False
        return any(point_in_ring(lon, lat, ring) for ring in self.polygons)


def point_in_ring(x: float, y: float, ring: Ring) -> bool:
    """Even-odd ray casting: is (x, y) inside the closed ring?"""
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


@cache
def load_states(path: Path = ASSET_PATH) -> tuple[StateShape, ...]:
    """The 50 states and DC, sorted by abbreviation."""
    document = json.loads(path.read_text())
    return tuple(
        StateShape(
            fips=s["fips"],
            abbr=s["abbr"],
            name=s["name"],
            centroid=(s["centroid"][0], s["centroid"][1]),
            bbox=(s["bbox"][0], s["bbox"][1], s["bbox"][2], s["bbox"][3]),
            polygons=tuple(
                tuple((lon, lat) for lon, lat in ring) for ring in s["polygons"]
            ),
        )
        for s in sorted(document["states"], key=lambda s: s["abbr"])
    )


def states_by_abbr(path: Path = ASSET_PATH) -> dict[str, StateShape]:
    return {shape.abbr: shape for shape in load_states(path)}


def find_state_at(
    lon: float, lat: float, states: tuple[StateShape, ...] | None = None
) -> StateShape | None:
    """The state containing the point, or ``None`` (ocean, Canada, ...)."""
    for shape in load_states() if states is None else states:
        if shape.contains(lon, lat):
            return shape
    return None


# --- camera ---------------------------------------------------------------

TILE_SIZE = 256.0
MAX_ZOOM = 9.0
MIN_ZOOM = 1.5


def _mercator_y(lat: float) -> float:
    """Web Mercator y in [0, 1] world units (0 at the north edge)."""
    lat = max(min(lat, 85.0), -85.0)
    s = math.sin(math.radians(lat))
    return 0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)


def _latitude(y: float) -> float:
    n = math.pi - 2 * math.pi * y
    return math.degrees(math.atan(math.sinh(n)))


def camera_for_bbox(
    bbox: tuple[float, float, float, float],
    width: float,
    height: float,
    padding: float = 24.0,
) -> tuple[float, float, float]:
    """Center and zoom that fit ``bbox`` in a map of ``width`` × ``height`` px.

    :returns: ``(latitude, longitude, zoom)``.
    """
    west, south, east, north = bbox
    usable_w = max(width - 2 * padding, 32.0)
    usable_h = max(height - 2 * padding, 32.0)
    span_x = max((east - west) / 360.0, 1e-6)
    top, bottom = _mercator_y(north), _mercator_y(south)
    span_y = max(bottom - top, 1e-6)
    zoom = min(
        math.log2(usable_w / (span_x * TILE_SIZE)),
        math.log2(usable_h / (span_y * TILE_SIZE)),
    )
    zoom = max(MIN_ZOOM, min(MAX_ZOOM, zoom))
    return _latitude((top + bottom) / 2), (west + east) / 2, zoom
