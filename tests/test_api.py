"""Full HTTP stack (routing, validation, middleware) against mocked upstreams."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.security import CONTENT_SECURITY_POLICY
from tests.conftest import ClientFactory, FakeLLM, Upstream

DELHI = {"latitude": 28.6519, "longitude": 77.2315, "name": "Delhi", "country_code": "IN"}
PROFILE = {"adults": 2, "children": 1, "commute_mode": "car_petrol", "commute_km": 12}


def test_health(client: TestClient) -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": "1.0.0", "llm_provider": "none"}


def test_security_headers_on_api_and_pages(client: TestClient) -> None:
    api = client.get("/api/health")
    page = client.get("/")
    for response in (api, page):
        assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["x-frame-options"] == "DENY"
        assert "geolocation=(self)" in response.headers["permissions-policy"]
        assert "strict-transport-security" not in response.headers
    assert api.headers["cache-control"] == "no-store"
    assert "no-store" not in page.headers.get("cache-control", "")


def test_hsts_in_production(make_client: ClientFactory) -> None:
    production = make_client(environment="production")
    assert "max-age=" in production.get("/api/health").headers["strict-transport-security"]


def test_serves_the_accessible_ui(client: TestClient) -> None:
    page = client.get("/")
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    assert '<html lang="en">' in page.text
    for asset in ("/js/app.js", "/js/format.js", "/css/styles.css", "/favicon.svg"):
        assert client.get(asset).status_code == 200


def test_openapi_published_but_no_docs_ui(client: TestClient) -> None:
    assert client.get("/api/openapi.json").json()["info"]["title"].startswith("AirCompass")
    assert client.get("/docs").status_code == 404


def test_geocode(client: TestClient) -> None:
    places = client.get("/api/geocode", params={"q": "Delhi"}).json()
    # Only places called Delhi; the two services' Indian Delhi appears once.
    assert [(p["label"], p["kind"], p["match"]) for p in places] == [
        ("Delhi, India", "city", "name"),
        ("Delhi, New York", "place", "name"),
    ]
    assert places[0]["admin1"] == "Delhi"
    assert "aliases" not in places[0]  # other names are used for matching, never sent
    assert client.get("/api/geocode", params={"q": "D"}).status_code == 422
    assert client.get("/api/geocode", params={"q": "x" * 101}).status_code == 422
    assert client.get("/api/geocode", params={"q": "\x00\x00"}).json() == []


def test_air(client: TestClient) -> None:
    report = client.get("/api/air", params=DELHI).json()
    assert report["us_aqi"] == 229
    assert report["india_naqi"]["value"] == 326
    assert len(report["next_hours"]) == 24
    assert report["location"]["name"] == "Delhi"


def test_air_validation(client: TestClient) -> None:
    assert client.get("/api/air", params={**DELHI, "latitude": 91}).status_code == 422
    assert client.get("/api/air", params={**DELHI, "country_code": "india"}).status_code == 422
    assert client.get("/api/air", params={"latitude": 1}).status_code == 422


def test_plan(client: TestClient) -> None:
    response = client.post("/api/plan", json={"location": DELHI, "profile": PROFILE})
    assert response.status_code == 200
    body = response.json()
    assert body["plan"]["source"] == "rules"
    assert body["impact"]["co2_saved_kg_week"] == 14.4
    assert body["impact"]["reduction_pct"] > 0
    assert body["air"]["us_aqi"] == 229
    assert body["plan"]["daily_routine"]


def test_plan_with_ai(make_client: ClientFactory) -> None:
    llm = FakeLLM()
    client = make_client(llm=llm)
    assert client.get("/api/health").json()["llm_provider"] == "fake"
    body = client.post("/api/plan", json={"location": DELHI, "language": "hi"}).json()
    assert (body["plan"]["source"], body["plan"]["language"]) == ("ai", "hi")


def test_plan_validation_rejects_bad_input(client: TestClient) -> None:
    bad_bodies: list[Any] = [
        {"location": DELHI, "profile": {**PROFILE, "adults": 0}},
        {"location": DELHI, "profile": {**PROFILE, "commute_mode": "teleport"}},
        {"location": DELHI, "language": "xx"},
        {"location": {**DELHI, "unexpected": True}},
        {"location": {**DELHI, "name": "   "}},
        {"profile": PROFILE},
    ]
    for body in bad_bodies:
        assert client.post("/api/plan", json=body).status_code == 422, body
    nan = b'{"location": {"latitude": NaN, "longitude": 77.2}}'
    headers = {"content-type": "application/json"}
    assert client.post("/api/plan", content=nan, headers=headers).status_code == 422
    assert client.post("/api/plan", content=b"{not json", headers=headers).status_code == 422


def test_validation_errors_do_not_echo_input(client: TestClient) -> None:
    secret = "my-home-address-42"
    response = client.post("/api/plan", json={"location": {**DELHI, "latitude": secret}})
    assert response.status_code == 422
    assert secret not in response.text
    error = response.json()["detail"][0]
    assert set(error) == {"loc", "msg", "type"}
    assert error["loc"] == ["body", "location", "latitude"]


def test_ask(client: TestClient) -> None:
    body = {"location": DELHI, "question": "Can my kids play outside?", "profile": PROFILE}
    response = client.post("/api/ask", json=body)
    assert response.status_code == 200
    assert response.json()["source"] == "rules"
    too_long = {"location": DELHI, "history": [{"role": "user", "content": "hi"}] * 7}
    assert client.post("/api/ask", json={**too_long, "question": "ok?"}).status_code == 422


def test_assumptions(client: TestClient) -> None:
    assumptions = client.get("/api/assumptions").json()
    keys = [a["key"] for a in assumptions]
    assert len(keys) == len(set(keys))
    assert {"cigarette_equivalent", "purifier_cadr", "bedroom_volume", "penetration"} <= set(keys)
    assert all(a["source"] and a["unit"] and a["description"] for a in assumptions)


def test_reverse(client: TestClient) -> None:
    found = client.get("/api/reverse", params={"latitude": 12.92491, "longitude": 80.09912})
    assert found.status_code == 200
    assert found.json()["label"] == (
        "West Tambaram, Tambaram, Chengalpattu district, Tamil Nadu, India"
    )
    assert (found.json()["latitude"], found.json()["longitude"]) == (12.925, 80.099)
    for bad in (
        {"latitude": 91, "longitude": 80},
        {"latitude": "nan", "longitude": 80},
        {"latitude": 12.9},
        {"latitude": 12.9, "longitude": 80.1, "extra": "x"},
    ):
        assert client.get("/api/reverse", params=bad).status_code == 422, bad


def test_upstream_failures_become_friendly_502s(client: TestClient, upstream: Upstream) -> None:
    upstream.air_status = 503
    upstream.geocode_status = 503
    upstream.nominatim_status = 503
    air = client.get("/api/air", params=DELHI)
    assert air.status_code == 502
    assert air.json() == {
        "detail": "Live air-quality data is unavailable right now. Please try again."
    }
    assert client.get("/api/geocode", params={"q": "Pune"}).status_code == 502
    reverse = client.get("/api/reverse", params={"latitude": 12.9, "longitude": 80.1})
    assert reverse.status_code == 502
    assert reverse.json() == {"detail": "Place search is unavailable right now. Please try again."}
    assert client.post("/api/plan", json={"location": DELHI}).status_code == 502


def test_genai_endpoints_are_rate_limited(make_client: ClientFactory) -> None:
    client = make_client(genai_rate_limit_per_minute=2)
    body = {"location": DELHI, "question": "Is it safe?"}
    assert [client.post("/api/ask", json=body).status_code for _ in range(2)] == [200, 200]
    limited = client.post("/api/ask", json=body)
    assert limited.status_code == 429
    assert int(limited.headers["retry-after"]) >= 1
    assert client.get("/api/health").status_code == 200  # exempt
    assert client.get("/api/air", params=DELHI).status_code == 200  # general budget still open


def test_oversized_bodies_are_rejected(make_client: ClientFactory) -> None:
    client = make_client(max_body_bytes=512)
    big = {"location": DELHI, "question": "x" * 600}
    assert client.post("/api/ask", json=big).status_code == 413

    def chunks():  # type: ignore[no-untyped-def]
        yield b'{"location": '
        yield b" " * 1024

    streamed = client.post(
        "/api/ask", content=chunks(), headers={"content-type": "application/json"}
    )
    assert streamed.status_code == 413


def test_untrusted_host_header_is_rejected(make_client: ClientFactory) -> None:
    client = make_client(allowed_hosts="aircompass.example.com")
    assert client.get("/api/health").status_code == 400
    ok = client.get("/api/health", headers={"host": "aircompass.example.com"})
    assert ok.status_code == 200


def test_real_lifespan_builds_and_closes_services() -> None:
    settings = Settings(_env_file=None, llm_provider="gemini", GEMINI_API_KEY="test-key")  # type: ignore[call-arg]
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/health").json()["llm_provider"] == "gemini"
