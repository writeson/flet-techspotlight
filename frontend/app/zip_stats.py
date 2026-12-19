"""The zip-code distribution popup: tap a zip code on the map to see how
the zip codes of its state spread for the current metric, as a histogram
with the fitted normal curve over it, and their min, max, mean, median and
standard deviation. ``HeatmapApp`` recomputes it on every refresh while it
is open. The statistics themselves are in ``stats.py``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping

import flet as ft
import flet_charts as fch

from colors import format_value
from models import Metric, ZipActivity
from stats import (
    Summary,
    axis_ticks,
    histogram,
    normal_curve,
    summarize,
    zip_values,
)

HISTOGRAM_COLOR = ft.Colors.PRIMARY
CURVE_COLOR = ft.Colors.ORANGE
MEAN_COLOR = ft.Colors.ON_SURFACE_VARIANT
TAPPED_COLOR = ft.Colors.RED


class ZipStatsSheet:
    """A bottom sheet; ``show`` fills it, ``HeatmapApp`` opens it."""

    def __init__(self, on_dismiss: Callable[[], None] | None = None) -> None:
        self.state: str | None = None
        self.zip: str | None = None
        self._on_dismiss = on_dismiss
        self.title = ft.Text(
            key="zip_stats_title", theme_style=ft.TextThemeStyle.TITLE_MEDIUM
        )
        self.subtitle = ft.Text(key="zip_stats_zip", size=13)
        self.numbers = ft.Row(
            key="zip_stats_numbers", wrap=True, spacing=16, run_spacing=6
        )
        self.empty = ft.Text(
            "No zip codes to measure yet.", key="zip_stats_empty", visible=False
        )
        self.chart = fch.LineChart(
            height=200,
            min_y=0,
            interactive=False,
            left_axis=fch.ChartAxis(label_size=36),
            bottom_axis=fch.ChartAxis(label_size=24),
            horizontal_grid_lines=fch.ChartGridLines(
                color=ft.Colors.with_opacity(0.15, ft.Colors.ON_SURFACE), width=1
            ),
        )
        self.key = ft.Row(
            [
                _swatch(HISTOGRAM_COLOR, "Zip codes"),
                _swatch(CURVE_COLOR, "Normal curve"),
                _swatch(MEAN_COLOR, "Mean"),
                _swatch(TAPPED_COLOR, "This zip code"),
            ],
            wrap=True,
            spacing=14,
        )
        self.note = ft.Text(
            size=11,
            italic=True,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        self.body = ft.Column(
            [
                self.title,
                self.subtitle,
                self.numbers,
                self.empty,
                self.chart,
                self.key,
                self.note,
            ],
            spacing=10,
            tight=True,
        )
        self.control = ft.BottomSheet(
            key="zip_stats",
            show_drag_handle=True,
            draggable=True,
            scrollable=True,
            content=ft.Container(
                content=self.body,
                padding=ft.Padding.only(left=20, right=20, bottom=20),
            ),
            on_dismiss=self._dismissed,
        )

    @property
    def is_open(self) -> bool:
        return self.state is not None

    def _dismissed(self) -> None:
        # Nothing on the page changes: skip the whole-page auto-update.
        ft.context.disable_auto_update()
        self.state = self.zip = None
        if self._on_dismiss is not None:
            self._on_dismiss()

    def show(
        self,
        *,
        zip_code: str,
        state: str,
        state_name: str,
        city: str,
        codes: Iterable[str],
        rows: Mapping[str, ZipActivity],
        metric: Metric,
        per_capita: bool,
    ) -> None:
        """Fill the sheet for the zip codes ``codes`` of ``state``, with
        ``zip_code`` (the one tapped) marked."""
        self.state, self.zip = state, zip_code
        values = zip_values(codes, rows, metric, per_capita)
        summary = summarize(values)
        what = "Volume" if metric == "volume" else "Payments"
        self.title.value = (
            f"{what} per 100k residents by zip code · {state_name}"
            if per_capita
            else f"{what} per zip code · {state_name}"
        )
        row = rows.get(zip_code)
        mine = (
            row.measure(metric, per_capita)
            if row is not None
            else (None if per_capita else 0.0)
        )
        self.subtitle.value = f"{zip_code} · {city}: " + (
            format_value(mine, metric, per_capita)
            if mine is not None
            else "too few residents to rate"
        )
        self.empty.visible = summary is None
        self.chart.visible = self.key.visible = summary is not None
        if summary is None:
            self.numbers.controls = []
            self.note.value = ""
            return
        self.numbers.controls = [
            _number(label, text)
            for label, text in _summary_texts(summary, metric, per_capita)
        ]
        self.note.value = _note(summary, per_capita)
        self._draw(values, summary, mine, metric, per_capita)

    def _draw(
        self,
        values: list[float],
        summary: Summary,
        mine: float | None,
        metric: Metric,
        per_capita: bool,
    ) -> None:
        bins = histogram(values)
        low, high = bins[0].low, bins[-1].high
        width = bins[0].high - bins[0].low
        curve = normal_curve(summary, low, high, width)
        top = max(
            max(b.count for b in bins),
            max((y for _, y in curve), default=0),
        )
        # fl_chart draws a custom axis label only on one of its ticks,
        # which fall on multiples of the label spacing (``axis_ticks``).
        # Every value is a count, volume or rate, so the x axis starts at 0.
        y_step, y_ticks = axis_ticks(top * 1.08, whole=True)
        top_y = y_ticks[-1]
        x_step, x_ticks = axis_ticks(high, whole=not per_capita)
        outline: list[tuple[float, float]] = [(low, 0)]
        for b in bins:
            outline += [(b.low, b.count), (b.high, b.count)]
        outline.append((high, 0))
        series = [
            fch.LineChartData(
                points=_points(outline),
                color=HISTOGRAM_COLOR,
                stroke_width=1.5,
                below_line_bgcolor=ft.Colors.with_opacity(0.25, HISTOGRAM_COLOR),
            ),
            _vertical(summary.mean, top_y, MEAN_COLOR),
        ]
        if curve:
            series.insert(
                1,
                fch.LineChartData(
                    points=_points(curve), color=CURVE_COLOR, stroke_width=2.5
                ),
            )
        if mine is not None:
            series.append(_vertical(mine, top_y, TAPPED_COLOR, dashed=False))
        self.chart.data_series = series
        self.chart.min_x, self.chart.max_x = 0, x_ticks[-1]
        self.chart.max_y = top_y
        self.chart.horizontal_grid_lines = fch.ChartGridLines(
            interval=y_step,
            color=ft.Colors.with_opacity(0.15, ft.Colors.ON_SURFACE),
            width=1,
        )
        self.chart.left_axis = fch.ChartAxis(
            label_size=36,
            label_spacing=y_step,
            labels=[
                fch.ChartAxisLabel(value=v, label=ft.Text(f"{v:,.0f}", size=10))
                for v in y_ticks
            ],
        )
        self.chart.bottom_axis = fch.ChartAxis(
            label_size=24,
            label_spacing=x_step,
            labels=[
                fch.ChartAxisLabel(
                    value=v,
                    label=ft.Text(format_value(v, metric, per_capita), size=10),
                )
                for v in x_ticks
            ],
        )


def _summary_texts(
    summary: Summary, metric: Metric, per_capita: bool
) -> list[tuple[str, str]]:
    def fmt(value: float) -> str:
        return format_value(value, metric, per_capita)

    return [
        ("Zip codes", f"{summary.count:,}"),
        ("Min", fmt(summary.minimum)),
        ("Max", fmt(summary.maximum)),
        ("Mean", fmt(summary.mean)),
        ("Median", fmt(summary.median)),
        ("Std dev", fmt(summary.std)),
    ]


def _note(summary: Summary, per_capita: bool) -> str:
    left = (
        "Zip codes with too few residents to rate are left out. "
        if per_capita
        else "Zip codes without payments count as 0. "
    )
    if summary.std > 0 and summary.mean - summary.median > 0.25 * summary.std:
        return left + (
            "The values are skewed (mean well above the median): a few busy "
            "zip codes, many quiet ones, so the normal curve fits loosely."
        )
    return left + "The normal curve uses the mean and standard deviation above."


def _number(label: str, value: str) -> ft.Control:
    return ft.Column(
        [
            ft.Text(label, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
            ft.Text(value, size=15, weight=ft.FontWeight.W_600),
        ],
        spacing=0,
        tight=True,
    )


def _swatch(color: ft.ColorValue, label: str) -> ft.Control:
    return ft.Row(
        [
            ft.Container(width=14, height=4, bgcolor=color, border_radius=2),
            ft.Text(label, size=11),
        ],
        spacing=4,
        tight=True,
    )


def _points(xy: Iterable[tuple[float, float]]) -> list[fch.LineChartDataPoint]:
    return [fch.LineChartDataPoint(x=x, y=y) for x, y in xy]


def _vertical(
    x: float, top: float, color: ft.ColorValue, *, dashed: bool = True
) -> fch.LineChartData:
    return fch.LineChartData(
        points=_points([(x, 0), (x, top)]),
        color=color,
        stroke_width=2,
        dash_pattern=[5, 4] if dashed else None,
    )
