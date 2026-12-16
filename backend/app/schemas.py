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
