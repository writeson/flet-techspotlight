"""The data the UI shows, parsed from the API's JSON.

The shapes follow ``backend/app/schemas.py``. The contract fixtures in
``frontend/tests/fixtures/api`` are real responses, and the tests parse
them, so a change to the API breaks the tests instead of the app.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

Metric = Literal["count", "volume"]


@dataclass(frozen=True)
class StateActivity:
    state: str
    count: int
    sum_cents: int

    def value(self, metric: Metric) -> int:
        return self.count if metric == "count" else self.sum_cents


@dataclass(frozen=True)
class Kpis:
    count: int
    sum_cents: int
    per_second: float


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
    kpis: Kpis
    timeseries: tuple[MinutePoint, ...]
    top_merchants: tuple[TopMerchant, ...]

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Dashboard:
        return cls(
            as_of=float(data["as_of"]),
            window=int(data["window"]),
            state=data.get("state"),
            metric=data.get("metric", "count"),
            latest_payment_at=data.get("latest_payment_at"),
            states=tuple(StateActivity(**s) for s in data["states"]),
            kpis=Kpis(**data["kpis"]),
            timeseries=tuple(MinutePoint(**p) for p in data["timeseries"]),
            top_merchants=tuple(TopMerchant(**m) for m in data["top_merchants"]),
        )

    def activity_by_state(self) -> dict[str, StateActivity]:
        return {s.state: s for s in self.states}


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
