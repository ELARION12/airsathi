"""Place search via the Open-Meteo geocoding API (no key required), cached for a day."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import httpx

from app.schemas import Place
from app.services.cache import TTLCache

logger = logging.getLogger(__name__)

GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
MAX_RESULTS = 6


class GeocodingError(RuntimeError):
    """Place search failed upstream."""


def _label(name: str, admin1: str | None, country: str | None) -> str:
    parts = [name]
    for part in (admin1, country):
        if part and part not in parts:
            parts.append(part)
    return ", ".join(parts)


def parse_places(payload: Mapping[str, Any]) -> list[Place]:
    places = []
    for item in payload.get("results") or []:
        try:
            name = str(item["name"])
            latitude = float(item["latitude"])
            longitude = float(item["longitude"])
        except (KeyError, TypeError, ValueError):
            continue  # skip malformed entries rather than failing the whole search
        admin1 = item.get("admin1")
        country = item.get("country")
        places.append(
            Place(
                name=name,
                label=_label(name, admin1, country),
                latitude=latitude,
                longitude=longitude,
                admin1=admin1,
                country=country,
                country_code=item.get("country_code"),
            )
        )
    return places


class GeocodingService:
    def __init__(self, client: httpx.AsyncClient, *, cache_ttl: float, timeout: float) -> None:
        self._client = client
        self._timeout = timeout
        self._cache: TTLCache[str, list[Place]] = TTLCache(cache_ttl, max_entries=1024)

    async def search(self, query: str) -> list[Place]:
        normalised = " ".join(query.split()).casefold()
        return await self._cache.get_or_load(normalised, lambda: self._fetch(normalised))

    async def _fetch(self, query: str) -> list[Place]:
        params: dict[str, str | int] = {
            "name": query,
            "count": MAX_RESULTS,
            "language": "en",
            "format": "json",
        }
        try:
            response = await self._client.get(GEOCODING_URL, params=params, timeout=self._timeout)
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("Geocoding request failed: %s", type(exc).__name__)
            raise GeocodingError("Place search unavailable") from exc
        return parse_places(payload) if isinstance(payload, Mapping) else []
