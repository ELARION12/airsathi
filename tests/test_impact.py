"""Impact engine: exposure model, CO₂ maths and the per-action impact report."""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.domain import factors as f
from app.domain.impact import (
    AirContext,
    assess_impact,
    baseline_scenario,
    commute_co2_kg_week,
    commute_hours,
    estimate_exposure,
    indoor_concentration,
    suggest_commute,
    vehicle_km_week,
)
from app.schemas import ActionId, CommuteMode, ExerciseTime, HouseholdProfile, MaskType

SMOGGY = AirContext(
    daily_mean=150.0,
    rush_hour=170.0,
    morning=170.0,
    afternoon=80.0,
    evening=165.0,
    clean_window=75.0,
    clean_window_label="1–3 PM",
    peak_window_label="8–11 PM",
    aqi=229,
)
CLEAN = AirContext(
    daily_mean=8.0,
    rush_hour=8.0,
    morning=8.0,
    afternoon=8.0,
    evening=8.0,
    clean_window=8.0,
    clean_window_label="1–3 PM",
    peak_window_label="8–11 PM",
    aqi=33,
)


def ids(report_actions: list) -> list[ActionId]:  # type: ignore[type-arg]
    return [a.id for a in report_actions]


# ------------------------------------------------------------------ physics


def test_indoor_concentration_mass_balance() -> None:
    closed = indoor_concentration(100, 0, air_exchange=f.AIR_EXCHANGE_CLOSED, purifier_cadr=0)
    assert closed == pytest.approx(0.8 * 100 / 1.2)
    sealed = indoor_concentration(100, 0, air_exchange=f.AIR_EXCHANGE_SEALED, purifier_cadr=0)
    filtered = indoor_concentration(100, 0, air_exchange=f.AIR_EXCHANGE_CLOSED, purifier_cadr=300)
    assert filtered < sealed < closed


def test_indoor_source_is_calibrated_to_closed_room() -> None:
    # A source "adds 15 µg/m³ with windows shut and no purifier" by definition.
    assert indoor_concentration(0, 15, air_exchange=1.0, purifier_cadr=0) == pytest.approx(15)


def test_commute_hours() -> None:
    car = HouseholdProfile(commute_mode=CommuteMode.CAR_PETROL, commute_km=11, commute_days=7)
    assert commute_hours(car, CommuteMode.CAR_PETROL) == pytest.approx(1.0)
    assert commute_hours(car, CommuteMode.WFH) == 0.0
    marathon = HouseholdProfile(commute_mode=CommuteMode.WALK, commute_km=150, commute_days=7)
    assert commute_hours(marathon, CommuteMode.WALK) == 6.0
    assert commute_hours(HouseholdProfile(commute_days=0), CommuteMode.BUS) == 0.0


def test_commute_co2_and_vehicle_km() -> None:
    profile = HouseholdProfile(commute_mode=CommuteMode.CAR_PETROL, commute_km=12, commute_days=5)
    assert commute_co2_kg_week(profile, CommuteMode.CAR_PETROL) == pytest.approx(18.0)
    assert commute_co2_kg_week(profile, CommuteMode.CAR_PETROL, carpool=True) == pytest.approx(9.0)
    assert commute_co2_kg_week(profile, CommuteMode.METRO) == pytest.approx(3.6)
    assert commute_co2_kg_week(profile, CommuteMode.METRO, carpool=True) == pytest.approx(3.6)
    assert commute_co2_kg_week(profile, CommuteMode.WFH) == 0.0
    assert vehicle_km_week(profile, CommuteMode.CAR_PETROL) == 120
    assert vehicle_km_week(profile, CommuteMode.CAR_PETROL, carpool=True) == 60
    assert vehicle_km_week(profile, CommuteMode.BUS) == 0


@pytest.mark.parametrize(
    ("mode", "km", "aqi", "expected"),
    [
        (CommuteMode.CAR_PETROL, 12, 229, CommuteMode.METRO),
        (CommuteMode.CAR_DIESEL, 3, 120, CommuteMode.CYCLE),
        (CommuteMode.CAR_DIESEL, 3, 229, CommuteMode.METRO),  # too smoggy to cycle
        (CommuteMode.TWO_WHEELER, 8, 229, CommuteMode.METRO),
        (CommuteMode.BUS, 12, 229, None),
        (CommuteMode.CAR_PETROL, 0, 229, None),
    ],
)
def test_suggest_commute(mode: CommuteMode, km: float, aqi: int, expected: CommuteMode) -> None:
    profile = HouseholdProfile(commute_mode=mode, commute_km=km)
    assert suggest_commute(profile, replace(SMOGGY, aqi=aqi)) is expected


def test_exposure_scales_with_pollution_and_purifiers() -> None:
    profile = HouseholdProfile()
    smoggy = estimate_exposure(profile, baseline_scenario(profile, SMOGGY), SMOGGY)
    clean = estimate_exposure(profile, baseline_scenario(profile, CLEAN), CLEAN)
    assert clean.daily_dose_ug < smoggy.daily_dose_ug
    with_purifier = HouseholdProfile(purifiers=2)
    filtered = estimate_exposure(with_purifier, baseline_scenario(with_purifier, SMOGGY), SMOGGY)
    assert filtered.daily_dose_ug < smoggy.daily_dose_ug
    assert smoggy.cigarettes_per_day == pytest.approx(smoggy.effective_pm2_5 / 22, abs=0.01)


# ------------------------------------------------------------------ report


def test_car_family_gets_a_quantified_plan(car_family: HouseholdProfile) -> None:
    report = assess_impact(car_family, SMOGGY)
    assert report.household_size == 4
    assert report.with_plan.daily_dose_ug < report.baseline.daily_dose_ug
    assert report.reduction_pct > 30
    assert report.commute is not None
    assert report.commute.suggested_mode is CommuteMode.METRO
    # 2 × 12 km × 5 days = 120 km/week: 18 kg by petrol car vs 3.6 kg by metro.
    assert report.co2_saved_kg_week == pytest.approx(14.4)
    assert report.vehicle_km_avoided_week == pytest.approx(120)
    action_ids = ids(report.actions)
    assert len(action_ids) == len(set(action_ids))
    for expected in (
        ActionId.EXERCISE_TIMING,
        ActionId.COMMUTE_SWITCH,
        ActionId.CARPOOL,
        ActionId.BEDROOM_PURIFIER,
        ActionId.STOP_INCENSE,
        ActionId.NO_BURNING,
    ):
        assert expected in action_ids


def test_action_texts_are_fully_rendered(car_family: HouseholdProfile) -> None:
    for action in assess_impact(car_family, SMOGGY).actions:
        assert action.title and action.detail and action.why
        assert "{" not in action.why and "}" not in action.why
        if action.quantified:
            assert action.metric
            assert action.dose_reduction_pct >= 0
        else:
            assert action.metric == ""
            assert action.dose_reduction_pct == 0


def test_alternatives_are_not_double_counted(car_family: HouseholdProfile) -> None:
    report = assess_impact(car_family, SMOGGY)
    carpool = next(a for a in report.actions if a.id is ActionId.CARPOOL)
    assert carpool.co2_saved_kg_week == pytest.approx(9.0)
    assert report.co2_saved_kg_week == pytest.approx(14.4)  # metro switch only, not + carpool


def test_exercise_moves_indoors_when_even_the_best_hours_are_very_unhealthy() -> None:
    profile = HouseholdProfile(exercise_time=ExerciseTime.MORNING)
    air = replace(SMOGGY, clean_window=180.0)
    action = next(
        a for a in assess_impact(profile, air).actions if a.id is ActionId.EXERCISE_TIMING
    )
    assert action.title == "Exercise indoors today"
    assert action.dose_reduction_pct > 0


def test_mask_advice_for_exposed_commuters_only() -> None:
    rider = HouseholdProfile(commute_mode=CommuteMode.TWO_WHEELER, commute_km=8)
    assert ActionId.N95_MASK in ids(assess_impact(rider, SMOGGY).actions)
    assert ActionId.N95_MASK not in ids(assess_impact(rider, CLEAN).actions)
    masked = HouseholdProfile(commute_mode=CommuteMode.BUS, mask=MaskType.N95)
    assert ActionId.N95_MASK not in ids(assess_impact(masked, SMOGGY).actions)


def test_work_from_home_has_no_commute_impact() -> None:
    report = assess_impact(HouseholdProfile(commute_mode=CommuteMode.WFH), SMOGGY)
    assert report.commute is None
    assert report.co2_saved_kg_week == 0
    assert ActionId.COMMUTE_SWITCH not in ids(report.actions)


def test_indoor_sources_are_the_biggest_wins_for_smokers() -> None:
    profile = HouseholdProfile(
        smoking_indoors=True, cooking_fuel="biomass", heating="wood_coal", purifiers=1
    )
    report = assess_impact(profile, CLEAN)
    by_id = {a.id: a for a in report.actions}
    assert by_id[ActionId.SMOKE_FREE_HOME].dose_reduction_pct > 10
    assert ActionId.CLEAN_COOKING in by_id
    assert ActionId.SAFE_HEATING in by_id
    assert ActionId.BEDROOM_PURIFIER not in by_id  # already has one
