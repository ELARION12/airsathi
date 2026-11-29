"""Place search and reverse lookup: parsing, labels, merging, caching, failures and throttling."""

from __future__ import annotations

import asyncio
import itertools
from typing import Any

import httpx
import pytest

from app.schemas import Place
from app.services.geocoding import (
    NOMINATIM_MAX_WAIT_SECONDS,
    USER_AGENT,
    GeocodingError,
    GeocodingService,
    _label,
    merge_places,
    parse_nominatim_reverse,
    parse_nominatim_search,
    parse_open_meteo,
    respell,
)
from tests.conftest import (
    GEOCODE_PAYLOAD,
    NOMINATIM_REVERSE_PAYLOAD,
    NOMINATIM_SEARCH_PAYLOAD,
    Upstream,
    make_http_client,
)

OPEN_METEO = "geocoding-api.open-meteo.com"
NOMINATIM = "nominatim.openstreetmap.org"


def service(upstream: Upstream, **options: Any) -> GeocodingService:
    options.setdefault("nominatim_interval", 0)
    return GeocodingService(make_http_client(upstream), cache_ttl=60, timeout=5, **options)


def place(
    name: str, kind: Any = "city", latitude: float = 18.52, longitude: float = 73.85
) -> Place:
    return Place(name=name, label=name, latitude=latitude, longitude=longitude, kind=kind)


# --------------------------------------------------------------------------- parsing


def test_open_meteo_labels_and_skips_bad_entries() -> None:
    places = parse_open_meteo(GEOCODE_PAYLOAD)
    assert [p.label for p in places] == [
        "Delhi, National Capital Territory of Delhi, India",
        "Delhi, New York",
    ]
    assert places[0].country_code == "IN"
    assert parse_open_meteo({}) == []
    assert parse_open_meteo({"results": None}) == []
    assert parse_open_meteo({"results": ["not a place"]}) == []


def test_open_meteo_kinds_and_administrative_areas() -> None:
    base = {"latitude": 18.5, "longitude": 73.8, "country": "India", "country_code": "IN"}
    payload = {
        "results": [
            {**base, "name": "Maharashtra", "feature_code": "ADM1"},
            {**base, "name": "Pune", "feature_code": "ADM2", "admin1": "Maharashtra"},
            {
                **base,
                "name": "Haveli",
                "feature_code": "ADM3",
                "admin1": "Maharashtra",
                "admin2": "Pune",
            },
            {**base, "name": "Mumbai", "feature_code": "PPLA", "admin1": "Maharashtra"},
            {**base, "name": "Lonavala", "feature_code": "PPL", "population": 57_000},
            {**base, "name": "Wagholi", "feature_code": "PPL", "population": 1_200},
            {**base, "name": "Sinhagad", "feature_code": "MT"},  # a mountain: not a place to live
        ]
    }
    places = parse_open_meteo(payload)
    assert [(p.name, p.kind) for p in places] == [
        ("Maharashtra", "state"),
        ("Pune", "district"),
        ("Haveli", "sub-district"),
        ("Mumbai", "city"),
        ("Lonavala", "town"),
        ("Wagholi", "place"),
    ]
    assert places[1].label == "Pune district, Maharashtra, India"
    assert places[2].label == "Haveli, Pune district, Maharashtra, India"
    assert (places[2].admin1, places[2].admin2) == ("Maharashtra", "Pune")


def test_nominatim_search_kinds_labels_and_filtering() -> None:
    places = parse_nominatim_search(NOMINATIM_SEARCH_PAYLOAD)
    # The railway station and the malformed entry are skipped.
    assert [(p.name, p.kind) for p in places] == [
        ("Chengalpattu", "district"),
        ("Tambaram", "sub-district"),
        ("Delhi", "city"),
    ]
    assert [p.label for p in places] == [
        "Chengalpattu district, Tamil Nadu, India",
        "Tambaram, Chengalpattu district, Tamil Nadu, India",
        "Delhi, India",
    ]
    assert places[1].admin2 == "Chengalpattu"
    assert places[1].admin3 == "Tambaram"
    assert places[0].country_code == "IN"
    assert parse_nominatim_search({"error": "nope"}) == []
    assert parse_nominatim_search(["not a place"]) == []


def test_nominatim_reverse_keeps_the_given_point() -> None:
    found = parse_nominatim_reverse(NOMINATIM_REVERSE_PAYLOAD, 12.925, 80.1)
    assert found is not None
    assert (found.latitude, found.longitude) == (12.925, 80.1)
    assert found.kind == "area"
    assert found.label == "West Tambaram, Tambaram, Chengalpattu district, Tamil Nadu, India"
    assert parse_nominatim_reverse({"error": "Unable to geocode"}, 0, 0) is None
    assert parse_nominatim_reverse(["unexpected"], 0, 0) is None


def test_nominatim_reverse_falls_back_to_the_area_name() -> None:
    payload = {
        "addresstype": "city_district",
        "name": "",
        "address": {"suburb": "Narela", "state_district": "North West Delhi", "state": "Delhi"},
    }
    found = parse_nominatim_reverse(payload, 28.85, 77.09)
    assert found is not None
    assert found.name == "Narela"
    assert found.kind == "sub-district"  # Delhi's sub-divisions have no tehsil above them
    assert parse_nominatim_reverse({"name": "", "address": {}}, 0, 0) is None


def test_labels_name_each_area_once() -> None:
    assert (
        _label(
            "Connaught Place",
            "area",
            locality="New Delhi",
            district="New Delhi",
            state="Delhi",
            country="India",
            country_code="IN",
        )
        == "Connaught Place, New Delhi, Delhi, India"
    )
    # Only Indian districts get the word "district".
    assert _label("Camden Town", "area", district="Camden", state="England") == (
        "Camden Town, Camden, England"
    )


# --------------------------------------------------------------------------- merging


def test_merge_alternates_sources_and_drops_repeats() -> None:
    city = place("Pune", "city")
    district = place("Pune", "district", 18.55, 73.90)  # same name and centre, different answer
    repeat = place("Pune", "town", 18.53, 73.86)  # the same city, from the other source
    elsewhere = place("Pune", "place", -9.43, 124.2)  # Pune in Timor-Leste
    merged = merge_places([city, district], [repeat, elsewhere])
    assert merged == [city, district, elsewhere]
    assert merge_places([city], [elsewhere], limit=1) == [city]


# --------------------------------------------------------------------------- search


async def test_search_merges_both_sources(upstream: Upstream) -> None:
    places = await service(upstream).search("Delhi")
    assert [p.label for p in places] == [
        "Chengalpattu district, Tamil Nadu, India",
        "Delhi, National Capital Territory of Delhi, India",
        "Tambaram, Chengalpattu district, Tamil Nadu, India",
        "Delhi, New York",
    ]  # OpenStreetMap's Delhi repeats Open-Meteo's, so it appears once
    nominatim = next(r for r in upstream.requests if r.url.host == NOMINATIM)
    assert nominatim.url.params["countrycodes"] == "in"
    assert nominatim.url.params["layer"] == "address"
    assert nominatim.headers["User-Agent"] == USER_AGENT


async def test_search_normalises_queries_for_the_cache(upstream: Upstream) -> None:
    geo = service(upstream)
    first = await geo.search("  New   DELHI ")
    second = await geo.search("new delhi")
    assert first == second
    assert upstream.count(OPEN_METEO) == upstream.count(NOMINATIM) == 1
    assert next(r for r in upstream.requests if r.url.host == OPEN_METEO).url.params["name"] == (
        "new delhi"
    )


async def test_search_drops_near_misses_when_the_name_is_found(upstream: Upstream) -> None:
    upstream.nominatim_search_payload = []
    upstream.geocode_payload = {
        "results": [
            {"name": "Pune", "latitude": 18.52, "longitude": 73.85},
            {"name": "Pūnel", "latitude": 37.4, "longitude": 49.4},
        ]
    }
    assert [p.name for p in await service(upstream).search("pune")] == ["Pune"]
    # Accents don't stop a match; and with no exact match, near-misses are all there is.
    assert [p.name for p in await service(upstream).search("punel")] == ["Pūnel"]
    assert [p.name for p in await service(upstream).search("pun")] == ["Pune", "Pūnel"]


async def test_search_survives_one_source_failing(upstream: Upstream) -> None:
    geo = service(upstream)
    upstream.nominatim_status = 503
    assert {p.label for p in await geo.search("Delhi")} == {
        "Delhi, National Capital Territory of Delhi, India",
        "Delhi, New York",
    }
    # The failure was not cached: once OpenStreetMap is back, the same search asks it again.
    upstream.nominatim_status = 200
    assert len(await geo.search("Delhi")) == 4
    assert upstream.count(NOMINATIM) == 2

    upstream.geocode_status = 500
    assert [p.name for p in await geo.search("Tambaram")] == ["Chengalpattu", "Tambaram", "Delhi"]


async def test_search_fails_only_when_both_sources_fail(upstream: Upstream) -> None:
    upstream.geocode_status = upstream.nominatim_status = 503
    with pytest.raises(GeocodingError):
        await service(upstream).search("Delhi")


async def test_unexpected_payloads_mean_no_results(upstream: Upstream) -> None:
    upstream.geocode_payload = ["unexpected"]
    upstream.nominatim_search_payload = {"unexpected": True}
    assert await service(upstream).search("Delhi") == []


# --------------------------------------------------------------------------- reverse lookup


async def test_reverse_rounds_the_point_and_caches(upstream: Upstream) -> None:
    geo = service(upstream)
    found = await geo.reverse(12.92491, 80.09912)
    assert found.label == "West Tambaram, Tambaram, Chengalpattu district, Tamil Nadu, India"
    assert (found.latitude, found.longitude) == (12.925, 80.099)
    params = upstream.requests[0].url.params
    assert (params["lat"], params["lon"], params["zoom"]) == ("12.925", "80.099", "14")
    await geo.reverse(12.92509, 80.09889)  # rounds to the same point: served from the cache
    assert upstream.count(NOMINATIM) == 1


async def test_reverse_errors(upstream: Upstream) -> None:
    upstream.nominatim_reverse_payload = {"error": "Unable to geocode"}
    with pytest.raises(GeocodingError):
        await service(upstream).reverse(10.0, 70.0)  # out at sea
    upstream.nominatim_status = 500
    with pytest.raises(GeocodingError):
        await service(upstream).reverse(12.9, 80.1)


# --------------------------------------------------------------------------- usage policy


async def test_nominatim_calls_are_spaced_out(upstream: Upstream) -> None:
    upstream.geocode_status = 503  # only Nominatim requests are timed below
    geo = service(upstream, nominatim_interval=0.1)
    await asyncio.gather(geo.search("Pune"), geo.search("Chennai"), geo.search("Delhi"))
    times = [
        t for r, t in zip(upstream.requests, upstream.times, strict=True) if r.url.host == NOMINATIM
    ]
    assert len(times) == 3
    assert all(later - earlier >= 0.09 for earlier, later in itertools.pairwise(times))


async def test_busy_nominatim_is_skipped_not_queued(upstream: Upstream) -> None:
    geo = service(upstream, nominatim_interval=NOMINATIM_MAX_WAIT_SECONDS + 5)
    await geo.search("Pune")
    places = await geo.search("Chennai")  # the next free slot is too far off: Open-Meteo only
    assert upstream.count(NOMINATIM) == 1
    assert {p.name for p in places} == {"Delhi"}


# --------------------------------------------------------------------------- spelling


def test_respell_plainer_romanisation() -> None:
    assert respell("madhurai") == "madurai"
    assert respell("tirupathi") == "tirupati"
    assert respell("aagra") == "agra"
    assert respell("pune") == "pune"


async def test_search_tries_a_plainer_spelling_when_the_name_is_not_found() -> None:
    asked: list[str] = []
    thane = {**NOMINATIM_SEARCH_PAYLOAD[3], "name": "Thane", "lat": "19.2", "lon": "72.97"}
    answers = {
        "madurai": NOMINATIM_SEARCH_PAYLOAD[:1],  # the plainer spelling finds the place
        "madhurai": NOMINATIM_SEARCH_PAYLOAD[1:2],  # the typed one only finds something else
        "thane": [thane],
    }

    def upstream(request: httpx.Request) -> httpx.Response:
        query = request.url.params.get("q") or request.url.params.get("name") or ""
        asked.append(query)
        if request.url.host == NOMINATIM:
            return httpx.Response(200, json=answers.get(query, []))
        return httpx.Response(200, json={})

    client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    geo = GeocodingService(client, cache_ttl=60, timeout=5, nominatim_interval=0)
    assert [p.name for p in await geo.search("Madhurai")] == ["Chengalpattu", "Tambaram"]
    assert sorted(asked) == ["madhurai", "madhurai", "madurai", "madurai"]
    asked.clear()
    assert [p.name for p in await geo.search("Thane")] == ["Thane"]  # found as typed: no retry
    assert asked == ["thane", "thane"]
    asked.clear()
    assert await geo.search("Pune") == []  # no plainer spelling to try
    assert asked == ["pune", "pune"]
