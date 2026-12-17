"""Shared test setup: a stub API that the app under test talks to.

``flet test`` runs the UI tests in *device mode*: the app runs inside the
Flutter test host with its own embedded Python, and tests see only the
widget tree. The app inherits this process's environment, so pointing
``HEATMAP_API_URL`` at the stub here, before any app starts, is enough.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

from stub_api import StubApi


@pytest.fixture(scope="session", autouse=True)
def stub_api() -> Iterator[StubApi]:
    stub = StubApi()
    stub.start()
    previous = os.environ.get("HEATMAP_API_URL")
    os.environ["HEATMAP_API_URL"] = stub.url
    yield stub
    stub.stop()
    if previous is None:
        os.environ.pop("HEATMAP_API_URL", None)
    else:
        os.environ["HEATMAP_API_URL"] = previous
