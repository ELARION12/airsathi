"""Pydantic models for the HTTP API and the LLM output contract.

Every inbound field is typed and bounded, so malformed or malicious input is rejected with
HTTP 422 before it reaches business logic or an LLM prompt.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from pydantic.json_schema import SkipJsonSchema

from app.textutil import clean_text

# --------------------------------------------------------------------------- enums


class CommuteMode(StrEnum):
    CAR_PETROL = "car_petrol"
    CAR_DIESEL = "car_diesel"
    CAR_CNG = "car_cng"
    CAR_EV = "car_ev"
    TWO_WHEELER = "two_wheeler"
    AUTO_RICKSHAW = "auto_rickshaw"
    BUS = "bus"
    METRO = "metro"
    CYCLE = "cycle"
    WALK = "walk"
    WFH = "wfh"


class MaskType(StrEnum):
    NONE = "none"
    CLOTH = "cloth"
    SURGICAL = "surgical"
    N95 = "n95"


class ExerciseTime(StrEnum):
    NONE = "none"
    MORNING = "morning"
    AFTERNOON = "afternoon"
    EVENING = "evening"
    INDOOR = "indoor"


class CookingFuel(StrEnum):
    LPG = "lpg"
    ELECTRIC = "electric"
    BIOMASS = "biomass"
    KEROSENE = "kerosene"


class HeatingType(StrEnum):
    NONE = "none"
    ELECTRIC = "electric"
    GAS = "gas"
    WOOD_COAL = "wood_coal"


class Language(StrEnum):
    EN = "en"
    HI = "hi"
    BN = "bn"
    MR = "mr"
    TA = "ta"
    TE = "te"
    KN = "kn"
    GU = "gu"
    PA = "pa"
    ML = "ml"
    UR = "ur"


LANGUAGE_NAMES: dict[Language, str] = {
    Language.EN: "English",
    Language.HI: "Hindi (हिन्दी)",
    Language.BN: "Bengali (বাংলা)",
    Language.MR: "Marathi (मराठी)",
    Language.TA: "Tamil (தமிழ்)",
    Language.TE: "Telugu (తెలుగు)",
    Language.KN: "Kannada (ಕನ್ನಡ)",
    Language.GU: "Gujarati (ગુજરાતી)",
    Language.PA: "Punjabi (ਪੰਜਾਬੀ)",
    Language.ML: "Malayalam (മലയാളം)",
    Language.UR: "Urdu (اردو)",
}


class ActionId(StrEnum):
    """Stable identifiers for actions whose impact the engine can explain."""

    EXERCISE_TIMING = "exercise_timing"
    N95_MASK = "n95_mask"
    VENTILATE_SMART = "ventilate_smart"
    COMMUTE_SWITCH = "commute_switch"
    CARPOOL = "carpool"
    TRIP_CHAINING = "trip_chaining"
    BEDROOM_PURIFIER = "bedroom_purifier"
    DIY_PURIFIER = "diy_purifier"
    SEAL_GAPS = "seal_gaps"
    STOP_INCENSE = "stop_incense"
    SMOKE_FREE_HOME = "smoke_free_home"
    CLEAN_COOKING = "clean_cooking"
    SAFE_HEATING = "safe_heating"
    WET_CLEANING = "wet_cleaning"
    NO_BURNING = "no_burning"


class ImpactRef(StrEnum):
    """What the LLM may cite: any ActionId, or ``none`` (kept in sync by a unit test)."""

    NONE = "none"
    EXERCISE_TIMING = "exercise_timing"
    N95_MASK = "n95_mask"
    VENTILATE_SMART = "ventilate_smart"
    COMMUTE_SWITCH = "commute_switch"
    CARPOOL = "carpool"
    TRIP_CHAINING = "trip_chaining"
    BEDROOM_PURIFIER = "bedroom_purifier"
    DIY_PURIFIER = "diy_purifier"
    SEAL_GAPS = "seal_gaps"
    STOP_INCENSE = "stop_incense"
    SMOKE_FREE_HOME = "smoke_free_home"
    CLEAN_COOKING = "clean_cooking"
    SAFE_HEATING = "safe_heating"
    WET_CLEANING = "wet_cleaning"
    NO_BURNING = "no_burning"


ActionCategory = Literal["routine", "indoor", "swap"]

# --------------------------------------------------------------------------- inputs


def _clean_place_name(value: str) -> str:
    cleaned = clean_text(value, max_length=120)
    if not cleaned:
        raise ValueError("Place name must contain visible characters.")
    return cleaned


def _clean_message(value: str) -> str:
    cleaned = clean_text(value, max_length=1200, allow_newlines=True)
    if not cleaned:
        raise ValueError("Message must contain visible characters.")
    return cleaned


PlaceName = Annotated[str, Field(min_length=1, max_length=120), AfterValidator(_clean_place_name)]
MessageText = Annotated[str, Field(min_length=1, max_length=1200), AfterValidator(_clean_message)]


class StrictModel(BaseModel):
    """Base for request bodies: unknown fields, NaN and infinity are rejected."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class Point(StrictModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)


class Location(Point):
    name: PlaceName = "Your location"
    country_code: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")


class HouseholdProfile(StrictModel):
    """Who lives in the home and how they spend the day - the inputs that tailor the plan."""

    adults: int = Field(default=2, ge=1, le=20)
    children: int = Field(default=0, ge=0, le=20, description="Under 12 years old")
    seniors: int = Field(default=0, ge=0, le=20, description="65 years or older")
    respiratory_condition: bool = Field(default=False, description="Asthma, COPD or heart disease")
    pregnant: bool = False
    commute_mode: CommuteMode = CommuteMode.BUS
    commute_km: float = Field(default=8.0, ge=0, le=150, description="One-way distance in km")
    commute_days: int = Field(default=5, ge=0, le=7)
    mask: MaskType = MaskType.NONE
    exercise_minutes: int = Field(default=30, ge=0, le=300)
    exercise_time: ExerciseTime = ExerciseTime.MORNING
    cooking_fuel: CookingFuel = CookingFuel.LPG
    heating: HeatingType = HeatingType.NONE
    purifiers: int = Field(default=0, ge=0, le=10)
    smoking_indoors: bool = False
    incense_or_coils: bool = False

    @property
    def household_size(self) -> int:
        return self.adults + self.children + self.seniors

    @property
    def has_sensitive_members(self) -> bool:
        return bool(self.children or self.seniors or self.respiratory_condition or self.pregnant)


class PlanRequest(StrictModel):
    location: Location
    profile: HouseholdProfile = Field(default_factory=HouseholdProfile)
    language: Language = Language.EN


class ChatTurn(StrictModel):
    role: Literal["user", "assistant"]
    content: MessageText


class AskRequest(StrictModel):
    location: Location
    question: Annotated[str, Field(min_length=2, max_length=500), AfterValidator(_clean_message)]
    profile: HouseholdProfile | None = None
    language: Language = Language.EN
    history: list[ChatTurn] = Field(default_factory=list, max_length=6)


def _clean_speech(value: str) -> str:
    cleaned = clean_text(value, max_length=SPEECH_MAX_CHARS, allow_newlines=True)
    if not cleaned:
        raise ValueError("Text must contain visible characters.")
    return cleaned


SPEECH_MAX_CHARS = 1500  # the page sends a long plan in parts of at most this size


class SpeechRequest(StrictModel):
    """Text to read aloud, for browsers with no voice for its language."""

    text: Annotated[
        str, Field(min_length=1, max_length=SPEECH_MAX_CHARS), AfterValidator(_clean_speech)
    ]
    language: Language = Language.EN


# --------------------------------------------------------------------------- outputs


PlaceKind = Literal["state", "district", "sub-district", "city", "town", "village", "area", "place"]
PlaceMatch = Literal["name", "other-name", "spelling"]


class Place(BaseModel):
    name: str
    label: str = Field(description="The name with the areas it sits in, most local first")
    latitude: float
    longitude: float
    kind: PlaceKind = "place"
    admin1: str | None = Field(default=None, description="State or province")
    admin2: str | None = Field(default=None, description="District")
    admin3: str | None = Field(
        default=None, description="Sub-district: tehsil, taluk, mandal or block"
    )
    country: str | None = None
    country_code: str | None = None
    match: PlaceMatch | None = Field(
        default=None,
        description=(
            "How a search result matched: by its name (in any common spelling), by another of "
            "its names such as an old one, or as the closest spelling to a name that was not "
            "found. Not set when nothing was close, nor for reverse lookups."
        ),
    )
    # Old, alternative and official names, used only to match searches; never sent out.
    aliases: SkipJsonSchema[tuple[str, ...]] = Field(default=(), exclude=True, repr=False)


class HourlyPoint(BaseModel):
    time: str = Field(description="Local time, ISO 8601 without offset")
    pm2_5: float
    aqi: int = Field(description="US AQI equivalent of this hour's PM2.5")


class Pollutants(BaseModel):
    pm2_5: float | None = None
    pm10: float | None = None
    nitrogen_dioxide: float | None = None
    ozone: float | None = None
    sulphur_dioxide: float | None = None
    carbon_monoxide: float | None = None


class AqiCategoryOut(BaseModel):
    key: str
    label: str
    color: str
    advice: str
    sensitive_advice: str


class TimeWindow(BaseModel):
    start: str
    end: str
    mean_pm2_5: float
    aqi: int
    category: str
    label: str


class NaqiOut(BaseModel):
    value: int
    category: str
    dominant_pollutant: str


class AirReport(BaseModel):
    location: Location
    observed_at: str
    timezone: str
    us_aqi: int
    category: AqiCategoryOut
    pollutants: Pollutants
    pm2_5_24h_mean: float
    cigarettes_per_day: float
    india_naqi: NaqiOut | None = None
    next_hours: list[HourlyPoint]
    clean_windows: list[TimeWindow]
    peak_window: TimeWindow | None = None
    attribution: str


class ExposureEstimate(BaseModel):
    daily_dose_ug: float = Field(description="PM2.5 inhaled per day by an adult, micrograms")
    effective_pm2_5: float = Field(description="Breathing-weighted average concentration, µg/m³")
    cigarettes_per_day: float


class ActionImpact(BaseModel):
    id: ActionId
    category: ActionCategory
    title: str
    detail: str
    why: str
    quantified: bool
    dose_reduction_pct: float = 0.0
    cigarettes_avoided: float = 0.0
    co2_saved_kg_week: float = 0.0
    metric: str = ""


class CommuteImpact(BaseModel):
    current_mode: CommuteMode
    suggested_mode: CommuteMode
    suggested_label: str
    weekly_km: float
    current_co2_kg_week: float
    suggested_co2_kg_week: float
    co2_saved_kg_week: float
    vehicle_km_avoided_week: float


class ImpactReport(BaseModel):
    household_size: int
    baseline: ExposureEstimate
    with_plan: ExposureEstimate
    reduction_pct: float
    co2_saved_kg_week: float
    vehicle_km_avoided_week: float
    commute: CommuteImpact | None = None
    actions: list[ActionImpact]


class PlanItem(BaseModel):
    title: str
    detail: str
    why: str
    time: str | None = None
    impact: ActionImpact | None = None


class Plan(BaseModel):
    source: Literal["ai", "rules"]
    provider: str | None = None
    language: Language
    headline: str
    risk_note: str
    daily_routine: list[PlanItem]
    indoor_hacks: list[PlanItem]
    sustainable_swaps: list[PlanItem]
    community_action: str


class PlanResponse(BaseModel):
    air: AirReport
    impact: ImpactReport
    plan: Plan
    disclaimer: str


class AskResponse(BaseModel):
    answer: str
    source: Literal["ai", "rules"]


class AssumptionOut(BaseModel):
    key: str
    value: float
    unit: str
    description: str
    source: str


class HealthResponse(BaseModel):
    status: Literal["ok"]
    version: str
    llm_provider: str


# --------------------------------------------------------------------------- LLM contract
# Kept deliberately simple (strings, enums, lists) so both Claude structured outputs and
# Gemini response schemas accept it. Length limits are enforced after parsing.


class LLMRoutineStep(BaseModel):
    time: str = Field(description="When to do it, e.g. '7:00 AM' or '1-3 PM'")
    title: str = Field(description="Short imperative action, max 8 words")
    detail: str = Field(description="How to do it, specific to this household")
    why: str = Field(description="The direct impact of this choice, in plain words")
    impact_ref: ImpactRef = Field(description="id of the matching candidate action, or 'none'")


class LLMTip(BaseModel):
    title: str = Field(description="Short imperative action, max 8 words")
    detail: str = Field(description="How to do it, specific to this household")
    why: str = Field(description="The direct impact of this choice, in plain words")
    impact_ref: ImpactRef = Field(description="id of the matching candidate action, or 'none'")


class LLMPlan(BaseModel):
    headline: str
    risk_note: str
    daily_routine: list[LLMRoutineStep]
    indoor_hacks: list[LLMTip]
    sustainable_swaps: list[LLMTip]
    community_action: str
