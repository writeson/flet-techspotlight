"""The data the UI shows, parsed from the API's JSON.

The shapes follow ``backend/app/schemas.py``. The contract fixtures in
``frontend/tests/fixtures/api`` are real responses, and the tests parse
them, so a change to the API breaks the tests instead of the app.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

Metric = Literal["count", "volume"]

#: Per-capita rates are per this many residents.
PER_CAPITA = 100_000
#: Areas with fewer residents get no rate (gray): a mostly commercial zip
#: code with 50 residents and a busy clinic would otherwise top the scale.
MIN_POPULATION = 1_000


def per_capita_rate(value: float, population: int | None) -> float | None:
    """``value`` per 100k residents, or ``None`` when there are too few."""
    if population is None or population < MIN_POPULATION:
        return None
    return value / population * PER_CAPITA


@dataclass(frozen=True)
class StateActivity:
    state: str
    count: int
    sum_cents: int
    population: int | None = None

    def value(self, metric: Metric) -> int:
        return self.count if metric == "count" else self.sum_cents

    def measure(self, metric: Metric, per_capita: bool = False) -> float | None:
        """The total, or the rate per 100k residents (``None``: too few)."""
        value = self.value(metric)
        return per_capita_rate(value, self.population) if per_capita else value


@dataclass(frozen=True)
class ZipActivity:
    zipcode: str
    state: str
    count: int
    sum_cents: int
    population: int | None = None

    def value(self, metric: Metric) -> int:
        return self.count if metric == "count" else self.sum_cents

    def measure(self, metric: Metric, per_capita: bool = False) -> float | None:
        """The total, or the rate per 100k residents (``None``: too few)."""
        value = self.value(metric)
        return per_capita_rate(value, self.population) if per_capita else value


@dataclass(frozen=True)
class PrefixActivity:
    """A 3-digit zip area: every zip code starting with ``prefix``."""

    prefix: str
    count: int
    sum_cents: int
    population: int | None = None

    def value(self, metric: Metric) -> int:
        return self.count if metric == "count" else self.sum_cents

    def measure(self, metric: Metric, per_capita: bool = False) -> float | None:
        """The total, or the rate per 100k residents (``None``: too few)."""
        value = self.value(metric)
        return per_capita_rate(value, self.population) if per_capita else value


@dataclass(frozen=True)
class ScaleRange:
    """Where a color scale starts and ends (see ``colors.ColorScale``)."""

    low: float | None
    high: float | None
    capped: bool = False


@dataclass(frozen=True)
class ZipScales:
    """The zip-code scale ranges over the whole country, from the API: the
    dashboard only carries the zip codes of the states the map draws."""

    count: ScaleRange
    volume: ScaleRange
    count_per_capita: ScaleRange
    volume_per_capita: ScaleRange

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> ZipScales:
        return cls(**{name: ScaleRange(**data[name]) for name in data})

    def get(self, metric: Metric, per_capita: bool) -> ScaleRange:
        name = f"{metric}_per_capita" if per_capita else metric
        return getattr(self, name)


@dataclass(frozen=True)
class Kpis:
    count: int
    sum_cents: int
    per_second: float
    population: int | None = None


@dataclass(frozen=True)
class MinutePoint:
    minute: int  # epoch seconds at the start of the minute
    count: int
    sum_cents: int

    def value(self, metric: Metric) -> int:
        return self.count if metric == "count" else self.sum_cents


@dataclass(frozen=True)
class TopMerchant:
    id: int
    name: str
    brand: str | None
    specialty: str
    city: str
    state: str
    count: int
    sum_cents: int

    def value(self, metric: Metric) -> int:
        return self.count if metric == "count" else self.sum_cents


@dataclass(frozen=True)
class Dashboard:
    """One refresh: what ``GET /api/v1/dashboard`` returns."""

    as_of: float
    window: int
    state: str | None
    metric: Metric
    latest_payment_at: int | None
    states: tuple[StateActivity, ...]
    #: Only the states the app asked for (``zip_states``).
    zips: tuple[ZipActivity, ...]
    kpis: Kpis
    timeseries: tuple[MinutePoint, ...]
    top_merchants: tuple[TopMerchant, ...]
    #: Over every zip code in the country; ``None`` from an older API.
    zip_scales: ZipScales | None = None
    #: Every 3-digit zip area with payments (empty from an older API).
    prefixes: tuple[PrefixActivity, ...] = ()

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Dashboard:
        return cls(
            as_of=float(data["as_of"]),
            window=int(data["window"]),
            state=data.get("state"),
            metric=data.get("metric", "count"),
            latest_payment_at=data.get("latest_payment_at"),
            states=tuple(StateActivity(**s) for s in data["states"]),
            zips=tuple(ZipActivity(**z) for z in data.get("zips", [])),
            kpis=Kpis(**data["kpis"]),
            timeseries=tuple(MinutePoint(**p) for p in data["timeseries"]),
            top_merchants=tuple(TopMerchant(**m) for m in data["top_merchants"]),
            zip_scales=(
                ZipScales.from_json(data["zip_scales"])
                if data.get("zip_scales")
                else None
            ),
            prefixes=tuple(PrefixActivity(**p) for p in data.get("prefixes", [])),
        )

    def activity_by_state(self) -> dict[str, StateActivity]:
        return {s.state: s for s in self.states}

    def activity_by_zip(self) -> dict[str, ZipActivity]:
        return {z.zipcode: z for z in self.zips}

    def activity_by_prefix(self) -> dict[str, PrefixActivity]:
        return {p.prefix: p for p in self.prefixes}


@dataclass(frozen=True)
class Health:
    """What ``GET /api/v1/health`` returns (the parts the app uses)."""

    status: str
    as_of: float
    schema_revision: str | None
    merchants: int
    latest_payment_at: int | None

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Health:
        return cls(
            status=data["status"],
            as_of=float(data["as_of"]),
            schema_revision=data.get("schema_revision"),
            merchants=int(data["merchants"]),
            latest_payment_at=data.get("latest_payment_at"),
        )
