"""A small in-memory TTL + LRU cache with in-flight request de-duplication.

Single-process by design (no extra infrastructure for a hackathon deployment); swap in Redis
behind the same interface when running multiple instances.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Hashable


class TTLCache[K: Hashable, V]:
    def __init__(
        self,
        ttl_seconds: float,
        *,
        max_entries: int = 256,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if ttl_seconds <= 0 or max_entries <= 0:
            raise ValueError("ttl_seconds and max_entries must be positive")
        self._ttl = ttl_seconds
        self._max_entries = max_entries
        self._clock = clock
        self._entries: OrderedDict[K, tuple[float, V]] = OrderedDict()
        self._inflight: dict[K, asyncio.Task[V]] = {}

    def __len__(self) -> int:
        return len(self._entries)

    def get(self, key: K) -> V | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if self._clock() >= expires_at:
            del self._entries[key]
            return None
        self._entries.move_to_end(key)
        return value

    def set(self, key: K, value: V) -> None:
        self._entries[key] = (self._clock() + self._ttl, value)
        self._entries.move_to_end(key)
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)

    def clear(self) -> None:
        self._entries.clear()

    async def get_or_load(
        self,
        key: K,
        loader: Callable[[], Awaitable[V]],
        *,
        cache_if: Callable[[V], bool] | None = None,
    ) -> V:
        """Return a cached value, or load it once even if many callers ask concurrently.

        ``cache_if`` can veto storing a result (e.g. a degraded fallback worth retrying soon).
        """
        cached = self.get(key)
        if cached is not None:
            return cached
        task = self._inflight.get(key)
        if task is None:

            async def run() -> V:
                return await loader()

            task = asyncio.create_task(run())
            self._inflight[key] = task
            task.add_done_callback(lambda _: self._inflight.pop(key, None))
        value = await asyncio.shield(task)
        if cache_if is None or cache_if(value):
            self.set(key, value)
        return value
