"""Unit tests for the modules that don't need Flet: no app host needed."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

import app_state
import colors
import geometry
import heatmap
import settings
from api_client import ApiClient, ApiError
from models import (
    MIN_POPULATION,
    Dashboard,
    Health,
    StateActivity,
    ZipActivity,
    per_capita_rate,
)
from refresh import Backoff, Refresher
from stub_api import FIXTURES, load_fixture

# --- colors -----------------------------------------------------------------


def test_scale_spans_lowest_to_highest_step():
    scale = colors.ColorScale.from_values([0, 3, 40, 900])
    assert scale.step(3) == 1
    assert scale.step(900) == 9
    assert scale.color(3) == colors.PALETTE[0] == "#ffffcc"
    assert scale.color(900) == colors.PALETTE[-1] == "#800026"
    middle = scale.step(40)
    assert middle is not None and 1 < middle < 9


def test_labels_use_the_more_readable_text_color():
    # Black on the yellows and oranges, white on the three darkest reds.
    white = [colors.needs_white_text(c) for c in colors.PALETTE]
    assert white == [False] * 6 + [True] * 3
    assert not colors.needs_white_text("#ffffff")
    assert colors.needs_white_text("#000000")


@pytest.mark.parametrize(("dark", "backdrop"), [(False, "#ffffff"), (True, "#000000")])
def test_selected_state_is_a_plain_backdrop_under_its_zip_codes(dark, backdrop):
    view = heatmap.HeatmapView(
        geometry.load_states(), geometry.load_zips(), on_select=lambda _: None,
        dark=dark,
    )  # fmt: skip
    california = geometry.states_by_abbr()["CA"]
    view.camera = geometry.camera_for_bbox(california.bbox, *view.size)
    view.set_selected("CA")
    view._show_zips_in_view()
    assert view.showing_zips
    # Zip codes without payments show the backdrop, not California's color.
    assert view.fills["CA"] == backdrop
    # Neighbors stay as they were (no data here, so their gray).
    assert view.fills["NV"] == colors.no_data_color(dark)
    # Deselected and zoomed out, California goes back to its own color.
    view.set_selected(None)
    view.camera = geometry.camera_for_bbox(geometry.CONTIGUOUS_US, *view.size)
    view._show_zips_in_view()
    assert view.fills["CA"] == colors.no_data_color(dark)


def _map(*, on_view_change=None) -> heatmap.HeatmapView:
    return heatmap.HeatmapView(
        geometry.load_states(), geometry.load_zips(), on_select=lambda _: None,
        on_view_change=on_view_change,
    )  # fmt: skip


def test_selected_state_draws_only_its_own_zip_codes():
    view = _map()
    california = geometry.states_by_abbr()["CA"]
    view.camera = geometry.camera_for_bbox(california.bbox, *view.size)
    view.set_selected("CA")
    view._show_zips_in_view()
    states = {view.by_zip[code].state for code in view.visible_zips}
    assert states == {"CA"} and len(view.visible_zips) > 1000
    assert view.zip_states_needed == {"CA"}


def test_zip_states_needed_follow_the_view():
    view = _map()
    assert view.zip_states_needed == frozenset()  # states view: no zip codes
    # Zoomed in on Lake Tahoe, unselected: California's and Nevada's.
    view.camera = (39.1, -120.0, 7.5)
    view._show_zips_in_view()
    assert view.showing_zips
    assert view.zip_states_needed == {"CA", "NV"}


def test_zip_colors_use_the_country_wide_scale_from_the_api():
    board = Dashboard.from_json(load_fixture("dashboard_CA.json"))
    assert board.zip_scales is not None
    view = _map()
    california = geometry.states_by_abbr()["CA"]
    view.camera = geometry.camera_for_bbox(california.bbox, *view.size)
    view.set_selected("CA")
    view.set_data(
        board.activity_by_state(), "count", board.activity_by_zip(),
        zip_scales=board.zip_scales,
    )  # fmt: skip
    span = board.zip_scales.count
    assert (view.zip_scale.low, view.zip_scale.high) == (span.low, span.high)
    # Not the range of the few California rows on hand.
    assert span.high is not None and span.high > max(z.count for z in board.zips)
    view.set_data(board.activity_by_state(), "volume", per_capita=True)
    span = board.zip_scales.volume_per_capita
    assert (view.zip_scale.low, view.zip_scale.high) == (span.low, span.high)


def test_flush_sends_only_what_changed():
    view = _map()
    california = geometry.states_by_abbr()["CA"]
    view.camera = geometry.camera_for_bbox(california.bbox, *view.size)
    view.set_selected("CA")
    board = Dashboard.from_json(load_fixture("dashboard_CA.json"))
    view.set_data(
        board.activity_by_state(), "count", board.activity_by_zip(),
        zip_scales=board.zip_scales,
    )  # fmt: skip
    sent: list = []

    class Page:
        def update(self, *controls):
            sent.extend(controls)

    page = Page()
    view._page = lambda: page  # ty: ignore[invalid-assignment]
    view.flush()  # first time: the zip layer and the rest that changed shape
    assert view.zip_layer in sent and view.selection_layer in sent
    sent.clear()
    view.flush()
    assert sent == []  # nothing changed since
    # A refresh that changes one zip code's color sends just its markers.
    code = next(c for c in view.visible_zips if c not in view.zip_activity)
    rows = dict(view.zip_activity)
    rows[code] = ZipActivity(code, "CA", count=1, sum_cents=100)
    view.set_data(view.activity, "count", rows)
    view.flush()
    assert sent and all(isinstance(c, heatmap.fm.PolygonMarker) for c in sent)
    assert {id(m) for m in sent} == {id(m) for m in view._zip_markers[code]}


def test_zero_is_gray_not_the_lowest_color():
    scale = colors.ColorScale.from_values([0, 5, 50])
    assert scale.step(0) is None
    assert scale.color(0) == colors.NO_DATA_LIGHT
    assert scale.color(0, dark=True) == colors.NO_DATA_DARK


def test_scale_is_logarithmic():
    scale = colors.ColorScale.from_values([1, 1_000_000_000])
    # Linear would put 1,000 in step 1; log puts it mid-scale.
    assert scale.step(1_000) == 4
    edges = scale.edges()
    assert len(edges) == 10
    assert edges[0] == pytest.approx(1) and edges[-1] == pytest.approx(1e9)


def test_empty_and_single_value_scales():
    empty = colors.ColorScale.from_values([0, 0])
    assert empty.step(5) is None and empty.legend("count") == []
    single = colors.ColorScale.from_values([7])
    assert single.step(7) == 9


def test_legend_units_follow_the_metric():
    scale = colors.ColorScale.from_values([120, 40_000])
    assert scale.legend("count")[0][1].endswith("payments")
    assert scale.legend("volume")[0][1].startswith("$")
    assert colors.format_count(128_430) == "128.4k"
    assert colors.format_cents(652_000_000) == "$6.5M"
    assert colors.format_count(950) == "950"


def test_per_capita_scale_caps_at_the_99th_percentile():
    values = [float(v) for v in range(1, 201)] + [100_000.0]
    scale = colors.ColorScale.from_values(values, colors.CAP_QUANTILE)
    assert scale.low == 1 and scale.high == 199 and scale.capped
    assert scale.step(100_000) == colors.STEPS  # above the cap: top color
    uncapped = colors.ColorScale.from_values(values)
    assert uncapped.high == 100_000 and not uncapped.capped
    # Areas without a rate (None) are skipped, and colored gray.
    assert colors.ColorScale.from_values([None, 5.0, 50.0]).low == 5
    assert scale.color(None) == colors.NO_DATA_LIGHT


def test_rate_formatting():
    assert colors.format_rate(0.425) == "0.42"
    assert colors.format_rate(0) == "0"
    assert colors.format_rate(4.25) == "4.2"
    assert colors.format_rate(42.5) == "42"
    assert colors.format_rate(4_250) == "4.2k"
    # Volume rates are cents per 100k residents, shown in dollars.
    assert colors.format_value(1_250_000, "volume", per_capita=True) == "$12.5k"
    assert colors.format_range(1, 10, "count", per_capita=True) == (
        "1.0 – 10 per 100k residents"
    )


# --- per capita --------------------------------------------------------------


def test_per_capita_rates():
    assert per_capita_rate(50, 1_000_000) == pytest.approx(5.0)
    assert per_capita_rate(5, MIN_POPULATION - 1) is None  # too few residents
    assert per_capita_rate(5, None) is None
    ca = StateActivity("CA", count=3_950, sum_cents=1, population=39_500_000)
    sd = StateActivity("SD", count=100, sum_cents=1, population=886_000)
    # CA has 40× the payments but fewer per resident.
    assert ca.value("count") > sd.value("count")
    ca_rate = ca.measure("count", per_capita=True)
    sd_rate = sd.measure("count", per_capita=True)
    assert ca_rate is not None and sd_rate is not None
    assert ca_rate < sd_rate
    office = ZipActivity("10004", "NY", count=40, sum_cents=1, population=600)
    assert office.measure("count", per_capita=True) is None


# --- geometry ---------------------------------------------------------------


def test_asset_has_the_fifty_states_and_dc():
    shapes = geometry.load_states()
    assert len(shapes) == 51
    assert {"DC", "AK", "HI"} <= {s.abbr for s in shapes}
    assert geometry.ASSET_PATH.stat().st_size < 400 * 1024


@pytest.mark.parametrize(
    ("lon", "lat", "expected"),
    [
        (-82.99, 39.96, "OH"),  # Columbus
        (-118.24, 34.05, "CA"),  # Los Angeles
        (-73.97, 40.78, "NY"),  # Manhattan
        (-157.86, 21.31, "HI"),  # Honolulu
        (-149.90, 61.22, "AK"),  # Anchorage
        (-77.04, 38.90, "DC"),
        (-90.0, 27.0, None),  # Gulf of Mexico
        (-100.0, 55.0, None),  # Canada
    ],
)
def test_find_state_at(lon, lat, expected):
    shape = geometry.find_state_at(lon, lat)
    assert (shape.abbr if shape else None) == expected


def test_zip_asset_has_the_merchant_zip_codes():
    # With the default merchants, every populated ZCTA has one.
    zips = geometry.load_zips()
    assert len(zips) > 33_000
    assert len({z.zip for z in zips}) == len(zips)
    assert all(len(z.zip) == 5 and len(z.state) == 2 and z.polygons for z in zips)
    # Shared borders are simplified once for both neighbors (no overlaps),
    # which keeps more points than simplifying each zip code on its own.
    assert geometry.ZIPS_ASSET_PATH.stat().st_size < 10 * 1024 * 1024
    assert sum(len(r) for z in zips for r in z.polygons) < 350_000


@pytest.mark.parametrize(
    ("lon", "lat", "expected"),
    [
        (-73.9855, 40.758, "10036"),  # Times Square
        (-122.4194, 37.7749, "94103"),  # San Francisco
        (-104.99, 39.74, "80202"),  # Denver
        (-90.0, 27.0, None),  # Gulf of Mexico
        (-110.6, 44.6, "82190"),  # Yellowstone
    ],
)
def test_find_zip_at(lon, lat, expected):
    shape = geometry.find_zip_at(lon, lat)
    assert (shape.zip if shape else None) == expected
    index = geometry.ZipIndex(geometry.load_zips())
    found = index.find(lon, lat)
    assert (found.zip if found else None) == expected


def test_bbox_for_camera_inverts_camera_for_bbox():
    texas = (-106.6, 25.8, -93.5, 36.5)
    lat, lon, zoom = geometry.camera_for_bbox(texas, 700, 600, padding=0)
    west, south, east, north = geometry.bbox_for_camera(lat, lon, zoom, 700, 600)
    # The tighter side fits exactly; the other has room to spare.
    eps = 1e-6
    assert west <= -106.6 + eps and east >= -93.5 - eps
    assert south <= 25.8 + eps and north >= 36.5 - eps
    assert south == pytest.approx(25.8) and north == pytest.approx(36.5)


def test_zip_index_finds_the_zip_codes_in_view():
    index = geometry.ZipIndex(geometry.load_zips())
    manhattan = index.in_bbox((-74.02, 40.70, -73.93, 40.80))
    codes = {z.zip for z in manhattan}
    assert "10036" in codes and len(codes) < 200
    assert all(z.bbox[0] <= -73.93 and z.bbox[2] >= -74.02 for z in manhattan)
    assert index.in_bbox((-40.0, 30.0, -39.0, 31.0)) == []  # the Atlantic


def test_camera_fits_a_bbox():
    lat, lon, zoom = geometry.camera_for_bbox(geometry.CONTIGUOUS_US, 900, 600)
    assert lon == pytest.approx(-95.85)
    assert 30 < lat < 45
    assert 3.5 < zoom < 5
    # A small state zooms in further; a tiny window zooms out.
    assert geometry.camera_for_bbox((-71.9, 41.1, -71.1, 42.0), 900, 600)[2] > zoom
    assert geometry.camera_for_bbox(geometry.CONTIGUOUS_US, 300, 200)[2] < zoom


# --- settings ---------------------------------------------------------------


def test_api_address_per_platform():
    assert settings.api_base_url("android", env={}) == "http://10.0.2.2:8000"
    assert settings.api_base_url("ios", env={}) == "http://127.0.0.1:8000"
    assert settings.api_base_url("macos", env={}) == "http://127.0.0.1:8000"
    assert settings.api_base_url(None, env={}) == "http://127.0.0.1:8000"
    override = {"HEATMAP_API_URL": "http://127.0.0.1:9999/"}
    assert settings.api_base_url("android", env=override) == "http://127.0.0.1:9999"


# --- models and the API client ------------------------------------------------


@pytest.mark.parametrize(
    "name", ["dashboard.json", "dashboard_CA.json", "dashboard_volume_1h.json"]
)
def test_dashboard_fixtures_parse(name):
    board = Dashboard.from_json(load_fixture(name))
    assert board.window in settings.WINDOWS
    assert len(board.timeseries) == 60
    assert board.states and board.top_merchants
    assert all(s.population for s in board.states)
    assert board.kpis.population
    # Zip codes only for the states asked for (zip_states): CA's fixture
    # asks for California's, the others for none.
    assert {z.state for z in board.zips} == ({"CA"} if board.state == "CA" else set())
    by_state = board.activity_by_state()
    if board.state == "CA":
        assert sum(z.count for z in board.zips) == by_state["CA"].count
    # The zip scales cover the whole country, whatever came with them.
    scales = board.zip_scales
    assert scales is not None
    assert scales.count.low is not None and scales.count.high is not None
    assert scales.get("volume", True) is scales.volume_per_capita
    assert board.kpis.count >= 0


def test_health_fixture_parses():
    health = Health.from_json(load_fixture("health.json"))
    assert health.status == "ok" and health.merchants > 0


def _client(handler) -> ApiClient:
    return ApiClient("http://api.test", transport=httpx.MockTransport(handler))


def test_client_sends_filters_and_parses():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["params"] = dict(request.url.params)
        return httpx.Response(200, json=load_fixture("dashboard_CA.json"))

    async def go():
        client = _client(handler)
        try:
            return await client.dashboard(
                window=900, state="CA", metric="count", zip_states=("NV", "CA")
            )
        finally:
            await client.aclose()

    board = asyncio.run(go())
    assert seen["path"] == "/api/v1/dashboard"
    assert seen["params"] == {
        "window": "900",
        "state": "CA",
        "metric": "count",
        "top": "10",
        "zip_states": "CA,NV",
    }
    assert board.state == "CA"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, text="boom"),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"as_of": 1}),
    ],
)
def test_client_errors_become_api_errors(response):
    async def go():
        client = _client(lambda _request: response)
        try:
            await client.dashboard(window=900)
        finally:
            await client.aclose()

    with pytest.raises(ApiError):
        asyncio.run(go())


def test_client_reports_an_unreachable_server():
    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    async def go():
        client = _client(handler)
        try:
            await client.health()
        finally:
            await client.aclose()

    with pytest.raises(ApiError, match="can't reach"):
        asyncio.run(go())


def test_fixtures_are_real_api_json():
    """The fixtures come from the backend test; check they weren't hand-edited."""
    for path in FIXTURES.glob("*.json"):
        text = path.read_text()
        assert text == json.dumps(json.loads(text), indent=2, sort_keys=True) + "\n"


# --- refresh loop -------------------------------------------------------------


def test_backoff_doubles_to_a_cap_and_resets():
    backoff = Backoff()
    assert [backoff.next() for _ in range(6)] == [5, 10, 20, 40, 60, 60]
    backoff.reset()
    assert backoff.next() == 5


def test_refresher_backs_off_then_recovers():
    results = [False, False, True, True]
    calls: list[float] = []

    async def refresh() -> bool:
        calls.append(asyncio.get_running_loop().time())
        return results.pop(0) if results else True

    async def go():
        refresher = Refresher(
            refresh, interval=0.2, backoff=Backoff(first=0.02, maximum=0.04)
        )
        task = asyncio.create_task(refresher.run())
        await asyncio.sleep(0.15)
        task.cancel()
        return refresher

    refresher = asyncio.run(go())
    # Fail, retry after 0.02 s, fail, retry after 0.04 s, succeed, then wait
    # the full 0.2 s interval: three calls in 0.15 s.
    assert len(calls) == 3
    assert calls[1] - calls[0] == pytest.approx(0.02, abs=0.015)
    assert calls[2] - calls[1] == pytest.approx(0.04, abs=0.015)
    assert refresher.backoff.next() == 0.02  # reset by the success


def test_wake_refreshes_now_but_never_overlaps():
    running = 0
    overlaps = 0
    calls = 0

    async def refresh() -> bool:
        nonlocal running, overlaps, calls
        calls += 1
        running += 1
        overlaps += running > 1
        await asyncio.sleep(0.03)
        running -= 1
        return True

    async def go():
        refresher = Refresher(refresh, interval=60)
        task = asyncio.create_task(refresher.run())
        await asyncio.sleep(0.01)  # first refresh in flight
        for _ in range(5):
            refresher.wake()  # a burst of filter changes
        await asyncio.sleep(0.1)
        task.cancel()

    asyncio.run(go())
    assert overlaps == 0
    assert calls == 2  # the first, plus one for the whole burst


def test_paused_refresher_waits_for_resume():
    calls = 0

    async def refresh() -> bool:
        nonlocal calls
        calls += 1
        return True

    async def go():
        refresher = Refresher(refresh, interval=0.01)
        refresher.pause()
        task = asyncio.create_task(refresher.run())
        await asyncio.sleep(0.05)
        paused_calls = calls
        refresher.resume()
        await asyncio.sleep(0.005)
        task.cancel()
        return paused_calls

    assert asyncio.run(go()) == 0
    assert calls >= 1


# --- status line ----------------------------------------------------------------


def test_status_text():
    board = Dashboard.from_json(load_fixture("dashboard.json"))
    state = app_state.AppState()
    assert app_state.status_text(state) == "Connecting…"
    state.online = False
    assert app_state.status_text(state) == "Offline · retrying"
    state.online, state.dashboard, state.last_success = True, board, board.as_of
    assert app_state.status_text(state).startswith("Live · updated ")
    state.paused = True
    assert app_state.status_text(state).startswith("Paused")
    state.paused, state.online = False, False
    assert app_state.status_text(state).startswith("Offline · last updated ")
    state.online = True
    stale = load_fixture("dashboard.json") | {
        "latest_payment_at": int(board.as_of) - 120
    }
    state.dashboard = Dashboard.from_json(stale)
    assert app_state.status_text(state).startswith("Generator stopped")


def test_camera_chips_move_to_the_top_on_narrow_maps():
    view = _map()
    view.size = (390.0, 420.0)  # a phone in portrait
    view._place_jumps()
    assert (view.jumps.top, view.jumps.bottom) == (12, None)
    view.size = (1000.0, 700.0)
    view._place_jumps()
    assert (view.jumps.top, view.jumps.bottom) == (None, 12)


# --- zip-code distribution popup ----------------------------------------------


def test_summary_uses_quartiles_and_counts_the_zeros():
    import stats

    values = [0.0, 0.0, 1.0, 2.0, 2.0, 3.0, 4.0, 7.0, 12.0, 95.0]
    summary = stats.summarize(values)
    assert summary is not None
    assert (summary.count, summary.minimum, summary.maximum) == (10, 0, 95)
    assert summary.median == 2.5
    assert (summary.lower_quartile, summary.upper_quartile) == (1.25, 6.25)
    assert summary.zero_share == 0.2
    assert stats.summarize([]) is None
    one = stats.summarize([5.0])
    assert one is not None and one.median == one.lower_quartile == 5


def test_standing_ranks_ties_together():
    import stats

    values = [0.0, 1.0, 3.0, 3.0, 8.0]
    assert stats.standing(values, 3.0) == stats.Standing(
        rank=2, count=5, below_share=0.4
    )
    assert stats.standing(values, 8.0).rank == 1
    assert stats.standing(values, 0.0).below_share == 0


def test_log_bins_widen_1_2_5_with_zeros_apart():
    import stats

    assert stats.log_edges(1, 95, whole=True) == [1, 2, 5, 10, 20, 50, 100]
    assert stats.log_edges(1.9, 556) == [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000]
    assert stats.log_edges(3, 3, whole=True) == [2, 5]  # one bin holding 3
    assert stats.log_edges(0.42, 0.42) == [0.2, 0.5]
    assert stats.log_edges(0.3, 0.9, whole=True) == [1, 2]  # counts start at 1
    # Too many 1-2-5 bins: whole powers of ten instead.
    wide = stats.log_edges(0.004, 30_000)
    assert wide == [0.001, 0.01, 0.1, 1, 10, 100, 1000, 10_000, 100_000]
    bins = stats.log_bins([0, 0, 0, 1, 1, 2, 3, 4, 7, 12, 40, 95], whole=True)
    assert [(b.low, b.high, b.count) for b in bins] == [
        (0, 0, 3), (1, 2, 2), (2, 5, 3), (5, 10, 1), (10, 20, 1), (20, 50, 1),
        (50, 100, 1),
    ]  # fmt: skip
    assert bins[0].is_zero and bins[0].holds(0) and not bins[1].holds(0)
    assert bins[2].holds(4.99) and not bins[2].holds(5)
    assert stats.log_bins([]) == [] and stats.log_bins([0.0])[0].count == 1
    # Empty bins stay, so the bars read as one scale.
    assert [b.count for b in stats.log_bins([1, 60], whole=True)] == [1, 0, 0, 0, 0, 1]


def test_zip_values_count_quiet_zip_codes_as_zero_but_dont_rate_them():
    import stats

    rows = {
        "10001": ZipActivity("10001", "NY", count=4, sum_cents=800, population=20_000),
        "10002": ZipActivity("10002", "NY", count=2, sum_cents=100, population=10),
    }
    codes = ["10001", "10002", "10003"]
    assert stats.zip_values(codes, rows, "count", False) == [4, 2, 0]
    assert stats.zip_values(codes, rows, "volume", False) == [800, 100, 0]
    # 10002 has too few residents, 10003 no row (no population): unrated.
    assert stats.zip_values(codes, rows, "count", True) == [per_capita_rate(4, 20_000)]


def test_zip_stats_popup_describes_the_clicked_zip_codes_state():
    from zip_stats import ZipStatsSheet

    view = _map()
    board = Dashboard.from_json(load_fixture("dashboard_CA.json"))
    rows = board.activity_by_zip()
    code = next(iter(rows))
    sheet = ZipStatsSheet()
    assert not sheet.is_open
    codes = view.zips_by_state["CA"]

    def show(code, codes, rows, metric="count", per_capita=False):
        sheet.show(
            kind="zip", code=code, name=f"{code} · Somewhere", group="California",
            group_possessive="California's", noun="zip code", codes=codes,
            rows=rows, metric=metric, per_capita=per_capita,
        )  # fmt: skip

    show(code, codes, rows)
    assert sheet.is_open and sheet.area == ("zip", code)
    assert sheet.title.value == "Payments per zip code · California"
    assert sheet.subtitle.value is not None
    assert sheet.subtitle.value.startswith(f"{code} · Somewhere: ")
    numbers = {c.controls[0].value: c.controls[1].value for c in sheet.numbers.controls}
    assert list(numbers) == ["Zip codes", "Median", "Middle half", "Max", "No payments"]
    assert numbers["Zip codes"] == f"{len(codes):,}"
    # The fixture's few payments leave most zip codes at 0.
    assert numbers["Median"] == "0" and numbers["No payments"].endswith("%")
    assert sheet.standing.value is not None
    assert sheet.standing.value.startswith("Busier than ")
    assert "of California's zip codes" in sheet.standing.value
    assert sheet.standing.value.endswith(f" of {len(codes):,}")
    # One bar per log bin, "none" first; the clicked zip code's bar is red
    # and the median's (none) outlined.
    groups = sheet.chart.groups
    labels = [label.label.value for label in sheet.chart.bottom_axis.labels]
    assert labels[0] == "none" and len(groups) == len(labels) > 2
    rods = [group.rods[0] for group in groups]
    assert sum(rod.color == "red" for rod in rods) == 1
    assert rods[0].border_side is not None
    assert sum(rod.to_y for rod in rods) == len(codes)
    # A zip code with no payments says so instead of a rank.
    quiet = next(c for c in codes if c not in rows)
    show(quiet, codes, rows)
    assert sheet.standing.value is not None
    assert sheet.standing.value.startswith("No payments, like ")
    assert rods[0].color != "red" and sheet.chart.groups[0].rods[0].color == "red"
    # A state without data: no numbers, a message instead of the chart.
    show(code, [], {}, "volume", True)
    assert sheet.empty.visible and not sheet.chart.visible
    assert sheet.empty.value == "No zip codes to measure yet."
    assert sheet.numbers.controls == []


def test_prefix_popup_compares_with_every_3_digit_area():
    from typing import Any, cast

    from zip_stats import ZipStatsSheet

    prefixes = geometry.load_prefixes()
    board = Dashboard.from_json(load_fixture("dashboard.json"))
    rows = board.activity_by_prefix()
    code = next(iter(rows))  # the busiest
    sheet = ZipStatsSheet()
    sheet.show(
        kind="prefix", code=code, name=f"{code}xx · Somewhere", group="United States",
        group_possessive="the country's", noun="3-digit zip area",
        codes=[p.prefix for p in prefixes], rows=rows, metric="count",
        per_capita=False,
    )  # fmt: skip
    assert sheet.area == ("prefix", code)
    assert sheet.title.value == "Payments per 3-digit zip area · United States"
    assert sheet.standing.value is not None
    assert sheet.standing.value.startswith("Busier than ")
    assert sheet.standing.value.endswith(
        f"% of the country's 3-digit zip areas · #1 of {len(prefixes):,}"
    )
    numbers = {
        c.controls[0].value: c.controls[1].value
        for c in cast(list[Any], sheet.numbers.controls)
    }
    assert numbers["3-digit zip areas"] == f"{len(prefixes):,}"
    swatches = [row.controls[1].value for row in cast(list[Any], sheet.key.controls)]
    assert swatches == ["3-digit zip areas", "This 3-digit zip area's bar",
                        "The median's bar"]  # fmt: skip


def _event(lon: float, lat: float):
    from types import SimpleNamespace
    from typing import Any, cast

    coordinates = SimpleNamespace(longitude=lon, latitude=lat)
    return cast(Any, SimpleNamespace(coordinates=coordinates))


def test_click_selects_the_state_and_right_click_opens_details():
    selected: list[str | None] = []
    details: list[tuple[str, str]] = []
    view = heatmap.HeatmapView(
        geometry.load_states(), geometry.load_zips(), geometry.load_prefixes(),
        on_select=selected.append, on_details=lambda *hit: details.append(hit),
    )  # fmt: skip
    view.camera = (39.1, -120.0, 7.5)  # Lake Tahoe: zip codes drawn
    view._show_zips_in_view()
    lon, lat = next(
        (x / 100, y / 100)
        for x in range(-12100, -11900, 7)
        for y in range(3850, 3950, 7)
        if (view._hit(x / 100, y / 100) or ("",))[0] == "zip"
    )
    zip_code = view.zip_index.find(lon, lat)
    assert zip_code is not None
    # A click on a zip code selects (zooms to) its state ...
    view._tap(_event(lon, lat))
    assert selected == [zip_code.state] and details == []
    # ... a right-click (or long press) opens its details.
    view._details(_event(lon, lat))
    assert details == [("zip", zip_code.zip)]
    # Zoomed out, the same point is in a 3-digit area.
    view.camera = geometry.camera_for_bbox(geometry.CONTIGUOUS_US, *view.size)
    view._show_zips_in_view()
    assert view.showing_prefixes
    view._details(_event(lon, lat))
    assert details[-1] == ("prefix", zip_code.zip[:3])
    view._tap(_event(lon, lat))
    assert selected[-1] == zip_code.state
    # Off the map, a right-click does nothing and a click deselects.
    view._details(_event(-140.0, 30.0))
    view._tap(_event(-140.0, 30.0))
    assert len(details) == 2 and selected[-1] is None


def test_country_view_colors_3_digit_areas_over_faded_states():
    view = heatmap.HeatmapView(
        geometry.load_states(), geometry.load_zips(), geometry.load_prefixes(),
        on_select=lambda _: None,
    )  # fmt: skip
    board = Dashboard.from_json(load_fixture("dashboard.json"))
    view.set_data(
        board.activity_by_state(), "count", board.activity_by_zip(),
        per_capita=False, zip_scales=board.zip_scales,
        prefix_activity=board.activity_by_prefix(),
    )  # fmt: skip
    assert view.showing_prefixes and not view.showing_zips
    assert view.prefix_layer.visible and view.scale == view.prefix_scale
    assert view.legend_range.value is not None
    assert view.legend_range.value.endswith("per 3-digit zip area")
    busiest = board.prefixes[0].prefix
    assert view.prefix_fills[busiest] == colors.PALETTE[-1]
    quiet = next(
        p.prefix for p in view.prefixes if p.prefix not in view.prefix_activity
    )
    assert view.prefix_fills[quiet] == "transparent"
    # Between the areas, the states are a faint gray, whatever their totals.
    faint = heatmap.ft.Colors.with_opacity(
        heatmap.STATE_FADE, colors.no_data_color(False)
    )
    assert view.fills[board.states[0].state] == faint == view.fills["WY"]
    # Zoomed in to a state, zip codes replace the areas.
    view.set_selected("CA")
    california = geometry.states_by_abbr()["CA"]
    view.camera = geometry.camera_for_bbox(california.bbox, *view.size)
    view._show_zips_in_view()
    assert view.showing_zips and not view.prefix_layer.visible


def test_3_digit_areas_cover_every_zip_codes_prefix():
    prefixes = geometry.load_prefixes()
    codes = {p.prefix for p in prefixes}
    assert len(prefixes) > 800
    assert {z.zip[:3] for z in geometry.load_zips()} == codes
    index = geometry.PrefixIndex(prefixes)
    manhattan = index.find(-73.98, 40.76)
    assert manhattan is not None and manhattan.prefix == "100"
    assert heatmap.prefix_name(manhattan) == "100xx · New York, NY"
    assert index.find(-140.0, 30.0) is None


def test_dashboard_prefixes_add_up_to_the_country():
    board = Dashboard.from_json(load_fixture("dashboard.json"))
    assert board.prefixes
    assert sum(p.count for p in board.prefixes) == board.kpis.count
    assert sum(p.sum_cents for p in board.prefixes) == board.kpis.sum_cents


def test_axis_ticks_are_round_multiples_from_zero_past_the_top():
    from stats import MAX_TICKS, axis_ticks

    assert axis_ticks(424) == (100, [0, 100, 200, 300, 400, 500])
    assert axis_ticks(569) == (200, [0, 200, 400, 600])
    assert axis_ticks(102.6) == (25, [0, 25, 50, 75, 100, 125])
    assert axis_ticks(0.3) == (0.1, [0, 0.1, 0.2, 0.3])  # no float noise
    assert axis_ticks(0) == (1, [0, 1])
    # Counts: whole-number steps only.
    assert axis_ticks(0.3, whole=True) == (1, [0, 1])
    assert axis_ticks(9, whole=True) == (2, [0, 2, 4, 6, 8, 10])
    for top in (1, 3, 7.5, 99, 1234, 25_800 * 1.1, 5e9):
        step, ticks = axis_ticks(top)
        assert ticks[0] == 0 and ticks[-2] < top <= ticks[-1]
        assert len(ticks) - 1 <= MAX_TICKS
        assert all(t == pytest.approx(i * step) for i, t in enumerate(ticks))
