"""The map: state polygons colored blue (low) to red (high).

One ``PolygonMarker`` per state part sits in the state layer; refreshing
changes only the fill colors that changed. A second layer draws the
selected state's outline on top, so neighbors never cover it. Overlays on
the map hold the legend, the hover card (desktop and web) and the AK / HI /
US camera chips.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import flet as ft
import flet_map as fm

from colors import (
    BORDER_DARK,
    BORDER_LIGHT,
    PALETTE,
    SELECTED_DARK,
    SELECTED_LIGHT,
    ColorScale,
    format_value,
    no_data_color,
)
from geometry import CONTIGUOUS_US, StateShape, camera_for_bbox, find_state_at
from models import Metric, StateActivity

#: Steps dark enough to need a white label.
_DARK_STEPS = {PALETTE[0], PALETTE[1], PALETTE[7], PALETTE[8]}
JUMPS: dict[str, tuple[float, float, float, float]] = {
    "AK": (-179.2, 51.2, -129.9, 71.4),
    "HI": (-160.3, 18.9, -154.8, 22.3),
    "US": CONTIGUOUS_US,
}


def _point(lon: float, lat: float) -> fm.MapLatitudeLongitude:
    return fm.MapLatitudeLongitude(latitude=lat, longitude=lon)


def _bounds(bbox: tuple[float, float, float, float]) -> fm.MapLatitudeLongitudeBounds:
    west, south, east, north = bbox
    return fm.MapLatitudeLongitudeBounds(_point(west, north), _point(east, south))


class HeatmapView:
    def __init__(
        self,
        shapes: tuple[StateShape, ...],
        *,
        on_select: Callable[[str | None], None],
        dark: bool = False,
    ) -> None:
        self.shapes = shapes
        self.by_abbr = {shape.abbr: shape for shape in shapes}
        self._on_select = on_select
        self.dark = dark
        self.metric: Metric = "count"
        self.scale = ColorScale(None, None)
        self.activity: dict[str, StateActivity] = {}
        self.selected: str | None = None
        self.size = (800.0, 500.0)
        self._hovered: str | None = None
        self._coordinates: dict[str, list[list[fm.MapLatitudeLongitude]]] = {}
        self._markers: dict[str, list[fm.PolygonMarker]] = {}
        self.fills: dict[str, str] = {}

        polygons: list[fm.PolygonMarker] = []
        for shape in shapes:
            rings = [[_point(lon, lat) for lon, lat in ring] for ring in shape.polygons]
            self._coordinates[shape.abbr] = rings
            markers = [
                fm.PolygonMarker(
                    coordinates=ring,
                    color=no_data_color(dark),
                    border_color=self._border(),
                    border_stroke_width=0.8,
                    label=shape.abbr if index == 0 else None,
                    label_text_style=ft.TextStyle(
                        size=10, weight=ft.FontWeight.W_600, color=ft.Colors.BLACK
                    ),
                )
                for index, ring in enumerate(rings)
            ]
            self._markers[shape.abbr] = markers
            self.fills[shape.abbr] = no_data_color(dark)
            polygons.extend(markers)

        self.state_layer = fm.PolygonLayer(polygons=polygons, polygon_labels=True)
        self.selection_layer = fm.PolygonLayer(polygons=[], polygon_labels=False)
        self.map = fm.Map(
            key="map",
            expand=True,
            layers=[self.state_layer, self.selection_layer],
            initial_camera_fit=fm.CameraFit(
                bounds=_bounds(CONTIGUOUS_US), padding=ft.Padding.all(16)
            ),
            min_zoom=1.5,
            max_zoom=9,
            bgcolor=ft.Colors.TRANSPARENT,
            interaction_configuration=fm.InteractionConfiguration(
                flags=fm.InteractionFlag.ALL & ~fm.InteractionFlag.ROTATE
            ),
            on_tap=self._tap,
            on_hover=self._hover,
            on_size_change=self._resized,
        )

        self.hover_name = ft.Text(weight=ft.FontWeight.BOLD)
        self.hover_numbers = ft.Text(size=12)
        self.hover_card = ft.Container(
            key="hover_info",
            visible=False,
            left=12,
            top=12,
            padding=ft.Padding.symmetric(horizontal=12, vertical=8),
            border_radius=8,
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGHEST,
            content=ft.Column([self.hover_name, self.hover_numbers], spacing=2),
        )

        self.legend_swatches = ft.Row(spacing=0)
        self.no_data_swatch = ft.Container(
            width=14, height=14, bgcolor=no_data_color(dark), tooltip="No payments"
        )
        self.legend_range = ft.Text("", key="legend_units", size=12)
        self.legend = ft.Container(
            left=12,
            bottom=12,
            padding=ft.Padding.symmetric(horizontal=10, vertical=8),
            border_radius=8,
            bgcolor=ft.Colors.with_opacity(0.9, ft.Colors.SURFACE_CONTAINER_HIGH),
            content=ft.Column(
                [
                    ft.Row(
                        [
                            ft.Text("low", size=11),
                            self.legend_swatches,
                            ft.Text("high", size=11),
                            self.no_data_swatch,
                            ft.Text("none", size=11),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.legend_range,
                ],
                spacing=4,
            ),
        )

        self.jumps = ft.Row(
            [
                ft.FilledTonalButton(
                    content=label,
                    key=f"jump_{label}",
                    height=48,
                    tooltip="Contiguous US" if label == "US" else None,
                    on_click=lambda _e, label=label: self._jump(label),
                )
                for label in JUMPS
            ],
            right=12,
            bottom=12,
            spacing=8,
        )
        self.control = ft.Stack(
            [self.map, self.hover_card, self.legend, self.jumps], expand=True
        )

    # --- colors ----------------------------------------------------------

    def _border(self) -> str:
        return BORDER_DARK if self.dark else BORDER_LIGHT

    def set_data(self, activity: dict[str, StateActivity], metric: Metric) -> None:
        """Recolor the states; the scale always spans every state."""
        self.activity = activity
        self.metric = metric
        self.scale = ColorScale.from_values(a.value(metric) for a in activity.values())
        for abbr, markers in self._markers.items():
            row = activity.get(abbr)
            fill = self.scale.color(row.value(metric) if row else 0, self.dark)
            if fill == self.fills[abbr]:
                continue
            self.fills[abbr] = fill
            label = ft.Colors.WHITE if fill in _DARK_STEPS else ft.Colors.BLACK
            for marker in markers:
                marker.color = fill
                if marker.label_text_style is not None:
                    marker.label_text_style = ft.TextStyle(
                        size=10, weight=ft.FontWeight.W_600, color=label
                    )
        self._update_legend()
        if self._hovered:
            self._show_hover(self._hovered)

    def _update_legend(self) -> None:
        stops = self.scale.legend(self.metric)
        self.legend_swatches.controls = [
            ft.Container(width=18, height=14, bgcolor=color, tooltip=label)
            for color, label in stops
        ] or [ft.Container(width=18, height=14, bgcolor=c) for c in PALETTE]
        if self.scale.low is None or self.scale.high is None:
            self.legend_range.value = "No payments in this window"
        else:
            low = format_value(self.scale.low, self.metric)
            high = format_value(self.scale.high, self.metric)
            unit = " payments" if self.metric == "count" else ""
            self.legend_range.value = f"{low} – {high}{unit} per state"

    def set_dark(self, dark: bool) -> None:
        self.dark = dark
        border = self._border()
        for markers in self._markers.values():
            for marker in markers:
                marker.border_color = border
        self.no_data_swatch.bgcolor = no_data_color(dark)
        self.fills = {abbr: "" for abbr in self.fills}  # force a recolor
        self.set_data(self.activity, self.metric)
        self.set_selected(self.selected)

    # --- selection and camera --------------------------------------------

    def set_selected(self, abbr: str | None) -> None:
        self.selected = abbr
        color = SELECTED_DARK if self.dark else SELECTED_LIGHT
        self.selection_layer.polygons = [
            fm.PolygonMarker(
                coordinates=ring,
                color=ft.Colors.TRANSPARENT,
                border_color=color,
                border_stroke_width=4,
            )
            for ring in (self._coordinates.get(abbr, []) if abbr else [])
        ]

    async def fit(self, bbox: tuple[float, float, float, float]) -> None:
        lat, lon, zoom = camera_for_bbox(bbox, *self.size)
        await self.map.move_to(destination=_point(lon, lat), zoom=zoom)

    async def fit_selection(self) -> None:
        shape = self.by_abbr.get(self.selected or "")
        await self.fit(shape.bbox if shape else CONTIGUOUS_US)

    def _jump(self, label: str) -> None:
        asyncio.create_task(self.fit(JUMPS[label]))

    # --- events ----------------------------------------------------------

    def _resized(self, e: ft.LayoutSizeChangeEvent) -> None:
        if e.width and e.height:
            self.size = (e.width, e.height)

    def _tap(self, e: fm.MapTapEvent) -> None:
        shape = find_state_at(
            e.coordinates.longitude, e.coordinates.latitude, self.shapes
        )
        self._on_select(shape.abbr if shape else None)

    def _hover(self, e: fm.MapHoverEvent) -> None:
        shape = find_state_at(
            e.coordinates.longitude, e.coordinates.latitude, self.shapes
        )
        abbr = shape.abbr if shape else None
        if abbr == self._hovered:
            return
        self._hovered = abbr
        if abbr is None:
            self.hover_card.visible = False
        else:
            self._show_hover(abbr)
        self.hover_card.update()

    def _show_hover(self, abbr: str) -> None:
        row = self.activity.get(abbr)
        count = row.count if row else 0
        cents = row.sum_cents if row else 0
        self.hover_name.value = self.by_abbr[abbr].name
        self.hover_numbers.value = (
            f"{count:,} payments · {format_value(cents, 'volume')}"
        )
        self.hover_card.visible = True
