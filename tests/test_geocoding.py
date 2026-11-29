"""Place search and reverse lookup: parsing, spelling, merging, caching, failures, throttling."""

from __future__ import annotations

import asyncio
import itertools
from typing import Any

import httpx
import pytest

from app.schemas import Place
from app.services import geocoding
from app.services.geocoding import (
    INDIA_BBOX,
    NOMINATIM_MAX_WAIT_SECONDS,
    USER_AGENT,
    GeocodingError,
    GeocodingService,
    _label,
    allowed_edits,
    closest_only,
    merge_places,
    misspelling,
    name_key,
    parse_nominatim_lookup,
    parse_nominatim_reverse,
    parse_nominatim_search,
    parse_open_meteo,
    parse_photon,
    respell,
)
from tests.conftest import (
    GEOCODE_PAYLOAD,
    MANNARGUDI_TOWN,
    NOMINATIM_LOOKUP_PAYLOAD,
    NOMINATIM_REVERSE_PAYLOAD,
    NOMINATIM_SEARCH_PAYLOAD,
    PHOTON_PAYLOAD,
    Upstream,
    make_http_client,
)

OPEN_METEO = "geocoding-api.open-meteo.com"
NOMINATIM = "nominatim.openstreetmap.org"
PHOTON = "photon.komoot.io"


def service(upstream: Upstream, **options: Any) -> GeocodingService:
    options.setdefault("nominatim_interval", 0)
    return GeocodingService(make_http_client(upstream), cache_ttl=60, timeout=5, **options)


def place(
    name: str,
    kind: Any = "city",
    latitude: float = 18.52,
    longitude: float = 73.85,
    aliases: tuple[str, ...] = (),
) -> Place:
    return Place(
        name=name,
        label=f"{name}, Somewhere",
        latitude=latitude,
        longitude=longitude,
        kind=kind,
        aliases=aliases,
    )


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


def test_both_services_name_districts_alike() -> None:
    town = {
        "name": "Mannargudi",
        "latitude": 10.66,
        "longitude": 79.45,
        "feature_code": "PPL",
        "admin1": "Tamil Nadu",
        "admin2": "Thiruvarur District",
        "country": "India",
        "country_code": "IN",
    }
    found = parse_open_meteo({"results": [town]})[0]
    assert found.admin2 == "Thiruvarur"
    assert found.label == "Mannargudi, Thiruvarur district, Tamil Nadu, India"
    assert parse_nominatim_search([MANNARGUDI_TOWN])[0].label == found.label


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


def test_other_names_come_from_namedetails_and_stay_private() -> None:
    item = {
        **NOMINATIM_SEARCH_PAYLOAD[3],
        "name": "Bengaluru",
        "namedetails": {
            "name": "Bengaluru",
            "old_name": "Bangalore",
            "alt_name": "Bengalooru; Bangalore",
            "name:kn": "ಬೆಂಗಳೂರು",  # names in other scripts are not used for matching
        },
    }
    found = parse_nominatim_search([item])[0]
    assert found.aliases == ("Bangalore", "Bengalooru")
    assert "aliases" not in found.model_dump()
    assert "aliases" not in Place.model_json_schema(mode="serialization")["properties"]
    assert parse_nominatim_search([{**item, "namedetails": "junk"}])[0].aliases == ()


def test_nominatim_reverse_keeps_the_given_point() -> None:
    found = parse_nominatim_reverse(NOMINATIM_REVERSE_PAYLOAD, 12.925, 80.1)
    assert found is not None
    assert (found.latitude, found.longitude) == (12.925, 80.1)
    assert found.kind == "area"
    assert found.label == "West Tambaram, Tambaram, Chengalpattu district, Tamil Nadu, India"
    assert found.match is None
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
    # Two spellings of one name count as one: the taluk "Thoothukkudi" isn't repeated.
    assert _label(
        "Thoothukudi", "city", sub_district="Thoothukkudi", state="Tamil Nadu", country="India"
    ) == ("Thoothukudi, Tamil Nadu, India")
    # Only Indian districts get the word "district".
    assert _label("Camden Town", "area", district="Camden", state="England") == (
        "Camden Town, Camden, England"
    )


def test_photon_answers_become_openstreetmap_ids() -> None:
    # Only places in India (not the Sri Lankan town), only places (not the housing estate),
    # each once, and nothing from malformed entries.
    assert parse_photon(PHOTON_PAYLOAD) == ["R10319527", "N1639051840"]
    assert parse_photon({}) == []
    assert parse_photon({"features": "unexpected"}) == []
    assert parse_photon(["unexpected"]) == []


def test_lookup_results_keep_photons_order() -> None:
    places = parse_nominatim_lookup(NOMINATIM_LOOKUP_PAYLOAD, ["R10319527", "N1639051840"])
    assert [(p.name, p.kind) for p in places] == [
        ("Mannargudi", "sub-district"),
        ("Mannargudi", "town"),
    ]
    assert parse_nominatim_lookup({"error": "unexpected"}, ["R1"]) == []


# --------------------------------------------------------------------------- spelling


@pytest.mark.parametrize(
    ("spelled", "plainer"),
    [
        ("Thiruvarur", "Tiruvarur"),
        ("Mannargudi", "Mannarkudi"),
        ("Pudukkottai", "Pudukottai"),
        ("Kancheepuram", "Kanchipuram"),
        ("Chhattisgarh", "Chattisgarh"),
        ("Mannārgudi", "MANNARGUDI"),
        ("Tamil Nadu", "tamil  nadu"),
    ],
)
def test_common_romanisations_share_a_spelling_key(spelled: str, plainer: str) -> None:
    assert name_key(spelled) == name_key(plainer)


def test_spelling_keys_still_tell_names_apart() -> None:
    assert name_key("Madurai") != name_key("Mathura")
    assert name_key("Pune") != name_key("Puri")
    assert name_key("மன்னார்குடி") == ""  # other scripts are left to the services


def test_misspelling_counts_letters_off() -> None:
    assert misspelling("Mannargudi", name_key("mannarkudi")) == 0
    assert misspelling("Mannargudi", name_key("mannargudi, tamil nadu")) == 0  # name and where
    assert misspelling("Tamil Nadu", name_key("tamilnadu")) == 0
    assert misspelling("New Delhi", name_key("delhi")) == 1  # one word of a longer name
    assert misspelling("Coimbatore", name_key("coimbatur")) == 2
    assert misspelling("Madurai", name_key("maduria")) == 1  # two letters swapped
    assert misspelling("West Bengal", name_key("west bengol")) == 1
    assert misspelling("மன்னார்குடி", name_key("mannargudi")) > 100
    assert allowed_edits(name_key("pune")) == 1
    assert allowed_edits(name_key("coimbatur")) == 2


def test_respell_plainer_romanisation() -> None:
    assert respell("madhurai") == "madurai"
    assert respell("tirupathi") == "tirupati"
    assert respell("aagra") == "agra"
    assert respell("pune") == "pune"


def test_closest_only_keeps_the_name_as_typed() -> None:
    town = place("Mannargudi", "town")
    village = place("Mannargudi", "village", 11.27, 79.55)
    colony = place("Celon Colony", "village", 11.3, 78.9, aliases=("Mannargudi",))
    elsewhere = place("Mannarkad", "sub-district", 11.0, 76.5)  # close, but not the name
    kept = closest_only([town, colony, village, elsewhere], name_key("mannargudi"))
    assert [(p.label, p.match) for p in kept] == [
        ("Mannargudi, Somewhere", "name"),
        ("Celon Colony (Mannargudi), Somewhere", "other-name"),  # found by another name
        ("Mannargudi, Somewhere", "name"),
    ]


def test_closest_only_offers_bigger_places_spelled_alike() -> None:
    village = place("Vadodra", "place")
    city = place("Vadodara", "city", 22.3, 73.2)
    hamlet = place("Vadodri", "village", 21.0, 72.0)
    kept = closest_only([village, hamlet, city], name_key("vadodra"))
    # Only a hamlet has the name, so the city spelled alike is offered too, first: it is far more
    # likely to be the place meant. The hamlet stays on the list.
    assert [(p.name, p.match) for p in kept] == [("Vadodara", "spelling"), ("Vadodra", "name")]
    # A town with the name needs no suggestions.
    assert closest_only([place("Vadodra", "town"), city], name_key("vadodra")) == [
        place("Vadodra", "town").model_copy(update={"match": "name"})
    ]


def test_closest_only_prefers_towns_among_close_spellings() -> None:
    madure = place("Madure", "village", 13.2, 77.5)
    madurai = place("Madurai", "city", 9.92, 78.12)
    kept = closest_only([madure, madurai], name_key("madurei"))
    assert [(p.name, p.match) for p in kept] == [("Madurai", "spelling")]
    assert [p.name for p in closest_only([madure], name_key("madurei"))] == ["Madure"]


def test_closest_only_shows_the_other_name_that_was_close() -> None:
    bengaluru = place("Bengaluru", aliases=("Bengalooru", "Bangalore"))
    kept = closest_only([bengaluru], name_key("banglore"))
    assert [(p.label, p.match) for p in kept] == [("Bengaluru (Bangalore), Somewhere", "spelling")]


def test_closest_only_keeps_everything_when_nothing_is_close() -> None:
    beijing = place("Beijing")  # found by a name the service did not send
    assert closest_only([beijing], name_key("peking")) == [beijing]
    assert closest_only([], name_key("anything")) == []


# --------------------------------------------------------------------------- merging


def test_merge_lists_each_place_once() -> None:
    taluk = place("Mannargudi", "sub-district", 10.59, 79.45)
    other = place("Mannargudi", "village", 11.27, 79.55)  # another district: a different place
    town = place("Mannargudi", "town", 10.67, 79.44)
    # The town takes the place of the taluk named after it.
    assert merge_places([taluk, other, town]) == [town, other]
    # The same town from both services: the first entry stays.
    again = place("Mannargudi", "place", 10.666, 79.445)
    assert merge_places([town, again]) == [town]
    # A district named after a town nearby reads as the town, whatever the spelling.
    district = place("Thiruvarur District", "district", 10.75, 79.6)
    seat = place("Tiruvarur", "town", 10.77, 79.64)
    assert merge_places([district, seat]) == [seat]
    # The same name far away is another place.
    timor = place("Pune", "place", -9.43, 124.2)
    assert merge_places([place("Pune"), timor]) == [place("Pune"), timor]
    assert merge_places([town, other], limit=1) == [town]


# --------------------------------------------------------------------------- search


async def test_search_merges_both_sources(upstream: Upstream) -> None:
    places = await service(upstream).search("Delhi")
    # Only places called Delhi. OpenStreetMap's Delhi repeats Open-Meteo's, so it appears once.
    assert [(p.label, p.match) for p in places] == [
        ("Delhi, India", "name"),
        ("Delhi, New York", "name"),
    ]
    nominatim = next(r for r in upstream.requests if r.url.host == NOMINATIM)
    assert nominatim.url.params["countrycodes"] == "in"
    assert nominatim.url.params["layer"] == "address"
    assert nominatim.url.params["namedetails"] == "1"
    assert nominatim.headers["User-Agent"] == USER_AGENT
    assert upstream.count(PHOTON) == 0  # the name was found: no need for close spellings


async def test_search_normalises_queries_for_the_cache(upstream: Upstream) -> None:
    geo = service(upstream)
    first = await geo.search("  New   DELHI ")
    second = await geo.search("new delhi")
    assert first == second
    assert upstream.count(OPEN_METEO) == upstream.count(NOMINATIM) == upstream.count(PHOTON) == 1
    assert next(r for r in upstream.requests if r.url.host == OPEN_METEO).url.params["name"] == (
        "new delhi"
    )


async def test_search_keeps_only_the_name_when_it_is_found(upstream: Upstream) -> None:
    upstream.nominatim_search_payload = []
    upstream.geocode_payload = {
        "results": [
            {"name": "Pune", "latitude": 18.52, "longitude": 73.85},
            {"name": "Pūnel", "latitude": 37.4, "longitude": 49.4},
        ]
    }
    assert [p.name for p in await service(upstream).search("pune")] == ["Pune"]
    # Accents don't stop a match; and with no exact match, the closest spelling is offered.
    assert [p.name for p in await service(upstream).search("punel")] == ["Pūnel"]
    assert [(p.name, p.match) for p in await service(upstream).search("pun")] == [
        ("Pune", "spelling")
    ]


async def test_search_corrects_a_misspelling(upstream: Upstream) -> None:
    upstream.nominatim_search_payload = []  # nothing has the name as typed
    upstream.geocode_payload = {"results": []}
    upstream.photon_payload = PHOTON_PAYLOAD
    geo = service(upstream, nominatim_interval=0.05)
    places = await geo.search("Mannargudy")
    # The taluk and the town named alike are one answer: the town.
    assert [(p.label, p.kind, p.match) for p in places] == [
        ("Mannargudi, Thiruvarur district, Tamil Nadu, India", "town", "spelling")
    ]
    photon = next(r for r in upstream.requests if r.url.host == PHOTON)
    assert photon.url.params["q"] == "mannargudy"
    assert photon.url.params["bbox"] == INDIA_BBOX
    assert photon.url.params.get_list("layer") == [
        "city",
        "county",
        "district",
        "state",
        "locality",
    ]
    lookup = next(r for r in upstream.requests if r.url.path == "/lookup")
    assert lookup.url.params["osm_ids"] == "R10319527,N1639051840"
    assert lookup.url.params["namedetails"] == "1"
    # The lookup is a Nominatim call too, so it waits its turn after the search.
    times = [
        t for r, t in zip(upstream.requests, upstream.times, strict=True) if r.url.host == NOMINATIM
    ]
    assert len(times) == 2
    assert times[1] - times[0] >= 0.04
    # Asked again, it is served from the cache.
    assert await geo.search("mannargudy") == places
    assert upstream.count(PHOTON) == 1


async def test_search_without_close_spellings(upstream: Upstream) -> None:
    upstream.nominatim_search_payload = []
    upstream.geocode_payload = {"results": []}
    upstream.photon_status = 503
    assert await service(upstream).search("Mannargudy") == []  # Photon down: no error
    upstream.photon_status = 200
    upstream.photon_payload = {"features": []}
    upstream.geocode_payload = {
        "results": [{"name": "Mannar", "latitude": 8.98, "longitude": 79.9}]
    }
    # Nothing is close: what the services found is shown, unmarked.
    assert [(p.name, p.match) for p in await service(upstream).search("Mannargudy")] == [
        ("Mannar", None)
    ]


async def test_photon_is_asked_only_when_a_lookup_can_follow(
    upstream: Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(geocoding, "NOMINATIM_MAX_WAIT_SECONDS", 0.1)
    upstream.nominatim_search_payload = []
    upstream.geocode_payload = {"results": []}
    upstream.photon_payload = PHOTON_PAYLOAD
    geo = service(upstream, nominatim_interval=0.3)
    # The search itself took Nominatim's next slot, so Photon's answers could not be looked up
    # in time: Photon is not asked. This keeps Photon at Nominatim's pace.
    assert await geo.search("Mannargudy") == []
    assert upstream.count(PHOTON) == 0
    await asyncio.sleep(0.35)
    # Nothing was cached: once Nominatim is free, the same search asks Photon.
    assert [p.kind for p in await geo.search("Mannargudy")] == ["town"]
    assert upstream.count(PHOTON) == 1


async def test_search_survives_one_source_failing(upstream: Upstream) -> None:
    geo = service(upstream)
    upstream.nominatim_status = 503
    assert [p.label for p in await geo.search("Delhi")] == [
        "Delhi, National Capital Territory of Delhi, India",
        "Delhi, New York",
    ]
    # The failure was not cached: once OpenStreetMap is back, the same search asks it again.
    upstream.nominatim_status = 200
    assert [p.label for p in await geo.search("Delhi")] == ["Delhi, India", "Delhi, New York"]
    assert upstream.count(NOMINATIM) == 2

    upstream.geocode_status = 500
    assert [p.name for p in await geo.search("Tambaram")] == ["Tambaram"]


async def test_search_fails_only_when_both_sources_fail(upstream: Upstream) -> None:
    upstream.geocode_status = upstream.nominatim_status = 503
    with pytest.raises(GeocodingError):
        await service(upstream).search("Delhi")


async def test_unexpected_payloads_mean_no_results(upstream: Upstream) -> None:
    upstream.geocode_payload = ["unexpected"]
    upstream.nominatim_search_payload = {"unexpected": True}
    assert await service(upstream).search("Delhi") == []


async def test_search_in_another_script_is_left_to_the_services(upstream: Upstream) -> None:
    places = await service(upstream).search("दिल्ली")
    # No spelling rules apply, so everything found is listed (each place once), unmarked.
    assert [(p.name, p.match) for p in places] == [
        ("Chengalpattu", None),
        ("Tambaram", None),
        ("Delhi", None),
        ("Delhi", None),
    ]
    assert upstream.count(PHOTON) == 0


async def test_search_tries_a_plainer_spelling_when_the_name_is_not_found() -> None:
    asked: list[str] = []
    city = NOMINATIM_SEARCH_PAYLOAD[3]
    answers = {
        "madurai": [{**city, "name": "Madurai", "lat": "9.92", "lon": "78.12"}],
        "madhurai": NOMINATIM_SEARCH_PAYLOAD[1:2],  # as typed, it only finds something else
        "thane": [{**city, "name": "Thane", "lat": "19.2", "lon": "72.97"}],
    }

    def upstream(request: httpx.Request) -> httpx.Response:
        if request.url.host == PHOTON:
            return httpx.Response(200, json={"features": []})
        query = request.url.params.get("q") or request.url.params.get("name") or ""
        asked.append(query)
        if request.url.host == NOMINATIM:
            return httpx.Response(200, json=answers.get(query, []))
        return httpx.Response(200, json={})

    client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    geo = GeocodingService(client, cache_ttl=60, timeout=5, nominatim_interval=0)
    assert [(p.name, p.match) for p in await geo.search("Madhurai")] == [("Madurai", "name")]
    assert sorted(asked) == ["madhurai", "madhurai", "madurai", "madurai"]
    asked.clear()
    assert [p.name for p in await geo.search("Thane")] == ["Thane"]  # found as typed: no retry
    assert asked == ["thane", "thane"]
    asked.clear()
    assert await geo.search("Pune") == []  # no plainer spelling to try
    assert asked == ["pune", "pune"]


async def test_a_failed_retry_keeps_what_was_found() -> None:
    def upstream(request: httpx.Request) -> httpx.Response:
        query = request.url.params.get("q") or request.url.params.get("name") or ""
        if request.url.host == PHOTON:
            return httpx.Response(200, json={"features": []})
        if query == "madurai":
            return httpx.Response(503)  # both services fail for the plainer spelling
        if request.url.host == NOMINATIM:
            return httpx.Response(200, json=NOMINATIM_SEARCH_PAYLOAD[1:2])
        return httpx.Response(200, json={})

    client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    geo = GeocodingService(client, cache_ttl=60, timeout=5, nominatim_interval=0)
    assert [p.name for p in await geo.search("Madhurai")] == ["Tambaram"]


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
    geo = service(upstream, nominatim_interval=0.25)
    await asyncio.gather(geo.search("Pune"), geo.search("Chennai"), geo.search("Delhi"))
    times = [
        t for r, t in zip(upstream.requests, upstream.times, strict=True) if r.url.host == NOMINATIM
    ]
    assert len(times) == 3
    # Times are taken when a request arrives, a little after its slot, and the first one has no
    # wait to absorb delays (CI under coverage is slow), so allow 50 ms. Unspaced calls are ~0 s.
    assert all(later - earlier >= 0.2 for earlier, later in itertools.pairwise(times))


async def test_busy_nominatim_is_skipped_not_queued(upstream: Upstream) -> None:
    geo = service(upstream, nominatim_interval=NOMINATIM_MAX_WAIT_SECONDS + 5)
    await geo.search("Pune")
    places = await geo.search("Chennai")  # the next free slot is too far off: Open-Meteo only
    assert upstream.count(NOMINATIM) == 1
    assert {p.name for p in places} == {"Delhi"}
