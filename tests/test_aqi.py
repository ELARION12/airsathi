"""AQI science: US EPA (2024 breakpoints), India NAQI and cigarette equivalence."""

from __future__ import annotations

import itertools
import math

import pytest

from app.domain.aqi import (
    US_AQI_CATEGORIES,
    category_for_aqi,
    cigarettes_per_day,
    india_naqi,
    us_aqi_from_pm25,
)


@pytest.mark.parametrize(
    ("pm25", "expected"),
    [
        (0.0, 0),
        (9.0, 50),
        (9.09, 50),  # EPA truncates to one decimal before looking up the breakpoint
        (9.1, 51),
        (35.4, 100),
        (35.5, 101),
        (55.4, 150),
        (55.5, 151),
        (125.4, 200),
        (125.5, 201),
        (153.6, 229),
        (225.4, 300),
        (225.5, 301),
        (325.4, 500),
        (900.0, 500),
    ],
)
def test_us_aqi_breakpoints(pm25: float, expected: int) -> None:
    assert us_aqi_from_pm25(pm25) == expected


@pytest.mark.parametrize("bad", [-0.1, math.nan])
def test_us_aqi_rejects_invalid_concentrations(bad: float) -> None:
    with pytest.raises(ValueError, match="non-negative"):
        us_aqi_from_pm25(bad)


def test_us_aqi_is_monotonic() -> None:
    values = [us_aqi_from_pm25(c / 10) for c in range(0, 4000)]
    assert values == sorted(values)


@pytest.mark.parametrize(
    ("aqi", "key"),
    [(0, "good"), (50, "good"), (51, "moderate"), (150, "usg"), (151, "unhealthy"),
     (229, "very_unhealthy"), (301, "hazardous"), (999, "hazardous")],
)  # fmt: skip
def test_category_for_aqi(aqi: int, key: str) -> None:
    assert category_for_aqi(aqi).key == key


def test_categories_are_contiguous_and_explained() -> None:
    for lower, upper in itertools.pairwise(US_AQI_CATEGORIES):
        assert upper.low == lower.high + 1
    assert all(c.advice and c.sensitive_advice for c in US_AQI_CATEGORIES)
    assert all(c.color.startswith("#") and len(c.color) == 7 for c in US_AQI_CATEGORIES)


@pytest.mark.parametrize(
    ("pm25", "value", "label"),
    [(0, 0, "Good"), (30, 50, "Good"), (60, 100, "Satisfactory"), (90, 200, "Moderate"),
     (120, 300, "Poor"), (153.6, 326, "Very Poor"), (250, 400, "Very Poor"),
     (300, 438, "Severe"), (1000, 500, "Severe")],
)  # fmt: skip
def test_india_naqi_pm25(pm25: float, value: int, label: str) -> None:
    result = india_naqi(pm25)
    assert (result.value, result.label, result.dominant) == (value, label, "pm2_5")


def test_india_naqi_uses_the_worse_pollutant() -> None:
    result = india_naqi(20, pm10_24h=300)
    assert (result.value, result.label, result.dominant) == (250, "Poor", "pm10")
    assert india_naqi(200, pm10_24h=60).dominant == "pm2_5"


def test_india_naqi_rejects_negative_pm10() -> None:
    with pytest.raises(ValueError):
        india_naqi(50, pm10_24h=-1)


def test_cigarette_equivalence() -> None:
    assert cigarettes_per_day(22) == pytest.approx(1.0)
    assert cigarettes_per_day(153.6) == pytest.approx(6.98, abs=0.01)
    assert cigarettes_per_day(-5) == 0.0
