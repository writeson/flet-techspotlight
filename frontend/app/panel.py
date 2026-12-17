"""The side panel: filters, KPI tiles, the per-minute chart and top lists."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

import flet as ft
import flet_charts as fch

from colors import ColorScale, format_value
from geometry import StateShape
from models import Dashboard, Metric

ALL = "all"
WINDOW_LABELS = {300: "5m", 900: "15m", 3600: "1h"}
TOP_STATES = 8


def kpi_money(cents: int) -> str:
    dollars = cents / 100
    if dollars >= 1e6:
        return f"${dollars / 1e6:.2f}M"
    if dollars >= 1e4:
        return f"${dollars / 1e3:.1f}k"
    return f"${dollars:,.2f}"


def _section(title: str, *controls: ft.Control) -> ft.Control:
    return ft.Column(
        [ft.Text(title, theme_style=ft.TextThemeStyle.TITLE_SMALL), *controls],
        spacing=8,
    )


class Panel:
    def __init__(
        self,
        shapes: tuple[StateShape, ...],
        *,
        on_state: Callable[[str | None], None],
        on_metric: Callable[[Metric], None],
        on_window: Callable[[int], None],
        on_aspen: Callable[[bool], None],
        window: int,
    ) -> None:
        self.names = {shape.abbr: shape.name for shape in shapes}
        self.state_filter = ft.Dropdown(
            key="state_filter",
            label="State",
            value=ALL,
            expand=True,
            options=[ft.DropdownOption(key=ALL, text="All states")]
            + [
                ft.DropdownOption(key=shape.abbr, text=f"{shape.name} ({shape.abbr})")
                for shape in sorted(shapes, key=lambda s: s.name)
            ],
            on_select=lambda e: on_state(
                None if e.control.value in (None, "", ALL) else e.control.value
            ),
        )
        self.metric = ft.SegmentedButton(
            key="metric",
            selected=["count"],
            segments=[
                ft.Segment(value="count", label="Count"),
                ft.Segment(value="volume", label="$ Volume"),
            ],
            on_change=lambda e: on_metric(e.control.selected[0]),
        )
        self.window = ft.SegmentedButton(
            key="window",
            selected=[str(window)],
            segments=[
                ft.Segment(value=str(seconds), label=label)
                for seconds, label in WINDOW_LABELS.items()
            ],
            on_change=lambda e: on_window(int(e.control.selected[0])),
        )
        self.aspen = ft.Switch(
            key="aspen_only",
            label="Aspen Dental only (merchant list)",
            value=False,
            on_change=lambda e: on_aspen(bool(e.control.value)),
        )

        self.kpi_title = ft.Text(
            "United States", key="kpi_title", theme_style=ft.TextThemeStyle.TITLE_MEDIUM
        )
        self.kpi_count = ft.Text(
            "–", key="kpi_count", theme_style=ft.TextThemeStyle.HEADLINE_SMALL
        )
        self.kpi_volume = ft.Text("–", key="kpi_volume", size=16)
        self.kpi_rate = ft.Text("–", key="kpi_rate", size=16)

        self.line = fch.LineChart(
            height=160,
            min_y=0,
            interactive=True,
            left_axis=fch.ChartAxis(label_size=44),
            bottom_axis=fch.ChartAxis(label_size=24),
            horizontal_grid_lines=fch.ChartGridLines(
                color=ft.Colors.with_opacity(0.15, ft.Colors.ON_SURFACE), width=1
            ),
        )
        self.bars = fch.BarChart(
            height=180,
            interactive=True,
            left_axis=fch.ChartAxis(label_size=44),
            bottom_axis=fch.ChartAxis(label_size=24),
        )
        self.top_states_title = ft.Text(
            "Top states", theme_style=ft.TextThemeStyle.TITLE_SMALL
        )
        self.merchants_title = ft.Text(
            "Top merchants", theme_style=ft.TextThemeStyle.TITLE_SMALL
        )
        self.merchants = ft.Column(key="top_merchants", spacing=4)

        self.control = ft.Column(
            [
                ft.Row([self.state_filter]),
                _section("Metric", self.metric),
                _section("Window", self.window),
                self.aspen,
                ft.Divider(),
                ft.Column(
                    [self.kpi_title, self.kpi_count, self.kpi_volume, self.kpi_rate],
                    spacing=2,
                ),
                ft.Divider(),
                _section("Last 60 minutes", self.line),
                ft.Divider(),
                ft.Column([self.top_states_title, self.bars], spacing=8),
                ft.Divider(),
                ft.Column([self.merchants_title, self.merchants], spacing=8),
            ],
            spacing=12,
        )

    def set_selected(self, abbr: str | None) -> None:
        self.state_filter.value = abbr or ALL

    def set_metric(self, metric: Metric) -> None:
        self.metric.selected = [metric]

    def show(
        self,
        board: Dashboard,
        *,
        metric: Metric,
        selected: str | None,
        scale: ColorScale,
        brand: str | None,
    ) -> None:
        name = self.names.get(selected or "", "United States")
        self.kpi_title.value = name
        self.kpi_count.value = f"{board.kpis.count:,} payments"
        self.kpi_volume.value = f"{kpi_money(board.kpis.sum_cents)} volume"
        self.kpi_rate.value = f"{board.kpis.per_second:,.1f} payments/s"
        self._show_line(board, metric)
        self._show_bars(board, metric, selected, scale)
        self._show_merchants(board, metric, selected, brand)

    def _show_line(self, board: Dashboard, metric: Metric) -> None:
        values = [p.value(metric) for p in board.timeseries]
        top = max(values, default=0)
        self.line.max_y = max(top * 1.15, 1)
        self.line.min_x = 0
        self.line.max_x = max(len(values) - 1, 1)
        self.line.data_series = [
            fch.LineChartData(
                points=[
                    fch.LineChartDataPoint(
                        x=i,
                        y=v,
                        tooltip=f"{datetime.fromtimestamp(p.minute):%H:%M} · "
                        f"{format_value(v, metric)}",
                    )
                    for i, (p, v) in enumerate(zip(board.timeseries, values))
                ],
                color=ft.Colors.PRIMARY,
                stroke_width=2,
                curved=True,
                prevent_curve_over_shooting=True,
                below_line_bgcolor=ft.Colors.with_opacity(0.15, ft.Colors.PRIMARY),
            )
        ]
        self.line.left_axis = fch.ChartAxis(
            label_size=44,
            labels=[
                fch.ChartAxisLabel(
                    value=v, label=ft.Text(format_value(v, metric), size=10)
                )
                for v in (0, top / 2, top)
                if top
            ],
        )
        self.line.bottom_axis = fch.ChartAxis(
            label_size=24,
            labels=[
                fch.ChartAxisLabel(
                    value=i,
                    label=ft.Text(
                        f"{datetime.fromtimestamp(board.timeseries[i].minute):%H:%M}",
                        size=10,
                    ),
                )
                for i in range(0, len(board.timeseries), 15)
            ],
        )

    def _show_bars(
        self, board: Dashboard, metric: Metric, selected: str | None, scale: ColorScale
    ) -> None:
        ranked = sorted(board.states, key=lambda s: s.value(metric), reverse=True)
        top = ranked[:TOP_STATES]
        if selected and selected not in {s.state for s in top}:
            top = top + [s for s in ranked if s.state == selected]
        self.top_states_title.value = (
            f"Top states by {'payments' if metric == 'count' else 'volume'}"
        )
        peak = max((s.value(metric) for s in top), default=0)
        self.bars.max_y = max(peak * 1.1, 1)
        self.bars.groups = [
            fch.BarChartGroup(
                x=i,
                rods=[
                    fch.BarChartRod(
                        to_y=s.value(metric),
                        width=16,
                        color=scale.color(s.value(metric)),
                        border_radius=3,
                        border_side=ft.BorderSide(2, ft.Colors.ON_SURFACE)
                        if s.state == selected
                        else None,
                        tooltip=f"{self.names.get(s.state, s.state)}: "
                        f"{format_value(s.value(metric), metric)}",
                    )
                ],
            )
            for i, s in enumerate(top)
        ]
        self.bars.bottom_axis = fch.ChartAxis(
            label_size=24,
            labels=[
                fch.ChartAxisLabel(value=i, label=ft.Text(s.state, size=10))
                for i, s in enumerate(top)
            ],
        )
        self.bars.left_axis = fch.ChartAxis(
            label_size=44,
            labels=[
                fch.ChartAxisLabel(
                    value=v, label=ft.Text(format_value(v, metric), size=10)
                )
                for v in (0, peak / 2, peak)
                if peak
            ],
        )

    def _show_merchants(
        self, board: Dashboard, metric: Metric, selected: str | None, brand: str | None
    ) -> None:
        where = self.names.get(selected or "", "the US")
        kind = f"{brand} offices" if brand else "merchants"
        self.merchants_title.value = f"Top {kind} in {where}"
        if not board.top_merchants:
            self.merchants.controls = [
                ft.Text("No payments in this window.", italic=True, size=12)
            ]
            return
        self.merchants.controls = [
            ft.ListTile(
                dense=True,
                content_padding=ft.Padding.symmetric(horizontal=4),
                leading=ft.Text(f"{rank}.", width=24),
                title=ft.Text(m.name, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                subtitle=ft.Text(f"{m.specialty} · {m.city}, {m.state}", size=12),
                trailing=ft.Text(
                    format_value(m.value(metric), metric)
                    if metric == "volume"
                    else f"{m.count:,}",
                    weight=ft.FontWeight.W_600,
                ),
            )
            for rank, m in enumerate(board.top_merchants, start=1)
        ]
