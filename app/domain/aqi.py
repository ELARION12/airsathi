"""Air Quality Index science.

* US EPA AQI for PM2.5 using the breakpoints in force since May 2024.
* India's National AQI (CPCB, 2014) for PM2.5 and PM10, which Indian users recognise.
* Cigarette equivalence: 22 µg/m³ of PM2.5 breathed for 24 h ≈ smoking one cigarette
  (Berkeley Earth, Muller & Muller 2015).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

CIGARETTE_PM25_EQUIVALENT = 22.0


@dataclass(frozen=True, slots=True)
class AqiCategory:
    key: str
    label: str
    low: int
    high: int
    color: str
    advice: str
    sensitive_advice: str


US_AQI_CATEGORIES: tuple[AqiCategory, ...] = (
    AqiCategory(
        "good",
        "Good",
        0,
        50,
        "#00e400",
        "Air quality is good. A great time for outdoor activity and to air out your home.",
        "No special precautions are needed.",
    ),
    AqiCategory(
        "moderate",
        "Moderate",
        51,
        100,
        "#ffff00",
        "Air quality is acceptable for most people.",
        "Unusually sensitive people should shorten long or intense outdoor activity.",
    ),
    AqiCategory(
        "usg",
        "Unhealthy for Sensitive Groups",
        101,
        150,
        "#ff7e00",
        "Most people are fine, but limit long, intense outdoor exertion.",
        "Children, older adults, pregnant women and people with asthma or heart disease "
        "should reduce prolonged outdoor exertion.",
    ),
    AqiCategory(
        "unhealthy",
        "Unhealthy",
        151,
        200,
        "#ff0000",
        "Everyone may feel effects. Cut back on prolonged or heavy outdoor exertion.",
        "Sensitive groups should avoid prolonged outdoor exertion and keep reliever "
        "medication handy.",
    ),
    AqiCategory(
        "very_unhealthy",
        "Very Unhealthy",
        201,
        300,
        "#8f3f97",
        "Health alert: everyone should avoid prolonged outdoor exertion and keep windows shut.",
        "Sensitive groups should stay indoors in filtered air and avoid outdoor exertion.",
    ),
    AqiCategory(
        "hazardous",
        "Hazardous",
        301,
        500,
        "#7e0023",
        "Emergency conditions: stay indoors, run air purifiers and wear an N95 if you must go out.",
        "Sensitive groups should stay in the cleanest room and seek medical advice if "
        "symptoms appear.",
    ),
)

# (C_low, C_high, I_low, I_high) for 24-hour PM2.5 in µg/m³ - US EPA, effective 2024-05-06.
_US_PM25_BREAKPOINTS: tuple[tuple[float, float, int, int], ...] = (
    (0.0, 9.0, 0, 50),
    (9.1, 35.4, 51, 100),
    (35.5, 55.4, 101, 150),
    (55.5, 125.4, 151, 200),
    (125.5, 225.4, 201, 300),
    (225.5, 325.4, 301, 500),
)

# Continuous piecewise-linear segments for India's NAQI sub-indices (CPCB 2014). The open-ended
# "Severe" band is extrapolated with the "Very Poor" slope and capped at 500.
_NAQI_PM25: tuple[tuple[float, float, float, float], ...] = (
    (0, 30, 0, 50),
    (30, 60, 50, 100),
    (60, 90, 100, 200),
    (90, 120, 200, 300),
    (120, 250, 300, 400),
    (250, 380, 400, 500),
)
_NAQI_PM10: tuple[tuple[float, float, float, float], ...] = (
    (0, 50, 0, 50),
    (50, 100, 50, 100),
    (100, 250, 100, 200),
    (250, 350, 200, 300),
    (350, 430, 300, 400),
    (430, 510, 400, 500),
)
_NAQI_LABELS: tuple[tuple[int, str], ...] = (
    (50, "Good"),
    (100, "Satisfactory"),
    (200, "Moderate"),
    (300, "Poor"),
    (400, "Very Poor"),
    (500, "Severe"),
)


@dataclass(frozen=True, slots=True)
class NaqiResult:
    value: int
    label: str
    dominant: str


def _round_half_up(value: float) -> int:
    return math.floor(value + 0.5)


def _check_concentration(value: float) -> None:
    if math.isnan(value) or value < 0:
        raise ValueError(f"Concentration must be a non-negative number, got {value!r}")


def us_aqi_from_pm25(concentration: float) -> int:
    """US AQI (0-500) for a PM2.5 concentration in µg/m³."""
    _check_concentration(concentration)
    truncated = math.floor(concentration * 10) / 10  # EPA truncates to one decimal place
    for c_low, c_high, i_low, i_high in _US_PM25_BREAKPOINTS:
        if truncated <= c_high:
            span = (i_high - i_low) / (c_high - c_low)
            return _round_half_up(span * (max(truncated, c_low) - c_low) + i_low)
    return 500


def category_for_aqi(aqi: int) -> AqiCategory:
    """The US AQI category that contains ``aqi`` (values above 500 are Hazardous)."""
    for category in US_AQI_CATEGORIES:
        if aqi <= category.high:
            return category
    return US_AQI_CATEGORIES[-1]


def _sub_index(
    concentration: float, segments: tuple[tuple[float, float, float, float], ...]
) -> float:
    for c_low, c_high, i_low, i_high in segments:
        if concentration <= c_high:
            return i_low + (i_high - i_low) * (concentration - c_low) / (c_high - c_low)
    return 500.0


def india_naqi(pm25_24h: float, pm10_24h: float | None = None) -> NaqiResult:
    """India's National AQI from 24-hour mean PM2.5 (and PM10 when available)."""
    _check_concentration(pm25_24h)
    value, dominant = _sub_index(pm25_24h, _NAQI_PM25), "pm2_5"
    if pm10_24h is not None:
        _check_concentration(pm10_24h)
        pm10_index = _sub_index(pm10_24h, _NAQI_PM10)
        if pm10_index > value:
            value, dominant = pm10_index, "pm10"
    rounded = min(500, _round_half_up(value))
    label = next(name for upper, name in _NAQI_LABELS if rounded <= upper)
    return NaqiResult(value=rounded, label=label, dominant=dominant)


def cigarettes_per_day(pm25_24h: float) -> float:
    """Cigarette-equivalent of breathing ``pm25_24h`` µg/m³ of PM2.5 for a whole day."""
    return max(0.0, pm25_24h) / CIGARETTE_PM25_EQUIVALENT
