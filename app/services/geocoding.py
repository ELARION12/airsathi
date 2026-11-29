"""Place search and reverse lookup, using free services that need no API key.

**Search** follows these rules, in order:

1. Ask two services at once:

   - OpenStreetMap's Nominatim, limited to India. It knows every administrative unit: all
     states and union territories, every district (including recent ones) and the sub-districts
     within them (tehsil, taluk, mandal, block). It also knows old and other names, so
     "Bangalore" finds Bengaluru.
   - Open-Meteo's geocoder (GeoNames data) covers towns and villages worldwide.

   Either service may fail on its own; a search only fails when both do.
2. Compare names by a spelling key (``name_key``) that the common romanisations of an Indian
   name share: "Thiruvarur" and "Tiruvarur", "Mannargudi" and "Mannarkudi", "tamilnadu" and
   "Tamil Nadu". A query may add where the place is: "mannargudi tamil nadu".
3. If no town or larger place has the name, try the plainer spelling maps use ("madhurai"
   becomes "madurai"). If there is still none, the name is probably misspelled, so ask Photon,
   a typo-tolerant search over the same OpenStreetMap data, for places in India with a similar
   name.
4. Keep the places whose name, or another of their names, has the query's spelling key. If none
   of them is a town or larger, the query is probably a misspelling of one, so the closest
   spellings come first: at most one letter off per four letters typed (``allowed_edits``),
   towns and larger places before villages, and the fewest letters off. If nothing is that
   close, keep what the services found.
5. List each place once. A place both services know appears as Nominatim's entry, which names
   the district and sub-district. A town and the sub-district or district named after it appear
   as the town, since the air-quality data can't tell them apart.

**Reverse lookup**, for "Use my current location", names the neighbourhood, sub-district,
district and state around a point, using Nominatim.

Results are cached for a day, and Nominatim is called at most once a second, as its usage policy
asks (https://operations.osmfoundation.org/policies/nominatim/).
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
import unicodedata
from collections.abc import Awaitable, Mapping, Sequence
from typing import Any

import httpx

from app import __version__
from app.schemas import Place, PlaceKind, PlaceMatch
from app.services.cache import TTLCache

logger = logging.getLogger(__name__)

OPEN_METEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
NOMINATIM_URL = "https://nominatim.openstreetmap.org"
PHOTON_URL = "https://photon.komoot.io/api/"
USER_AGENT = f"AirCompass/{__version__} (urban air-quality assistant)"  # Nominatim requires one
NOMINATIM_INTERVAL_SECONDS = 1.0
NOMINATIM_MAX_WAIT_SECONDS = 4.0  # when busier than this, answer from Open-Meteo alone
REVERSE_ZOOM = 14  # neighbourhood level: names the area without pointing at a street or house
MAX_RESULTS = 8
SAME_PLACE_KM = 10.0  # one place, listed by both services
SAME_AREA_KM = 25.0  # a town and the sub-district or district named after it
INDIA_BBOX = "68.1,6.5,97.4,35.7"  # west, south, east, north; Photon's answers are then filtered
PHOTON_LIMIT = 10
_PHOTON_LAYERS = ("city", "county", "district", "state", "locality")
_ADMIN_KINDS = frozenset({"state", "district", "sub-district"})
_SMALL_KINDS = frozenset({"village", "area", "place"})
_FAR = 1_000  # the distance of a name with no spelling key (another script)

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
# The OpenStreetMap name tags that searches can match, besides the name itself.
_NAME_TAGS = (
    "name",
    "name:en",
    "official_name",
    "official_name:en",
    "old_name",
    "old_name:en",
    "alt_name",
    "alt_name:en",
    "short_name",
    "short_name:en",
    "loc_name",
)
# GeoNames feature codes worth offering: populated places, administrative areas and islands.
_OPEN_METEO_CODES = ("PPL", "ADM", "ISL")


class GeocodingError(RuntimeError):
    """Place search or lookup failed upstream."""


# --------------------------------------------------------------------------- spelling


def _fold(text: str) -> str:
    """Casefolded, without accents, so "Srīperumbūdūr" matches "Sriperumbudur"."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold().strip()


_NOT_LETTERS = re.compile(r"[^a-z0-9]+")
_ASPIRATED_H = re.compile(r"(?<=[bcdfghjklmnpqrstvwxz])h")  # the h of th, dh, kh, sh, zh...
_DOUBLED = re.compile(r"(.)\1+")
_VOICING = str.maketrans("gdbwqz", "ktpvkj")  # Tamil script, for one, writes k and g alike


def name_key(text: str) -> str:
    """A spelling key that the common romanisations of one Indian name share.

    "Thiruvarur" and "Tiruvarur", "Mannargudi" and "Mannarkudi", "Pudukkottai" and
    "Pudukottai", and "Kancheepuram" and "Kanchipuram" have the same key. Text in other scripts
    has an empty key, and is matched by the services alone.
    """
    key = _NOT_LETTERS.sub(" ", _fold(text)).strip()
    key = _ASPIRATED_H.sub("", key.replace("ee", "i").replace("oo", "u"))
    return _DOUBLED.sub(r"\1", key.translate(_VOICING))


# Spellings that maps usually write more plainly. When no place has the name as typed, the search
# tries once more with them: "madhurai" -> "madurai".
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


def _edits(a: str, b: str) -> int:
    """Letters to add, drop, change or swap to turn ``a`` into ``b`` (optimal string alignment)."""
    before: list[int] = []
    previous = list(range(len(b) + 1))
    for i, letter in enumerate(a, 1):
        current = [i]
        for j, other in enumerate(b, 1):
            best = min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (letter != other))
            if i > 1 and j > 1 and letter == b[j - 2] and a[i - 2] == other:
                best = min(best, before[j - 2] + 1)  # two neighbouring letters swapped
            current.append(best)
        before, previous = previous, current
    return previous[-1]


def allowed_edits(wanted: str) -> int:
    """How many letters a name may be off and still count as close: one per four, at least one."""
    return max(1, len(wanted.replace(" ", "")) // 4)


def misspelling(name: str, wanted: str) -> int:
    """How many letters ``name`` is off the query's key ``wanted``: 0 for the name itself.

    The name itself means the same key, or the query is the name and where it is ("mannargudi
    tamil nadu"). A query that is one whole word of a longer name ("delhi" in "New Delhi") counts
    as one letter off. Otherwise it is the letters between them, comparing as many words of the
    query as the name has.
    """
    key = name_key(name)
    if not key:
        return _FAR
    if key.replace(" ", "") == wanted.replace(" ", "") or wanted.startswith(f"{key} "):
        return 0
    if f" {wanted} " in f" {key} ":
        return 1
    words = len(key.split())
    return _edits(key.replace(" ", ""), "".join(wanted.split()[:words]))


def _closest_name(place: Place, wanted: str) -> tuple[int, str]:
    """The place's name, or other name, that is spelled closest to the query, and how far it is."""
    names = (place.name, *place.aliases)
    distances = [misspelling(name, wanted) for name in names]
    best = min(range(len(names)), key=distances.__getitem__)  # on a tie, its own name
    return distances[best], names[best]


def _settled(places: Sequence[Place], wanted: str) -> bool:
    """Whether a town, city or larger area has the name as typed.

    If only villages have it, or nothing does, the query may be a misspelling of a bigger place:
    "vadodra" for Vadodara.
    """
    return any(
        place.kind not in _SMALL_KINDS and _closest_name(place, wanted)[0] == 0 for place in places
    )


def closest_only(places: Sequence[Place], wanted: str) -> list[Place]:
    """Keep the places with the name as typed, and the closest spellings when those may be meant.

    Closest spellings are kept when no town, city or larger area has the name: of the places at
    most ``allowed_edits`` letters off, the towns and larger places if there are any (otherwise
    villages, unless a village has the name), and of those the fewest letters off. They come
    first, since someone typing "gurugaon" almost surely means Gurugram rather than the hamlets
    that really are called Gurugaon. Each place is marked with how it matched, and one found by
    another name shows it: "Bengaluru (Bangalore), Karnataka, India". When nothing is close, all
    are kept, unmarked.
    """
    scored = [(place, *_closest_name(place, wanted)) for place in places]
    exact = [(place, name) for place, distance, name in scored if distance == 0]
    close = [item for item in scored if 0 < item[1] <= allowed_edits(wanted)]
    similar: list[tuple[Place, str]] = []
    if close and not _settled(places, wanted):
        bigger = [item for item in close if item[0].kind not in _SMALL_KINDS]
        pool = bigger or ([] if exact else close)
        fewest = min((distance for _, distance, _ in pool), default=0)
        similar = [(place, name) for place, distance, name in pool if distance == fewest]
    if not exact and not similar:
        return list(places)
    return [
        *(_marked(place, name, "spelling") for place, name in similar),
        *(_marked(place, name, "name") for place, name in exact),
    ]


def _marked(place: Place, name: str, match: PlaceMatch) -> Place:
    """The place marked with how it matched. One found by another name shows that name."""
    if name == place.name:
        return place.model_copy(update={"match": match})
    head, comma, rest = place.label.partition(", ")
    return place.model_copy(
        update={
            "match": "other-name" if match == "name" else match,
            "label": f"{head} ({name}){comma}{rest}",
        }
    )


# --------------------------------------------------------------------------- labels


def _bare_district(name: str | None) -> str | None:
    """Drop a trailing "District", so both services name a district alike."""
    if name is None:
        return None
    return re.sub(r"\s+district$", "", name, flags=re.IGNORECASE) or name


def _district(name: str, country_code: str | None) -> str:
    """Indian districts read better with the word: "Chengalpattu district"."""
    if country_code != "IN":
        return name
    return f"{_bare_district(name)} district"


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
        key = name_key(part).removesuffix(" tistrict")  # the key of "district"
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
        state, sub_district = _text(item.get("admin1")), _text(item.get("admin3"))
        district = _bare_district(_text(item.get("admin2")))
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


def _other_names(details: Any, name: str) -> tuple[str, ...]:
    """Old, alternative and official names, from Nominatim's namedetails."""
    if not isinstance(details, Mapping):
        return ()
    names: list[str] = []
    for tag in _NAME_TAGS:
        for value in str(details.get(tag) or "").split(";"):
            other = value.strip()
            if other and other != name and other not in names:
                names.append(other)
    return tuple(names)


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
    district = _bare_district(_text(address.get("state_district")))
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
        aliases=_other_names(item.get("namedetails"), name),
    )


def _is_place(category: object, kind: object) -> bool:
    """Settlements and administrative areas: not stations, shops, roads or electoral wards."""
    return category == "place" or (category == "boundary" and kind == "administrative")


def parse_nominatim_search(payload: Any) -> list[Place]:
    places = []
    for item in payload if isinstance(payload, list) else []:
        if not isinstance(item, Mapping) or not _is_place(item.get("category"), item.get("type")):
            continue
        if place := _nominatim_place(item):
            places.append(place)
    return places


def _osm_ref(item: Mapping[str, Any]) -> str:
    """Nominatim's {"osm_type": "relation", "osm_id": 42} -> "R42", the form /lookup takes."""
    return f"{str(item.get('osm_type') or '')[:1].upper()}{item.get('osm_id')}"


def parse_nominatim_lookup(payload: Any, refs: Sequence[str]) -> list[Place]:
    """Nominatim's details of the places in ``refs``, in that order."""
    rank = {ref: index for index, ref in enumerate(refs)}
    items = [i for i in payload if isinstance(i, Mapping)] if isinstance(payload, list) else []
    items.sort(key=lambda item: rank.get(_osm_ref(item), len(rank)))
    return parse_nominatim_search(items)


def parse_photon(payload: Any) -> list[str]:
    """The OpenStreetMap ids ("R10319527") of the places in India that Photon found, best first."""
    features = payload.get("features") if isinstance(payload, Mapping) else None
    refs: list[str] = []
    for feature in features if isinstance(features, list) else []:
        found = feature.get("properties") if isinstance(feature, Mapping) else None
        if not isinstance(found, Mapping) or found.get("countrycode") != "IN":
            continue  # the box around India takes in parts of its neighbours
        if not _is_place(found.get("osm_key"), found.get("osm_value")):
            continue
        osm_type, osm_id = found.get("osm_type"), found.get("osm_id")
        if osm_type in ("N", "W", "R") and isinstance(osm_id, int):
            ref = f"{osm_type}{osm_id}"
            if ref not in refs:
                refs.append(ref)
    return refs


def parse_nominatim_reverse(payload: Any, latitude: float, longitude: float) -> Place | None:
    if not isinstance(payload, Mapping) or "error" in payload:
        return None  # e.g. a point at sea
    return _nominatim_place(payload, at=(latitude, longitude))


# --------------------------------------------------------------------------- merging


def _distance_km(a: Place, b: Place) -> float:
    """Equirectangular approximation: plenty for distances of a few kilometres."""
    mid = math.radians((a.latitude + b.latitude) / 2)
    dx = math.radians(b.longitude - a.longitude) * math.cos(mid)
    dy = math.radians(b.latitude - a.latitude)
    return 6371.0 * math.hypot(dx, dy)


def _same_place(a: Place, b: Place) -> bool:
    """Two entries that a person would read as one place: the same name, close together.

    Either one place listed twice, or a town and the sub-district or district named after it.
    """
    if name_key(_bare_district(a.name) or "") != name_key(_bare_district(b.name) or ""):
        return False
    both_areas_or_both_towns = (a.kind in _ADMIN_KINDS) == (b.kind in _ADMIN_KINDS)
    return _distance_km(a, b) < (SAME_PLACE_KM if both_areas_or_both_towns else SAME_AREA_KM)


def merge_places(places: Sequence[Place], *, limit: int = MAX_RESULTS) -> list[Place]:
    """Each place once, in the order given.

    Of two entries for one place the first is kept, except that a town takes the place of the
    sub-district or district named after it: that is where people live.
    """
    merged: list[Place] = []
    for place in places:
        index = next((i for i, kept in enumerate(merged) if _same_place(place, kept)), None)
        if index is None:
            merged.append(place)
        elif place.kind not in _ADMIN_KINDS and merged[index].kind in _ADMIN_KINDS:
            merged[index] = place
    return merged[:limit]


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
        self._similar: TTLCache[str, list[Place]] = TTLCache(cache_ttl, max_entries=1024)
        self._reverse: TTLCache[str, Place] = TTLCache(cache_ttl, max_entries=1024)
        self._interval = nominatim_interval
        self._next_slot = -math.inf  # the earliest moment the next Nominatim call may start

    async def search(self, query: str) -> list[Place]:
        """Places for ``query``, best first, following the rules in this module's docstring."""
        normalised = " ".join(query.split()).casefold()
        wanted = name_key(normalised)
        india, world = await self._search(normalised)
        if wanted and not _settled([*india, *world], wanted):
            plainer = respell(normalised)
            if plainer != normalised:
                try:
                    more_india, more_world = await self._search(plainer)
                except GeocodingError:
                    more_india, more_world = [], []
                india, world = [*more_india, *india], [*more_world, *world]
        if wanted and not _settled([*india, *world], wanted):
            # Still no town or larger place with that name: it may be misspelled ("mannarkudi").
            similar = self._similar.get_or_load(
                normalised, lambda: self._search_similar(normalised)
            )
            india = [*india, *(await self._quietly(similar, "Photon") or [])]
        found = [*india, *world]  # Indian answers first: they name district and sub-district
        return merge_places(closest_only(found, wanted) if wanted else found)

    async def _search(self, normalised: str) -> tuple[list[Place], list[Place]]:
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
        return india or [], world or []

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
            "namedetails": 1,
            "layer": "address",
            "countrycodes": "in",
            "accept-language": "en",
            "limit": MAX_RESULTS,
        }
        return parse_nominatim_search(await self._nominatim("search", params))

    async def _search_similar(self, query: str) -> list[Place]:
        """Places in India whose names are spelled like ``query``, from Photon.

        Photon names the state but not the district, so one Nominatim lookup fills in the full
        hierarchy and the other names of every place found. Photon is asked only when that
        lookup could run without a long wait, which also keeps it at Nominatim's pace: about
        one request a second, the fair use Photon asks for.
        """
        if self._nominatim_busy():
            raise GeocodingError("OpenStreetMap is busy")  # not cached: the next search asks again
        params: tuple[tuple[str, str | int], ...] = (
            ("q", query),
            ("limit", PHOTON_LIMIT),
            ("lang", "en"),
            ("bbox", INDIA_BBOX),
            *(("layer", layer) for layer in _PHOTON_LAYERS),
        )
        refs = parse_photon(
            await self._get_json(PHOTON_URL, params, headers={"User-Agent": USER_AGENT})
        )
        if not refs:
            return []
        details: dict[str, str | int] = {
            "osm_ids": ",".join(refs),
            "format": "jsonv2",
            "addressdetails": 1,
            "namedetails": 1,
            "accept-language": "en",
        }
        return parse_nominatim_lookup(await self._nominatim("lookup", details), refs)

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
        if self._nominatim_busy():
            raise GeocodingError("OpenStreetMap is busy")
        now = time.monotonic()
        start = max(now, self._next_slot)
        self._next_slot = start + self._interval
        if start > now:
            await asyncio.sleep(start - now)
        return await self._get_json(
            f"{NOMINATIM_URL}/{path}", params, headers={"User-Agent": USER_AGENT}
        )

    def _nominatim_busy(self) -> bool:
        """Whether Nominatim's next free slot is further off than a search may wait."""
        return self._next_slot - time.monotonic() > NOMINATIM_MAX_WAIT_SECONDS

    async def _get_json(
        self,
        url: str,
        params: Mapping[str, str | int | float] | tuple[tuple[str, str | int], ...],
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
