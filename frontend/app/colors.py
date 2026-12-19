"""The light-yellow (low) to dark-red (high) fill scale for the map.

The nine steps of ColorBrewer's YlOrRd, in its own order. Steps are equal
widths in log space between the smallest and largest nonzero values,
because state totals span more than 50×. States with no payments are
gray, not the lowest yellow.

Per-capita scales cap the top at the 99th percentile, so a few outlier
zip codes don't squeeze everything else into the bottom steps; values
above the cap take the top color.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass

PALETTE: tuple[str, ...] = (
    "#ffffcc",
    "#ffeda0",
    "#fed976",
    "#feb24c",
    "#fd8d3c",
    "#fc4e2a",
    "#e31a1c",
    "#bd0026",
    "#800026",
)
STEPS = len(PALETTE)
NO_DATA_LIGHT = "#bdbdbd"
NO_DATA_DARK = "#424242"
BORDER_LIGHT = "#616161"
BORDER_DARK = "#bdbdbd"
SELECTED_LIGHT = "#000000"
SELECTED_DARK = "#ffffff"
#: The selected state's fill under its zip codes: wherever no zip code is
#: colored (no payments, or no merchants) the state shows this instead of
#: its own faded color. Black in dark mode, where white would glare.
SELECTED_BACKDROP_LIGHT = "#ffffff"
SELECTED_BACKDROP_DARK = "#000000"


def no_data_color(dark: bool) -> str:
    return NO_DATA_DARK if dark else NO_DATA_LIGHT


def selected_backdrop(dark: bool) -> str:
    return SELECTED_BACKDROP_DARK if dark else SELECTED_BACKDROP_LIGHT


def _luminance(color: str) -> float:
    """WCAG relative luminance of a ``#rrggbb`` color, 0 (black) to 1."""
    channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (
        c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels
    )
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def needs_white_text(fill: str) -> bool:
    """Whether white text contrasts better than black on ``fill``."""
    luminance = _luminance(fill)
    return 1.05 / (luminance + 0.05) > (luminance + 0.05) / 0.05


#: Where per-capita scales top out.
CAP_QUANTILE = 0.99


@dataclass(frozen=True)
class ColorScale:
    """Log-scale buckets over the current nonzero values."""

    low: float | None
    high: float | None
    #: True when ``high`` is a percentile cap below the largest value.
    capped: bool = False

    @classmethod
    def from_values(
        cls, values: Iterable[float | None], cap_quantile: float | None = None
    ) -> ColorScale:
        """Span the nonzero values; ``None`` (no rate) and zero are skipped.

        :param cap_quantile: Top the scale at this quantile (nearest rank),
            e.g. 0.99, instead of at the largest value.
        """
        nonzero = sorted(v for v in values if v is not None and v > 0)
        if not nonzero:
            return cls(None, None)
        high = nonzero[-1]
        if cap_quantile is not None:
            rank = max(0, math.ceil(cap_quantile * len(nonzero)) - 1)
            high = nonzero[rank]
        return cls(float(nonzero[0]), float(high), capped=high < nonzero[-1])

    def step(self, value: float | None) -> int | None:
        """1 (lowest) to 9 (highest); ``None`` for no payments or no rate."""
        if value is None or value <= 0 or self.low is None or self.high is None:
            return None
        if self.high <= self.low:
            return STEPS
        position = (math.log(value) - math.log(self.low)) / (
            math.log(self.high) - math.log(self.low)
        )
        return max(1, min(STEPS, int(position * STEPS) + 1))

    def color(self, value: float | None, dark: bool = False) -> str:
        step = self.step(value)
        return no_data_color(dark) if step is None else PALETTE[step - 1]

    def edges(self) -> list[float]:
        """The ``STEPS + 1`` boundaries between steps, low to high."""
        if self.low is None or self.high is None:
            return []
        lo, hi = math.log(self.low), math.log(self.high)
        return [math.exp(lo + (hi - lo) * i / STEPS) for i in range(STEPS + 1)]

    def legend(self, metric: str, per_capita: bool = False) -> list[tuple[str, str]]:
        """(color, label) per step, e.g. ``("#ffffcc", "1 – 3 payments")``."""
        edges = self.edges()
        if not edges:
            return []
        return [
            (PALETTE[i], format_range(edges[i], edges[i + 1], metric, per_capita))
            for i in range(STEPS)
        ]


def format_count(value: float) -> str:
    """Compact counts: 950, 12.3k, 1.2M."""
    for size, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if value >= size:
            text = f"{value / size:.1f}".rstrip("0").rstrip(".")
            return f"{text}{suffix}"
    return f"{value:.0f}"


def format_cents(cents: float) -> str:
    """Compact dollars from cents: $950, $12.3k, $6.5M."""
    return "$" + format_count(cents / 100)


def format_rate(value: float) -> str:
    """Per-capita rates keep a decimal when small: 0.42, 4.2, 42, 4.2k
    (and 0, not 0.00)."""
    if value == 0:
        return "0"
    if value < 1:
        return f"{value:.2f}"
    if value < 10:
        return f"{value:.1f}"
    return format_count(value)


def format_value(value: float, metric: str, per_capita: bool = False) -> str:
    if per_capita:
        rate = format_rate(value / 100 if metric == "volume" else value)
        return f"${rate}" if metric == "volume" else rate
    return format_cents(value) if metric == "volume" else format_count(value)


def format_range(low: float, high: float, metric: str, per_capita: bool = False) -> str:
    low_text = format_value(low, metric, per_capita)
    high_text = format_value(high, metric, per_capita)
    if per_capita:
        return f"{low_text} – {high_text} per 100k residents"
    if metric == "volume":
        return f"{low_text} – {high_text}"
    return f"{low_text} – {high_text} payments"
