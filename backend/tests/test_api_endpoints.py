"""The dashboard endpoints: results against plain SQL, validation, the cache,
and the contract fixtures the Flet app's tests read.

The payments here are generated with a fixed seed at a fixed clock, so the
responses are the same on every run. ``test_contract_fixtures`` keeps
``frontend/tests/fixtures/api/*.json`` equal to them: when a response shape
changes on purpose, regenerate the fixtures with

    UPDATE_API_FIXTURES=1 uv run pytest test_api_endpoints.py

and commit them with the change, so the app's tests see the new shape.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import random
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import api
import generator
import pytest
from fastapi.testclient import TestClient
from queries import create_read_engine

#: The frozen "now" for these tests: 2027-01-15 08:00 UTC (a weekday morning).
NOW = 1_800_000_000
FIXTURES = (
    Path(__file__).resolve().parents[2] / "frontend" / "tests" / "fixtures" / "api"
)


def _fill(path: Path) -> None:
    """Insert 90 minutes of payments ending at ``NOW``, a batch per 10 s."""
    connection = sqlite3.connect(path)
    world = generator.load_world(connection)
    rng = random.Random(7)
    rows = []
    for step in range(540):
        moment = datetime.fromtimestamp(NOW - step * 10, timezone.utc)
        rows += generator.build_batch(world, rng, now=moment, size=12)
    connection.executemany(
        "INSERT INTO payments (created_at, amount_cents, zipcode, state, "
        "state_name, merchant_id) VALUES (:created_at, :amount_cents, :zipcode, "
        ":state, :state_name, :merchant_id)",
        rows,
    )
    connection.commit()
    connection.close()


@pytest.fixture
def payments_db(merchant_db: Path) -> Path:
    _fill(merchant_db)
    return merchant_db


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def client(payments_db: Path):
    app = api.create_app(
        path=payments_db, generate=False, cache_seconds=0, clock=Clock(NOW)
    )
    with TestClient(app) as test_client:
        yield test_client


def sql(path: Path, query: str, *params) -> list[tuple]:
    connection = sqlite3.connect(path)
    try:
        return connection.execute(query, params).fetchall()
    finally:
        connection.close()


def test_states_are_the_fifty_and_dc(client):
    body = client.get("/api/v1/states").json()
    # The fixture reference data has three states.
    assert [s["abbr"] for s in body["states"]] == ["CA", "NY", "WY"]
    assert body["states"][0] == {"fips": "06", "abbr": "CA", "name": "California"}


@pytest.mark.parametrize("window", [300, 900, 3600])
def test_activity_matches_sql(client, payments_db, window):
    body = client.get("/api/v1/activity/states", params={"window": window}).json()
    expected = sql(
        payments_db,
        "SELECT state, COUNT(*), SUM(amount_cents) FROM payments "
        "WHERE created_at >= ? GROUP BY state",
        NOW - window,
    )
    assert {(s["state"], s["count"], s["sum_cents"]) for s in body["states"]} == set(
        expected
    )
    counts = [s["count"] for s in body["states"]]
    assert counts == sorted(counts, reverse=True)
    assert body["window"] == window and body["as_of"] == NOW


@pytest.mark.parametrize("window", [300, 3600])
def test_zip_activity_matches_sql(client, payments_db, window):
    body = client.get("/api/v1/activity/zips", params={"window": window}).json()
    expected = sql(
        payments_db,
        "SELECT zipcode, state, COUNT(*), SUM(amount_cents) FROM payments "
        "WHERE created_at >= ? GROUP BY zipcode",
        NOW - window,
    )
    assert {
        (z["zipcode"], z["state"], z["count"], z["sum_cents"]) for z in body["zips"]
    } == set(expected)
    counts = [z["count"] for z in body["zips"]]
    assert counts == sorted(counts, reverse=True)
    assert body["window"] == window and body["as_of"] == NOW


def test_populations_come_from_zcta_density(client, payments_db):
    body = client.get(
        "/api/v1/dashboard", params={"window": 3600, "zip_states": "CA,NY,WY"}
    ).json()
    by_state = dict(
        sql(
            payments_db,
            "SELECT s.state_abbr, SUM(d.population) FROM zcta_density AS d "
            "JOIN us_states AS s ON s.state_fips = d.state_fips GROUP BY 1",
        )
    )
    by_zip = dict(sql(payments_db, "SELECT zcta5, population FROM zcta_density"))
    assert body["states"] and body["zips"]
    for row in body["states"]:
        assert row["population"] == by_state[row["state"]] > 0
    for row in body["zips"]:
        assert row["population"] == by_zip[row["zipcode"]]
    assert body["kpis"]["population"] == sum(by_state.values())
    ca = client.get("/api/v1/kpis", params={"state": "CA"}).json()
    assert ca["population"] == by_state["CA"]


@pytest.mark.parametrize("state", [None, "CA", "ny"])
def test_kpis_match_sql(client, payments_db, state):
    params = {"window": 300} | ({"state": state} if state else {})
    body = client.get("/api/v1/kpis", params=params).json()
    where = " AND state = ?" if state else ""
    count, total = sql(
        payments_db,
        "SELECT COUNT(*), COALESCE(SUM(amount_cents), 0) FROM payments "
        "WHERE created_at >= ?" + where,
        *([NOW - 300] + ([state.upper()] if state else [])),
    )[0]
    assert (body["count"], body["sum_cents"]) == (count, total)
    assert body["per_second"] == pytest.approx(count / 300)
    assert body["state"] == (state.upper() if state else None)


def test_timeseries_is_zero_filled_and_matches_sql(client, payments_db):
    body = client.get("/api/v1/timeseries", params={"minutes": 120}).json()
    points = body["points"]
    assert len(points) == 120
    minutes = [p["minute"] for p in points]
    assert minutes == list(range(minutes[0], minutes[0] + 120 * 60, 60))
    assert minutes[-1] == NOW // 60 * 60
    # Payments cover the last 90 minutes only, so the oldest minutes are empty.
    assert points[0] == {"minute": minutes[0], "count": 0, "sum_cents": 0}
    total = sql(
        payments_db, "SELECT COUNT(*) FROM payments WHERE created_at >= ?", minutes[0]
    )[0][0]
    assert sum(p["count"] for p in points) == total


@pytest.mark.parametrize("metric", ["count", "volume"])
def test_top_merchants_match_sql(client, payments_db, metric):
    body = client.get(
        "/api/v1/merchants/top", params={"window": 3600, "n": 5, "metric": metric}
    ).json()
    order = "COUNT(*)" if metric == "count" else "SUM(amount_cents)"
    expected = sql(
        payments_db,
        f"SELECT merchant_id, COUNT(*), SUM(amount_cents) FROM payments "
        f"WHERE created_at >= ? GROUP BY merchant_id "
        f"ORDER BY {order} DESC, merchant_id LIMIT 5",
        NOW - 3600,
    )
    assert [(m["id"], m["count"], m["sum_cents"]) for m in body["merchants"]] == [
        tuple(row) for row in expected
    ]


def test_top_merchants_by_brand(client):
    body = client.get(
        "/api/v1/merchants/top",
        params={"window": 3600, "n": 50, "brand": "Aspen Dental"},
    ).json()
    assert body["merchants"]
    assert {m["brand"] for m in body["merchants"]} == {"Aspen Dental"}


def test_dashboard_zips_only_for_the_states_asked(client):
    everywhere = client.get("/api/v1/activity/zips", params={"window": 3600}).json()
    assert {z["state"] for z in everywhere["zips"]} == {"CA", "NY", "WY"}
    none = client.get("/api/v1/dashboard", params={"window": 3600}).json()
    assert none["zips"] == []
    some = client.get(
        "/api/v1/dashboard", params={"window": 3600, "zip_states": "wy, CA"}
    ).json()
    assert some["zips"] == [z for z in everywhere["zips"] if z["state"] != "NY"]
    # The scales span the whole country either way.
    assert none["zip_scales"] == some["zip_scales"]


def test_dashboard_prefixes_total_their_zip_codes(client, payments_db):
    zips = client.get("/api/v1/activity/zips", params={"window": 3600}).json()["zips"]
    body = client.get(
        "/api/v1/dashboard", params={"window": 3600, "state": "CA"}
    ).json()
    expected: dict[str, list[int]] = {}
    for row in zips:
        entry = expected.setdefault(row["zipcode"][:3], [0, 0])
        entry[0] += row["count"]
        entry[1] += row["sum_cents"]
    prefixes = body["prefixes"]
    # The whole country whatever the selected state, busiest first.
    assert {p["prefix"]: [p["count"], p["sum_cents"]] for p in prefixes} == expected
    assert [p["count"] for p in prefixes] == sorted(
        (p["count"] for p in prefixes), reverse=True
    )
    populations: dict[str, int] = {}
    for zcta, population in sql(
        payments_db, "SELECT zcta5, population FROM zcta_density"
    ):
        populations[zcta[:3]] = populations.get(zcta[:3], 0) + population
    for row in prefixes:
        assert row["population"] == populations[row["prefix"]]


def _app_scale(values, cap=None):
    """The app's ColorScale.from_values (frontend/app/colors.py)."""
    nonzero = sorted(v for v in values if v is not None and v > 0)
    if not nonzero:
        return {"low": None, "high": None, "capped": False}
    high = nonzero[-1]
    if cap is not None:
        high = nonzero[max(0, math.ceil(cap * len(nonzero)) - 1)]
    return {"low": nonzero[0], "high": high, "capped": high < nonzero[-1]}


def test_zip_scales_match_the_app_over_every_zip_code(client):
    zips = client.get("/api/v1/activity/zips", params={"window": 3600}).json()["zips"]
    scales = client.get("/api/v1/dashboard", params={"window": 3600}).json()[
        "zip_scales"
    ]

    def rate(value, population):
        if population is None or population < api.MIN_POPULATION:
            return None
        return value / population * api.PER_CAPITA

    assert scales["count"] == _app_scale([z["count"] for z in zips])
    assert scales["volume"] == _app_scale([z["sum_cents"] for z in zips])
    assert scales["count_per_capita"] == _app_scale(
        [rate(z["count"], z["population"]) for z in zips], api.CAP_QUANTILE
    )
    assert scales["volume_per_capita"] == _app_scale(
        [rate(z["sum_cents"], z["population"]) for z in zips], api.CAP_QUANTILE
    )
    assert scales["count"]["low"] >= 1 and not scales["count"]["capped"]


def test_dashboard_combines_the_parts(client):
    params = {"window": 900, "state": "CA", "top": 3, "zip_states": "CA"}
    body = client.get("/api/v1/dashboard", params=params).json()
    kpis = client.get("/api/v1/kpis", params={"window": 900, "state": "CA"}).json()
    activity = client.get("/api/v1/activity/states", params={"window": 900}).json()
    zips = client.get("/api/v1/activity/zips", params={"window": 900}).json()
    series = client.get("/api/v1/timeseries", params={"state": "CA"}).json()
    top = client.get(
        "/api/v1/merchants/top", params={"window": 900, "state": "CA", "n": 3}
    ).json()
    assert body["kpis"] == {
        k: kpis[k] for k in ("count", "sum_cents", "per_second", "population")
    }
    # The map stays national while the panel follows the state.
    assert body["states"] == activity["states"]
    assert body["zips"] == [z for z in zips["zips"] if z["state"] == "CA"]
    assert body["timeseries"] == series["points"]
    assert body["top_merchants"] == top["merchants"]
    assert body["latest_payment_at"] <= NOW
    assert body["metric"] == "count"


@pytest.mark.parametrize(
    ("path", "params"),
    [
        ("/api/v1/kpis", {"window": 60}),
        ("/api/v1/kpis", {"state": "ZZ"}),
        ("/api/v1/dashboard", {"state": "OH"}),  # real, but not in the fixture
        ("/api/v1/dashboard", {"zip_states": "CA,ZZ"}),
        ("/api/v1/dashboard", {"metric": "average"}),
        ("/api/v1/merchants/top", {"n": 0}),
        ("/api/v1/timeseries", {"minutes": 5000}),
    ],
)
def test_bad_parameters_are_422(client, path, params):
    response = client.get(path, params=params)
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"][0] == "query"


def test_responses_are_cached(payments_db):
    clock = Clock(NOW)
    ticks = Clock(0.0)
    app = api.create_app(path=payments_db, generate=False, clock=clock)
    with TestClient(app) as client:
        app.state.backend.cache.clock = ticks
        first = client.get("/api/v1/kpis").json()
        clock.now += 30  # a fresh query would see a different as_of
        assert client.get("/api/v1/kpis").json() == first
        ticks.now += api.CACHE_SECONDS + 0.1
        assert client.get("/api/v1/kpis").json()["as_of"] == NOW + 30


def test_cache_drops_expired_entries():
    """Expired entries (and their locks) go when a new entry is stored, so
    the cache can't grow without bound as request keys change."""
    ticks = Clock(0.0)
    cache = api.ResponseCache(ttl=5, clock=ticks)
    calls: list[str] = []

    def compute(value: str):
        async def run() -> str:
            calls.append(value)
            return value

        return run

    async def scenario() -> None:
        assert await cache.get("a", compute("a1")) == "a1"
        assert await cache.get("b", compute("b1")) == "b1"
        ticks.now += 3
        assert await cache.get("a", compute("a2")) == "a1"  # still fresh
        ticks.now += 3  # both expired now
        assert await cache.get("c", compute("c1")) == "c1"

    asyncio.run(scenario())
    assert calls == ["a1", "b1", "c1"]
    assert set(cache._entries) == {"c"}
    assert set(cache._locks) == {"c"}


def test_totals_reread_the_directory_for_a_new_merchant(payments_db, monkeypatch):
    """A payment from a merchant the backend hasn't seen (one added while it
    runs, e.g. by init_merchants.py --replace) makes it reread the merchant
    directory instead of dropping or failing on that merchant."""
    since = NOW - 900
    reads = 0
    real_directory = api.queries.merchant_directory

    async def counting_directory(engine):
        nonlocal reads
        reads += 1
        return await real_directory(engine)

    monkeypatch.setattr(api.queries, "merchant_directory", counting_directory)

    def add_merchant_with_a_payment() -> int:
        connection = sqlite3.connect(payments_db)
        specialty, city, state, state_name, zipcode = connection.execute(
            "SELECT specialty, city, state, state_name, zipcode FROM merchants "
            "ORDER BY id LIMIT 1"
        ).fetchone()
        merchant_id = connection.execute(
            "INSERT INTO merchants (name, brand, specialty, street_address, city, "
            "state, state_name, zipcode, activity_weight, created_at) "
            "VALUES ('Brand New Practice', NULL, ?, '1 Main St', ?, ?, ?, ?, 1.0, ?)",
            (specialty, city, state, state_name, zipcode, NOW),
        ).lastrowid
        connection.execute(
            "INSERT INTO payments (created_at, amount_cents, zipcode, state, "
            "state_name, merchant_id) VALUES (?, 2500, ?, ?, ?, ?)",
            (NOW - 60, zipcode, state, state_name, merchant_id),
        )
        connection.commit()
        connection.close()
        assert merchant_id is not None
        return merchant_id

    async def scenario():
        engine = create_read_engine(payments_db)
        backend = api.Backend(read_engine=engine)
        try:
            before = await backend.totals(since, 900)
            assert reads == 1
            merchant_id = add_merchant_with_a_payment()
            after = await backend.totals(since, 900)
            assert reads == 2
            # The reread directory is kept: the next request reads none.
            again = await backend.totals(since, 900)
            assert reads == 2
        finally:
            await engine.dispose()
        return before, after, again, merchant_id

    before, after, again, merchant_id = asyncio.run(scenario())
    assert merchant_id not in before.directory
    assert after.by_merchant[merchant_id] == (1, 2500)
    assert after.directory[merchant_id].name == "Brand New Practice"
    assert again.directory[merchant_id].name == "Brand New Practice"
    # Every merchant with payments in the window can be named.
    assert set(after.by_merchant) <= set(after.directory)


def test_endpoints_never_write(payments_db):
    before = sql(payments_db, "SELECT COUNT(*), MAX(id) FROM payments")
    app = api.create_app(path=payments_db, generate=False, clock=Clock(NOW))
    with TestClient(app) as client:
        for path in (
            "states",
            "activity/states",
            "activity/zips",
            "kpis",
            "timeseries",
            "merchants/top",
            "dashboard",
        ):
            assert client.get(f"/api/v1/{path}").status_code == 200
    assert sql(payments_db, "SELECT COUNT(*), MAX(id) FROM payments") == before


def test_cors_is_off_unless_asked(payments_db):
    origin = {"Origin": "http://localhost:8550"}
    with TestClient(api.create_app(path=payments_db, generate=False)) as client:
        headers = client.get("/api/v1/health", headers=origin).headers
        assert "access-control-allow-origin" not in headers
    app = api.create_app(
        path=payments_db, generate=False, cors_origins=["http://localhost:8550"]
    )
    with TestClient(app) as client:
        headers = client.get("/api/v1/health", headers=origin).headers
        assert headers["access-control-allow-origin"] == "http://localhost:8550"


CONTRACT = {
    "dashboard.json": ("/api/v1/dashboard", {"window": 900}),
    "dashboard_CA.json": (
        "/api/v1/dashboard",
        {"window": 900, "state": "CA", "zip_states": "CA"},
    ),
    "dashboard_volume_1h.json": (
        "/api/v1/dashboard",
        {"window": 3600, "metric": "volume"},
    ),
    "health.json": ("/api/v1/health", {}),
    "states.json": ("/api/v1/states", {}),
}


def test_contract_fixtures(client):
    """The frontend's fixtures are real responses; fail when they drift."""
    update = os.environ.get("UPDATE_API_FIXTURES") == "1"
    stale = []
    for name, (path, params) in CONTRACT.items():
        response = client.get(path, params=params)
        assert response.status_code == 200, (name, response.text)
        text = json.dumps(response.json(), indent=2, sort_keys=True) + "\n"
        target = FIXTURES / name
        if update:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        elif not target.exists() or target.read_text() != text:
            stale.append(name)
    assert (
        not stale
    ), f"stale API fixtures {stale}: rerun with UPDATE_API_FIXTURES=1 and commit them"
