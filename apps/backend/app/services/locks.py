"""Coordination of concurrent refreshes of the same platform.

`RefreshLock` is the seam for a distributed lock later. The in-process implementation
only protects ONE process: separate serverless instances/workers can still refresh the
same platform at the same time (worst case: duplicate scraping; snapshot protection
and the store's write path keep the stored data consistent).
"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Protocol, TypeVar

T = TypeVar("T")


class RefreshLock(Protocol):
    async def run(self, key: str, fn: Callable[[], Awaitable[T]]) -> T:
        """Run `fn` for `key`. Implementations decide what happens when `key` is already
        being refreshed (join it, wait, or raise)."""
        ...


class InProcessSingleFlight:
    """Callers asking for a key that is already in flight join it and share its result
    (or its exception) instead of starting a second run."""

    def __init__(self) -> None:
        self._inflight: dict[str, asyncio.Future] = {}

    async def run(self, key: str, fn: Callable[[], Awaitable[T]]) -> T:
        task = self._inflight.get(key)
        if task is None:
            task = asyncio.ensure_future(fn())
            self._inflight[key] = task
            task.add_done_callback(lambda t, k=key: self._finished(k, t))
        # shield: one caller being cancelled must not cancel the run others are waiting on
        return await asyncio.shield(task)

    def _finished(self, key: str, task: asyncio.Future) -> None:
        if self._inflight.get(key) is task:
            del self._inflight[key]
        if not task.cancelled():
            task.exception()  # mark retrieved even if every waiter was cancelled