"""Open-Meteo clients against a mocked transport: requests, caching, errors."""

from __future__ import annotations

import httpx
import pytest

from app.domain.report import AirQualityError
from app.services.air_quality import AIR_QUALITY_URL, AirQualityService, round_coordinate
from app.services.geocoding import GeocodingError, GeocodingService, parse_places
from tests.conftest import GEOCODE_PAYLOAD, Upstream, make_http_client

AIR_HOST = "air-quality-api.open-meteo.com"
GEO_HOST = "geocoding-api.open-meteo.com"


def test_round_coordinate() -> None:
    assert round_coordinate(28.65195) == 28.65
    assert round_coordinate(-74.906) == -74.91


async def test_air_quality_request_rounds_coordinates_and_caches(upstream: Upstream) -> None:
    service = AirQualityService(make_http_client(upstream), cache_ttl=60, timeout=5)
    first = await service.get_snapshot(28.65195, 77.23149)
    again = await service.get_snapshot(28.6523, 77.2321)  # same ~1 km cell
    assert first is again
    assert upstream.count(AIR_HOST) == 1
    request = upstream.requests[0]
    assert str(request.url).startswith(AIR_QUALITY_URL)
    params = request.url.params
    assert (params["latitude"], params["longitude"]) == ("28.65", "77.23")
    assert params["timezone"] == "auto"
    assert "pm2_5" in params["hourly"] and "us_aqi" in params["current"]


@pytest.mark.parametrize("status", [429, 500, 503])
async def test_air_quality_http_errors(upstream: Upstream, status: int) -> None:
    upstream.air_status = status
    service = AirQualityService(make_http_client(upstream), cache_ttl=60, timeout=5)
    with pytest.raises(AirQualityError):
        await service.get_snapshot(1, 2)


async def test_air_quality_rejects_non_json_and_non_objects() -> None:
    def not_json(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>oops</html>")

    def a_list(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[1, 2, 3])

    for handler in (not_json, a_list):
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with pytest.raises(AirQualityError):
            await AirQualityService(client, cache_ttl=60, timeout=5).get_snapshot(1, 2)


async def test_air_quality_network_failure() -> None:
    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(offline))
    with pytest.raises(AirQualityError):
        await AirQualityService(client, cache_ttl=60, timeout=5).get_snapshot(1, 2)


def test_parse_places_labels_and_skips_bad_entries() -> None:
    places = parse_places(GEOCODE_PAYLOAD)
    assert [p.label for p in places] == [
        "Delhi, National Capital Territory of Delhi, India",
        "Delhi, New York",
    ]
    assert places[0].country_code == "IN"
    assert parse_places({}) == []
    assert parse_places({"results": None}) == []


async def test_geocoding_normalises_queries_for_the_cache(upstream: Upstream) -> None:
    service = GeocodingService(make_http_client(upstream), cache_ttl=60, timeout=5)
    first = await service.search("  New   DELHI ")
    second = await service.search("new delhi")
    assert first == second
    assert upstream.count(GEO_HOST) == 1
    assert upstream.requests[0].url.params["name"] == "new delhi"


async def test_geocoding_errors(upstream: Upstream) -> None:
    upstream.geocode_status = 500
    service = GeocodingService(make_http_client(upstream), cache_ttl=60, timeout=5)
    with pytest.raises(GeocodingError):
        await service.search("Delhi")


async def test_geocoding_unexpected_payload_means_no_results(upstream: Upstream) -> None:
    upstream.geocode_payload = ["unexpected"]
    service = GeocodingService(make_http_client(upstream), cache_ttl=60, timeout=5)
    assert await service.search("Delhi") == []
