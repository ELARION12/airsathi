"""Quantified impact engine.

Estimates how much PM2.5 an adult in the household inhales in a day (a time-activity model:
concentration × breathing rate × hours, summed over sleep, home, commute and exercise), then
re-runs the model with each recommended change to show its *direct* effect on that dose and,
for travel, on the household's CO₂ emissions. All numbers come from ``factors.py``.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from typing import Any

from app.domain import factors as f
from app.domain.aqi import CIGARETTE_PM25_EQUIVALENT, us_aqi_from_pm25
from app.schemas import (
    ActionCategory,
    ActionId,
    ActionImpact,
    CommuteImpact,
    CommuteMode,
    CookingFuel,
    ExerciseTime,
    ExposureEstimate,
    HeatingType,
    HouseholdProfile,
    ImpactReport,
    MaskType,
)

MAX_COMMUTE_HOURS = 6.0
VERY_UNHEALTHY_AQI = 200
MASK_AQI_THRESHOLD = 100
CYCLING_MAX_AQI = 150


@dataclass(frozen=True, slots=True)
class AirContext:
    """Ambient PM2.5 (µg/m³) at the times of day the model needs, plus the current AQI."""

    daily_mean: float
    rush_hour: float
    morning: float
    afternoon: float
    evening: float
    clean_window: float
    clean_window_label: str
    peak_window_label: str
    aqi: int


@dataclass(frozen=True, slots=True)
class Scenario:
    """The modifiable behaviours of a household on a given day."""

    commute_mode: CommuteMode
    mask: MaskType
    exercise_outdoor_pm25: float | None  # None -> exercising indoors (or not at all)
    purifier_cadr: tuple[float, ...]  # rated CADR per purifier: bedroom first, then living room
    sealed: bool
    smoking_indoors: bool
    incense_or_coils: bool
    cooking_fuel: CookingFuel
    heating: HeatingType
    carpool: bool = False


@dataclass(frozen=True, slots=True)
class _Exposure:
    dose: float
    effective: float

    def to_model(self) -> ExposureEstimate:
        return ExposureEstimate(
            daily_dose_ug=round(self.dose, 1),
            effective_pm2_5=round(self.effective, 1),
            cigarettes_per_day=round(self.effective / CIGARETTE_PM25_EQUIVALENT, 2),
        )


@dataclass(frozen=True, slots=True)
class _Change:
    action_id: ActionId
    category: ActionCategory
    title: str
    detail: str
    why: str  # may contain {pct}, {cig}, {co2}, {vkm} placeholders
    overrides: dict[str, Any] = field(default_factory=dict)
    in_plan: bool = True  # alternatives (DIY filter, carpool) are shown but not double-counted

    @property
    def quantified(self) -> bool:
        return bool(self.overrides)


# --------------------------------------------------------------------------- physics


def indoor_concentration(
    outdoor: float, source: float, *, air_exchange: float, purifier_cadr: float
) -> float:
    """Steady-state indoor PM2.5 for one well-mixed room.

    ``source`` is the indoor-source increment measured with windows closed and no purifier;
    it is converted to an emission rate so that sealing or filtering scales it correctly.
    """
    filtration = purifier_cadr * f.REAL_WORLD_CADR_FACTOR / f.ROOM_VOLUME_M3
    losses = air_exchange + f.DEPOSITION_RATE + filtration
    emission = source * (f.AIR_EXCHANGE_CLOSED + f.DEPOSITION_RATE)
    return (f.PENETRATION * air_exchange * outdoor + emission) / losses


def indoor_source(scenario: Scenario) -> float:
    total = f.COOKING_SOURCE[scenario.cooking_fuel] + f.HEATING_SOURCE[scenario.heating]
    if scenario.smoking_indoors:
        total += f.SOURCE_SMOKING
    if scenario.incense_or_coils:
        total += f.SOURCE_INCENSE_OR_COILS
    return total


def commute_hours(profile: HouseholdProfile, mode: CommuteMode) -> float:
    """Average hours per day spent commuting (round trip, spread across the week)."""
    if mode is CommuteMode.WFH or profile.commute_km == 0 or profile.commute_days == 0:
        return 0.0
    speed = f.COMMUTE_FACTORS[mode].speed_kmh
    hours = 2 * profile.commute_km / speed * profile.commute_days / 7
    return min(hours, MAX_COMMUTE_HOURS)


def weekly_km(profile: HouseholdProfile) -> float:
    return 2 * profile.commute_km * profile.commute_days


def commute_co2_kg_week(
    profile: HouseholdProfile, mode: CommuteMode, *, carpool: bool = False
) -> float:
    factors = f.COMMUTE_FACTORS[mode]
    sharing = f.CARPOOL_OCCUPANCY if carpool and factors.private_vehicle else 1
    return 0.0 if mode is CommuteMode.WFH else weekly_km(profile) * factors.co2_kg_per_km / sharing


def vehicle_km_week(
    profile: HouseholdProfile, mode: CommuteMode, *, carpool: bool = False
) -> float:
    factors = f.COMMUTE_FACTORS[mode]
    if not factors.private_vehicle:
        return 0.0
    return weekly_km(profile) / (f.CARPOOL_OCCUPANCY if carpool else 1)


def _exercise_ambient(time: ExerciseTime, air: AirContext) -> float | None:
    return {
        ExerciseTime.MORNING: air.morning,
        ExerciseTime.AFTERNOON: air.afternoon,
        ExerciseTime.EVENING: air.evening,
    }.get(time)


def baseline_scenario(profile: HouseholdProfile, air: AirContext) -> Scenario:
    return Scenario(
        commute_mode=profile.commute_mode,
        mask=profile.mask,
        exercise_outdoor_pm25=_exercise_ambient(profile.exercise_time, air),
        purifier_cadr=(f.PURIFIER_CADR_M3H,) * min(profile.purifiers, 2),
        sealed=False,
        smoking_indoors=profile.smoking_indoors,
        incense_or_coils=profile.incense_or_coils,
        cooking_fuel=profile.cooking_fuel,
        heating=profile.heating,
    )


def _exposure(profile: HouseholdProfile, scenario: Scenario, air: AirContext) -> _Exposure:
    mode = f.COMMUTE_FACTORS[scenario.commute_mode]
    travel_h = commute_hours(profile, scenario.commute_mode)
    exercising = profile.exercise_time is not ExerciseTime.NONE and profile.exercise_minutes > 0
    exercise_h = profile.exercise_minutes / 60 if exercising else 0.0
    home_h = max(0.0, 24 - f.SLEEP_HOURS - travel_h - exercise_h)

    source = indoor_source(scenario)
    air_exchange = f.AIR_EXCHANGE_SEALED if scenario.sealed else f.AIR_EXCHANGE_CLOSED
    cadr = [*scenario.purifier_cadr, 0.0, 0.0]
    bedroom = indoor_concentration(
        air.daily_mean, source, air_exchange=air_exchange, purifier_cadr=cadr[0]
    )
    living = indoor_concentration(
        air.daily_mean, source, air_exchange=air_exchange, purifier_cadr=cadr[1]
    )

    mask_factor = 1 - f.MASK_PROTECTION[scenario.mask] if mode.mask_friendly else 1.0
    commute_conc = air.rush_hour * mode.exposure_multiplier * mask_factor
    commute_breathing = f.BREATHING_ACTIVE_TRAVEL if mode.active else f.BREATHING_SEATED_TRAVEL
    outdoor = scenario.exercise_outdoor_pm25
    exercise_conc = living if outdoor is None else outdoor

    segments = (
        (bedroom, f.BREATHING_SLEEP, f.SLEEP_HOURS),
        (living, f.BREATHING_INDOOR, home_h),
        (commute_conc, commute_breathing, travel_h),
        (exercise_conc, f.BREATHING_EXERCISE, exercise_h),
    )
    dose = sum(conc * rate * hours for conc, rate, hours in segments)
    volume = sum(rate * hours for _, rate, hours in segments)
    return _Exposure(dose=dose, effective=dose / volume if volume else 0.0)


def estimate_exposure(
    profile: HouseholdProfile, scenario: Scenario, air: AirContext
) -> ExposureEstimate:
    return _exposure(profile, scenario, air).to_model()


def suggest_commute(profile: HouseholdProfile, air: AirContext) -> CommuteMode | None:
    """A lower-emission commute for private-vehicle users, or None if already low-emission."""
    if not f.COMMUTE_FACTORS[profile.commute_mode].private_vehicle:
        return None
    if profile.commute_km == 0 or profile.commute_days == 0:
        return None
    if profile.commute_km <= f.SHORT_TRIP_KM and air.aqi <= CYCLING_MAX_AQI:
        return CommuteMode.CYCLE
    return CommuteMode.METRO


# --------------------------------------------------------------------------- candidate actions


def _exercise_change(profile: HouseholdProfile, air: AirContext, base: Scenario) -> _Change | None:
    current = base.exercise_outdoor_pm25
    if current is None or profile.exercise_minutes == 0:
        return None
    minutes = profile.exercise_minutes
    if us_aqi_from_pm25(air.clean_window) > VERY_UNHEALTHY_AQI:
        return _Change(
            ActionId.EXERCISE_TIMING,
            "routine",
            "Exercise indoors today",
            f"Even the cleanest hours today stay above AQI {VERY_UNHEALTHY_AQI}. Swap your "
            f"{minutes}-minute outdoor session for yoga, skipping or stair climbing indoors "
            "with the windows shut.",
            "You breathe about five times more air while exercising, so moving indoors cuts "
            "your daily PM2.5 dose by {pct}.",
            {"exercise_outdoor_pm25": None},
        )
    if air.clean_window >= current * 0.95:
        return None
    return _Change(
        ActionId.EXERCISE_TIMING,
        "routine",
        f"Move your workout to {air.clean_window_label}",
        f"Do your {minutes}-minute {profile.exercise_time.value} session at "
        f"{air.clean_window_label}, the cleanest stretch in the forecast "
        f"(about {air.clean_window:.0f} vs {current:.0f} µg/m³ PM2.5).",
        "You breathe about five times more air while exercising, so better timing cuts your "
        "daily PM2.5 dose by {pct}.",
        {"exercise_outdoor_pm25": air.clean_window},
    )


def _commute_changes(
    profile: HouseholdProfile, air: AirContext, base: Scenario
) -> Iterator[_Change]:
    mode = f.COMMUTE_FACTORS[base.commute_mode]
    travels = commute_hours(profile, base.commute_mode) > 0
    if (
        travels
        and mode.mask_friendly
        and base.mask is not MaskType.N95
        and air.aqi > MASK_AQI_THRESHOLD
    ):
        yield _Change(
            ActionId.N95_MASK,
            "routine",
            "Wear a well-fitted N95 on your commute",
            "Choose an N95 or FFP2 (not cloth or surgical), pinch the nose clip and check for "
            "leaks; replace it when it is soiled or breathing gets harder.",
            "A sealed N95 stops about 80% of the fine particles you would breathe on the road, "
            "cutting your daily dose by {pct}.",
            {"mask": MaskType.N95},
        )
    suggestion = suggest_commute(profile, air)
    if suggestion is None:
        return
    km = f"{profile.commute_km:g}"
    if suggestion is CommuteMode.CYCLE:
        detail = (
            f"Your {km} km trip is short enough to cycle on days when the AQI is below "
            f"{CYCLING_MAX_AQI}; pick quieter side streets and wear an N95."
        )
    else:
        detail = (
            f"Take the metro, a suburban train or an AC bus for your {km} km trip on "
            f"{profile.commute_days} days a week; keep your N95 on at stops and stations."
        )
    overrides: dict[str, Any] = {"commute_mode": suggestion}
    if f.COMMUTE_FACTORS[suggestion].mask_friendly and air.aqi > MASK_AQI_THRESHOLD:
        overrides["mask"] = MaskType.N95  # the advice above includes masking up on the way
    yield _Change(
        ActionId.COMMUTE_SWITCH,
        "swap",
        f"Switch to {f.COMMUTE_FACTORS[suggestion].label.lower()} for your commute",
        detail,
        "Saves {co2} kg of CO₂ and takes {vkm} vehicle-km off the road every week, {dose_clause}.",
        overrides,
    )
    if base.commute_mode.value.startswith("car_"):
        yield _Change(
            ActionId.CARPOOL,
            "swap",
            "Share the ride with a colleague or neighbour",
            f"If transit is impractical, pool your {km} km commute with one other person "
            "on your route.",
            "Halving the cars on your route saves {co2} kg of CO₂ and {vkm} vehicle-km a week; "
            "fewer engines also mean less NOx, a key ingredient of winter smog.",
            {"carpool": True},
            in_plan=False,
        )


def _home_changes(profile: HouseholdProfile, base: Scenario) -> Iterator[_Change]:
    if profile.purifiers == 0:
        yield _Change(
            ActionId.BEDROOM_PURIFIER,
            "indoor",
            "Run a HEPA purifier in the bedroom",
            "Place a HEPA purifier (CADR about 300 m³/h) where the family sleeps, keep the door "
            "closed and switch it on an hour before bedtime.",
            "You spend a third of the day asleep, so filtered bedroom air cuts your daily "
            "PM2.5 dose by {pct}.",
            {"purifier_cadr": (f.PURIFIER_CADR_M3H,)},
        )
        yield _Change(
            ActionId.DIY_PURIFIER,
            "indoor",
            "Build a budget box-fan filter",
            "Strap a HEPA or MERV-13 filter sheet to the back of a box or table fan and run it in "
            "the bedroom - a fraction of the price of a purifier.",
            "Even a DIY filter cuts your daily PM2.5 dose by about {pct}.",
            {"purifier_cadr": (f.DIY_PURIFIER_CADR_M3H,)},
            in_plan=False,
        )
    if base.smoking_indoors:
        yield _Change(
            ActionId.SMOKE_FREE_HOME,
            "indoor",
            "Make your home smoke-free",
            "Smoke only outside, away from doors and windows - or use this smog season to quit "
            "with help from your doctor or a quitline.",
            "Second-hand smoke is often the biggest indoor source; a smoke-free home cuts "
            "everyone's dose by {pct}.",
            {"smoking_indoors": False},
        )
    if base.incense_or_coils:
        yield _Change(
            ActionId.STOP_INCENSE,
            "indoor",
            "Swap incense and mosquito coils",
            "Use mosquito nets, window screens or plug-in repellents instead of coils, and "
            "flowers or electric diyas instead of incense.",
            "One mosquito coil can release as much fine particulate as 75-137 cigarettes; "
            "stopping cuts your dose by {pct}.",
            {"incense_or_coils": False},
        )
    if base.heating is HeatingType.WOOD_COAL:
        yield _Change(
            ActionId.SAFE_HEATING,
            "indoor",
            "Replace the coal or wood heater",
            "Use an electric or oil-filled heater, warm layers and draught-proofing instead of "
            "an angithi or brazier - never burn fuel in a closed room.",
            "Braziers fill rooms with smoke and can cause fatal carbon-monoxide poisoning; "
            "switching cuts your dose by {pct}.",
            {"heating": HeatingType.ELECTRIC},
        )
    if base.cooking_fuel in (CookingFuel.BIOMASS, CookingFuel.KEROSENE):
        yield _Change(
            ActionId.CLEAN_COOKING,
            "swap",
            f"Switch from {base.cooking_fuel.value} to LPG or induction",
            "Cook on LPG, piped gas or an induction plate, keep lids on pots and run the exhaust "
            "fan; ask about subsidised LPG connections.",
            "Solid-fuel and kerosene smoke is the largest indoor pollution source; cleaner "
            "cooking cuts your dose by {pct}.",
            {"cooking_fuel": CookingFuel.LPG},
        )
    yield _Change(
        ActionId.SEAL_GAPS,
        "indoor",
        "Seal gaps around doors and windows",
        "Fit foam weather-strip tape and a door snake where smog leaks in, and keep the kitchen "
        "exhaust running while you cook.",
        "Halving leakage keeps more of the outdoor smog out, lowering your daily dose by {pct}.",
        {"sealed": True},
    )


def _qualitative_changes(profile: HouseholdProfile, air: AirContext) -> Iterator[_Change]:
    yield _Change(
        ActionId.VENTILATE_SMART,
        "routine",
        "Air out only in the cleanest hours",
        f"Keep windows shut during the {air.peak_window_label} peak; open them for 10-15 "
        f"minutes around {air.clean_window_label} to clear cooking fumes and stale air.",
        "Homes still need fresh air for CO₂ and humidity; timing it to the cleanest hours "
        "avoids letting the worst smog in.",
    )
    yield _Change(
        ActionId.WET_CLEANING,
        "indoor",
        "Wet-mop instead of sweeping",
        "Dust with a damp cloth and wet-mop floors daily; leave shoes at the door.",
        "Dry sweeping kicks settled smog particles back into the air your family breathes.",
    )
    if f.COMMUTE_FACTORS[profile.commute_mode].private_vehicle:
        yield _Change(
            ActionId.TRIP_CHAINING,
            "swap",
            "Chain errands into one trip - and don't idle",
            "Combine shopping and school runs into one loop, and switch the engine off at long "
            "signals and while waiting.",
            "Cold starts and idling are the dirtiest minutes of driving; avoiding them cuts "
            "exhaust right where your neighbours breathe.",
        )
    yield _Change(
        ActionId.NO_BURNING,
        "swap",
        "Never burn leaves or rubbish",
        "Compost dry leaves, hand segregated waste to municipal collection and report open "
        "burning to local authorities.",
        "Open burning is a major winter smog source and releases toxic smoke right where "
        "people live.",
    )


def _candidate_changes(
    profile: HouseholdProfile, air: AirContext, base: Scenario
) -> Iterator[_Change]:
    exercise = _exercise_change(profile, air, base)
    if exercise is not None:
        yield exercise
    yield from _commute_changes(profile, air, base)
    yield from _home_changes(profile, base)
    yield from _qualitative_changes(profile, air)


# --------------------------------------------------------------------------- report


def _pct_text(pct: float) -> str:
    return "less than 1%" if pct < 1 else f"{pct:.0f}%"


def _dose_clause(pct: float) -> str:
    if pct >= 1:
        return f"and cuts your own daily PM2.5 dose by {pct:.0f}%"
    if pct <= -1:
        return f"though your own dose rises {-pct:.0f}% on smoggy days unless you mask up"
    return "with little change to your own dose"


def _metric(pct: float, cigarettes: float, co2: float) -> str:
    parts = []
    if pct >= 0.5:
        parts.append(f"−{pct:.0f}% daily PM2.5 dose")
    if cigarettes >= 0.1:
        parts.append(f"≈{cigarettes:.1f} fewer cigarettes/day")
    if co2 >= 0.1:
        parts.append(f"−{co2:.1f} kg CO₂/week")
    return " · ".join(parts)


def _commute_impact(profile: HouseholdProfile, air: AirContext) -> CommuteImpact | None:
    suggestion = suggest_commute(profile, air)
    if suggestion is None:
        return None
    current_co2 = commute_co2_kg_week(profile, profile.commute_mode)
    suggested_co2 = commute_co2_kg_week(profile, suggestion)
    return CommuteImpact(
        current_mode=profile.commute_mode,
        suggested_mode=suggestion,
        suggested_label=f.COMMUTE_FACTORS[suggestion].label,
        weekly_km=round(weekly_km(profile), 1),
        current_co2_kg_week=round(current_co2, 1),
        suggested_co2_kg_week=round(suggested_co2, 1),
        co2_saved_kg_week=round(current_co2 - suggested_co2, 1),
        vehicle_km_avoided_week=round(
            vehicle_km_week(profile, profile.commute_mode) - vehicle_km_week(profile, suggestion), 1
        ),
    )


def assess_impact(profile: HouseholdProfile, air: AirContext) -> ImpactReport:
    """Baseline exposure, exposure with the full plan, and the effect of each action."""
    base_scenario = baseline_scenario(profile, air)
    base = _exposure(profile, base_scenario, air)
    base_co2 = commute_co2_kg_week(profile, base_scenario.commute_mode)
    base_vkm = vehicle_km_week(profile, base_scenario.commute_mode)

    actions: list[ActionImpact] = []
    plan_overrides: dict[str, Any] = {}
    for change in _candidate_changes(profile, air, base_scenario):
        pct = cigarettes = co2 = vkm = 0.0
        if change.quantified:
            scenario = replace(base_scenario, **change.overrides)
            exposure = _exposure(profile, scenario, air)
            reduction = base.dose - exposure.dose
            pct = 100 * reduction / base.dose if base.dose else 0.0
            cigarettes = (base.effective - exposure.effective) / CIGARETTE_PM25_EQUIVALENT
            co2 = base_co2 - commute_co2_kg_week(
                profile, scenario.commute_mode, carpool=scenario.carpool
            )
            vkm = base_vkm - vehicle_km_week(
                profile, scenario.commute_mode, carpool=scenario.carpool
            )
            if pct <= 0 and co2 <= 0:
                continue  # e.g. sealing a home that still has strong indoor sources
            if change.in_plan:
                plan_overrides.update(change.overrides)
        why = change.why.format(
            pct=_pct_text(max(pct, 0.0)),
            dose_clause=_dose_clause(pct),
            co2=f"{max(co2, 0.0):.1f}",
            vkm=f"{max(vkm, 0.0):.0f}",
        )
        actions.append(
            ActionImpact(
                id=change.action_id,
                category=change.category,
                title=change.title,
                detail=change.detail,
                why=why,
                quantified=change.quantified,
                dose_reduction_pct=round(max(pct, 0.0), 1),
                cigarettes_avoided=round(max(cigarettes, 0.0), 2),
                co2_saved_kg_week=round(max(co2, 0.0), 1),
                metric=_metric(pct, cigarettes, co2) if change.quantified else "",
            )
        )

    plan_scenario = replace(base_scenario, **plan_overrides)
    planned = _exposure(profile, plan_scenario, air)
    commute = _commute_impact(profile, air) if "commute_mode" in plan_overrides else None
    return ImpactReport(
        household_size=profile.household_size,
        baseline=base.to_model(),
        with_plan=planned.to_model(),
        reduction_pct=round(100 * (base.dose - planned.dose) / base.dose, 1) if base.dose else 0.0,
        co2_saved_kg_week=commute.co2_saved_kg_week if commute else 0.0,
        vehicle_km_avoided_week=commute.vehicle_km_avoided_week if commute else 0.0,
        commute=commute,
        actions=actions,
    )
