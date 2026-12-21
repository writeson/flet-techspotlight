"""UI tests: the app in the Flet test host, against the stub API.

Run with ``uv run flet test --tests-dir .`` (device mode: the app runs in
the test host, and these tests drive it through the widget tree). The
stub's request log shows what the app asked the API for.
"""

from __future__ import annotations

import time

import flet.testing as ftt
import pytest

from stub_api import StubApi, load_fixture

NATIONAL = load_fixture("dashboard.json")
CALIFORNIA = load_fixture("dashboard_CA.json")


@pytest.fixture(autouse=True)
def api(stub_api: StubApi) -> StubApi:
    stub_api.requests.clear()
    return stub_api


async def wait_for_text(
    flet_app: ftt.FletTestApp, pattern: str, timeout: float = 15.0
) -> None:
    """Pump until some text matches ``pattern`` (a regular expression)."""
    tester = flet_app.tester
    deadline = time.monotonic() + timeout
    while (await tester.find_by_text_containing(pattern)).count == 0:
        if time.monotonic() > deadline:
            raise AssertionError(f"no text matching {pattern!r}")
        await tester.pump(200)


def dashboard_requests(api: StubApi) -> list[dict[str, str]]:
    return [params for path, params in api.requests if path == "/api/v1/dashboard"]


def payments(board: dict) -> str:
    return f"^{board['kpis']['count']:,} payments$"


async def test_loads_and_shows_the_fixture_numbers(flet_app: ftt.FletTestApp, api):
    await wait_for_text(flet_app, payments(NATIONAL))
    await wait_for_text(flet_app, "^Live · updated")
    tester = flet_app.tester
    assert (await tester.find_by_key("map")).count == 1
    assert (await tester.find_by_text("United States")).count == 1
    assert dashboard_requests(api)[0] == {
        "window": "900",
        "metric": "count",
        "top": "10",
    }
    # The busiest merchant in the fixture is listed.
    assert (await tester.find_by_text(NATIONAL["top_merchants"][0]["name"])).count >= 1


async def pick_state(flet_app: ftt.FletTestApp, label: str) -> None:
    tester = flet_app.tester
    await tester.tap(await tester.find_by_key("state_filter"))
    await tester.pump_and_settle()
    await tester.tap((await tester.find_by_text(label)).last)


async def test_picking_a_state_filters_the_panel(flet_app: ftt.FletTestApp, api):
    await wait_for_text(flet_app, payments(NATIONAL))
    tester = flet_app.tester
    await tester.tap(await tester.find_by_key("state_filter"))
    await tester.pump_and_settle()
    await tester.tap((await tester.find_by_text("California (CA)")).last)
    await wait_for_text(flet_app, payments(CALIFORNIA))
    assert (await tester.find_by_text("California")).count >= 1
    assert dashboard_requests(api)[-1]["state"] == "CA"


async def test_metric_toggle_changes_the_legend_units(flet_app: ftt.FletTestApp, api):
    # The map starts on the 3-digit zip area view.
    await wait_for_text(flet_app, r"payments per 3-digit zip area$")
    tester = flet_app.tester
    await tester.tap(await tester.find_by_text("$ Volume"))
    await wait_for_text(flet_app, r"^\$.* per 3-digit zip area$")
    assert dashboard_requests(api)[-1]["metric"] == "volume"
    await tester.tap(await tester.find_by_text("Count"))
    await wait_for_text(flet_app, r"payments per 3-digit zip area$")


async def test_map_starts_on_3_digit_areas_and_shows_zip_codes_for_a_state(
    flet_app: ftt.FletTestApp, api
):
    # Zoomed out to the whole country: 3-digit zip areas, and a hint.
    await wait_for_text(flet_app, "^Zoom in or pick a state to see zip codes$")
    await wait_for_text(flet_app, r"payments per 3-digit zip area$")
    await wait_for_text(flet_app, "^Top states by payments$")
    # There is no manual switch any more.
    assert (await flet_app.tester.find_by_key("level")).count == 0
    await pick_state(flet_app, "California (CA)")
    # Picking a state zooms in and draws its zip codes.
    await wait_for_text(flet_app, r"payments per zip code$")
    await wait_for_text(flet_app, "^Top zip codes in California by payments$")
    assert (await flet_app.tester.find_by_key("zoom_hint")).count == 0


async def test_per_capita_toggle(flet_app: ftt.FletTestApp, api):
    await wait_for_text(flet_app, r"payments per 3-digit zip area$")
    tester = flet_app.tester
    before = len(dashboard_requests(api))
    await tester.tap(await tester.find_by_text("Per 100k residents"))
    await wait_for_text(flet_app, r"payments per 100k residents, by 3-digit zip area$")
    await wait_for_text(flet_app, "^Top states by payments per 100k residents$")
    # Populations come with the data, so the switch doesn't refetch.
    assert len(dashboard_requests(api)) == before
    await tester.tap(await tester.find_by_text("Total"))
    await wait_for_text(flet_app, r"payments per 3-digit zip area$")


async def test_offline_then_recovers(flet_app: ftt.FletTestApp, api: StubApi):
    await wait_for_text(flet_app, "^Live · updated")
    tester = flet_app.tester
    api.stop()
    try:
        # A filter change refreshes at once instead of waiting 5 s.
        await tester.tap(await tester.find_by_text("5m"))
        await wait_for_text(flet_app, "^Offline · last updated")
        # The last data stays on screen.
        assert (await tester.find_by_text_containing(payments(NATIONAL))).count == 1
    finally:
        api.start()
    # The first retry comes 5 s after the failure.
    await wait_for_text(flet_app, "^Live · updated", timeout=20)


async def test_pause_stops_updates(flet_app: ftt.FletTestApp, api: StubApi):
    await wait_for_text(flet_app, "^Live · updated")
    tester = flet_app.tester
    await tester.tap(await tester.find_by_key("pause"))
    await wait_for_text(flet_app, "^Paused · updated")
    before = len(api.requests)
    await tester.tap(await tester.find_by_text("1h"))
    await tester.pump(1500)
    assert len(api.requests) == before
    await tester.tap(await tester.find_by_key("pause"))
    await wait_for_text(flet_app, "^Live · updated")
    assert dashboard_requests(api)[-1]["window"] == "3600"


async def test_theme_toggle(flet_app: ftt.FletTestApp):
    await wait_for_text(flet_app, "^Live · updated")
    tester = flet_app.tester
    assert (await tester.find_by_tooltip("Dark mode")).count == 1
    await tester.tap(await tester.find_by_key("theme"))
    # The redraw after the switch can take a moment.
    started = time.monotonic()
    while (await tester.find_by_tooltip("Light mode")).count == 0:
        assert time.monotonic() - started < 15, "theme didn't switch in 15 s"
        await tester.pump(200)
    print(f"theme switched in {time.monotonic() - started:.1f} s")
    await wait_for_text(flet_app, "^Live · updated")
