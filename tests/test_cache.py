"""TTL + LRU cache with in-flight de-duplication."""

from __future__ import annotations

import asyncio

import pytest

from app.services.cache import TTLCache


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_expiry_and_lru_eviction() -> None:
    clock = Clock()
    cache: TTLCache[str, int] = TTLCache(10, max_entries=2, clock=clock)
    cache.set("a", 1)
    cache.set("b", 2)
    assert cache.get("a") == 1  # touch "a" so "b" becomes least recently used
    cache.set("c", 3)
    assert cache.get("b") is None
    assert (cache.get("a"), cache.get("c"), len(cache)) == (1, 3, 2)
    clock.now = 10
    assert cache.get("a") is None
    cache.clear()
    assert len(cache) == 0


@pytest.mark.parametrize(("ttl", "size"), [(0, 1), (1, 0), (-5, 10)])
def test_rejects_invalid_configuration(ttl: float, size: int) -> None:
    with pytest.raises(ValueError):
        TTLCache(ttl, max_entries=size)


async def test_get_or_load_deduplicates_concurrent_callers() -> None:
    cache: TTLCache[str, str] = TTLCache(60)
    calls = 0

    async def loader() -> str:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.01)
        return "value"

    results = await asyncio.gather(*(cache.get_or_load("k", loader) for _ in range(5)))
    assert results == ["value"] * 5
    assert calls == 1
    assert await cache.get_or_load("k", loader) == "value"
    assert calls == 1


async def test_cache_if_can_veto_storing() -> None:
    cache: TTLCache[str, str] = TTLCache(60)
    calls = 0

    async def loader() -> str:
        nonlocal calls
        calls += 1
        return "degraded"

    for _ in range(2):
        await cache.get_or_load("k", loader, cache_if=lambda v: v != "degraded")
    assert calls == 2
    assert len(cache) == 0


async def test_failures_are_not_cached() -> None:
    cache: TTLCache[str, str] = TTLCache(60)

    async def broken() -> str:
        raise RuntimeError("upstream down")

    with pytest.raises(RuntimeError):
        await cache.get_or_load("k", broken)

    async def healthy() -> str:
        return "ok"

    assert await cache.get_or_load("k", healthy) == "ok"
