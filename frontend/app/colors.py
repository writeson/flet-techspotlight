"""The blue (low) to red (high) fill scale for the state polygons.

Nine steps of ColorBrewer's RdYlBu, reversed, with the near-white middle
dropped. Steps are equal widths in log space between the smallest and
largest nonzero values, because state totals span more than 50×. States
with no payments are gray, not the lowest blue.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass

PALETTE: tuple[str, ...] = (
    "#313695",
    "#4575b4",
    "#74add1",
    "#abd9e9",
    "#fee090",
    "#fdae61",
    "#f46d43",
    "#d73027",
    "#a50026",
)
STEPS = len(PALETTE)
NO_DATA_LIGHT = "#bdbdbd"
NO_DATA_DARK = "#424242"
BORDER_LIGHT = "#616161"
BORDER_DARK = "#bdbdbd"
SELECTED_LIGHT = "#000000"
SELECTED_DARK = "#ffffff"


def no_data_color(dark: bool) -> str:
    return NO_DATA_DARK if dark else NO_DATA_LIGHT


@dataclass(frozen=True)
class ColorScale:
    """Log-scale buckets over the current nonzero values."""

    low: float | None
    high: float | None

    @classmethod
    def from_values(cls, values: Iterable[float]) -> ColorScale:
        nonzero = [v for v in values if v > 0]
        if not nonzero:
            return cls(None, None)
        return cls(float(min(nonzero)), float(max(nonzero)))

    def step(self, value: float) -> int | None:
        """1 (lowest) to 9 (highest); ``None`` for no payments."""
        if value <= 0 or self.low is None or self.high is None:
            return None
        if self.high <= self.low:
            return STEPS
        position = (math.log(value) - math.log(self.low)) / (
            math.log(self.high) - math.log(self.low)
        )
        return max(1, min(STEPS, int(position * STEPS) + 1))

    def color(self, value: float, dark: bool = False) -> str:
        step = self.step(value)
        return no_data_color(dark) if step is None else PALETTE[step - 1]

    def edges(self) -> list[float]:
        """The ``STEPS + 1`` boundaries between steps, low to high."""
        if self.low is None or self.high is None:
            return []
        lo, hi = math.log(self.low), math.log(self.high)
        return [math.exp(lo + (hi - lo) * i / STEPS) for i in range(STEPS + 1)]

    def legend(self, metric: str) -> list[tuple[str, str]]:
        """(color, label) per step, e.g. ``("#313695", "1 – 3 payments")``."""
        edges = self.edges()
        if not edges:
            return []
        return [
            (PALETTE[i], format_range(edges[i], edges[i + 1], metric))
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


def format_value(value: float, metric: str) -> str:
    return format_cents(value) if metric == "volume" else format_count(value)


def format_range(low: float, high: float, metric: str) -> str:
    if metric == "volume":
        return f"{format_cents(low)} – {format_cents(high)}"
    return f"{format_count(low)} – {format_count(high)} payments"
