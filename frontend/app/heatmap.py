"""The map: state or zip-code polygons colored light yellow (low) to dark red (high).

The view follows the camera; there is no toggle:

- **States** (the default, zoomed out): each state's polygon is colored on
  a scale that spans every state, with a hint to zoom in.
- **Zip codes**, once a state is selected or the map is zoomed in to
  about state level (``ZIP_MIN_ZOOM``). There are about 33,500, too many
  for flet-map to draw (or anyone to read) at once, so the zip layer holds
  just the zip codes in view (at most ``MAX_VISIBLE_ZIPS``; with a state
  selected, only that state's), refreshed shortly after the camera stops
  moving. Zip codes are colored on a scale that spans every zip code in
  the country (its range comes from the API, which sends only the zip
  codes of the states drawn: ``zip_states_needed``); those without
  payments in the window are see-through, and the states underneath show
  their state-level color, faded (``STATE_FADE``).

Either view can show totals or rates per 100k residents (``per_capita``).
Rates leave areas with too few residents gray, and their scale tops out
at the 99th percentile.

One ``PolygonMarker`` per polygon part; refreshing changes only the fill
colors that changed, and ``flush`` sends just those markers (or the
controls that changed shape), because Flet diffs every point of every
marker under a control it updates: a whole-page update costs 30-80 ms.
For the same reason the camera, pointer and size handlers turn off Flet's
automatic page update after each event. A top layer draws the selected state's outline, so
nothing covers it. Overlays on the map hold the legend, the hover card
(desktop and web) and the AK / HI / US camera chips.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import cast

import flet as ft
import flet_map as fm

from colors import (
    BORDER_DARK,
    BORDER_LIGHT,
    CAP_QUANTILE,
    PALETTE,
    SELECTED_DARK,
    SELECTED_LIGHT,
    ColorScale,
    format_value,
    needs_white_text,
    no_data_color,
    selected_backdrop,
)
from geometry import (
    CONTIGUOUS_US,
    StateShape,
    ZipIndex,
    ZipShape,
    bbox_for_camera,
    camera_for_bbox,
    find_state_at,
)
from models import MIN_POPULATION, Metric, StateActivity, ZipActivity, ZipScales

#: Opacity of the state colors under the zip layer.
STATE_FADE = 0.35
#: Zip codes show from this zoom (about one large state on screen) ...
ZIP_MIN_ZOOM = 5.5
#: ... or for a selected state, up to this many at a time.
MAX_VISIBLE_ZIPS = 4000
#: Seconds the camera must rest before the zip codes in view are redrawn.
CAMERA_SETTLE_SECONDS = 0.3
#: Narrower maps (phones) put the AK / HI / US chips at the top, where they
#: don't cover the legend.
NARROW_MAP_WIDTH = 600
#: Seconds the map size must rest before the camera refits to it.
RESIZE_SETTLE_SECONDS = 0.2
#: ``flush`` updates changed markers one by one up to this many, else
#: their whole layer (one message instead of hundreds).
MAX_MARKER_UPDATES = 300
ZOOM_HINT = "Zoom in or pick a state to see zip codes"

#: Steps dark enough to need a white label (by contrast, so it follows
#: the palette).
_DARK_STEPS = {color for color in PALETTE if needs_white_text(color)}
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
        zips: tuple[ZipShape, ...] = (),
        *,
        on_select: Callable[[str | None], None],
        on_view_change: Callable[[], None] | None = None,
        on_zip_tap: Callable[[str], None] | None = None,
        dark: bool = False,
    ) -> None:
        self.shapes = shapes
        self.zips = zips
        self.by_abbr = {shape.abbr: shape for shape in shapes}
        self.by_zip = {shape.zip: shape for shape in zips}
        self.zip_index = ZipIndex(zips)
        #: Every zip code with an outline, by state.
        self.zips_by_state: dict[str, list[str]] = {}
        for shape in zips:
            self.zips_by_state.setdefault(shape.state, []).append(shape.zip)
        self._on_select = on_select
        self._on_zip_tap = on_zip_tap
        self._on_view_change = on_view_change
        self.dark = dark
        self.metric: Metric = "count"
        self.per_capita = False
        self.scale = ColorScale(None, None)
        #: Spans every zip code in the country, drawn or not.
        self.zip_scale = ColorScale(None, None)
        #: Spans every state; also colors the faded states under zip codes.
        self.state_scale = ColorScale(None, None)
        self.activity: dict[str, StateActivity] = {}
        self.zip_activity: dict[str, ZipActivity] = {}
        #: The country-wide zip scale ranges, from the API.
        self.zip_scales: ZipScales | None = None
        self.selected: str | None = None
        self.size = (800.0, 500.0)
        #: (latitude, longitude, zoom) of the camera, as last reported.
        self.camera = camera_for_bbox(CONTIGUOUS_US, *self.size, padding=16)
        #: Zip codes in the zip layer now (empty when zoomed out).
        self.visible_zips: list[str] = []
        self._visible_set: frozenset[str] = frozenset()
        self._settle: asyncio.Task[None] | None = None
        self._refit: asyncio.Task[None] | None = None
        #: Whether the user has panned or zoomed; until then the camera
        #: refits the selection (or the US) whenever the map changes size.
        self._user_moved = False
        #: ("zip", "11226") or ("state", "NY") under the pointer.
        self._hovered: tuple[str, str] | None = None
        self._coordinates: dict[str, list[list[fm.MapLatitudeLongitude]]] = {}
        self._markers: dict[str, list[fm.PolygonMarker]] = {}
        self.fills: dict[str, str] = {}
        self._zip_markers: dict[str, list[fm.PolygonMarker]] = {}
        self.zip_fills: dict[str, str] = {}
        #: What ``flush`` sends: controls that changed shape, and markers
        #: whose colors changed.
        self._dirty: set[ft.BaseControl] = set()
        self._changed_states: list[fm.PolygonMarker] = []
        self._changed_zips: list[fm.PolygonMarker] = []
        self._legend_key: tuple | None = None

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
        # Filled with the zip codes in view by _show_zips_in_view.
        self.zip_layer = fm.PolygonLayer(
            key="zip_layer", polygons=[], polygon_labels=False
        )
        self.selection_layer = fm.PolygonLayer(polygons=[], polygon_labels=False)
        self.map = fm.Map(
            key="map",
            expand=True,
            layers=[self.state_layer, self.zip_layer, self.selection_layer],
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
            on_position_change=self._moved,
        )

        self.hover_name = ft.Text(weight=ft.FontWeight.BOLD)
        self.hover_numbers = ft.Text(size=12)
        self.hover_rate = ft.Text(size=12, visible=False)
        self.hover_card = ft.Container(
            key="hover_info",
            visible=False,
            left=12,
            top=12,
            padding=ft.Padding.symmetric(horizontal=12, vertical=8),
            border_radius=8,
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGHEST,
            content=ft.Column(
                [self.hover_name, self.hover_numbers, self.hover_rate], spacing=2
            ),
        )

        self.legend_swatches = ft.Row(spacing=0)
        self.no_data_swatch = ft.Container(
            width=14, height=14, bgcolor=no_data_color(dark), tooltip="No payments"
        )
        self.legend_range = ft.Text("", key="legend_units", size=12)
        self.zoom_hint = ft.Text(
            ZOOM_HINT, key="zoom_hint", size=11, italic=True, visible=False
        )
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
                    self.zoom_hint,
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

    def set_data(
        self,
        activity: dict[str, StateActivity],
        metric: Metric,
        zip_activity: dict[str, ZipActivity] | None = None,
        per_capita: bool | None = None,
        zip_scales: ZipScales | None = None,
    ) -> None:
        """Recolor the map (call ``flush`` to send the changes).

        The scale spans every state, or every zip code, in the country,
        whatever is selected. ``zip_activity`` may hold only some states'
        zip codes; ``zip_scales`` then gives the country-wide ranges.
        """
        self.activity = activity
        self.metric = metric
        if zip_activity is not None:
            self.zip_activity = zip_activity
        if zip_scales is not None:
            self.zip_scales = zip_scales
        if per_capita is not None:
            self.per_capita = per_capita
        cap = CAP_QUANTILE if self.per_capita else None
        self.state_scale = ColorScale.from_values(
            (a.measure(metric, self.per_capita) for a in activity.values()), cap
        )
        if self.zip_scales is not None:
            span = self.zip_scales.get(metric, self.per_capita)
            self.zip_scale = ColorScale(span.low, span.high, span.capped)
        else:
            self.zip_scale = ColorScale.from_values(
                (
                    z.measure(metric, self.per_capita)
                    for z in self.zip_activity.values()
                ),
                cap,
            )
        self._show_zips_in_view()
        self._update_legend()
        if self._hovered:
            self._show_hover(*self._hovered)
            self._dirty.add(self.hover_card)

    @property
    def showing_zips(self) -> bool:
        return bool(self.visible_zips)

    @property
    def zip_states_needed(self) -> frozenset[str]:
        """The states whose zip codes the map draws (or is about to, for a
        selected state): what the app asks the API for."""
        if self.selected is not None:
            return frozenset({self.selected})
        return frozenset(self.by_zip[code].state for code in self.visible_zips)

    def _zips_to_show(self) -> list[str]:
        """The zip codes the camera shows now, or none when zoomed out."""
        lat, lon, zoom = self.camera
        if zoom < ZIP_MIN_ZOOM and self.selected is None:
            return []
        in_view = self.zip_index.in_bbox(bbox_for_camera(lat, lon, zoom, *self.size))
        if self.selected is not None:
            # Only the selected state's: its bounding box takes in many of
            # its neighbors' zip codes, each one more polygon to send.
            in_view = [z for z in in_view if z.state == self.selected]
        if len(in_view) > MAX_VISIBLE_ZIPS:
            return []
        return [z.zip for z in in_view]

    def _show_zips_in_view(self) -> None:
        """Fill the zip layer with the zip codes in view, then recolor."""
        codes = self._zips_to_show()
        if codes != self.visible_zips:
            self.visible_zips = codes
            self._visible_set = frozenset(codes)
            polygons: list[fm.PolygonMarker] = []
            for code in codes:
                polygons.extend(self._zip_markers_for(code))
            self.zip_layer.polygons = polygons
            self._dirty.add(self.zip_layer)
        self.scale = self.zip_scale if self.showing_zips else self.state_scale
        if self.state_layer.polygon_labels == self.showing_zips:
            self.state_layer.polygon_labels = not self.showing_zips
            self._dirty.add(self.state_layer)
        if self.zoom_hint.visible == self.showing_zips:
            self.zoom_hint.visible = not self.showing_zips
            self._dirty.add(self.legend)
        self._color_zips()
        self._color_states()
        self._update_legend()

    def _zip_markers_for(self, code: str) -> list[fm.PolygonMarker]:
        """A zip code's polygons, built the first time it comes into view."""
        markers = self._zip_markers.get(code)
        if markers is None:
            markers = [
                fm.PolygonMarker(
                    coordinates=[_point(lon, lat) for lon, lat in ring],
                    color=ft.Colors.TRANSPARENT,
                )
                for ring in self.by_zip[code].polygons
            ]
            self._zip_markers[code] = markers
            self.zip_fills[code] = ft.Colors.TRANSPARENT
        return markers

    def _color_zips(self) -> None:
        """Recolor the zip codes in view (only those are drawn)."""
        for code in self.visible_zips:
            markers = self._zip_markers[code]
            row = self.zip_activity.get(code)
            step = self.zip_scale.step(
                row.measure(self.metric, self.per_capita) if row else 0
            )
            # No payments (or no rate): let the faded state show through.
            fill = ft.Colors.TRANSPARENT if step is None else PALETTE[step - 1]
            if fill == self.zip_fills[code]:
                continue
            self.zip_fills[code] = fill
            for marker in markers:
                marker.color = fill
            self._changed_zips.extend(markers)

    def _color_states(self) -> None:
        """State fills on the state scale: solid in the states view, faded
        under zip codes. Under its zip codes the selected state is a plain
        backdrop (white in light mode), so its zip codes without payments
        read as empty rather than taking the state's color."""
        for abbr, markers in self._markers.items():
            row = self.activity.get(abbr)
            fill = self.state_scale.color(
                row.measure(self.metric, self.per_capita) if row else 0, self.dark
            )
            label = ft.Colors.WHITE if fill in _DARK_STEPS else ft.Colors.BLACK
            if self.showing_zips and abbr == self.selected:
                fill = selected_backdrop(self.dark)
            elif self.showing_zips and fill != no_data_color(self.dark):
                fill = ft.Colors.with_opacity(STATE_FADE, fill)
            if fill == self.fills[abbr]:
                continue
            self.fills[abbr] = fill
            for marker in markers:
                marker.color = fill
                if marker.label_text_style is not None:
                    marker.label_text_style = ft.TextStyle(
                        size=10, weight=ft.FontWeight.W_600, color=label
                    )
            self._changed_states.extend(markers)

    def _update_legend(self) -> None:
        key = (self.scale, self.metric, self.per_capita, self.showing_zips)
        if key == self._legend_key:
            return  # rebuilding the swatches would send them all again
        self._legend_key = key
        self._dirty.add(self.legend)
        stops = self.scale.legend(self.metric, self.per_capita)
        self.legend_swatches.controls = [
            ft.Container(width=18, height=14, bgcolor=color, tooltip=label)
            for color, label in stops
        ] or [ft.Container(width=18, height=14, bgcolor=c) for c in PALETTE]
        if self.scale.low is None or self.scale.high is None:
            self.legend_range.value = "No payments in this window"
        else:
            low = format_value(self.scale.low, self.metric, self.per_capita)
            high = format_value(self.scale.high, self.metric, self.per_capita)
            if self.scale.capped:
                high += "+"
            unit = " payments" if self.metric == "count" else ""
            where = "zip code" if self.showing_zips else "state"
            if self.per_capita:
                self.legend_range.value = (
                    f"{low} – {high}{unit} per 100k residents, by {where}"
                )
            else:
                self.legend_range.value = f"{low} – {high}{unit} per {where}"

    def set_dark(self, dark: bool) -> None:
        self.dark = dark
        border = self._border()
        for markers in self._markers.values():
            for marker in markers:
                marker.border_color = border
        self.no_data_swatch.bgcolor = no_data_color(dark)
        self._dirty.update((self.state_layer, self.legend))
        # Force the states to recolor (no-data gray depends on the theme).
        # Zip fills don't: palette colors or transparent in either theme,
        # and recoloring 33,500 polygons for nothing is slow.
        self.fills = {abbr: "" for abbr in self.fills}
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
        self._dirty.add(self.selection_layer)
        # The selected state's backdrop moves with the selection.
        self._color_states()

    async def fit(self, bbox: tuple[float, float, float, float]) -> None:
        lat, lon, zoom = camera_for_bbox(bbox, *self.size)
        await self.map.move_to(destination=_point(lon, lat), zoom=zoom)
        # Don't wait for position events: show the zip codes for the new
        # view now (a selected state always shows its zip codes).
        self.camera = (lat, lon, zoom)
        self._redraw_view()

    def flush(self) -> None:
        """Send what changed since the last flush: the controls that changed
        shape, and the markers whose colors changed (their whole layer when
        there are many). Nothing else is diffed."""
        controls = list(self._dirty)
        for layer, markers in (
            (self.state_layer, self._changed_states),
            (self.zip_layer, self._changed_zips),
        ):
            if layer in self._dirty:
                continue  # updating the layer sends its markers
            if len(markers) > MAX_MARKER_UPDATES:
                controls.append(layer)
            else:
                controls.extend(markers)
        self._dirty.clear()
        self._changed_states.clear()
        self._changed_zips.clear()
        page = self._page()
        if controls and page is not None:
            # Markers are BaseControls; Page.update patches any control,
            # whatever its annotation says (BaseControl.update does the same).
            page.update(*cast(list[ft.Control], controls))

    def _page(self) -> ft.Page | None:
        try:
            return self.control.page
        except RuntimeError:
            return None  # not on a page yet (unit tests)

    def _redraw_view(self) -> None:
        before = (list(self.visible_zips), self.zoom_hint.visible)
        self._show_zips_in_view()
        if (self.visible_zips, self.zoom_hint.visible) != before:
            self._hovered = None
            self.hover_card.visible = False
            self._dirty.add(self.hover_card)
            if self._on_view_change is not None:
                self._on_view_change()
        self.flush()

    async def _moved(self, e: fm.MapPositionChangeEvent) -> None:
        """Track the camera; redraw the zip codes once it comes to rest."""
        # A camera animation fires dozens of these: don't let Flet diff the
        # whole page after each one.
        ft.context.disable_auto_update()
        if e.has_gesture:
            self._user_moved = True
        camera = e.camera
        self.camera = (camera.center.latitude, camera.center.longitude, camera.zoom)
        if self._settle is not None:
            self._settle.cancel()
        self._settle = asyncio.create_task(self._settled())

    async def _settled(self) -> None:
        await asyncio.sleep(CAMERA_SETTLE_SECONDS)
        self._redraw_view()

    async def fit_selection(self) -> None:
        shape = self.by_abbr.get(self.selected or "")
        await self.fit(shape.bbox if shape else CONTIGUOUS_US)

    def _jump(self, label: str) -> None:
        self._user_moved = True  # keep the chosen view through resizes
        asyncio.create_task(self.fit(JUMPS[label]))

    # --- events ----------------------------------------------------------

    def _resized(self, e: ft.LayoutSizeChangeEvent) -> None:
        ft.context.disable_auto_update()
        if not (e.width and e.height):
            return
        self.size = (e.width, e.height)
        self._place_jumps()
        self.flush()
        if not self._user_moved:
            # The map fit the US at its first size, which on a phone is the
            # wide layout's before the page settles: refit to the real one.
            if self._refit is not None:
                self._refit.cancel()
            self._refit = asyncio.create_task(self._refit_after_resize())

    async def _refit_after_resize(self) -> None:
        await asyncio.sleep(RESIZE_SETTLE_SECONDS)
        await self.fit_selection()

    def _place_jumps(self) -> None:
        """Bottom right beside the legend, or top right on narrow maps,
        where the legend takes the bottom's whole width."""
        top, bottom = (12, None) if self.size[0] < NARROW_MAP_WIDTH else (None, 12)
        if (self.jumps.top, self.jumps.bottom) != (top, bottom):
            self.jumps.top, self.jumps.bottom = top, bottom
            self._dirty.add(self.jumps)

    def _tap(self, e: fm.MapTapEvent) -> None:
        """A drawn zip code opens its state's distribution popup; anywhere
        else selects the state under the tap (or none). Both callbacks
        send their own targeted updates."""
        ft.context.disable_auto_update()
        lon, lat = e.coordinates.longitude, e.coordinates.latitude
        hit = self._hit(lon, lat)
        if hit is not None and hit[0] == "zip" and self._on_zip_tap is not None:
            self._on_zip_tap(hit[1])
            return
        shape = find_state_at(lon, lat, self.shapes)
        self._on_select(shape.abbr if shape else None)

    def _hit(self, lon: float, lat: float) -> tuple[str, str] | None:
        """What's under the pointer: a zip code (when shown), else a state."""
        if self.showing_zips:
            zip_shape = self.zip_index.find(lon, lat)
            if zip_shape is not None and zip_shape.zip in self._visible_set:
                return ("zip", zip_shape.zip)
        shape = find_state_at(lon, lat, self.shapes)
        return ("state", shape.abbr) if shape else None

    def _hover(self, e: fm.MapHoverEvent) -> None:
        # Fires on every pointer move: update the card alone, if anything.
        ft.context.disable_auto_update()
        hit = self._hit(e.coordinates.longitude, e.coordinates.latitude)
        if hit == self._hovered:
            return
        self._hovered = hit
        if hit is None:
            self.hover_card.visible = False
        else:
            self._show_hover(*hit)
        self.hover_card.update()

    def _show_hover(self, kind: str, key: str) -> None:
        row: StateActivity | ZipActivity | None
        if kind == "zip":
            shape = self.by_zip[key]
            row = self.zip_activity.get(key)
            self.hover_name.value = f"{key} · {shape.city}, {shape.state}"
        else:
            row = self.activity.get(key)
            self.hover_name.value = self.by_abbr[key].name
        count = row.count if row else 0
        cents = row.sum_cents if row else 0
        self.hover_numbers.value = (
            f"{count:,} payments · {format_value(cents, 'volume')}"
        )
        # Population comes with the activity rows, so an area without
        # payments in the window just shows its zero totals.
        self.hover_rate.visible = self.per_capita and row is not None
        if self.hover_rate.visible:
            assert row is not None
            population = row.population
            rate = row.measure(self.metric, True)
            if population is None or population < MIN_POPULATION:
                self.hover_rate.value = (
                    f"Too few residents to rate ({population or 0:,})"
                )
            else:
                unit = " payments" if self.metric == "count" else ""
                rate_text = format_value(rate or 0, self.metric, True)
                self.hover_rate.value = (
                    f"{rate_text}{unit} per 100k residents · pop. {population:,}"
                )
        self.hover_card.visible = True
