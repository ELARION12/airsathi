"""Planner orchestration: AI narrative + verified numbers, fallbacks and caching."""

from __future__ import annotations

import asyncio

import pytest

from app.domain.report import AirSnapshot
from app.schemas import (
    ActionId,
    AskRequest,
    HouseholdProfile,
    ImpactRef,
    Language,
    LLMPlan,
    LLMRoutineStep,
    LLMTip,
    Location,
    PlanRequest,
)
from app.services.planner import (
    LIMITS,
    MAX_ROUTINE_STEPS,
    PlannerService,
    plan_cache_key,
)
from tests.conftest import FakeLLM


class FakeAir:
    def __init__(self, snapshot: AirSnapshot) -> None:
        self.snapshot = snapshot
        self.calls = 0

    async def get_snapshot(self, latitude: float, longitude: float) -> AirSnapshot:
        self.calls += 1
        return self.snapshot


def planner(snapshot: AirSnapshot, llm: FakeLLM | None) -> PlannerService:
    return PlannerService(FakeAir(snapshot), llm, cache_ttl=60)  # type: ignore[arg-type]


@pytest.fixture
def request_hi(delhi: Location, car_family: HouseholdProfile) -> PlanRequest:
    return PlanRequest(location=delhi, profile=car_family, language=Language.HI)


async def test_rules_plan_without_llm_is_cached(
    snapshot: AirSnapshot, request_hi: PlanRequest
) -> None:
    service = planner(snapshot, None)
    assert service.provider == "none"
    first = await service.plan(request_hi)
    assert first.plan.source == "rules"
    assert await service.plan(request_hi) is first
    assert "not medical advice" in first.disclaimer


async def test_ai_plan_gets_verified_impacts_and_rules_fallbacks(
    snapshot: AirSnapshot, request_hi: PlanRequest
) -> None:
    llm = FakeLLM()
    response = await planner(snapshot, llm).plan(request_hi)
    plan = response.plan
    assert (plan.source, plan.provider, plan.language) == ("ai", "fake", Language.HI)
    assert plan.headline.startswith("Smoggy day in Delhi")

    routine = plan.daily_routine
    assert [item.title for item in routine] == ["Walk in the cleanest hours", "Shut every window"]
    assert routine[0].impact is not None and routine[0].impact.id is ActionId.EXERCISE_TIMING
    assert routine[0].why == routine[0].impact.why  # blank "why" filled from the engine
    assert routine[1].impact is None  # an id is credited only once
    assert plan.indoor_hacks[0].impact is not None
    assert plan.indoor_hacks[0].impact.id is ActionId.BEDROOM_PURIFIER
    assert plan.indoor_hacks[1].impact is None  # cited an action this household wasn't offered
    # Empty sections come from the rules engine, so the plan is always complete.
    assert plan.sustainable_swaps and all(item.impact for item in plan.sustainable_swaps)
    assert "Sameer" in plan.community_action

    system, prompt = llm.plan_calls[0]
    assert "Hindi" in system
    assert prompt.startswith("<facts>")


async def test_llm_text_is_sanitised_and_bounded(
    snapshot: AirSnapshot, request_hi: PlanRequest
) -> None:
    step = LLMRoutineStep(
        time="7 AM" * 30,
        title="Open‮ the windows",
        detail="word " * 400,
        why="because",
        impact_ref=ImpactRef.NONE,
    )
    noisy = LLMPlan(
        headline="Smog! " * 200,
        risk_note="Careful\x00",
        daily_routine=[step] * 12,
        indoor_hacks=[LLMTip(title="t", detail="d", why="w", impact_ref=ImpactRef.NONE)] * 9,
        sustainable_swaps=[],
        community_action="Talk to your RWA.",
    )
    plan = (await planner(snapshot, FakeLLM(plan=noisy)).plan(request_hi)).plan
    assert len(plan.headline) <= LIMITS["headline"]
    assert plan.risk_note == "Careful"
    assert len(plan.daily_routine) == MAX_ROUTINE_STEPS
    item = plan.daily_routine[0]
    assert item.title == "Open the windows"
    assert len(item.detail) <= LIMITS["detail"] and item.detail.endswith("…")
    assert item.time is not None and len(item.time) <= LIMITS["time"]
    assert len(plan.indoor_hacks) == 6


async def test_failed_llm_serves_rules_and_retries_next_time(
    snapshot: AirSnapshot, request_hi: PlanRequest, failing_llm: FakeLLM
) -> None:
    service = planner(snapshot, failing_llm)
    assert (await service.plan(request_hi)).plan.source == "rules"
    assert (await service.plan(request_hi)).plan.source == "rules"
    assert len(failing_llm.plan_calls) == 2  # degraded answers are not cached


async def test_ai_plans_are_cached_and_concurrent_requests_share_one_call(
    snapshot: AirSnapshot, request_hi: PlanRequest
) -> None:
    llm = FakeLLM()
    service = planner(snapshot, llm)
    results = await asyncio.gather(*(service.plan(request_hi) for _ in range(4)))
    assert all(r is results[0] for r in results)
    await service.plan(request_hi)
    assert len(llm.plan_calls) == 1


def test_plan_cache_key(delhi: Location) -> None:
    base = PlanRequest(location=delhi)
    nearby = PlanRequest(location=delhi.model_copy(update={"latitude": 28.6521}))
    assert plan_cache_key(base, "t1") == plan_cache_key(nearby, "t1")
    assert plan_cache_key(base, "t1") != plan_cache_key(base, "t2")
    hindi = base.model_copy(update={"language": Language.HI})
    assert plan_cache_key(base, "t1") != plan_cache_key(hindi, "t1")
    smoker = base.model_copy(update={"profile": HouseholdProfile(smoking_indoors=True)})
    assert plan_cache_key(base, "t1") != plan_cache_key(smoker, "t1")


async def test_ask_without_llm(snapshot: AirSnapshot, delhi: Location) -> None:
    response = await planner(snapshot, None).ask(AskRequest(location=delhi, question="Run today?"))
    assert response.source == "rules"
    assert response.answer.startswith("AI answers are not enabled")


async def test_ask_with_llm_cleans_the_answer(
    snapshot: AirSnapshot, delhi: Location, car_family: HouseholdProfile
) -> None:
    llm = FakeLLM(answer_text="Yes‮, between 1 and 3 PM.\x00")
    request = AskRequest(location=delhi, question="Can the kids play?", profile=car_family)
    response = await planner(snapshot, llm).ask(request)
    assert (response.source, response.answer) == ("ai", "Yes, between 1 and 3 PM.")
    system, messages = llm.answer_calls[0]
    assert "<question>" in system and "<question>" in messages[-1]["content"]
    assert '"household"' in messages[-1]["content"] and '"impact"' in messages[-1]["content"]


async def test_ask_falls_back_when_the_llm_fails_or_says_nothing(
    snapshot: AirSnapshot, delhi: Location, failing_llm: FakeLLM
) -> None:
    request = AskRequest(location=delhi, question="Run today?")
    for llm in (failing_llm, FakeLLM(answer_text="\x00​")):
        response = await planner(snapshot, llm).ask(request)
        assert response.source == "rules"
        assert response.answer.startswith("The AI assistant is busy right now")
