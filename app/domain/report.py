"""Turn a normalised air-quality snapshot into the report the UI, impact engine and LLM share."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from statistics import fmean

from app.domain.aqi import category_for_aqi, cigarettes_per_day, india_naqi, us_aqi_from_pm25
from app.domain.impact import AirContext
from app.domain.windows import (
    AFTERNOON_HOURS,
    EVENING_HOURS,
    MORNING_HOURS,
    RUSH_HOURS,
    HourValue,
    Window,
    find_clean_windows,
    find_peak_window,
    mean_for_hours,
    parse_local,
)
from app.schemas import (
    AirReport,
    AqiCategoryOut,
    HourlyPoint,
    Location,
    NaqiOut,
    Pollutants,
    TimeWindow,
)

ATTRIBUTION = (
    "Air-quality data: Open-Meteo.com (CC BY 4.0), based on Copernicus Atmosphere "
    "Monitoring Service (CAMS) forecasts."
)
POLLUTANT_KEYS = (
    "pm2_5",
    "pm10",
    "nitrogen_dioxide",
    "ozone",
    "sulphur_dioxide",
    "carbon_monoxide",
)
INDIA_TIMEZONES = frozenset({"Asia/Kolkata", "Asia/Calcutta"})


class AirQualityError(RuntimeError):
    """Air-quality data could not be fetched, parsed or interpreted."""


@dataclass(frozen=True, slots=True)
class AirSnapshot:
    """Upstream data normalised into aligned, immutable series."""

    latitude: float
    longitude: float
    timezone: str
    current_time: str
    current: Mapping[str, float | None]
    times: tuple[str, ...]
    pm2_5: tuple[float | None, ...]
    pm10: tuple[float | None, ...]
    current_index: int

    def trailing_mean(self, series: Sequence[float | None], hours: int = 24) -> float | None:
        start = max(0, self.current_index - hours + 1)
        values = [v for v in series[start : self.current_index + 1] if v is not None]
        return fmean(values) if values else None

    def upcoming(self, hours: int = 24) -> list[tuple[str, float]]:
        end = self.current_index + hours
        pairs = zip(
            self.times[self.current_index : end], self.pm2_5[self.current_index : end], strict=True
        )
        return [(time, value) for time, value in pairs if value is not None]


def format_hour(moment: datetime) -> str:
    """``14:00`` -> ``2 PM``; ``00:00`` -> ``12 AM``."""
    hour = moment.hour % 12 or 12
    return f"{hour} {'AM' if moment.hour < 12 else 'PM'}"


def format_window(window: TimeWindow, reference: str | None = None) -> str:
    """``1–3 PM``, ``11 AM–1 PM``; suffixed with ``tomorrow`` if it starts after ``reference``."""
    start, end = parse_local(window.start), parse_local(window.end)
    first, last = format_hour(start), format_hour(end)
    same_half = (start.hour < 12) == (end.hour < 12) and end.hour != 0
    text = f"{first.split()[0]}–{last}" if same_half else f"{first}–{last}"
    if reference is not None and start.date() > parse_local(reference).date():
        text += " tomorrow"
    return text


def cleanest_window(report: AirReport) -> TimeWindow | None:
    return min(report.clean_windows, key=lambda w: (w.mean_pm2_5, w.start), default=None)


def _window_out(window: Window) -> TimeWindow:
    aqi = us_aqi_from_pm25(window.mean_pm2_5)
    category = category_for_aqi(aqi)
    return TimeWindow(
        start=window.start.isoformat(timespec="minutes"),
        end=window.end.isoformat(timespec="minutes"),
        mean_pm2_5=round(window.mean_pm2_5, 1),
        aqi=aqi,
        category=category.key,
        label=category.label,
    )


def _rounded(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


def is_india(location: Location, timezone: str) -> bool:
    if location.country_code is not None:
        return location.country_code == "IN"
    return timezone in INDIA_TIMEZONES


def build_air_report(snapshot: AirSnapshot, location: Location) -> AirReport:
    upcoming = snapshot.upcoming(24)
    pm25_24h = snapshot.trailing_mean(snapshot.pm2_5)
    if pm25_24h is None:
        pm25_24h = snapshot.current.get("pm2_5")
    if pm25_24h is None and upcoming:
        pm25_24h = fmean(value for _, value in upcoming)
    if pm25_24h is None:
        raise AirQualityError("No PM2.5 data available for this location")

    raw_aqi = snapshot.current.get("us_aqi")
    us_aqi = round(raw_aqi) if raw_aqi is not None else us_aqi_from_pm25(pm25_24h)
    category = category_for_aqi(us_aqi)

    points = [HourValue(parse_local(time), value) for time, value in upcoming]
    clean = find_clean_windows(points)
    peak = find_peak_window(points)

    naqi = None
    if is_india(location, snapshot.timezone):
        result = india_naqi(pm25_24h, snapshot.trailing_mean(snapshot.pm10))
        naqi = NaqiOut(
            value=result.value, category=result.label, dominant_pollutant=result.dominant
        )

    return AirReport(
        location=location,
        observed_at=snapshot.current_time,
        timezone=snapshot.timezone,
        us_aqi=us_aqi,
        category=AqiCategoryOut(
            key=category.key,
            label=category.label,
            color=category.color,
            advice=category.advice,
            sensitive_advice=category.sensitive_advice,
        ),
        pollutants=Pollutants(
            **{key: _rounded(snapshot.current.get(key)) for key in POLLUTANT_KEYS}
        ),
        pm2_5_24h_mean=round(pm25_24h, 1),
        cigarettes_per_day=round(cigarettes_per_day(pm25_24h), 1),
        india_naqi=naqi,
        next_hours=[
            HourlyPoint(time=time, pm2_5=round(value, 1), aqi=us_aqi_from_pm25(value))
            for time, value in upcoming
        ],
        clean_windows=[_window_out(window) for window in clean],
        peak_window=_window_out(peak) if peak else None,
        attribution=ATTRIBUTION,
    )


def air_context(report: AirReport) -> AirContext:
    """Summarise the report into the time-of-day concentrations the impact engine needs."""
    points = [HourValue(parse_local(p.time), p.pm2_5) for p in report.next_hours]
    daily = report.pm2_5_24h_mean

    def during(hours: frozenset[int]) -> float:
        value = mean_for_hours(points, hours)
        return daily if value is None else value

    cleanest = cleanest_window(report)
    peak = report.peak_window
    return AirContext(
        daily_mean=daily,
        rush_hour=during(RUSH_HOURS),
        morning=during(MORNING_HOURS),
        afternoon=during(AFTERNOON_HOURS),
        evening=during(EVENING_HOURS),
        clean_window=cleanest.mean_pm2_5 if cleanest else daily,
        clean_window_label=format_window(cleanest, report.observed_at) if cleanest else "midday",
        peak_window_label=format_window(peak, report.observed_at) if peak else "evening",
        aqi=report.us_aqi,
    )
