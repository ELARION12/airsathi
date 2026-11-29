"""Open-Meteo air-quality client.

One HTTP call returns current conditions plus a 72-hour hourly series (24 h back for daily
means, 48 h ahead for forecasts). Coordinates are rounded to ~1 km before they leave the server,
which protects user privacy and lets nearby users share cache entries.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping
from typing import Any

import httpx

from app.domain.report import AirQualityError, AirSnapshot
from app.services.cache import TTLCache

logger = logging.getLogger(__name__)

AIR_QUALITY_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
CURRENT_FIELDS = "us_aqi,pm2_5,pm10,nitrogen_dioxide,ozone,sulphur_dioxide,carbon_monoxide"
HOURLY_FIELDS = "pm2_5,pm10"
COORDINATE_DECIMALS = 2


def round_coordinate(value: float) -> float:
    return round(value, COORDINATE_DECIMALS)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) and number >= 0 else None


def parse_air_quality(payload: Mapping[str, Any]) -> AirSnapshot:
    """Validate and normalise an Open-Meteo response (raises AirQualityError if malformed)."""
    try:
        current = payload["current"]
        hourly = payload["hourly"]
        times = tuple(str(t) for t in hourly["time"])
        pm2_5 = tuple(_number(v) for v in hourly["pm2_5"])
        pm10 = tuple(_number(v) for v in hourly.get("pm10", [None] * len(times)))
        current_time = str(current["time"])
        latitude = float(payload["latitude"])
        longitude = float(payload["longitude"])
    except (KeyError, TypeError, ValueError) as exc:
        raise AirQualityError("Unexpected air-quality payload") from exc
    if not times or len(pm2_5) != len(times) or len(pm10) != len(times):
        raise AirQualityError("Air-quality series are empty or misaligned")

    hour = current_time[:13] + ":00"
    current_index = next((i for i, t in enumerate(times) if t >= hour), len(times) - 1)
    return AirSnapshot(
        latitude=latitude,
        longitude=longitude,
        timezone=str(payload.get("timezone", "UTC")),
        current_time=current_time,
        current={key: _number(current.get(key)) for key in CURRENT_FIELDS.split(",")},
        times=times,
        pm2_5=pm2_5,
        pm10=pm10,
        current_index=current_index,
    )


class AirQualityService:
    def __init__(self, client: httpx.AsyncClient, *, cache_ttl: float, timeout: float) -> None:
        self._client = client
        self._timeout = timeout
        self._cache: TTLCache[str, AirSnapshot] = TTLCache(cache_ttl, max_entries=512)

    async def get_snapshot(self, latitude: float, longitude: float) -> AirSnapshot:
        lat, lon = round_coordinate(latitude), round_coordinate(longitude)
        return await self._cache.get_or_load(f"{lat:.2f},{lon:.2f}", lambda: self._fetch(lat, lon))

    async def _fetch(self, latitude: float, longitude: float) -> AirSnapshot:
        params: dict[str, str | float | int] = {
            "latitude": latitude,
            "longitude": longitude,
            "current": CURRENT_FIELDS,
            "hourly": HOURLY_FIELDS,
            "past_days": 1,
            "forecast_days": 2,
            "timezone": "auto",
        }
        try:
            response = await self._client.get(AIR_QUALITY_URL, params=params, timeout=self._timeout)
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("Air-quality request failed: %s", type(exc).__name__)
            raise AirQualityError("Air-quality provider unavailable") from exc
        if not isinstance(payload, Mapping):
            raise AirQualityError("Unexpected air-quality payload")
        return parse_air_quality(payload)
