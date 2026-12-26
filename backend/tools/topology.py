"""Simplify a polygon coverage so neighbors keep sharing their borders.

A *coverage* is a set of polygons that don't overlap and whose shared
borders use the same vertices, such as the Census zip-code (ZCTA) or state
boundary files. Simplifying each polygon on its own (``shapely.simplify``)
redraws every shared border twice, once per neighbor, and the two versions
cross: the result overlaps and has gaps. ``shapely.coverage_simplify``
avoids that, but only with one tolerance for every polygon, which either
keeps far too many points on large rural polygons or crushes small urban
ones.

:func:`simplify_coverage` does what TopoJSON and mapshaper do. It splits
the coverage into *arcs*: the border between two junctions, stored once
however many polygons use it. Each arc is simplified once (Douglas-Peucker,
with its end points fixed) with the smallest tolerance among the polygons
that use it, and each polygon is rebuilt from its arcs. Neighbors therefore
always agree on their border, while every polygon is simplified in
proportion to its own tolerance.

:func:`keyhole_ring` turns a polygon with holes into a single ring, for
renderers that can't draw holes.

Depends only on shapely and numpy, so ``backend/tests`` can test it
without the census files.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import shapely
from shapely.geometry import LineString, MultiPolygon, Polygon
from shapely.geometry.polygon import orient

Coord = tuple[float, float]

#: Rounds of repair: a ring that collapses (fewer than 3 points or no area)
#: has the tolerance of its arcs halved, and after this many rounds its
#: arcs are used unsimplified.
REPAIR_ROUNDS = 6


@dataclass
class _Ring:
    geometry: int  # index into the input
    part: int
    hole: int  # -1 for the exterior, else the interior ring's index
    arcs: list[tuple[int, bool]]  # (arc id, reversed)


def _parts(geometry: Polygon | MultiPolygon) -> list[Polygon]:
    if isinstance(geometry, MultiPolygon):
        return [p for p in geometry.geoms if not p.is_empty]
    return [] if geometry.is_empty else [geometry]


def simplify_coverage(
    geometries: Sequence[Polygon | MultiPolygon],
    tolerances: Sequence[float],
) -> list[MultiPolygon]:
    """Simplify a coverage with a tolerance per polygon, keeping shared
    borders shared.

    :param geometries: The coverage: polygons that don't overlap and whose
        shared borders have identical vertices.
    :param tolerances: Douglas-Peucker tolerance for each geometry, in its
        units. A border shared by several geometries uses the smallest.
    :returns: One ``MultiPolygon`` per input, in order. A polygon part that
        can't be kept as a ring (it collapsed even unsimplified) is dropped.
    """
    if len(geometries) != len(tolerances):
        raise ValueError("need one tolerance per geometry")

    # 1. Every ring as an array of vertex ids (closing vertex dropped).
    ring_meta: list[tuple[int, int, int]] = []
    ring_coords: list[np.ndarray] = []
    for g, geometry in enumerate(geometries):
        for p, part in enumerate(_parts(geometry)):
            rings = [part.exterior, *part.interiors]
            for h, ring in enumerate(rings):
                coords = np.asarray(ring.coords)[:-1]
                # Drop repeated consecutive vertices.
                keep = np.any(coords != np.roll(coords, 1, axis=0), axis=1)
                coords = coords[keep] if keep.any() else coords[:1]
                if len(coords) < 3:
                    continue
                ring_meta.append((g, p, h - 1))
                ring_coords.append(coords)
    if not ring_coords:
        return [MultiPolygon() for _ in geometries]
    lengths = np.array([len(c) for c in ring_coords])
    stacked = np.concatenate(ring_coords)
    vertices, ids = np.unique(stacked, axis=0, return_inverse=True)
    ids = ids.reshape(-1)
    starts = np.concatenate([[0], np.cumsum(lengths)[:-1]])

    # 2. Junctions ("nodes"): vertices with other than two distinct
    # neighbors, where a border between two polygons begins or ends.
    nxt = np.empty_like(ids)
    for start, length in zip(starts, lengths, strict=True):
        segment = ids[start : start + length]
        nxt[start : start + length] = np.roll(segment, -1)
    edges = np.unique(np.sort(np.stack([ids, nxt], axis=1), axis=1), axis=0)
    degree = np.bincount(edges.ravel(), minlength=len(vertices))
    is_node = degree != 2

    # 3. Split rings into arcs, each stored once in a canonical direction.
    arc_ids: dict[tuple[int, ...], int] = {}
    arc_vertices: list[tuple[int, ...]] = []
    arc_tolerance: list[float] = []
    arc_closed: list[bool] = []  # a whole ring with no junction on it
    rings: list[_Ring] = []

    def add_arc(sequence: tuple[int, ...], closed: bool, tolerance: float):
        if closed:
            # Same ring from any start, either direction: start at the
            # smallest id and pick the smaller of the two directions.
            k = sequence.index(min(sequence))
            forward = sequence[k:] + sequence[:k]
            backward = (forward[0], *reversed(forward[1:]))
            key, reverse = min((forward, False), (backward, True))
        else:
            backward = sequence[::-1]
            key, reverse = min((sequence, False), (backward, True))
        arc = arc_ids.get(key)
        if arc is None:
            arc = arc_ids[key] = len(arc_vertices)
            arc_vertices.append(key)
            arc_tolerance.append(tolerance)
            arc_closed.append(closed)
        else:
            arc_tolerance[arc] = min(arc_tolerance[arc], tolerance)
        return arc, reverse

    for (g, p, h), start, length in zip(ring_meta, starts, lengths, strict=True):
        ring = ids[start : start + length].tolist()
        tolerance = float(tolerances[g])
        node_positions = [i for i, v in enumerate(ring) if is_node[v]]
        arcs: list[tuple[int, bool]] = []
        if not node_positions:
            arcs.append(add_arc(tuple(ring), True, tolerance))
        else:
            first = node_positions[0]
            ring = ring[first:] + ring[:first]
            cuts = [i - first for i in node_positions] + [len(ring)]
            ring.append(ring[0])  # close it, so the last arc ends at a node
            for a, b in zip(cuts, cuts[1:], strict=False):
                arcs.append(add_arc(tuple(ring[a : b + 1]), False, tolerance))
        rings.append(_Ring(g, p, h, arcs))

    # 4. Simplify the arcs, then rebuild the rings; repair collapsed rings
    # by simplifying their arcs less.
    scale = np.ones(len(arc_vertices))
    tolerance_array = np.array(arc_tolerance)
    lines = np.array(
        [LineString(vertices[list(seq) + ([seq[0]] if closed else [])])
         for seq, closed in zip(arc_vertices, arc_closed, strict=True)],
        dtype=object,
    )  # fmt: skip
    simplified = shapely.simplify(lines, tolerance_array, preserve_topology=False)
    built: list[np.ndarray | None] = [None] * len(rings)
    pending = list(range(len(rings)))
    for round_ in range(REPAIR_ROUNDS + 1):
        failed: list[int] = []
        for r in pending:
            coords = _assemble(rings[r].arcs, simplified)
            if coords is None:
                failed.append(r)
            else:
                built[r] = coords
        if not failed or round_ == REPAIR_ROUNDS:
            break
        redo = sorted({arc for r in failed for arc, _ in rings[r].arcs})
        last = round_ + 1 == REPAIR_ROUNDS
        for arc in redo:
            scale[arc] = 0.0 if last else scale[arc] / 2
        simplified[redo] = shapely.simplify(
            lines[redo], tolerance_array[redo] * scale[redo], preserve_topology=False
        )
        # A changed arc changes every ring that uses it.
        changed = set(redo)
        pending = [
            r for r in range(len(rings))
            if any(arc in changed for arc, _ in rings[r].arcs)
        ]  # fmt: skip

    # 5. Back to polygons.
    by_part: dict[tuple[int, int], tuple[np.ndarray | None, list[np.ndarray]]] = {}
    for ring, coords in zip(rings, built, strict=True):
        if coords is None:
            continue
        shell, holes = by_part.get((ring.geometry, ring.part), (None, []))
        if ring.hole < 0:
            shell = coords
        else:
            holes.append(coords)
        by_part[(ring.geometry, ring.part)] = (shell, holes)
    result: list[list[Polygon]] = [[] for _ in geometries]
    for (g, _p), (shell, holes) in sorted(by_part.items()):
        if shell is not None:
            result[g].append(Polygon(shell, holes))
    return [MultiPolygon(parts) for parts in result]


def _assemble(
    arcs: list[tuple[int, bool]], simplified: np.ndarray
) -> np.ndarray | None:
    """A ring's coordinates from its simplified arcs, or None if it
    collapsed (fewer than 3 distinct points, or no area)."""
    pieces = []
    for arc, reverse in arcs:
        coords = shapely.get_coordinates(simplified[arc])
        pieces.append(coords[::-1] if reverse else coords)
    coords = np.concatenate(pieces)
    keep = np.any(coords != np.roll(coords, 1, axis=0), axis=1)
    coords = coords[keep]
    if len(coords) < 3:
        return None
    x, y = coords[:, 0], coords[:, 1]
    area = 0.5 * abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))
    return coords if area > 0 else None


def keyhole_ring(polygon: Polygon) -> list[Coord]:
    """The polygon as one closed ring, holes included.

    Each hole is joined to the ring by a zero-width cut: the ring runs to
    the hole, around it the other way, and back along the same line. With
    the hole wound opposite to the outside, the hole stays empty under both
    the even-odd and the non-zero fill rules, so renderers and
    point-in-polygon tests that only handle simple rings still leave it out.

    :returns: Closed ring (first point repeated at the end), exterior
        counter-clockwise.
    """
    polygon = orient(polygon, 1.0)  # exterior CCW, holes CW
    ring: list[Coord] = list(polygon.exterior.coords)[:-1]
    for interior in polygon.interiors:
        hole: list[Coord] = list(interior.coords)[:-1]
        if len(hole) < 3:
            continue
        here = np.array(ring)
        there = np.array(hole)
        distance = ((here[:, None, :] - there[None, :, :]) ** 2).sum(axis=2)
        # The shortest cut that stays inside the polygon.
        for flat in np.argsort(distance, axis=None)[:50]:
            i, j = np.unravel_index(flat, distance.shape)
            cut = LineString([ring[i], hole[j]])
            if cut.length == 0 or polygon.covers(cut):
                break
        else:
            i, j = np.unravel_index(np.argmin(distance), distance.shape)
        i, j = int(i), int(j)
        around = hole[j:] + hole[:j] + [hole[j]]
        ring = ring[: i + 1] + around + ring[i:]
    return ring + [ring[0]]
