"""Deterministic plan builder.

Used when no LLM is configured, when the LLM fails or returns something unusable, and to fill
any section the LLM leaves empty - so families always get a complete, sensible plan.
"""

from __future__ import annotations

from app.domain.report import cleanest_window, format_window
from app.domain.windows import parse_local
from app.schemas import (
    ActionId,
    ActionImpact,
    AirReport,
    HouseholdProfile,
    ImpactReport,
    Language,
    Plan,
    PlanItem,
)

MAX_ITEMS = 5


def _item(action: ActionImpact, time: str | None = None) -> PlanItem:
    return PlanItem(
        title=action.title, detail=action.detail, why=action.why, time=time, impact=action
    )


def _join(words: list[str]) -> str:
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def sensitive_groups(profile: HouseholdProfile) -> list[str]:
    groups = []
    if profile.children:
        groups.append("children")
    if profile.seniors:
        groups.append("seniors")
    if profile.respiratory_condition:
        groups.append("anyone with asthma, COPD or heart disease")
    if profile.pregnant:
        groups.append("the pregnant family member")
    return groups


def headline(report: AirReport, impact: ImpactReport) -> str:
    text = (
        f"{report.category.label} air in {report.location.name} today (US AQI {report.us_aqi}): "
        f"breathing it all day is like smoking {report.cigarettes_per_day:.1f} cigarettes."
    )
    if impact.reduction_pct >= 5:
        text += f" This plan can cut your exposure by about {impact.reduction_pct:.0f}%."
    return text


def risk_note(report: AirReport, profile: HouseholdProfile) -> str:
    groups = sensitive_groups(profile)
    if not groups:
        return (
            f"{report.category.advice} Watch for coughing, a sore throat or headaches and ease "
            "off outdoor activity if they appear."
        )
    return (
        f"Most at risk today: {_join(groups)}. {report.category.sensitive_advice} Watch for "
        "wheezing, chest tightness or breathlessness, and follow any action plan from your doctor."
    )


def community_action(report: AirReport) -> str:
    if report.india_naqi is not None:
        return (
            "Propose a no-burning pledge to your RWA or school: no leaf, garbage or crop-residue "
            "fires, shared carpools for school runs, and reporting open burning through the "
            "CPCB 'Sameer' app."
        )
    return (
        "Start a neighbourhood no-burning pledge and a school-run carpool group, and share daily "
        "air-quality alerts on your residents' chat."
    )


def _routine(report: AirReport, impact: ImpactReport, profile: HouseholdProfile) -> list[PlanItem]:
    """Time-stamped steps for the day, ordered by the hour they happen."""
    by_id = {action.id: action for action in impact.actions}
    best = cleanest_window(report)
    clean = format_window(best, report.observed_at) if best else "Midday"
    clean_hour = parse_local(best.start).hour if best else 13
    steps: list[tuple[int, PlanItem]] = [
        (
            7,
            PlanItem(
                time="Morning",
                title="Keep windows shut through the morning smog",
                detail="Smog trapped overnight lingers until mid-morning. Keep doors and windows "
                "closed and run any purifier you have.",
                why="Keeping the worst air outside protects everyone at home before the day "
                "starts.",
            ),
        ),
        (
            18,
            PlanItem(
                time="Evening",
                title="Close up for the night",
                detail="Shut windows at sunset as the smog settles, and cook with lids on and the "
                "exhaust fan running.",
                why="Cold evening air traps smoke and exhaust close to the ground, so night-time "
                "air is often the most polluted.",
            ),
        ),
        (
            22,
            PlanItem(
                time="Night",
                title="Sleep in your cleanest room",
                detail=(
                    "Keep the bedroom door closed and the purifier running on a quiet setting all "
                    "night."
                    if profile.purifiers
                    else "Sleep in the most airtight room with the door closed; see the purifier "
                    "tips below."
                ),
                why="You breathe for eight hours straight at night, so the bedroom matters most.",
            ),
        ),
    ]
    if ActionId.N95_MASK in by_id:
        steps.append((8, _item(by_id[ActionId.N95_MASK], "Before you leave")))
    for action_id in (ActionId.EXERCISE_TIMING, ActionId.VENTILATE_SMART):
        if action_id in by_id:
            steps.append((clean_hour, _item(by_id[action_id], clean)))
    if report.peak_window is not None:
        peak = report.peak_window
        steps.append(
            (
                parse_local(peak.start).hour,
                PlanItem(
                    time=format_window(peak, report.observed_at),
                    title="Stay in during the smoggiest hours",
                    detail="This is the worst stretch in the forecast: postpone walks, outdoor "
                    "play and chores, and keep everyone inside with the windows shut.",
                    why="Skipping just the peak hours keeps the most concentrated smog out of "
                    "your family's lungs.",
                ),
            )
        )
    return [item for _, item in sorted(steps, key=lambda step: step[0])]


def _by_category(impact: ImpactReport, category: str) -> list[PlanItem]:
    actions = [a for a in impact.actions if a.category == category]
    actions.sort(key=lambda a: a.dose_reduction_pct + a.co2_saved_kg_week, reverse=True)
    return [_item(action) for action in actions[:MAX_ITEMS]]


def build_rules_plan(
    report: AirReport, impact: ImpactReport, profile: HouseholdProfile, language: Language
) -> Plan:
    return Plan(
        source="rules",
        provider=None,
        language=Language.EN,  # the rules engine writes English; the UI says so if asked otherwise
        headline=headline(report, impact),
        risk_note=risk_note(report, profile),
        daily_routine=_routine(report, impact, profile),
        indoor_hacks=_by_category(impact, "indoor"),
        sustainable_swaps=_by_category(impact, "swap"),
        community_action=community_action(report),
    )


def rules_answer(report: AirReport, *, ai_configured: bool = False) -> str:
    """A useful reply to a question when no LLM answer is available."""
    clean = ", ".join(format_window(w, report.observed_at) for w in report.clean_windows)
    peak = format_window(report.peak_window, report.observed_at) if report.peak_window else None
    status = (
        "The AI assistant is busy right now"
        if ai_configured
        else "AI answers are not enabled on this server"
    )
    lines = [
        f"{status}, but here is today's key guidance for {report.location.name}:",
        f"- Air quality is {report.category.label} (US AQI {report.us_aqi}). "
        f"{report.category.advice}",
    ]
    if clean:
        lines.append(f"- Cleanest hours: {clean}.")
    if peak:
        lines.append(f"- Worst time to be outside: {peak}.")
    lines.append(f"- Sensitive groups: {report.category.sensitive_advice}")
    return "\n".join(lines)
