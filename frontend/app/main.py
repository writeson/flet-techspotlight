"""US Payments Heatmap: live payment activity per zip code or state, from the
backend API.

The app never opens the database. It polls ``GET /api/v1/dashboard`` every
5 s (``refresh.py``) and redraws the map (``heatmap.py``) and the side
panel (``panel.py``). Start the backend first:

    cd backend/app && uv run python main.py

then ``cd frontend/app && uv run flet run`` (add ``--web`` for a browser).
"""

from __future__ import annotations

import asyncio

import flet as ft

from api_client import ApiClient, ApiError
from app_state import AppState, now, status_text
from geometry import load_prefixes, load_states, load_zips
from heatmap import HeatmapView, prefix_name
from models import Metric
from panel import Panel
from refresh import Refresher
from settings import api_base_url
from zip_stats import ZipStatsSheet

TITLE = "US Payments Heatmap"
SEED_COLOR = ft.Colors.INDIGO
#: Wider than this (or a landscape phone) puts the panel beside the map.
WIDE_LAYOUT = 900
PANEL_WIDTH = 380
TOP_MERCHANTS = 10


class HeatmapApp:
    def __init__(self, page: ft.Page) -> None:
        self.page = page
        platform = page.platform.value if page.platform else None
        self.base_url = api_base_url(platform)
        self.client = ApiClient(self.base_url)
        self.state = AppState(dark=page.theme_mode == ft.ThemeMode.DARK)
        shapes = load_states()
        self.map = HeatmapView(
            shapes,
            load_zips(),
            load_prefixes(),
            on_select=self.select,
            on_view_change=self._view_changed,
            on_details=self.show_details,
            dark=self.state.dark,
        )
        #: The states whose zip codes the data on hand covers.
        self.zip_states_loaded: frozenset[str] = frozenset()
        self.panel = Panel(
            shapes,
            on_state=self.select,
            on_metric=self.set_metric,
            on_window=self.set_window,
            on_aspen=self.set_aspen,
            on_per_capita=self.set_per_capita,
            window=self.state.window,
            per_capita=self.state.per_capita,
        )
        self.zip_stats = ZipStatsSheet()
        self.refresher = Refresher(self.refresh)
        self.status = ft.Text(status_text(self.state), key="status", size=12)
        self.status_dot = ft.Icon(ft.Icons.CIRCLE, size=10, color=ft.Colors.GREY)
        self.pause_button = ft.IconButton(
            icon=ft.Icons.PAUSE,
            key="pause",
            tooltip="Pause live updates",
            on_click=self.toggle_pause,
        )
        self.theme_button = ft.IconButton(
            icon=ft.Icons.DARK_MODE,
            key="theme",
            tooltip="Dark mode",
            on_click=self.toggle_theme,
        )
        self.banner = ft.Container(
            key="banner",
            visible=False,
            padding=12,
            border_radius=8,
            bgcolor=ft.Colors.ERROR_CONTAINER,
            content=ft.Text(color=ft.Colors.ON_ERROR_CONTAINER),
        )
        self.wide: bool | None = None
        self.map_box = ft.Container(content=self.map.control, expand=True)
        self.panel_box = ft.Container(
            content=self.panel.control,
            padding=ft.Padding.only(left=16, right=16, bottom=16),
        )

    # --- page ------------------------------------------------------------

    def build(self) -> None:
        page = self.page
        page.title = TITLE
        page.padding = 0
        page.theme = ft.Theme(color_scheme_seed=SEED_COLOR)
        page.dark_theme = ft.Theme(color_scheme_seed=SEED_COLOR)
        page.appbar = ft.AppBar(
            title=ft.Column(
                [
                    ft.Text(TITLE, theme_style=ft.TextThemeStyle.TITLE_LARGE),
                    ft.Row([self.status_dot, self.status], spacing=6),
                ],
                spacing=0,
            ),
            toolbar_height=64,
            actions=[self.pause_button, self.theme_button, ft.Container(width=8)],
        )
        page.on_resize = self._resized
        self._update_theme_button()
        self.layout()

    def layout(self) -> bool:
        """Arrange map and panel for the window; whether anything changed."""
        width = self.page.width or 1280
        height = self.page.height or 800
        wide = width >= WIDE_LAYOUT or (width > height and width >= 600)
        changed = wide != self.wide
        if changed:
            self.wide = wide
            self.page.controls.clear()
            if wide:
                self.map_box.height = None
                self.map_box.expand = True
                self.panel_box.width = PANEL_WIDTH
                self.page.add(
                    ft.SafeArea(
                        expand=True,
                        content=ft.Row(
                            [
                                self.map_box,
                                ft.Column(
                                    [self.banner, self.panel_box],
                                    width=PANEL_WIDTH,
                                    scroll=ft.ScrollMode.AUTO,
                                ),
                            ],
                            expand=True,
                            spacing=0,
                            vertical_alignment=ft.CrossAxisAlignment.START,
                        ),
                    )
                )
            else:
                self.map_box.expand = False
                self.panel_box.width = None
                self.page.add(
                    ft.SafeArea(
                        expand=True,
                        content=ft.Column(
                            [self.banner, self.map_box, self.panel_box],
                            expand=True,
                            scroll=ft.ScrollMode.AUTO,
                        ),
                    )
                )
        if not wide:
            map_height = max(320, height * 0.5)
            changed = changed or map_height != self.map_box.height
            self.map_box.height = map_height
        return changed

    def _resized(self, _e: ft.PageResizeEvent) -> None:
        # Resizing fires many events; a whole-page update (every map
        # marker diffed) only when the layout actually changed.
        ft.context.disable_auto_update()
        if self.layout():
            self.page.update()

    def push(self, *extra: ft.Control, panel: bool = True) -> None:
        """Send the changes: the map's own (``HeatmapView.flush``: just the
        markers and controls that changed), the status line and banner, the
        panel and ``extra``. A whole-page update would diff every point of
        every map marker, 30-80 ms each time."""
        self.map.flush()
        controls: list[ft.Control] = [self.status, self.status_dot, self.banner, *extra]
        if panel:
            controls.append(self.panel.control)
            if self.zip_stats.is_open:
                controls.append(self.zip_stats.body)
        self.page.update(*controls)

    # --- data ------------------------------------------------------------

    async def refresh(self) -> bool:
        """Fetch the dashboard for the current filters and redraw."""
        request = (
            self.state.window,
            self.state.selected,
            self.state.metric,
            self.state.brand,
        )
        # Only the zip codes the map draws: all of them are tens of
        # thousands of rows (the API sends the country-wide scale apart).
        zip_states = self.map.zip_states_needed
        try:
            board = await self.client.dashboard(
                window=request[0],
                state=request[1],
                metric=request[2],
                top=TOP_MERCHANTS,
                brand=request[3],
                zip_states=tuple(zip_states),
            )
        except ApiError as error:
            self.state.online = False
            self.state.error = str(error)
            self.show_status()
            self.push(panel=False)
            return False
        current = (
            self.state.window,
            self.state.selected,
            self.state.metric,
            self.state.brand,
        )
        if request != current:
            return True  # the filters changed mid-request; a new refresh is queued
        self.state.dashboard = board
        self.state.online = True
        self.state.error = None
        self.state.last_success = now()
        self.zip_states_loaded = zip_states
        self.redraw()
        self.push()
        # The camera may have moved to other states during the request.
        self._view_changed()
        return True

    def _view_changed(self) -> None:
        """The map now draws zip codes of states the data doesn't cover:
        refresh now rather than in up to 5 s."""
        if not self.map.zip_states_needed <= self.zip_states_loaded:
            self.refresher.wake()

    def redraw(self) -> None:
        board = self.state.dashboard
        if board is not None:
            self.map.set_data(
                board.activity_by_state(),
                self.state.metric,
                board.activity_by_zip(),
                per_capita=self.state.per_capita,
                zip_scales=board.zip_scales,
                prefix_activity=board.activity_by_prefix(),
            )
            self.panel.show(
                board,
                metric=self.state.metric,
                selected=self.state.selected,
                state_scale=self.map.state_scale,
                zip_scale=self.map.zip_scale,
                brand=self.state.brand,
                per_capita=self.state.per_capita,
            )
            if self.zip_stats.area is not None:
                self._fill_details(*self.zip_stats.area)
        self.show_status()

    def show_status(self) -> None:
        state = self.state
        self.status.value = status_text(state)
        if not state.online:
            self.status_dot.color = ft.Colors.RED
        elif state.paused or state.generator_stopped():
            self.status_dot.color = ft.Colors.AMBER
        elif state.last_success is not None:
            self.status_dot.color = ft.Colors.GREEN
        text = self.banner.content
        assert isinstance(text, ft.Text)
        if not state.online and state.dashboard is None:
            text.value = (
                f"Can't reach the payments API at {self.base_url}. Start the "
                "backend: cd backend/app && uv run python main.py"
            )
            self.banner.visible = True
        elif state.dashboard is not None and not state.dashboard.states:
            text.value = (
                "No payments in this window yet. Is the generator running? "
                "(cd backend/app && uv run python main.py)"
            )
            self.banner.visible = True
        else:
            self.banner.visible = False

    def _fill_details(self, kind: str, code: str) -> None:
        """A zip code among its state's; a 3-digit area among the country's."""
        metric, per_capita = self.state.metric, self.state.per_capita
        if kind == "prefix":
            prefix = self.map.by_prefix[code]
            self.zip_stats.show(
                kind=kind,
                code=code,
                name=prefix_name(prefix),
                group="United States",
                group_possessive="the country's",
                noun="3-digit zip area",
                codes=self.map.by_prefix,
                rows=self.map.prefix_activity,
                metric=metric,
                per_capita=per_capita,
            )
            return
        shape = self.map.by_zip[code]
        state_name = self.map.by_abbr[shape.state].name
        self.zip_stats.show(
            kind=kind,
            code=code,
            name=f"{code} · {shape.city}",
            group=state_name,
            group_possessive=f"{state_name}'s",
            noun="zip code",
            codes=self.map.zips_by_state.get(shape.state, ()),
            rows=self.map.zip_activity,
            metric=metric,
            per_capita=per_capita,
        )

    # --- user actions ----------------------------------------------------

    def show_details(self, kind: str, code: str) -> None:
        """Open (or move) the popup on a right-clicked zip code or 3-digit
        area; every refresh while it is open recomputes it."""
        was_open = self.zip_stats.is_open
        self._fill_details(kind, code)
        if was_open:
            self.zip_stats.body.update()
        else:
            self.page.show_dialog(self.zip_stats.control)

    def select(self, abbr: str | None) -> None:
        if abbr == self.state.selected:
            return
        self.state.selected = abbr
        self.map.set_selected(abbr)
        self.panel.set_selected(abbr)
        self.push()
        self.page.run_task(self.map.fit_selection)
        self.refresher.wake()

    def set_metric(self, metric: Metric) -> None:
        self.state.metric = metric
        self.panel.set_metric(metric)
        self.redraw()  # recolor from the data on hand at once
        self.push()
        self.refresher.wake()

    def set_per_capita(self, on: bool) -> None:
        """Totals or rates per 100k residents; the data on hand has both."""
        self.state.per_capita = on
        self.redraw()
        self.push()

    def set_window(self, window: int) -> None:
        self.state.window = window
        self.refresher.wake()

    def set_aspen(self, on: bool) -> None:
        self.state.aspen_only = on
        self.refresher.wake()

    def toggle_pause(self, _e: ft.Event[ft.IconButton]) -> None:
        self.state.paused = not self.state.paused
        if self.state.paused:
            self.refresher.pause()
        else:
            self.refresher.resume()
        self.pause_button.icon = (
            ft.Icons.PLAY_ARROW if self.state.paused else ft.Icons.PAUSE
        )
        self.pause_button.tooltip = (
            "Resume live updates" if self.state.paused else "Pause live updates"
        )
        self.show_status()
        self.push(self.pause_button, panel=False)

    def toggle_theme(self, _e: ft.Event[ft.IconButton]) -> None:
        self.state.dark = not self.state.dark
        self.page.theme_mode = (
            ft.ThemeMode.DARK if self.state.dark else ft.ThemeMode.LIGHT
        )
        self.map.set_dark(self.state.dark)
        self._update_theme_button()
        self.redraw()
        self.page.update()

    def _update_theme_button(self) -> None:
        self.theme_button.icon = (
            ft.Icons.LIGHT_MODE if self.state.dark else ft.Icons.DARK_MODE
        )
        self.theme_button.tooltip = "Light mode" if self.state.dark else "Dark mode"


async def main(page: ft.Page) -> None:
    if page.theme_mode not in (ft.ThemeMode.LIGHT, ft.ThemeMode.DARK):
        page.theme_mode = ft.ThemeMode.LIGHT
    app = HeatmapApp(page)
    app.build()
    if page.web:
        # Right-click opens the map's own details popup, not the browser's menu.
        await ft.BrowserContextMenu().disable()
    page.data = app  # lets the UI tests reach the app
    page.update()
    task = page.run_task(app.refresher.run)

    async def closed(_e: ft.Event) -> None:
        task.cancel()
        await app.client.aclose()

    page.on_close = closed
    await asyncio.sleep(0)


if __name__ == "__main__":
    ft.run(main)
