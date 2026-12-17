"""Unit tests for the modules that don't need Flet: no app host needed."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

import app_state
import colors
import geometry
import settings
from api_client import ApiClient, ApiError
from models import Dashboard, Health
from refresh import Backoff, Refresher
from stub_api import FIXTURES, load_fixture

# --- colors -----------------------------------------------------------------


def test_scale_spans_lowest_to_highest_step():
    scale = colors.ColorScale.from_values([0, 3, 40, 900])
    assert scale.step(3) == 1
    assert scale.step(900) == 9
    assert scale.color(3) == colors.PALETTE[0] == "#313695"
    assert scale.color(900) == colors.PALETTE[-1] == "#a50026"
    middle = scale.step(40)
    assert middle is not None and 1 < middle < 9


def test_zero_is_gray_not_blue():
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
            return await client.dashboard(window=900, state="CA", metric="count")
        finally:
            await client.aclose()

    board = asyncio.run(go())
    assert seen["path"] == "/api/v1/dashboard"
    assert seen["params"] == {
        "window": "900",
        "state": "CA",
        "metric": "count",
        "top": "10",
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
