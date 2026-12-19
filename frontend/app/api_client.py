"""A small async client for the backend's REST API (``/api/v1``).

It returns ``models`` dataclasses, so the UI never handles raw JSON, and it
turns every failure (no server, timeout, HTTP error, bad JSON) into
``ApiError``. Retrying is the refresh loop's job (``refresh.py``).

Self-contained on purpose: ``flet build`` can't package the workspace's
``heatmap-shared``.
"""

from __future__ import annotations

from typing import Any

import httpx

from models import Dashboard, Health, Metric

API_PREFIX = "/api/v1"
TIMEOUT_SECONDS = 5.0


class ApiError(Exception):
    """The API could not be reached or gave an unusable answer."""


class ApiClient:
    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            base_url=self.base_url + API_PREFIX, timeout=timeout, transport=transport
        )

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        query = {k: v for k, v in (params or {}).items() if v is not None}
        try:
            response = await self._client.get(path, params=query)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as error:
            raise ApiError(
                f"{path} returned HTTP {error.response.status_code}"
            ) from error
        except httpx.HTTPError as error:
            raise ApiError(f"can't reach {self.base_url}: {error!r}") from error
        except ValueError as error:
            raise ApiError(f"{path} returned invalid JSON") from error

    async def dashboard(
        self,
        *,
        window: int,
        state: str | None = None,
        metric: Metric = "count",
        top: int = 10,
        brand: str | None = None,
        zip_states: tuple[str, ...] = (),
    ) -> Dashboard:
        """One refresh. ``zip_states``: the states whose zip codes the map
        draws (the dashboard has no zip codes otherwise)."""
        data = await self._get(
            "/dashboard",
            {
                "window": window,
                "state": state,
                "metric": metric,
                "top": top,
                "brand": brand,
                "zip_states": ",".join(sorted(zip_states)) or None,
            },
        )
        try:
            return Dashboard.from_json(data)
        except (KeyError, TypeError, ValueError) as error:
            raise ApiError(f"unexpected /dashboard response: {error!r}") from error

    async def health(self) -> Health:
        data = await self._get("/health")
        try:
            return Health.from_json(data)
        except (KeyError, TypeError, ValueError) as error:
            raise ApiError(f"unexpected /health response: {error!r}") from error

    async def aclose(self) -> None:
        await self._client.aclose()
