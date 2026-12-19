"""Topology-preserving simplification (backend/tools/coverage.py), on small
hand-made coverages: no census files needed."""

from __future__ import annotations

import math

import pytest
import shapely
import shapely.affinity
from coverage import keyhole_ring, simplify_coverage
from shapely.geometry import Polygon, box


def zigzag(n: int = 40, amplitude: float = 0.05) -> list[tuple[float, float]]:
    """A wiggly line from (1, 0) up to (1, 1)."""
    return [(1 + (amplitude if i % 2 else -amplitude), i / n) for i in range(1, n)]


def two_neighbors() -> tuple[Polygon, Polygon]:
    """Two unit squares sharing the wiggly border x ≈ 1."""
    border = zigzag()
    left = Polygon([(0, 0), (1, 0), *border, (1, 1), (0, 1)])
    right = Polygon([(1, 0), (2, 0), (2, 1), (1, 1), *reversed(border)])
    return left, right


def point_in_ring(x: float, y: float, ring) -> bool:
    """Even-odd ray casting, as the app does (frontend/app/geometry.py)."""
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def test_neighbors_still_share_their_border():
    left, right = two_neighbors()
    # Simplified separately, the two versions of the border cross.
    alone = [left.simplify(0.2), right.simplify(0.01)]
    assert alone[0].intersection(alone[1]).area > 0.001
    out = simplify_coverage([left, right], [0.2, 0.01])
    assert out[0].intersection(out[1]).area == pytest.approx(0, abs=1e-12)
    # No gap either: together they still fill the 2 × 1 rectangle.
    assert shapely.union_all(out).area == pytest.approx(2.0)
    # The shared border took the smaller tolerance (0.01 keeps the zigzag),
    # while the big tolerance flattened left's own outer edges.
    assert shapely.get_num_coordinates(out[1]) > 30
    assert all(part.is_valid for g in out for part in g.geoms)


def test_each_polygon_keeps_its_own_tolerance():
    # Two separate wiggly squares: no shared border, so each uses its own.
    wiggly = Polygon(
        [(0, 0), (1, 0), *zigzag(), (1, 1), (0, 1)]
    )  # fmt: skip
    far = shapely.affinity.translate(wiggly, xoff=10)
    out = simplify_coverage([wiggly, far], [0.01, 0.2])
    assert shapely.get_num_coordinates(out[0]) > shapely.get_num_coordinates(out[1])


def test_enclave_stays_a_hole_and_doesnt_overlap():
    outer = Polygon(box(0, 0, 3, 3).exterior, [box(1, 1, 2, 2).exterior.coords])
    inner = box(1, 1, 2, 2)
    out = simplify_coverage([outer, inner], [0.5, 0.5])
    assert out[0].intersection(out[1]).area == pytest.approx(0, abs=1e-12)
    assert len(out[0].geoms[0].interiors) == 1


def test_collapsed_ring_is_repaired_not_dropped():
    # A thin sliver that a huge tolerance would flatten to a line.
    sliver = Polygon([(0, 0), (1, 0.001), (2, 0), (1, -0.001)])
    out = simplify_coverage([sliver], [10.0])
    assert out[0].area > 0
    assert out[0].is_valid


def test_tolerances_must_match_geometries():
    with pytest.raises(ValueError):
        simplify_coverage([box(0, 0, 1, 1)], [0.1, 0.2])


def test_keyhole_ring_leaves_the_hole_empty():
    donut = Polygon(
        box(0, 0, 4, 4).exterior,
        [box(1, 1, 2, 2).exterior.coords, box(2.5, 2.5, 3.5, 3.5).exterior.coords],
    )
    ring = keyhole_ring(donut)
    assert ring[0] == ring[-1]
    # Shoelace area of the single ring: the outside minus both holes (the
    # zero-width cuts add nothing).
    area = 0.5 * sum(
        x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(ring, ring[1:], strict=False)
    )
    assert area == pytest.approx(donut.area)
    assert point_in_ring(0.5, 0.5, ring)  # in the donut
    assert point_in_ring(2.2, 1.5, ring)  # between the holes
    assert not point_in_ring(1.5, 1.5, ring)  # first hole
    assert not point_in_ring(3.0, 3.0, ring)  # second hole
    assert not point_in_ring(5.0, 5.0, ring)  # outside


def test_keyhole_ring_without_holes_is_the_exterior():
    square = box(0, 0, 1, 1)
    ring = keyhole_ring(square)
    assert len(ring) == 5
    assert Polygon(ring).equals(square)
    assert math.isclose(Polygon(ring).area, 1.0)
