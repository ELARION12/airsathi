"""Orchestrates a plan: live air data -> quantified impact -> GenAI narrative (or rules fallback).

The LLM writes the words; the numbers always come from the impact engine. Each AI item that cites
a candidate action (``impact_ref``) gets that action's computed impact attached server-side, so a
model can't hallucinate a figure into the impact badges.
"""

from __future__ import annotations

import hashlib
import logging

from app.domain.impact import assess_impact
from app.domain.report import air_context, build_air_report
from app.domain.rules_plan import build_rules_plan, rules_answer
from app.schemas import (
    ActionId,
    ActionImpact,
    AirReport,
    AskRequest,
    AskResponse,
    ImpactRef,
    ImpactReport,
    Language,
    LLMPlan,
    LLMRoutineStep,
    LLMTip,
    Location,
    Plan,
    PlanItem,
    PlanRequest,
    PlanResponse,
)
from app.services.air_quality import AirQualityService, round_coordinate
from app.services.cache import TTLCache
from app.services.llm import LLMClient, LLMError
from app.services.prompts import (
    ask_system_prompt,
    build_ask_messages,
    build_plan_prompt,
    plan_system_prompt,
)
from app.textutil import clean_text, clip

logger = logging.getLogger(__name__)

DISCLAIMER = (
    "General guidance based on forecasts and published averages, not medical advice. Impact "
    "figures are estimates for an adult in your household. Follow local health advisories and "
    "talk to a doctor about any symptoms."
)
MAX_ROUTINE_STEPS = 7
MAX_TIPS = 6
LIMITS = {
    "headline": 300,
    "risk_note": 600,
    "community_action": 600,
    "title": 90,
    "detail": 420,
    "why": 360,
    "time": 40,
    "answer": 2500,
}


def _text(value: str, limit_key: str) -> str:
    limit = LIMITS[limit_key]
    return clip(clean_text(value, max_length=limit * 2), limit)


def merge_llm_plan(
    llm_plan: LLMPlan,
    fallback: Plan,
    impact: ImpactReport,
    *,
    provider: str,
    language: Language,
) -> Plan:
    """Sanitise and bound the model's plan, attach verified impacts, and fill gaps from rules."""
    actions: dict[ActionId, ActionImpact] = {action.id: action for action in impact.actions}
    cited: set[ActionId] = set()

    def to_item(entry: LLMRoutineStep | LLMTip, time: str | None) -> PlanItem | None:
        title, detail = _text(entry.title, "title"), _text(entry.detail, "detail")
        if not title or not detail:
            return None
        attached = None
        if entry.impact_ref is not ImpactRef.NONE:
            action_id = ActionId(entry.impact_ref.value)
            if action_id in actions and action_id not in cited:
                attached = actions[action_id]
                cited.add(action_id)
        why = _text(entry.why, "why") or (attached.why if attached else "")
        return PlanItem(title=title, detail=detail, why=why, time=time, impact=attached)

    routine = [
        item
        for step in llm_plan.daily_routine[:MAX_ROUTINE_STEPS]
        if (item := to_item(step, _text(step.time, "time") or None))
    ]
    indoor = [item for tip in llm_plan.indoor_hacks[:MAX_TIPS] if (item := to_item(tip, None))]
    swaps = [item for tip in llm_plan.sustainable_swaps[:MAX_TIPS] if (item := to_item(tip, None))]
    return Plan(
        source="ai",
        provider=provider,
        language=language,
        headline=_text(llm_plan.headline, "headline") or fallback.headline,
        risk_note=_text(llm_plan.risk_note, "risk_note") or fallback.risk_note,
        daily_routine=routine or fallback.daily_routine,
        indoor_hacks=indoor or fallback.indoor_hacks,
        sustainable_swaps=swaps or fallback.sustainable_swaps,
        community_action=_text(llm_plan.community_action, "community_action")
        or fallback.community_action,
    )


def plan_cache_key(request: PlanRequest, observed_at: str) -> str:
    """Stable key: same place (~1 km), same household, same language, same air snapshot."""
    location = request.location.model_copy(
        update={
            "latitude": round_coordinate(request.location.latitude),
            "longitude": round_coordinate(request.location.longitude),
        }
    )
    material = "|".join(
        (
            location.model_dump_json(),
            request.profile.model_dump_json(),
            request.language.value,
            observed_at,
        )
    )
    return hashlib.sha256(material.encode()).hexdigest()


class PlannerService:
    def __init__(self, air: AirQualityService, llm: LLMClient | None, *, cache_ttl: float) -> None:
        self._air = air
        self._llm = llm
        self._plans: TTLCache[str, PlanResponse] = TTLCache(cache_ttl, max_entries=256)

    @property
    def provider(self) -> str:
        return self._llm.provider if self._llm else "none"

    async def air_report(self, location: Location) -> AirReport:
        snapshot = await self._air.get_snapshot(location.latitude, location.longitude)
        return build_air_report(snapshot, location)

    async def plan(self, request: PlanRequest) -> PlanResponse:
        report = await self.air_report(request.location)
        impact = assess_impact(request.profile, air_context(report))
        key = plan_cache_key(request, report.observed_at)
        # Cache AI plans; a rules fallback caused by a provider error is retried next time.
        return await self._plans.get_or_load(
            key,
            lambda: self._compose(report, impact, request),
            cache_if=lambda response: self._llm is None or response.plan.source == "ai",
        )

    async def _compose(
        self, report: AirReport, impact: ImpactReport, request: PlanRequest
    ) -> PlanResponse:
        plan = build_rules_plan(report, impact, request.profile, request.language)
        if self._llm is not None:
            try:
                llm_plan = await self._llm.generate_plan(
                    plan_system_prompt(request.language),
                    build_plan_prompt(report, impact, request.profile),
                )
                plan = merge_llm_plan(
                    llm_plan, plan, impact, provider=self._llm.provider, language=request.language
                )
            except LLMError as exc:
                logger.warning("GenAI plan unavailable, serving rules plan: %s", exc)
        return PlanResponse(air=report, impact=impact, plan=plan, disclaimer=DISCLAIMER)

    async def ask(self, request: AskRequest) -> AskResponse:
        report = await self.air_report(request.location)
        if self._llm is None:
            return AskResponse(answer=rules_answer(report), source="rules")
        impact = assess_impact(request.profile, air_context(report)) if request.profile else None
        try:
            answer = await self._llm.answer(
                ask_system_prompt(request.language), build_ask_messages(report, impact, request)
            )
        except LLMError as exc:
            logger.warning("GenAI answer unavailable, serving rules answer: %s", exc)
            return AskResponse(answer=rules_answer(report, ai_configured=True), source="rules")
        cleaned = clean_text(answer, max_length=LIMITS["answer"], allow_newlines=True)
        if not cleaned:
            return AskResponse(answer=rules_answer(report, ai_configured=True), source="rules")
        return AskResponse(answer=cleaned, source="ai")
