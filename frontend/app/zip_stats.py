"""The details popup: right-click (or long-press) an area on the map to see
where it stands among its peers for the current metric (its rank and the
share it beats), their median, middle half, maximum and share with no
payments, and a bar chart of how many fall in each log-scale bin, with its
bar and the median's marked. A zip code is compared with the zip codes of
its state; a 3-digit zip area with every 3-digit area in the country.
``HeatmapApp`` recomputes it on every refresh while it is open. The
statistics themselves are in ``stats.py``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping

import flet as ft
import flet_charts as fch

from colors import format_value
from models import Metric
from stats import (
    Bin,
    Measured,
    Summary,
    axis_ticks,
    log_bins,
    standing,
    summarize,
    zip_values,
)

BAR_COLOR = ft.Colors.PRIMARY
TAPPED_COLOR = ft.Colors.RED
MEDIAN_BORDER = ft.Colors.ON_SURFACE


class ZipStatsSheet:
    """A bottom sheet; ``show`` fills it, ``HeatmapApp`` opens it."""

    def __init__(self, on_dismiss: Callable[[], None] | None = None) -> None:
        #: ("zip", "11226") or ("prefix", "112") while open.
        self.area: tuple[str, str] | None = None
        self._on_dismiss = on_dismiss
        self.title = ft.Text(
            key="zip_stats_title", theme_style=ft.TextThemeStyle.TITLE_MEDIUM
        )
        self.subtitle = ft.Text(key="zip_stats_zip", size=13)
        self.standing = ft.Text(
            key="zip_stats_standing", size=14, weight=ft.FontWeight.W_600
        )
        self.numbers = ft.Row(
            key="zip_stats_numbers", wrap=True, spacing=16, run_spacing=6
        )
        self.empty = ft.Text("", key="zip_stats_empty", visible=False)
        self.chart = fch.BarChart(
            height=200,
            interactive=True,
            left_axis=fch.ChartAxis(label_size=36),
            bottom_axis=fch.ChartAxis(label_size=24),
        )
        self.key = ft.Row(wrap=True, spacing=14)
        self.note = ft.Text(size=11, italic=True, color=ft.Colors.ON_SURFACE_VARIANT)
        self.body = ft.Column(
            [
                self.title,
                self.subtitle,
                self.standing,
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
        return self.area is not None

    def _dismissed(self) -> None:
        # Nothing on the page changes: skip the whole-page auto-update.
        ft.context.disable_auto_update()
        self.area = None
        if self._on_dismiss is not None:
            self._on_dismiss()

    def show(
        self,
        *,
        kind: str,
        code: str,
        name: str,
        group: str,
        group_possessive: str,
        noun: str,
        codes: Iterable[str],
        rows: Mapping[str, Measured],
        metric: Metric,
        per_capita: bool,
    ) -> None:
        """Fill the sheet for the areas ``codes``, with ``code`` (the one
        clicked) marked.

        :param kind: ``"zip"`` or ``"prefix"``: what ``code`` is.
        :param name: The clicked area, e.g. ``"11226 · Brooklyn"``.
        :param group: Where its peers are, e.g. ``"Colorado"``.
        :param group_possessive: e.g. ``"Colorado's"`` or ``"the country's"``.
        :param noun: What the areas are, singular, e.g. ``"zip code"``.
        """
        self.area = (kind, code)
        nouns = f"{noun}s"
        values = zip_values(codes, rows, metric, per_capita)
        summary = summarize(values)
        what = "Volume" if metric == "volume" else "Payments"
        self.title.value = (
            f"{what} per 100k residents by {noun} · {group}"
            if per_capita
            else f"{what} per {noun} · {group}"
        )
        row = rows.get(code)
        mine = (
            row.measure(metric, per_capita)
            if row is not None
            else (None if per_capita else 0.0)
        )
        self.subtitle.value = f"{name}: " + (
            format_value(mine, metric, per_capita)
            if mine is not None
            else "too few residents to rate"
        )
        self.standing.value = _standing_text(values, mine, group_possessive, nouns)
        self.standing.visible = bool(self.standing.value)
        self.empty.value = f"No {nouns} to measure yet."
        self.empty.visible = summary is None
        self.chart.visible = self.key.visible = summary is not None
        if summary is None:
            self.numbers.controls = []
            self.note.value = ""
            return
        self.numbers.controls = [
            _number(label, text)
            for label, text in _summary_texts(summary, metric, per_capita, nouns)
        ]
        self.key.controls = [
            _swatch(nouns.capitalize(), BAR_COLOR),
            _swatch(f"This {noun}'s bar", TAPPED_COLOR),
            _swatch("The median's bar", None),
        ]
        self.note.value = _note(per_capita, nouns)
        self._draw(values, summary, mine, metric, per_capita, noun)

    def _draw(
        self,
        values: list[float],
        summary: Summary,
        mine: float | None,
        metric: Metric,
        per_capita: bool,
        noun: str,
    ) -> None:
        # Counts are whole; volumes (cents) and rates aren't.
        whole = metric == "count" and not per_capita
        bins = log_bins(values, whole=whole)
        top = max(b.count for b in bins)
        # fl_chart draws a custom axis label only on one of its ticks,
        # which fall on multiples of the label spacing (``axis_ticks``).
        step, ticks = axis_ticks(top * 1.08, whole=True)
        width = max(8.0, min(28.0, 300 / len(bins)))
        self.chart.max_y = ticks[-1]
        self.chart.groups = [
            fch.BarChartGroup(
                x=i,
                rods=[
                    fch.BarChartRod(
                        to_y=b.count,
                        width=width,
                        color=TAPPED_COLOR
                        if mine is not None and b.holds(mine)
                        else BAR_COLOR,
                        border_radius=2,
                        border_side=ft.BorderSide(2, MEDIAN_BORDER)
                        if b.holds(summary.median)
                        else None,
                        tooltip=f"{_range_text(b, metric, per_capita, whole)}: "
                        f"{b.count:,} {noun}{'' if b.count == 1 else 's'}",
                    )
                ],
            )
            for i, b in enumerate(bins)
        ]
        self.chart.horizontal_grid_lines = fch.ChartGridLines(
            interval=step,
            color=ft.Colors.with_opacity(0.15, ft.Colors.ON_SURFACE),
            width=1,
        )
        self.chart.left_axis = fch.ChartAxis(
            label_size=36,
            label_spacing=step,
            labels=[
                fch.ChartAxisLabel(value=v, label=ft.Text(f"{v:,.0f}", size=10))
                for v in ticks
            ],
        )
        # Each bar is labeled with its lower edge (its tooltip has the
        # range): ranges don't fit under narrow bars.
        self.chart.bottom_axis = fch.ChartAxis(
            label_size=24,
            labels=[
                fch.ChartAxisLabel(
                    value=i,
                    label=ft.Text(
                        "none"
                        if b.is_zero
                        else format_value(b.low, metric, per_capita),
                        size=9,
                    ),
                )
                for i, b in enumerate(bins)
            ],
        )


def _standing_text(
    values: list[float], mine: float | None, group_possessive: str, nouns: str
) -> str:
    if mine is None or not values:
        return ""
    if mine == 0:
        zeros = sum(1 for v in values if v == 0)
        return (
            f"No payments, like {zeros:,} of {group_possessive} "
            f"{len(values):,} {nouns}"
        )
    where = standing(values, mine)
    return (
        f"Busier than {round(where.below_share * 100)}% of {group_possessive} "
        f"{nouns} · #{where.rank:,} of {where.count:,}"
    )


def _summary_texts(
    summary: Summary, metric: Metric, per_capita: bool, nouns: str
) -> list[tuple[str, str]]:
    def fmt(value: float) -> str:
        return format_value(value, metric, per_capita)

    return [
        (nouns.capitalize(), f"{summary.count:,}"),
        ("Median", fmt(summary.median)),
        (
            "Middle half",
            f"{fmt(summary.lower_quartile)}–{fmt(summary.upper_quartile)}",
        ),
        ("Max", fmt(summary.maximum)),
        ("No payments", f"{round(summary.zero_share * 100)}%"),
    ]


def _range_text(b: Bin, metric: Metric, per_capita: bool, whole: bool) -> str:
    if b.is_zero:
        return "No payments"
    if whole:  # whole counts: [2, 5) is 2-4
        low, high = int(b.low), int(b.high) - 1
        text = f"{low:,}" if low == high else f"{low:,}–{high:,}"
        return f"{text} payment{'' if high == 1 else 's'}"
    low = format_value(b.low, metric, per_capita)
    high = format_value(b.high, metric, per_capita)
    return f"{low} to under {high}"


def _note(per_capita: bool, nouns: str) -> str:
    left = (
        f"{nouns.capitalize()} with too few residents to rate are left out. "
        if per_capita
        else f"{nouns.capitalize()} without payments count as 0. "
    )
    return left + (
        f"Bars widen 1-2-5-10 to the right (a log scale), so the many quiet "
        f"{nouns} and the few busy ones both fit; each runs from its label to "
        "the next. Tap or hover a bar for its range."
    )


def _number(label: str, value: str) -> ft.Control:
    return ft.Column(
        [
            ft.Text(label, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
            ft.Text(value, size=15, weight=ft.FontWeight.W_600),
        ],
        spacing=0,
        tight=True,
    )


def _swatch(label: str, color: ft.ColorValue | None) -> ft.Control:
    """A small bar: filled, or outlined like the median's bar."""
    box = ft.Container(
        width=12,
        height=12,
        border_radius=2,
        bgcolor=color,
        border=None if color else ft.Border.all(2, MEDIAN_BORDER),
    )
    return ft.Row([box, ft.Text(label, size=11)], spacing=4, tight=True)
