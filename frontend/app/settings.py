"""Where the app finds the backend's REST API.

Every client runs on the developer's Mac, next to the backend, so the
address depends only on the platform:

- Android emulator: ``http://10.0.2.2:8000``, the emulator's alias for the
  Mac's localhost.
- Everything else (desktop, web, the iOS Simulator, which shares the Mac's
  network): ``http://127.0.0.1:8000``.

The address is ``127.0.0.1``, not ``localhost``: ``localhost`` resolves to
the IPv6 ``::1`` first, and another server on port 8000 there (Docker
Desktop, for one) would answer instead of the backend, which listens on
IPv4 only.

``HEATMAP_API_URL`` overrides both, for tests and for a backend on another
port.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

API_PORT = 8000
LOCAL_URL = f"http://127.0.0.1:{API_PORT}"
ANDROID_EMULATOR_URL = f"http://10.0.2.2:{API_PORT}"
ENV_VAR = "HEATMAP_API_URL"

#: Seconds between refreshes while things are working.
REFRESH_SECONDS = 20.0
#: Window choices in seconds, and the default.
WINDOWS: tuple[int, ...] = (300, 900, 3600)
DEFAULT_WINDOW = 900


def api_base_url(platform: str | None, env: Mapping[str, str] | None = None) -> str:
    """The API's base URL for a platform.

    :param platform: The page platform's value, e.g. ``"android"`` or
        ``"ios"``; ``None`` when unknown.
    :param env: Environment to read the override from; defaults to
        ``os.environ``.
    :returns: A base URL without a trailing slash.
    """
    env = os.environ if env is None else env
    override = env.get(ENV_VAR, "").strip()
    if override:
        return override.rstrip("/")
    if platform == "android":
        return ANDROID_EMULATOR_URL
    return LOCAL_URL
