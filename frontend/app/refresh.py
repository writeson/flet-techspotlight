"""The polling loop: refresh every 20 s, back off on failure, never overlap.

``Refresher.run`` loops until cancelled. Each pass calls ``refresh()``
(which fetches and redraws, returning whether it worked), then waits:
``interval`` after success, or the next ``Backoff`` delay (5 s, 10 s, ...
up to 60 s) after a failure. ``wake()`` cuts the wait short, so a filter
change refreshes at once; a wake during a refresh makes the loop go again
straight after, instead of starting a second request alongside it. While
paused it waits for ``wake()``.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable

from settings import REFRESH_SECONDS


class Backoff:
    def __init__(self, first: float = 5.0, maximum: float = 60.0) -> None:
        self.first = first
        self.maximum = maximum
        self._next = first

    def next(self) -> float:
        delay = self._next
        self._next = min(self._next * 2, self.maximum)
        return delay

    def reset(self) -> None:
        self._next = self.first


class Refresher:
    def __init__(
        self,
        refresh: Callable[[], Awaitable[bool]],
        *,
        interval: float = REFRESH_SECONDS,
        backoff: Backoff | None = None,
    ) -> None:
        self._refresh = refresh
        self.interval = interval
        self.backoff = backoff or Backoff()
        self.paused = False
        self.runs = 0
        self._wake = asyncio.Event()

    def wake(self) -> None:
        """Refresh now (or as soon as the current refresh finishes)."""
        self._wake.set()

    def pause(self) -> None:
        self.paused = True

    def resume(self) -> None:
        self.paused = False
        self.wake()

    async def _wait(self, delay: float | None) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._wake.wait(), delay)

    async def run(self) -> None:
        delay: float | None = 0
        while True:
            await self._wait(delay)
            self._wake.clear()
            if self.paused:
                delay = None
                continue
            self.runs += 1
            ok = await self._refresh()
            if ok:
                self.backoff.reset()
                delay = self.interval
            else:
                delay = self.backoff.next()
