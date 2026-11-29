"""Place search and reverse lookup, using two free services that need no API key.

* **Search** asks both services at once and merges their answers:
  - OpenStreetMap's Nominatim, limited to India, knows every administrative unit: all states and
    union territories, every district (including those created in recent years) and the
    sub-districts within them (tehsil, taluk, mandal, block).
  - Open-Meteo's geocoder (GeoNames data) covers towns and villages worldwide, ranked by size.
  Each service may fail on its own; a search only fails when both do.
* **Reverse lookup**, for "Use my current location", names the neighbourhood, sub-district,
  district and state around a point, using Nominatim.

Results are cached for a day, and Nominatim is called at most once a second, as its usage policy
asks (https://operations.osmfoundation.org/policies/nominatim/).
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
import unicodedata
from collections.abc import Awaitable, Iterator, Mapping, Sequence
from typing import Any

import httpx

from app import __version__
from app.schemas import Place, PlaceKind
from app.services.cache import TTLCache

logger = logging.getLogger(__name__)

OPEN_METEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
NOMINATIM_URL = "https://nominatim.openstreetmap.org"
USER_AGENT = f"AirCompass/{__version__} (urban air-quality assistant)"  # Nominatim requires one
NOMINATIM_INTERVAL_SECONDS = 1.0
NOMINATIM_MAX_WAIT_SECONDS = 4.0  # when busier than this, answer from Open-Meteo alone
REVERSE_ZOOM = 14  # neighbourhood level: names the area without pointing at a street or house
MAX_RESULTS = 8
SAME_PLACE_KM = 10.0
_ADMIN_KINDS = frozenset({"state", "district", "sub-district"})

# Nominatim's "addresstype" -> what the place is. In India, OpenStreetMap files districts under
# state_district and sub-districts (tehsil, taluk, mandal, block) under county.
_NOMINATIM_KINDS: dict[str, PlaceKind] = {
    "state": "state",
    "state_district": "district",
    "county": "sub-district",
    "city": "city",
    "town": "town",
    "village": "village",
    "hamlet": "village",
    "city_district": "area",
    "suburb": "area",
    "neighbourhood": "area",
    "quarter": "area",
    "borough": "area",
}
# GeoNames feature codes worth offering: populated places, administrative areas and islands.
_OPEN_METEO_CODES = ("PPL", "ADM", "ISL")


class GeocodingError(RuntimeError):
    """Place search or lookup failed upstream."""


# --------------------------------------------------------------------------- labels


def _fold(text: str) -> str:
    """Casefolded, without accents, so "Srīperumbūdūr" matches "Sriperumbudur"."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold().strip()


def _district(name: str, country_code: str | None) -> str:
    """Indian districts read better with the word: "Chengalpattu district"."""
    if country_code != "IN" or "district" in name.casefold():
        return name
    return f"{name} district"


def _label(
    name: str,
    kind: PlaceKind,
    *,
    locality: str | None = None,
    sub_district: str | None = None,
    district: str | None = None,
    state: str | None = None,
    country: str | None = None,
    country_code: str | None = None,
) -> str:
    """The name followed by the larger areas it sits in, each named once.

    "East Tambaram, Tambaram, Chengalpattu district, Tamil Nadu, India"
    """
    parts: list[str | None] = [_district(name, country_code) if kind == "district" else name]
    if kind not in _ADMIN_KINDS:
        parts += [locality, sub_district]
    if kind not in ("state", "district") and district:
        parts.append(_district(district, country_code))
    if kind != "state":
        parts.append(state)
    parts.append(country)
    kept: list[str] = []
    seen: set[str] = set()
    for part in parts:
        if not part:
            continue
        key = _fold(part).removesuffix(" district")
        if key not in seen:
            seen.add(key)
            kept.append(part)
    return ", ".join(kept)


def _text(value: Any) -> str | None:
    """A stripped string, or None for missing and blank values."""
    if value is None:
        return None
    return str(value).strip() or None


# --------------------------------------------------------------------------- parsing


def _open_meteo_kind(code: str, population: Any) -> PlaceKind:
    people = population if isinstance(population, int | float) else 0
    if code.startswith("ADM1"):
        return "state"
    if code.startswith("ADM2"):
        return "district"
    if code.startswith("ADM"):
        return "sub-district"
    if code in ("PPLC", "PPLA", "PPLA2") or people >= 100_000:
        return "city"
    if code.startswith("PPL") and people >= 5_000:
        return "town"
    return "place"


def parse_open_meteo(payload: Mapping[str, Any]) -> list[Place]:
    places = []
    for item in payload.get("results") or []:
        if not isinstance(item, Mapping):
            continue
        code = str(item.get("feature_code") or "")
        if code and not code.startswith(_OPEN_METEO_CODES):
            continue  # mountains, rivers, buildings and the like
        try:
            name = str(item["name"])
            latitude = float(item["latitude"])
            longitude = float(item["longitude"])
        except (KeyError, TypeError, ValueError):
            continue  # skip malformed entries rather than failing the whole search
        kind = _open_meteo_kind(code, item.get("population"))
        state, district, sub_district = (_text(item.get(k)) for k in ("admin1", "admin2", "admin3"))
        country, country_code = _text(item.get("country")), _text(item.get("country_code"))
        places.append(
            Place(
                name=name,
                label=_label(
                    name,
                    kind,
                    sub_district=sub_district,
                    district=district,
                    state=state,
                    country=country,
                    country_code=country_code,
                ),
                latitude=latitude,
                longitude=longitude,
                kind=kind,
                admin1=state,
                admin2=district,
                admin3=sub_district,
                country=country,
                country_code=country_code,
            )
        )
    return places


def _nominatim_place(
    item: Mapping[str, Any], *, at: tuple[float, float] | None = None
) -> Place | None:
    """One Nominatim result as a Place; ``at`` keeps a reverse lookup's own point."""
    raw_address = item.get("address")
    address: Mapping[str, Any] = raw_address if isinstance(raw_address, Mapping) else {}
    try:
        latitude, longitude = at or (float(item["lat"]), float(item["lon"]))
    except (KeyError, TypeError, ValueError):
        return None
    locality = _text(address.get("city") or address.get("town") or address.get("village"))
    sub_district = _text(address.get("county"))
    district = _text(address.get("state_district"))
    state = _text(address.get("state"))
    area = _text(address.get("suburb") or address.get("neighbourhood"))
    name = _text(item.get("name")) or area or locality or sub_district or district
    if not name:
        return None
    kind = _NOMINATIM_KINDS.get(str(item.get("addresstype")), "place")
    if kind == "area" and item.get("addresstype") == "city_district" and not sub_district:
        kind = "sub-district"  # e.g. Delhi's sub-divisions, which have no tehsil above them
    country = _text(address.get("country"))
    country_code = (_text(address.get("country_code")) or "").upper() or None
    return Place(
        name=name,
        label=_label(
            name,
            kind,
            locality=locality,
            sub_district=sub_district,
            district=district,
            state=state,
            country=country,
            country_code=country_code,
        ),
        latitude=latitude,
        longitude=longitude,
        kind=kind,
        admin1=state,
        admin2=district,
        admin3=sub_district,
        country=country,
        country_code=country_code,
    )


def parse_nominatim_search(payload: Any) -> list[Place]:
    places = []
    for item in payload if isinstance(payload, list) else []:
        if not isinstance(item, Mapping):
            continue
        category, kind = item.get("category"), item.get("type")
        if category != "place" and not (category == "boundary" and kind == "administrative"):
            continue  # stations, shops and electoral boundaries are not places to live
        if place := _nominatim_place(item):
            places.append(place)
    return places


def parse_nominatim_reverse(payload: Any, latitude: float, longitude: float) -> Place | None:
    if not isinstance(payload, Mapping) or "error" in payload:
        return None  # e.g. a point at sea
    return _nominatim_place(payload, at=(latitude, longitude))


# Romanised Indian names are spelled many ways. When no place has the name as typed, the search
# tries once more with the plainer spelling that maps usually use: "madhurai" -> "madurai".
_RESPELLINGS = (
    ("dh", "d"),
    ("th", "t"),
    ("bh", "b"),
    ("kh", "k"),
    ("gh", "g"),
    ("jh", "j"),
    ("ee", "i"),
    ("oo", "u"),
    ("aa", "a"),
)


def respell(query: str) -> str:
    for spelled, plainer in _RESPELLINGS:
        query = query.replace(spelled, plainer)
    return query


# --------------------------------------------------------------------------- merging


def _distance_km(a: Place, b: Place) -> float:
    """Equirectangular approximation: plenty for "within ten kilometres"."""
    mid = math.radians((a.latitude + b.latitude) / 2)
    dx = math.radians(b.longitude - a.longitude) * math.cos(mid)
    dy = math.radians(b.latitude - a.latitude)
    return 6371.0 * math.hypot(dx, dy)


def _alternate(first: Sequence[Place], second: Sequence[Place]) -> Iterator[Place]:
    for index in range(max(len(first), len(second))):
        yield from first[index : index + 1]
        yield from second[index : index + 1]


def _same_place(a: Place, b: Place) -> bool:
    """Same name, both areas or both settlements, and close together.

    Pune city and Pune district share a name and a centre, but are different answers.
    """
    return (
        _fold(a.name) == _fold(b.name)
        and (a.kind in _ADMIN_KINDS) == (b.kind in _ADMIN_KINDS)
        and _distance_km(a, b) < SAME_PLACE_KM
    )


def merge_places(
    first: Sequence[Place], second: Sequence[Place], *, limit: int = MAX_RESULTS
) -> list[Place]:
    """Take each list's best answers in turn, skipping a place already listed."""
    merged: list[Place] = []
    for place in _alternate(first, second):
        if not any(_same_place(place, kept) for kept in merged):
            merged.append(place)
        if len(merged) == limit:
            break
    return merged


# --------------------------------------------------------------------------- service


class GeocodingService:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        cache_ttl: float,
        timeout: float,
        nominatim_interval: float = NOMINATIM_INTERVAL_SECONDS,
    ) -> None:
        self._client = client
        self._timeout = timeout
        self._india: TTLCache[str, list[Place]] = TTLCache(cache_ttl, max_entries=1024)
        self._world: TTLCache[str, list[Place]] = TTLCache(cache_ttl, max_entries=1024)
        self._reverse: TTLCache[str, Place] = TTLCache(cache_ttl, max_entries=1024)
        self._interval = nominatim_interval
        self._next_slot = -math.inf  # the earliest moment the next Nominatim call may start

    async def search(self, query: str) -> list[Place]:
        normalised = " ".join(query.split()).casefold()
        places = await self._search(normalised)
        plainer = respell(normalised)
        wanted = _fold(normalised)
        if plainer != normalised and not any(_fold(p.name) == wanted for p in places):
            # Nothing has the name as typed: the plainer spelling's places come first.
            places = merge_places([*await self._search(plainer), *places], [])
        return places

    async def _search(self, normalised: str) -> list[Place]:
        india, world = await asyncio.gather(
            self._quietly(
                self._india.get_or_load(normalised, lambda: self._search_india(normalised)),
                "OpenStreetMap",
            ),
            self._quietly(
                self._world.get_or_load(normalised, lambda: self._search_world(normalised)),
                "Open-Meteo",
            ),
        )
        if india is None and world is None:
            raise GeocodingError("Place search unavailable")
        india, world = india or [], world or []
        # Open-Meteo also returns near-misses ("Punel" for "Pune"); drop them when the name
        # itself was found.
        wanted = _fold(normalised)
        if any(_fold(place.name) == wanted for place in (*india, *world)):
            world = [place for place in world if _fold(place.name) == wanted]
        return merge_places(india, world)

    async def reverse(self, latitude: float, longitude: float) -> Place:
        # Rounded to about 100 m: enough to name the neighbourhood, while the exact spot stays
        # private.
        point = (round(latitude, 3), round(longitude, 3))
        key = f"{point[0]},{point[1]}"
        return await self._reverse.get_or_load(key, lambda: self._lookup(point))

    @staticmethod
    async def _quietly(load: Awaitable[list[Place]], source: str) -> list[Place] | None:
        try:
            return await load
        except GeocodingError as exc:
            logger.warning("%s place search failed: %s", source, exc)
            return None  # failures are not cached, so the next search asks again

    async def _search_world(self, query: str) -> list[Place]:
        params: dict[str, str | int] = {
            "name": query,
            "count": MAX_RESULTS,
            "language": "en",
            "format": "json",
        }
        payload = await self._get_json(OPEN_METEO_URL, params)
        return parse_open_meteo(payload) if isinstance(payload, Mapping) else []

    async def _search_india(self, query: str) -> list[Place]:
        params: dict[str, str | int] = {
            "q": query,
            "format": "jsonv2",
            "addressdetails": 1,
            "layer": "address",
            "countrycodes": "in",
            "accept-language": "en",
            "limit": MAX_RESULTS,
        }
        return parse_nominatim_search(await self._nominatim("search", params))

    async def _lookup(self, point: tuple[float, float]) -> Place:
        params: dict[str, str | int | float] = {
            "lat": point[0],
            "lon": point[1],
            "zoom": REVERSE_ZOOM,
            "format": "jsonv2",
            "addressdetails": 1,
            "accept-language": "en",
        }
        place = parse_nominatim_reverse(await self._nominatim("reverse", params), *point)
        if place is None:
            raise GeocodingError("No place name for this point")
        return place

    async def _nominatim(self, path: str, params: Mapping[str, str | int | float]) -> Any:
        """Call Nominatim no more than once per interval, as its usage policy asks.

        Each caller books the next free slot. There is no await between reading and booking it,
        so concurrent callers can't take the same slot.
        """
        now = time.monotonic()
        start = max(now, self._next_slot)
        if start - now > NOMINATIM_MAX_WAIT_SECONDS:
            raise GeocodingError("OpenStreetMap is busy")
        self._next_slot = start + self._interval
        if start > now:
            await asyncio.sleep(start - now)
        return await self._get_json(
            f"{NOMINATIM_URL}/{path}", params, headers={"User-Agent": USER_AGENT}
        )

    async def _get_json(
        self,
        url: str,
        params: Mapping[str, str | int | float],
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        try:
            response = await self._client.get(
                url, params=params, headers=headers, timeout=self._timeout
            )
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise GeocodingError(f"{httpx.URL(url).host}: {type(exc).__name__}") from exc
