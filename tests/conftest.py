"""Shared fixtures: a realistic synthetic smog day, fake upstreams and a fake LLM.

No test touches the network or a real GenAI provider.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.domain.report import AirSnapshot, build_air_report
from app.main import Services, create_app
from app.schemas import (
    AirReport,
    CommuteMode,
    HouseholdProfile,
    ImpactRef,
    LLMPlan,
    LLMRoutineStep,
    LLMTip,
    Location,
)
from app.services.air_quality import AirQualityService, parse_air_quality
from app.services.geocoding import GeocodingService
from app.services.llm import ChatMessage, LLMError
from app.services.planner import PlannerService
from app.services.speech import SpeechService

# A Delhi-like winter day: smog trapped overnight, clearing in the early afternoon.
PM25_BY_HOUR = (
    180, 175, 170, 165, 160, 165, 170, 175, 170, 160, 140, 120,
    100, 80, 70, 75, 90, 120, 150, 180, 210, 240, 230, 200,
)  # fmt: skip
CURRENT_TIME = "2026-11-29T15:30"


def make_payload(**overrides: Any) -> dict[str, Any]:
    """An Open-Meteo air-quality response: 72 hourly values (yesterday, today, tomorrow)."""
    times = [f"2026-11-{day}T{hour:02d}:00" for day in (28, 29, 30) for hour in range(24)]
    pm2_5 = [float(PM25_BY_HOUR[i % 24]) for i in range(72)]
    payload: dict[str, Any] = {
        "latitude": 28.65,
        "longitude": 77.25,
        "timezone": "Asia/Kolkata",
        "current": {
            "time": CURRENT_TIME,
            "us_aqi": 229,
            "pm2_5": 75.0,
            "pm10": 120.0,
            "nitrogen_dioxide": 40.2,
            "ozone": 30.1,
            "sulphur_dioxide": 12.0,
            "carbon_monoxide": 900.0,
        },
        "hourly": {"time": times, "pm2_5": pm2_5, "pm10": [v * 1.6 for v in pm2_5]},
    }
    payload.update(overrides)
    return payload


GEOCODE_PAYLOAD: dict[str, Any] = {
    "results": [
        {
            "name": "Delhi",
            "latitude": 28.65195,
            "longitude": 77.23149,
            "admin1": "National Capital Territory of Delhi",
            "country": "India",
            "country_code": "IN",
        },
        {"name": "Delhi", "latitude": 42.27, "longitude": -74.91, "admin1": "New York"},
        {"name": "Broken entry", "latitude": "not-a-number", "longitude": 1},
    ]
}

# Shaped like Nominatim's jsonv2 answers (trimmed to the fields the app reads).
NOMINATIM_SEARCH_PAYLOAD: list[dict[str, Any]] = [
    {
        "lat": "12.6819",
        "lon": "79.9888",
        "category": "boundary",
        "type": "administrative",
        "addresstype": "state_district",
        "name": "Chengalpattu",
        "address": {
            "state_district": "Chengalpattu",
            "state": "Tamil Nadu",
            "country": "India",
            "country_code": "in",
        },
    },
    {
        "lat": "12.9249",
        "lon": "80.1275",
        "category": "boundary",
        "type": "administrative",
        "addresstype": "county",
        "name": "Tambaram",
        "address": {
            "county": "Tambaram",
            "state_district": "Chengalpattu",
            "state": "Tamil Nadu",
            "country": "India",
            "country_code": "in",
        },
    },
    {"lat": "12.92", "lon": "80.12", "category": "railway", "type": "station", "name": "Tambaram"},
    {
        "lat": "28.6517178",
        "lon": "77.2219388",
        "category": "place",
        "type": "city",
        "addresstype": "city",
        "name": "Delhi",
        "address": {"city": "Delhi", "state": "Delhi", "country": "India", "country_code": "in"},
    },
    {"lat": "bad", "lon": "1", "category": "place", "type": "village", "name": "Broken"},
]

MANNARGUDI_TALUK: dict[str, Any] = {
    "osm_type": "relation",
    "osm_id": 10319527,
    "lat": "10.5904",
    "lon": "79.4506",
    "category": "boundary",
    "type": "administrative",
    "addresstype": "county",
    "name": "Mannargudi",
    "address": {
        "county": "Mannargudi",
        "state_district": "Thiruvarur",
        "state": "Tamil Nadu",
        "country": "India",
        "country_code": "in",
    },
}
MANNARGUDI_TOWN: dict[str, Any] = {
    **MANNARGUDI_TALUK,
    "osm_type": "node",
    "osm_id": 1639051840,
    "lat": "10.6673",
    "lon": "79.4444",
    "category": "place",
    "type": "town",
    "addresstype": "town",
    "namedetails": {"name": "Mannargudi", "name:ta": "மன்னார்குடி"},
    "address": {**MANNARGUDI_TALUK["address"], "town": "Mannargudi"},
}
# Photon's answer for a misspelling, and Nominatim's details of the places it found.
PHOTON_PAYLOAD: dict[str, Any] = {
    "features": [
        {
            "properties": {
                "osm_type": "R",
                "osm_id": 10319527,
                "osm_key": "boundary",
                "osm_value": "administrative",
                "name": "Mannargudi",
                "countrycode": "IN",
            }
        },
        {
            "properties": {
                "osm_type": "W",
                "osm_id": 5,
                "osm_key": "landuse",
                "osm_value": "residential",
                "name": "Mannargudi Nagar",
                "countrycode": "IN",
            }
        },
        {
            "properties": {
                "osm_type": "N",
                "osm_id": 1639051840,
                "osm_key": "place",
                "osm_value": "town",
                "name": "Mannargudi",
                "countrycode": "IN",
            }
        },
        {
            "properties": {
                "osm_type": "N",
                "osm_id": 7,
                "osm_key": "place",
                "osm_value": "town",
                "name": "Mannar",
                "countrycode": "LK",
            }
        },
        {  # the same place twice
            "properties": {
                "osm_type": "N",
                "osm_id": 1639051840,
                "osm_key": "place",
                "osm_value": "town",
                "countrycode": "IN",
            }
        },
        {
            "properties": {
                "osm_type": "X",
                "osm_id": "bad",
                "osm_key": "place",
                "osm_value": "town",
                "countrycode": "IN",
            }
        },
        "not a feature",
    ]
}
NOMINATIM_LOOKUP_PAYLOAD: list[Any] = [MANNARGUDI_TOWN, MANNARGUDI_TALUK, "junk"]

NOMINATIM_REVERSE_PAYLOAD: dict[str, Any] = {
    "lat": "12.9254",
    "lon": "80.0991",
    "category": "place",
    "type": "suburb",
    "addresstype": "suburb",
    "name": "West Tambaram",
    "address": {
        "suburb": "West Tambaram",
        "city": "Tambaram",
        "county": "Tambaram",
        "state_district": "Chengalpattu",
        "state": "Tamil Nadu",
        "country": "India",
        "country_code": "in",
    },
}


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep real API keys or provider settings on the developer's machine out of tests."""
    for name in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "LLM_PROVIDER"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def payload() -> dict[str, Any]:
    return make_payload()


@pytest.fixture
def snapshot(payload: dict[str, Any]) -> AirSnapshot:
    return parse_air_quality(payload)


@pytest.fixture
def delhi() -> Location:
    return Location(latitude=28.6519, longitude=77.2315, name="Delhi", country_code="IN")


@pytest.fixture
def report(snapshot: AirSnapshot, delhi: Location) -> AirReport:
    return build_air_report(snapshot, delhi)


@pytest.fixture
def car_family() -> HouseholdProfile:
    return HouseholdProfile(
        adults=2,
        children=1,
        seniors=1,
        respiratory_condition=True,
        commute_mode=CommuteMode.CAR_PETROL,
        commute_km=12,
        incense_or_coils=True,
    )


def make_llm_plan() -> LLMPlan:
    return LLMPlan(
        headline="Smoggy day in Delhi: plan around the clean afternoon.",
        risk_note="Grandma and the children should stay indoors tonight.",
        daily_routine=[
            LLMRoutineStep(
                time="1–3 PM",
                title="Walk in the cleanest hours",
                detail="Take your 30-minute walk after lunch.",
                why="",
                impact_ref=ImpactRef.EXERCISE_TIMING,
            ),
            LLMRoutineStep(
                time="8 PM",
                title="Shut every window",
                detail="Close up before the evening peak.",
                why="Keeps the worst smog outside.",
                impact_ref=ImpactRef.EXERCISE_TIMING,  # duplicate citation: no second badge
            ),
            LLMRoutineStep(
                time="9 PM",
                title="   ",
                detail="Dropped because the title is blank.",
                why="",
                impact_ref=ImpactRef.NONE,
            ),
        ],
        indoor_hacks=[
            LLMTip(
                title="Filter the bedroom air",
                detail="Run a HEPA purifier with the door closed.",
                why="",
                impact_ref=ImpactRef.BEDROOM_PURIFIER,
            ),
            LLMTip(
                title="Fix the leaky window",
                detail="Use foam tape on the gaps.",
                why="Less smog seeps in.",
                impact_ref=ImpactRef.SMOKE_FREE_HOME,  # an action this household wasn't offered
            ),
        ],
        sustainable_swaps=[],
        community_action="",
    )


class FakeLLM:
    """Stands in for Claude/Gemini; records calls and can fail on demand."""

    provider = "fake"
    model = "fake-model"

    def __init__(
        self,
        plan: LLMPlan | None = None,
        answer_text: str = "Yes, between 1 and 3 PM.",
        error: Exception | None = None,
    ) -> None:
        self.plan = plan or make_llm_plan()
        self.answer_text = answer_text
        self.error = error
        self.plan_calls: list[tuple[str, str]] = []
        self.answer_calls: list[tuple[str, list[ChatMessage]]] = []
        self.closed = False

    async def generate_plan(self, system: str, prompt: str) -> LLMPlan:
        self.plan_calls.append((system, prompt))
        if self.error:
            raise self.error
        return self.plan

    async def answer(self, system: str, messages: list[ChatMessage]) -> str:
        self.answer_calls.append((system, messages))
        if self.error:
            raise self.error
        return self.answer_text

    async def aclose(self) -> None:
        self.closed = True


@pytest.fixture
def failing_llm() -> FakeLLM:
    return FakeLLM(error=LLMError("provider down"))


class Upstream:
    """httpx MockTransport handler imitating the Open-Meteo, Nominatim and Photon APIs."""

    def __init__(self) -> None:
        self.air_payload: Any = make_payload()
        self.geocode_payload: Any = GEOCODE_PAYLOAD
        self.nominatim_search_payload: Any = NOMINATIM_SEARCH_PAYLOAD
        self.nominatim_reverse_payload: Any = NOMINATIM_REVERSE_PAYLOAD
        self.nominatim_lookup_payload: Any = NOMINATIM_LOOKUP_PAYLOAD
        self.photon_payload: Any = {"features": []}  # by default, no close spellings
        self.air_status = 200
        self.geocode_status = 200
        self.nominatim_status = 200
        self.photon_status = 200
        self.requests: list[httpx.Request] = []
        self.times: list[float] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.times.append(time.monotonic())
        host, path = request.url.host, request.url.path
        if host == "air-quality-api.open-meteo.com":
            return httpx.Response(self.air_status, json=self.air_payload)
        if host == "geocoding-api.open-meteo.com":
            return httpx.Response(self.geocode_status, json=self.geocode_payload)
        if host == "nominatim.openstreetmap.org" and path in ("/search", "/reverse", "/lookup"):
            payload = {
                "/search": self.nominatim_search_payload,
                "/reverse": self.nominatim_reverse_payload,
                "/lookup": self.nominatim_lookup_payload,
            }[path]
            return httpx.Response(self.nominatim_status, json=payload)
        if host == "photon.komoot.io" and path == "/api/":
            return httpx.Response(self.photon_status, json=self.photon_payload)
        return httpx.Response(404)

    def count(self, host: str) -> int:
        return sum(1 for r in self.requests if r.url.host == host)


@pytest.fixture
def upstream() -> Upstream:
    return Upstream()


def make_http_client(upstream: Upstream) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(upstream))


ClientFactory = Callable[..., TestClient]


FAKE_ESPEAK = """\
import struct, sys, time
from pathlib import Path

text = sys.stdin.buffer.read()
Path(__file__).with_suffix(".args").write_text(" ".join(sys.argv[1:]))
if b"FAIL" in text:
    sys.exit(3)
if b"SLOW" in text:
    time.sleep(5)
if b"JUNK" in text:
    sys.stdout.buffer.write(b"not a wav file")
    sys.exit(0)
# Like eSpeak NG writing to a pipe: a WAV header whose sizes are left open, then the samples.
fmt = struct.pack("<HHIIHH", 1, 1, 22050, 44100, 2, 16)
header = b"RIFF" + b"\\xff" * 4 + b"WAVEfmt " + struct.pack("<I", 16) + fmt
sys.stdout.buffer.write(header + b"data" + b"\\xff" * 4 + bytes(2 * len(text)))
"""


@pytest.fixture(scope="session")
def fake_espeak(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """An executable standing in for eSpeak NG; it records its arguments next to itself."""
    program = tmp_path_factory.mktemp("espeak") / "espeak-ng"
    program.write_text(f"#!{sys.executable}\n{FAKE_ESPEAK}")
    program.chmod(0o755)
    return program


@pytest.fixture
def make_client(upstream: Upstream, fake_espeak: Path) -> Iterator[ClientFactory]:
    """Build a TestClient for the full app (middleware included) on mocked upstreams."""
    clients: list[TestClient] = []

    def factory(llm: FakeLLM | None = None, **settings_overrides: Any) -> TestClient:
        options: dict[str, Any] = {"llm_provider": "none", "environment": "test"}
        options.update(settings_overrides)
        settings = Settings(_env_file=None, **options)  # type: ignore[call-arg]
        http = make_http_client(upstream)
        services = Services(
            geocoder=GeocodingService(http, cache_ttl=60, timeout=5, nominatim_interval=0),
            planner=PlannerService(
                AirQualityService(http, cache_ttl=60, timeout=5), llm, cache_ttl=60
            ),
            speech=SpeechService(cache_ttl=60, command=str(fake_espeak)),
        )
        client = TestClient(create_app(settings, services=services))
        client.__enter__()
        clients.append(client)
        return client

    yield factory
    for client in clients:
        client.__exit__(None, None, None)


@pytest.fixture
def client(make_client: ClientFactory) -> TestClient:
    return make_client()
