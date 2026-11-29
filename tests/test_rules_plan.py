"""Deterministic plan used when no LLM is configured or the LLM fails."""

from __future__ import annotations

import re

from app.domain.impact import assess_impact
from app.domain.report import air_context
from app.domain.rules_plan import (
    MAX_ITEMS,
    build_rules_plan,
    community_action,
    headline,
    risk_note,
    rules_answer,
    sensitive_groups,
)
from app.domain.windows import parse_local
from app.schemas import AirReport, HouseholdProfile, Language, NaqiOut, PlanItem


def build(report: AirReport, profile: HouseholdProfile):  # type: ignore[no-untyped-def]
    impact = assess_impact(profile, air_context(report))
    return build_rules_plan(report, impact, profile, Language.HI), impact


def clock_hour(item: PlanItem) -> int:
    """Start hour of a routine step, e.g. "1–3 PM tomorrow" -> 13, "Evening" -> 18."""
    named = {"Morning": 7, "Before you leave": 8, "Midday": 13, "Evening": 18, "Night": 22}
    assert item.time is not None
    if item.time in named:
        return named[item.time]
    match = re.match(r"(\d+)(?:\s*(AM|PM))?", item.time)
    assert match is not None
    half = match.group(2) or re.search(r"AM|PM", item.time).group(0)  # type: ignore[union-attr]
    return int(match.group(1)) % 12 + (12 if half == "PM" else 0)


def test_rules_plan_is_complete_and_tailored(
    report: AirReport, car_family: HouseholdProfile
) -> None:
    plan, impact = build(report, car_family)
    assert plan.source == "rules"
    assert plan.provider is None
    assert plan.language is Language.EN  # rules text is English; the UI says so
    assert "Delhi" in plan.headline and "229" in plan.headline
    assert f"{impact.reduction_pct:.0f}%" in plan.headline
    assert "children" in plan.risk_note and "seniors" in plan.risk_note
    assert "Sameer" in plan.community_action
    assert 1 <= len(plan.indoor_hacks) <= MAX_ITEMS
    assert 1 <= len(plan.sustainable_swaps) <= MAX_ITEMS
    assert all(item.impact is not None for item in plan.indoor_hacks + plan.sustainable_swaps)


def test_routine_is_chronological_and_uses_the_forecast(
    report: AirReport, car_family: HouseholdProfile
) -> None:
    plan, _ = build(report, car_family)
    hours = [clock_hour(item) for item in plan.daily_routine]
    assert hours == sorted(hours)
    times = [item.time for item in plan.daily_routine]
    assert "1–3 PM tomorrow" in times  # workout and airing-out at the cleanest window
    assert "8–11 PM" in times  # stay in during the peak
    workout = next(i for i in plan.daily_routine if i.impact and i.impact.id == "exercise_timing")
    assert workout.time == "1–3 PM tomorrow"


def test_routine_without_forecast_windows(report: AirReport) -> None:
    bare = report.model_copy(update={"clean_windows": [], "peak_window": None})
    plan, _ = build(bare, HouseholdProfile(commute_mode="wfh", exercise_time="none", purifiers=1))
    assert [item.time for item in plan.daily_routine] == ["Morning", "Midday", "Evening", "Night"]
    assert "purifier running" in plan.daily_routine[-1].detail
    assert parse_local(report.observed_at).hour == 15


def test_headline_and_risk_note_variants(report: AirReport) -> None:
    profile = HouseholdProfile()
    impact = assess_impact(profile, air_context(report)).model_copy(update={"reduction_pct": 2.0})
    assert "cut your exposure" not in headline(report, impact)
    assert sensitive_groups(profile) == []
    assert risk_note(report, profile).startswith(report.category.advice)
    pregnant = HouseholdProfile(pregnant=True)
    assert "pregnant" in risk_note(report, pregnant)


def test_community_action_outside_india(report: AirReport) -> None:
    abroad = report.model_copy(update={"india_naqi": None})
    assert "Sameer" not in community_action(abroad)
    assert "Sameer" in community_action(
        report.model_copy(
            update={"india_naqi": NaqiOut(value=1, category="Good", dominant_pollutant="pm2_5")}
        )
    )


def test_rules_answer(report: AirReport) -> None:
    offline = rules_answer(report)
    assert offline.startswith("AI answers are not enabled on this server")
    assert "Cleanest hours: 3–5 PM, 1–3 PM tomorrow." in offline
    assert "Worst time to be outside: 8–11 PM." in offline
    busy = rules_answer(
        report.model_copy(update={"clean_windows": [], "peak_window": None}), ai_configured=True
    )
    assert busy.startswith("The AI assistant is busy right now")
    assert "Cleanest hours" not in busy and "Worst time" not in busy
