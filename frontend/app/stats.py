"""Statistics for the zip-code popup (``zip_stats.py``) and chart axis
ticks (``axis_ticks``) for every chart. No Flet here, so the unit tests can
check it.

The values are one per zip code in a state: its payment count or volume,
or the per-100k rate. They are heavily skewed: many quiet zip codes, a few
very busy ones (payments follow practice size and zip-code density). So the
popup describes them with ranks and quartiles rather than the mean and
standard deviation, and bins them on a log scale (``log_bins``): bins that
grow 1-2-5-10 give the crowded low end room and keep the busy few in view.
A normal curve would fit them badly, so there is none.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Protocol

from models import Metric

#: The most intervals ``axis_ticks`` divides an axis into.
MAX_TICKS = 5
#: Above this many 1-2-5 bins, ``log_bins`` uses whole powers of ten.
MAX_BINS = 12


class Measured(Protocol):
    def measure(self, metric: Metric, per_capita: bool = False) -> float | None: ...


@dataclass(frozen=True)
class Summary:
    count: int
    minimum: float
    maximum: float
    median: float
    #: The 25th and 75th percentiles: the middle half lies between.
    lower_quartile: float
    upper_quartile: float
    #: The share of values that are 0 (no payments).
    zero_share: float


@dataclass(frozen=True)
class Bin:
    """Values in ``[low, high)``; the zero bin holds exactly 0
    (``low == high == 0``)."""

    low: float
    high: float
    count: int

    @property
    def is_zero(self) -> bool:
        return self.high == 0

    def holds(self, value: float) -> bool:
        return value == 0 if self.is_zero else self.low <= value < self.high


@dataclass(frozen=True)
class Standing:
    """Where one value stands among the others."""

    #: 1 for the largest; equal values share a rank.
    rank: int
    count: int
    #: The share of values strictly below it.
    below_share: float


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
    if len(values) > 1:
        lower, median, upper = statistics.quantiles(values, n=4, method="inclusive")
    else:
        lower = median = upper = values[0]
    return Summary(
        count=len(values),
        minimum=min(values),
        maximum=max(values),
        median=median,
        lower_quartile=lower,
        upper_quartile=upper,
        zero_share=sum(1 for v in values if v == 0) / len(values),
    )


def standing(values: list[float], value: float) -> Standing:
    """``value``'s rank among ``values`` (which hold it) and the share of
    them below it."""
    return Standing(
        rank=1 + sum(1 for v in values if v > value),
        count=len(values),
        below_share=sum(1 for v in values if v < value) / len(values),
    )


def log_edges(low: float, high: float, *, whole: bool = False) -> list[float]:
    """Bin edges on a 1-2-5 sequence (1, 2, 5, 10, 20, ...) from the last
    edge at or below ``low`` to the first above ``high``, or on whole powers
    of ten when that would make more than ``MAX_BINS`` bins. ``whole``
    (counts) starts no lower than 1."""
    if whole:
        low = max(low, 1.0)
    high = max(high, low)
    first_exponent = math.floor(math.log10(low))
    last_exponent = math.floor(math.log10(high)) + 1
    edges: list[float] = []
    for factors in ((1, 2, 5), (1,)):
        candidates = [
            float(f"{factor * 10.0**exponent:.12g}")
            for exponent in range(first_exponent, last_exponent + 1)
            for factor in factors
        ]
        start = max(i for i, edge in enumerate(candidates) if edge <= low)
        stop = min(i for i, edge in enumerate(candidates) if edge > high)
        edges = candidates[start : stop + 1]
        if len(edges) - 1 <= MAX_BINS:
            break
    return edges


def log_bins(values: list[float], *, whole: bool = False) -> list[Bin]:
    """A zero bin (when any value is 0), then the positive values in
    ``log_edges`` bins, empty ones included, so the bars read as one
    scale."""
    bins: list[Bin] = []
    zeros = sum(1 for v in values if v == 0)
    if zeros:
        bins.append(Bin(0, 0, zeros))
    positive = [v for v in values if v > 0]
    if not positive:
        return bins
    edges = log_edges(min(positive), max(positive), whole=whole)
    counts = [0] * (len(edges) - 1)
    for value in positive:
        index = next(i for i in range(len(counts)) if value < edges[i + 1])
        counts[index] += 1
    return bins + [
        Bin(low, high, count) for low, high, count in zip(edges, edges[1:], counts)
    ]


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
