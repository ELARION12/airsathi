"""Air report: parsing Open-Meteo, AQI/NAQI, windows and the impact-engine context."""

from __future__ import annotations

from typing import Any

import pytest

from app.domain.report import (
    ATTRIBUTION,
    AirQualityError,
    AirSnapshot,
    air_context,
    build_air_report,
    cleanest_window,
    format_window,
    is_india,
)
from app.schemas import AirReport, Location, TimeWindow
from app.services.air_quality import parse_air_quality
from tests.conftest import make_payload


def window(start: str, end: str) -> TimeWindow:
    return TimeWindow(start=start, end=end, mean_pm2_5=50, aqi=137, category="usg", label="USG")


def test_parse_air_quality(snapshot: AirSnapshot) -> None:
    assert snapshot.timezone == "Asia/Kolkata"
    assert len(snapshot.times) == 72
    assert snapshot.times[snapshot.current_index] == "2026-11-29T15:00"
    assert snapshot.current["us_aqi"] == 229


@pytest.mark.parametrize(
    "broken",
    [
        {"hourly": None},
        {"current": {}},
        {"latitude": "north"},
        {"hourly": {"time": [], "pm2_5": []}},
        {"hourly": {"time": ["2026-11-29T00:00"], "pm2_5": [1.0, 2.0]}},
    ],
)
def test_parse_rejects_malformed_payloads(broken: dict[str, Any]) -> None:
    with pytest.raises(AirQualityError):
        parse_air_quality(make_payload(**broken))


def test_parse_drops_invalid_numbers() -> None:
    payload = make_payload()
    payload["hourly"]["pm2_5"][0] = -3
    payload["hourly"]["pm2_5"][1] = True
    payload["hourly"]["pm2_5"][2] = "12"
    payload["current"]["ozone"] = float("inf")
    snapshot = parse_air_quality(payload)
    assert snapshot.pm2_5[:3] == (None, None, None)
    assert snapshot.current["ozone"] is None


def test_build_air_report(report: AirReport) -> None:
    assert report.us_aqi == 229
    assert report.category.label == "Very Unhealthy"
    assert report.pm2_5_24h_mean == pytest.approx(154.0)
    assert report.cigarettes_per_day == pytest.approx(7.0)
    assert report.india_naqi is not None
    assert (report.india_naqi.value, report.india_naqi.category) == (326, "Very Poor")
    assert len(report.next_hours) == 24
    assert report.next_hours[0].time == "2026-11-29T15:00"
    assert [(w.start, w.end) for w in report.clean_windows] == [
        ("2026-11-29T15:00", "2026-11-29T17:00"),
        ("2026-11-30T13:00", "2026-11-30T15:00"),
    ]
    assert report.peak_window is not None
    assert (report.peak_window.start, report.peak_window.aqi) == ("2026-11-29T20:00", 303)
    assert report.pollutants.nitrogen_dioxide == pytest.approx(40.2)
    assert report.attribution == ATTRIBUTION


def test_report_prefers_upstream_aqi_and_falls_back_to_computing_it() -> None:
    payload = make_payload()
    payload["current"]["us_aqi"] = 180
    upstream = build_air_report(parse_air_quality(payload), Location(latitude=1, longitude=2))
    assert (upstream.us_aqi, upstream.category.key) == (180, "unhealthy")
    payload["current"]["us_aqi"] = None
    computed = build_air_report(parse_air_quality(payload), Location(latitude=1, longitude=2))
    assert computed.us_aqi == 229  # US AQI of the 24-hour mean, 154 µg/m³


def test_pm25_mean_fallback_chain() -> None:
    payload = make_payload()
    hourly = payload["hourly"]["pm2_5"]
    for i in range(16, 40):  # no PM2.5 in the past 24 hours
        hourly[i] = None
    assert (
        build_air_report(
            parse_air_quality(payload), Location(latitude=1, longitude=2)
        ).pm2_5_24h_mean
        == 75.0
    )
    payload["current"]["pm2_5"] = None  # nor right now: use the forecast
    forecast = build_air_report(parse_air_quality(payload), Location(latitude=1, longitude=2))
    assert forecast.pm2_5_24h_mean == pytest.approx(sum(hourly[40:63]) / 23, abs=0.05)
    payload["hourly"]["pm2_5"] = [None] * 72
    with pytest.raises(AirQualityError):
        build_air_report(parse_air_quality(payload), Location(latitude=1, longitude=2))


def test_naqi_only_for_india(snapshot: AirSnapshot) -> None:
    abroad = build_air_report(snapshot, Location(latitude=1, longitude=2, country_code="US"))
    assert abroad.india_naqi is None
    by_timezone = build_air_report(snapshot, Location(latitude=1, longitude=2))
    assert by_timezone.india_naqi is not None


def test_is_india() -> None:
    assert is_india(Location(latitude=1, longitude=2, country_code="IN"), "UTC")
    assert not is_india(Location(latitude=1, longitude=2, country_code="PK"), "Asia/Kolkata")
    assert is_india(Location(latitude=1, longitude=2), "Asia/Calcutta")
    assert not is_india(Location(latitude=1, longitude=2), "Europe/London")


@pytest.mark.parametrize(
    ("start", "end", "reference", "expected"),
    [
        ("2026-11-29T13:00", "2026-11-29T15:00", None, "1–3 PM"),
        ("2026-11-29T11:00", "2026-11-29T13:00", None, "11 AM–1 PM"),
        ("2026-11-29T21:00", "2026-11-30T00:00", None, "9 PM–12 AM"),
        ("2026-11-30T06:00", "2026-11-30T08:00", "2026-11-29T15:30", "6–8 AM tomorrow"),
        ("2026-11-29T16:00", "2026-11-29T18:00", "2026-11-29T15:30", "4–6 PM"),
    ],
)
def test_format_window(start: str, end: str, reference: str | None, expected: str) -> None:
    assert format_window(window(start, end), reference) == expected


def test_cleanest_window(report: AirReport) -> None:
    best = cleanest_window(report)
    assert best is not None and best.start == "2026-11-30T13:00"
    assert cleanest_window(report.model_copy(update={"clean_windows": []})) is None


def test_air_context(report: AirReport) -> None:
    air = air_context(report)
    assert air.daily_mean == pytest.approx(154.0)
    assert air.rush_hour == pytest.approx(1010 / 6)
    assert air.morning == pytest.approx(168.75)
    assert air.afternoon == pytest.approx(78.75)
    assert air.evening == pytest.approx(165.0)
    assert air.clean_window == pytest.approx(75.0)
    assert air.clean_window_label == "1–3 PM tomorrow"
    assert air.peak_window_label == "8–11 PM"
    assert air.aqi == 229


def test_air_context_without_forecast_uses_daily_mean(report: AirReport) -> None:
    bare = report.model_copy(update={"next_hours": [], "clean_windows": [], "peak_window": None})
    air = air_context(bare)
    assert air.rush_hour == air.morning == air.clean_window == pytest.approx(154.0)
    assert (air.clean_window_label, air.peak_window_label) == ("midday", "evening")
