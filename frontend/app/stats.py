"""Summary statistics, a histogram and a fitted normal curve for the zip-code
popup (``zip_stats.py``), and chart axis ticks (``axis_ticks``) for every
chart. No Flet here, so the unit tests can check it.

The values are one per zip code in a state: its payment count or volume,
or the per-100k rate. Totals are skewed (many small zip codes, a few busy
ones), so the popup draws the real distribution as a histogram and the
normal curve from the mean and standard deviation over it, instead of the
curve alone, which would hide how poorly it fits.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Protocol

from models import Metric

#: Histogram bins between the smallest and largest value.
BINS = 12
#: Points along the normal curve.
CURVE_POINTS = 61
#: The most intervals ``axis_ticks`` divides an axis into.
MAX_TICKS = 5


class Measured(Protocol):
    def measure(self, metric: Metric, per_capita: bool = False) -> float | None: ...


@dataclass(frozen=True)
class Summary:
    count: int
    minimum: float
    maximum: float
    mean: float
    median: float
    #: Population standard deviation (every zip code in the state, not a
    #: sample of them).
    std: float


@dataclass(frozen=True)
class Bin:
    low: float
    high: float
    count: int


def zip_values(
    codes: Iterable[str],
    rows: Mapping[str, Measured],
    metric: Metric,
    per_capita: bool,
) -> list[float]:
    """One value per zip code in ``codes``.

    A zip code without a row had no payments in the window: 0 for totals.
    Its rate is unknown (the rows carry the populations), so rates leave it
    out, as they do zip codes with too few residents to rate.
    """
    values: list[float] = []
    for code in codes:
        row = rows.get(code)
        if row is None:
            if not per_capita:
                values.append(0.0)
            continue
        value = row.measure(metric, per_capita)
        if value is not None:
            values.append(float(value))
    return values


def summarize(values: list[float]) -> Summary | None:
    if not values:
        return None
    return Summary(
        count=len(values),
        minimum=min(values),
        maximum=max(values),
        mean=statistics.fmean(values),
        median=statistics.median(values),
        std=statistics.pstdev(values),
    )


def histogram(values: list[float], bins: int = BINS) -> list[Bin]:
    """Equal-width bins from the smallest to the largest value; the last
    bin includes the largest."""
    if not values:
        return []
    low, high = min(values), max(values)
    if high <= low:
        return [Bin(low, low + 1, len(values))]
    width = (high - low) / bins
    counts = [0] * bins
    for value in values:
        counts[min(int((value - low) / width), bins - 1)] += 1
    return [
        Bin(low + i * width, low + (i + 1) * width, count)
        for i, count in enumerate(counts)
    ]


def normal_curve(
    summary: Summary, low: float, high: float, bin_width: float
) -> list[tuple[float, float]]:
    """The normal curve with the values' mean and standard deviation,
    scaled to the histogram (expected zip codes per bin), from ``low`` to
    ``high``. Empty when every value is the same."""
    if summary.std <= 0 or high <= low:
        return []
    scale = summary.count * bin_width / (summary.std * math.sqrt(2 * math.pi))
    step = (high - low) / (CURVE_POINTS - 1)
    points = []
    for i in range(CURVE_POINTS):
        x = low + i * step
        z = (x - summary.mean) / summary.std
        points.append((x, scale * math.exp(-0.5 * z * z)))
    return points


def axis_ticks(
    top: float, *, ticks: int = MAX_TICKS, whole: bool = False
) -> tuple[float, list[float]]:
    """``(step, ticks)`` for a chart axis from 0 to at least ``top``: a
    round step (1, 2, 2.5 or 5 times a power of ten; a whole number when
    ``whole``) and its multiples, at most ``ticks`` intervals. The
    last tick is the axis end.

    fl_chart draws a custom axis label only where it lands on one of its
    ticks, and its ticks fall on multiples of the label spacing, so a chart
    sets ``label_spacing`` to ``step`` and ``max`` to the last tick, and
    labels every tick.
    """
    if top <= 0:
        return 1.0, [0.0, 1.0]
    raw = max(top / ticks, 1.0) if whole else top / ticks
    magnitude = 10.0 ** math.floor(math.log10(raw))
    step = next(
        step
        for step in (f * magnitude for f in (1, 2, 2.5, 5, 10))
        if step >= raw and (not whole or step == round(step))
    )
    count = math.ceil(top / step - 1e-9)
    return step, [float(f"{i * step:.12g}") for i in range(count + 1)]
