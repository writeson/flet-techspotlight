"""State, zip-code and 3-digit zip area outlines for the map, from the
bundled assets ``assets/geo/us_states.json``, ``assets/geo/us_zips.json.gz``
(gzipped JSON: plain, it is too large for the repo) and
``assets/geo/us_zip3.json.gz``.

The assets are produced by ``backend/tools/export_map_geometry.py`` and
committed. The zip-code asset holds only the zip codes that have
merchants, the only ones payments can come from; the 3-digit areas are
those zip codes merged by their first three digits. Coordinates are ``[longitude, latitude]`` degrees. This module
also does the tap-to-select test (ray casting, no GIS library) and works
out camera positions, since flet-map can't fit bounds after it starts.
"""

from __future__ import annotations

import gzip
import json
import math
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Protocol

ASSET_DIR = Path(__file__).resolve().parent / "assets" / "geo"
ASSET_PATH = ASSET_DIR / "us_states.json"
ZIPS_ASSET_PATH = ASSET_DIR / "us_zips.json.gz"
PREFIXES_ASSET_PATH = ASSET_DIR / "us_zip3.json.gz"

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


@dataclass(frozen=True)
class ZipShape:
    zip: str
    state: str  # two-letter abbreviation
    city: str
    bbox: tuple[float, float, float, float]  # (west, south, east, north)
    # One ring per part, largest first. A hole (usually another zip code
    # inside this one) is cut into the ring with a zero-width slit, so the
    # ring draws and ray-casts with the hole left empty.
    polygons: tuple[Ring, ...]

    @property
    def code(self) -> str:
        return self.zip

    def contains(self, lon: float, lat: float) -> bool:
        west, south, east, north = self.bbox
        if not (west <= lon <= east and south <= lat <= north):
            return False
        return any(point_in_ring(lon, lat, ring) for ring in self.polygons)


@dataclass(frozen=True)
class PrefixShape:
    """A 3-digit zip area: the zip codes starting with ``prefix``, merged."""

    prefix: str
    #: The state most of its zip codes are in (a few cross state lines).
    state: str
    #: The city of its most populous zip code.
    city: str
    bbox: tuple[float, float, float, float]  # (west, south, east, north)
    polygons: tuple[Ring, ...]  # as ZipShape's

    @property
    def code(self) -> str:
        return self.prefix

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


@cache
def load_zips(path: Path = ZIPS_ASSET_PATH) -> tuple[ZipShape, ...]:
    """The zip codes that have merchants, sorted by zip code."""
    document = _read_json(path)
    return tuple(
        ZipShape(
            zip=z["zip"],
            state=z["state"],
            city=z["city"],
            bbox=(z["bbox"][0], z["bbox"][1], z["bbox"][2], z["bbox"][3]),
            polygons=tuple(
                tuple((lon, lat) for lon, lat in ring) for ring in z["polygons"]
            ),
        )
        for z in sorted(document["zips"], key=lambda z: z["zip"])
    )


def _read_json(path: Path) -> dict:
    data = path.read_bytes()
    return json.loads(gzip.decompress(data) if path.suffix == ".gz" else data)


@cache
def load_prefixes(path: Path = PREFIXES_ASSET_PATH) -> tuple[PrefixShape, ...]:
    """The 3-digit zip areas, sorted by prefix."""
    return tuple(
        PrefixShape(
            prefix=p["prefix"],
            state=p["state"],
            city=p["city"],
            bbox=(p["bbox"][0], p["bbox"][1], p["bbox"][2], p["bbox"][3]),
            polygons=tuple(
                tuple((lon, lat) for lon, lat in ring) for ring in p["polygons"]
            ),
        )
        for p in sorted(_read_json(path)["prefixes"], key=lambda p: p["prefix"])
    )


def find_zip_at(
    lon: float, lat: float, zips: tuple[ZipShape, ...] | None = None
) -> ZipShape | None:
    """The zip code containing the point, or ``None``.

    Only zip codes with merchants are in the asset, so most of the map
    is outside every one of them.
    """
    for shape in load_zips() if zips is None else zips:
        if shape.contains(lon, lat):
            return shape
    return None


class Area(Protocol):
    """A zip code or a 3-digit zip area."""

    @property
    def code(self) -> str: ...

    @property
    def bbox(self) -> tuple[float, float, float, float]: ...

    def contains(self, lon: float, lat: float) -> bool: ...


class AreaIndex[S: Area]:
    """Finds the area under a point quickly: a 1° grid of bounding boxes.

    There are about 33,500 zip codes (and 890 3-digit areas), too many to
    test one by one on every pointer move.
    """

    def __init__(self, shapes: tuple[S, ...]) -> None:
        self.cells: dict[tuple[int, int], list[S]] = {}
        for shape in shapes:
            west, south, east, north = shape.bbox
            for x in range(math.floor(west), math.floor(east) + 1):
                for y in range(math.floor(south), math.floor(north) + 1):
                    self.cells.setdefault((x, y), []).append(shape)

    def find(self, lon: float, lat: float) -> S | None:
        for shape in self.cells.get((math.floor(lon), math.floor(lat)), ()):
            if shape.contains(lon, lat):
                return shape
        return None

    def in_bbox(self, bbox: tuple[float, float, float, float]) -> list[S]:
        """Areas whose bounding boxes overlap ``bbox``, by code."""
        west, south, east, north = bbox
        found: dict[str, S] = {}
        for x in range(math.floor(west), math.floor(east) + 1):
            for y in range(math.floor(south), math.floor(north) + 1):
                for shape in self.cells.get((x, y), ()):
                    w, s, e, n = shape.bbox
                    if w <= east and e >= west and s <= north and n >= south:
                        found[shape.code] = shape
        return [found[code] for code in sorted(found)]


ZipIndex = AreaIndex[ZipShape]
PrefixIndex = AreaIndex[PrefixShape]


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


def bbox_for_camera(
    lat: float, lon: float, zoom: float, width: float, height: float
) -> tuple[float, float, float, float]:
    """The area a ``width`` × ``height`` px map shows: the inverse of
    :func:`camera_for_bbox` (without its padding).

    :returns: ``(west, south, east, north)`` in degrees.
    """
    world = TILE_SIZE * 2**zoom  # world width in pixels at this zoom
    half_x = width / 2 / world
    half_y = height / 2 / world
    center_y = _mercator_y(lat)
    return (
        lon - half_x * 360.0,
        _latitude(min(center_y + half_y, 1.0)),
        lon + half_x * 360.0,
        _latitude(max(center_y - half_y, 0.0)),
    )
