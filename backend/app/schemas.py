"""Pydantic response models for the REST API.

They define the OpenAPI schema (``/docs``, ``/openapi.json``), and the
Flet app's API client parses the same JSON shapes. Amounts are integer
cents and timestamps Unix epoch seconds, as in the database.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class GeneratorHealth(BaseModel):
    """The periodic payments task, as this process sees it."""

    enabled: bool = Field(description="False when started with --api-only")
    running: bool
    interval_seconds: float | None
    batches: int = Field(description="Batches inserted since startup")
    payments: int = Field(description="Payments inserted since startup")
    last_batch_at: float | None
    last_batch_size: int | None
    last_error: str | None
    consecutive_errors: int


class Health(BaseModel):
    """``GET /api/v1/health``."""

    status: Literal["ok", "degraded"] = Field(
        description="degraded when the generator is enabled but not running, "
        "or its latest batch failed"
    )
    as_of: float = Field(description="Server time the data was read")
    schema_revision: str | None
    merchants: int
    latest_payment_at: int | None = Field(
        description="created_at of the newest payment; lets the app show "
        "'generator stopped' when it falls behind"
    )
    generator: GeneratorHealth


# --- Dashboard data ---------------------------------------------------------


class StateInfo(BaseModel):
    fips: str
    abbr: str
    name: str


class States(BaseModel):
    """``GET /api/v1/states``: the 50 states and DC."""

    as_of: float
    states: list[StateInfo]


class StateActivity(BaseModel):
    state: str = Field(description="Two-letter abbreviation")
    count: int
    sum_cents: int
    population: int | None = Field(
        default=None, description="2020 census residents, for per-capita rates"
    )


class Activity(BaseModel):
    """``GET /api/v1/activity/states``."""

    as_of: float
    window: int
    states: list[StateActivity] = Field(
        description="Every state with payments in the window, busiest first; "
        "states without payments are omitted"
    )


class ZipActivity(BaseModel):
    zipcode: str = Field(description="Five-digit zip code (ZCTA)")
    state: str = Field(description="Two-letter abbreviation of its merchants' state")
    count: int
    sum_cents: int
    population: int | None = Field(
        default=None,
        description="2020 census residents; small or null for mostly "
        "commercial zip codes",
    )


class PrefixActivity(BaseModel):
    prefix: str = Field(
        description="First three digits of a zip code: every zip code starting "
        "with them (roughly a USPS sectional center's area)"
    )
    count: int
    sum_cents: int
    population: int | None = Field(
        default=None, description="2020 census residents of its zip codes"
    )


class ZipActivityResponse(BaseModel):
    """``GET /api/v1/activity/zips``."""

    as_of: float
    window: int
    zips: list[ZipActivity] = Field(
        description="Every zip code with payments in the window, busiest "
        "first; zip codes without payments are omitted"
    )


class ScaleRange(BaseModel):
    """Where a map color scale starts and ends (log steps in between)."""

    low: float | None = Field(description="Smallest nonzero value; null if none")
    high: float | None = Field(
        description="Largest value, or the 99th percentile for per-capita rates"
    )
    capped: bool = Field(description="True when high is below the largest value")


class ZipScales(BaseModel):
    """The zip-code color scales, over every zip code in the country.

    The app colors zip codes on a country-wide scale but only receives the
    rows for the states it draws, so the server works the ranges out.
    """

    count: ScaleRange
    volume: ScaleRange
    count_per_capita: ScaleRange = Field(description="Payments per 100k residents")
    volume_per_capita: ScaleRange = Field(description="Cents per 100k residents")


class Kpis(BaseModel):
    count: int
    sum_cents: int
    per_second: float
    population: int | None = Field(
        default=None, description="Residents of the selected state, or the US"
    )


class KpisResponse(Kpis):
    """``GET /api/v1/kpis``."""

    as_of: float
    window: int
    state: str | None


class MinutePoint(BaseModel):
    minute: int = Field(description="Epoch seconds at the start of the minute")
    count: int
    sum_cents: int


class Timeseries(BaseModel):
    """``GET /api/v1/timeseries``: one point per minute, oldest first."""

    as_of: float
    minutes: int
    state: str | None
    points: list[MinutePoint]


class TopMerchant(BaseModel):
    id: int
    name: str
    brand: str | None
    specialty: str
    city: str
    state: str
    count: int
    sum_cents: int


class TopMerchants(BaseModel):
    """``GET /api/v1/merchants/top``."""

    as_of: float
    window: int
    state: str | None
    brand: str | None
    merchants: list[TopMerchant]


class Dashboard(BaseModel):
    """``GET /api/v1/dashboard``: everything one app refresh needs."""

    as_of: float
    window: int
    state: str | None = Field(description="The selected state, or null for the US")
    metric: Literal["count", "volume"]
    latest_payment_at: int | None
    states: list[StateActivity] = Field(
        description="Every state with payments in the window, busiest first, "
        "regardless of the selected state (the map colors all of them)"
    )
    zips: list[ZipActivity] = Field(
        description="The zip codes with payments in the window in the "
        "states named by zip_states (none when it is omitted), busiest first"
    )
    zip_scales: ZipScales = Field(
        description="Color scale ranges over every zip code in the country"
    )
    prefixes: list[PrefixActivity] = Field(
        description="Every 3-digit zip-code area with payments in the window, "
        "busiest first, regardless of the selected state (the map's country "
        "view colors all of them)"
    )
    kpis: Kpis = Field(description="Totals for the selected state, or the US")
    timeseries: list[MinutePoint] = Field(
        description="The last 60 minutes, per minute, for the selected state "
        "or the US"
    )
    top_merchants: list[TopMerchant]
