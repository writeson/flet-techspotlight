"""What the user has chosen and what the app last heard from the API."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime

from models import Dashboard, Metric
from settings import DEFAULT_WINDOW

#: Without a payment this recent, the generator is reported as stopped.
GENERATOR_STALE_SECONDS = 60


@dataclass
class AppState:
    selected: str | None = None
    metric: Metric = "count"
    per_capita: bool = False
    window: int = DEFAULT_WINDOW
    aspen_only: bool = False
    paused: bool = False
    dark: bool = False
    dashboard: Dashboard | None = None
    last_success: float | None = None  # wall-clock time of the last good refresh
    online: bool = True
    error: str | None = None

    @property
    def brand(self) -> str | None:
        return "Aspen Dental" if self.aspen_only else None

    def generator_stopped(self) -> bool:
        board = self.dashboard
        if board is None:
            return False
        latest = board.latest_payment_at
        return latest is None or board.as_of - latest > GENERATOR_STALE_SECONDS


def clock_text(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp).strftime("%H:%M:%S")


def status_text(state: AppState) -> str:
    """The header's status line."""
    if state.last_success is None:
        return "Offline · retrying" if not state.online else "Connecting…"
    updated = clock_text(state.last_success)
    if not state.online:
        return f"Offline · last updated {updated}"
    if state.paused:
        return f"Paused · updated {updated}"
    if state.generator_stopped():
        return f"Generator stopped · updated {updated}"
    return f"Live · updated {updated}"


def now() -> float:
    return time.time()
