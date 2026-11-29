"""Forecast windows: cleanest hours to ventilate or exercise, smoggiest to avoid."""

from __future__ import annotations

import itertools
from datetime import datetime, timedelta

import pytest

from app.domain.windows import (
    AFTERNOON_HOURS,
    HourValue,
    find_clean_windows,
    find_peak_window,
    mean_for_hours,
    parse_local,
)

START = datetime(2026, 11, 29, 0, 0)


def series(values: list[float], start: datetime = START) -> list[HourValue]:
    return [HourValue(start + timedelta(hours=i), v) for i, v in enumerate(values)]


def test_parse_local() -> None:
    assert parse_local("2026-11-29T14:00") == datetime(2026, 11, 29, 14, 0)


def test_clean_windows_pick_lowest_non_overlapping_waking_hours() -> None:
    # Night-time hours are cleanest here but must be ignored: nobody airs out at 3 AM.
    values = (
        [10.0] * 6 + [200.0] * 6 + [50.0, 40.0, 45.0] + [200.0] * 3 + [60.0, 55.0] + [200.0] * 4
    )
    windows = find_clean_windows(series(values))
    assert [(w.start.hour, w.end.hour) for w in windows] == [(13, 15), (18, 20)]
    assert windows[0].mean_pm2_5 == pytest.approx(42.5)


def test_clean_windows_are_sorted_by_time_and_never_overlap() -> None:
    values = [100.0 - i for i in range(24)]
    windows = find_clean_windows(series(values), count=3)
    assert [w.start for w in windows] == sorted(w.start for w in windows)
    for a, b in itertools.pairwise(windows):
        assert a.end <= b.start


def test_clean_windows_do_not_cross_midnight_or_gaps() -> None:
    late = series([5.0, 5.0], start=datetime(2026, 11, 29, 21, 0))
    assert find_clean_windows(late) == []  # 21:00-23:00 ends after the 22:00 cut-off
    gap = [HourValue(datetime(2026, 11, 29, 13), 5.0), HourValue(datetime(2026, 11, 29, 15), 5.0)]
    assert find_clean_windows(gap) == []


def test_clean_windows_validate_arguments() -> None:
    with pytest.raises(ValueError):
        find_clean_windows(series([1.0, 2.0]), size=0)


def test_peak_window() -> None:
    values = [50.0] * 20 + [210.0, 240.0, 230.0, 200.0]
    peak = find_peak_window(series(values))
    assert peak is not None
    assert (peak.start.hour, peak.end.hour) == (20, 23)
    assert peak.mean_pm2_5 == pytest.approx(226.67, abs=0.01)


def test_peak_window_prefers_the_earliest_tie_and_needs_enough_data() -> None:
    peak = find_peak_window(series([9.0, 9.0, 9.0, 9.0]))
    assert peak is not None and peak.start.hour == 0
    assert find_peak_window(series([1.0, 2.0])) is None


def test_mean_for_hours() -> None:
    points = series([float(h) for h in range(24)])
    assert mean_for_hours(points, AFTERNOON_HOURS) == pytest.approx(14.5)
    assert mean_for_hours(points[:5], AFTERNOON_HOURS) is None
