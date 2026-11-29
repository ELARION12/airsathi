"""Forecast analysis: find the cleanest hours to ventilate or exercise, and the smoggiest to avoid.

Winter smog follows a daily rhythm - pollution is trapped under a low inversion layer at night
and early morning, then disperses in the afternoon - so timing alone can cut exposure sharply.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import pairwise
from statistics import fmean

ONE_HOUR = timedelta(hours=1)


@dataclass(frozen=True, slots=True)
class HourValue:
    time: datetime
    pm2_5: float


@dataclass(frozen=True, slots=True)
class Window:
    start: datetime
    end: datetime
    mean_pm2_5: float


def parse_local(time_str: str) -> datetime:
    """Parse Open-Meteo's local ISO timestamps such as ``2026-11-29T14:00``."""
    return datetime.fromisoformat(time_str)


def _contiguous(points: Sequence[HourValue]) -> bool:
    return all(b.time - a.time == ONE_HOUR for a, b in pairwise(points))


def _windows(points: Sequence[HourValue], size: int) -> list[Window]:
    windows = []
    for start in range(len(points) - size + 1):
        chunk = points[start : start + size]
        if _contiguous(chunk):
            windows.append(
                Window(
                    start=chunk[0].time,
                    end=chunk[-1].time + ONE_HOUR,
                    mean_pm2_5=fmean(p.pm2_5 for p in chunk),
                )
            )
    return windows


def find_clean_windows(
    points: Sequence[HourValue],
    *,
    size: int = 2,
    count: int = 2,
    earliest_hour: int = 6,
    latest_hour: int = 22,
) -> list[Window]:
    """Up to ``count`` non-overlapping waking-hour windows with the lowest mean PM2.5."""
    if size < 1 or count < 1:
        raise ValueError("size and count must be positive")
    candidates = [
        w
        for w in _windows(points, size)
        if w.start.hour >= earliest_hour
        and w.start.date() == (w.end - ONE_HOUR).date()
        and (w.end - ONE_HOUR).hour < latest_hour
    ]
    chosen: list[Window] = []
    for window in sorted(candidates, key=lambda w: (w.mean_pm2_5, w.start)):
        if all(window.end <= c.start or window.start >= c.end for c in chosen):
            chosen.append(window)
        if len(chosen) == count:
            break
    return sorted(chosen, key=lambda w: w.start)


def find_peak_window(points: Sequence[HourValue], *, size: int = 3) -> Window | None:
    """The ``size``-hour window with the highest mean PM2.5, if the series is long enough."""
    windows = _windows(points, size)
    return max(windows, key=lambda w: (w.mean_pm2_5, -w.start.timestamp())) if windows else None


def mean_for_hours(points: Iterable[HourValue], hours: frozenset[int]) -> float | None:
    """Mean PM2.5 over the points whose local hour is in ``hours``."""
    values = [p.pm2_5 for p in points if p.time.hour in hours]
    return fmean(values) if values else None


MORNING_HOURS = frozenset({6, 7, 8, 9})
AFTERNOON_HOURS = frozenset({13, 14, 15, 16})
EVENING_HOURS = frozenset({17, 18, 19, 20})
RUSH_HOURS = frozenset({8, 9, 10, 18, 19, 20})
