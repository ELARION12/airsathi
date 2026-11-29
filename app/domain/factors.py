"""Every number the impact model relies on, in one auditable place, with its source.

Values are deliberately conservative, rounded mid-range estimates. They are surfaced to users
through ``GET /api/assumptions`` so every impact figure in the app can be traced and challenged.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.schemas import CommuteMode, CookingFuel, HeatingType, MaskType

# ---------------------------------------------------------------- breathing (m³ of air per hour)
# US EPA Exposure Factors Handbook (2011), Chapter 6 - adult inhalation rates by activity level.
BREATHING_SLEEP = 0.3
BREATHING_INDOOR = 0.5
BREATHING_SEATED_TRAVEL = 0.6
BREATHING_ACTIVE_TRAVEL = 1.6
BREATHING_EXERCISE = 2.5
SLEEP_HOURS = 8.0

# ---------------------------------------------------------------- indoor air (mass balance)
# Single-zone steady state: C_in = P·a·C_out / (a + k + CADR/V)  (US EPA, Guide to Air Cleaners
# in the Home; AHAM CADR standard). Indoor sources add S / (a + k + CADR/V).
PENETRATION = 0.8
AIR_EXCHANGE_CLOSED = 1.0
AIR_EXCHANGE_SEALED = 0.5
DEPOSITION_RATE = 0.2
ROOM_VOLUME_M3 = 35.0
PURIFIER_CADR_M3H = 300.0
DIY_PURIFIER_CADR_M3H = 200.0
REAL_WORLD_CADR_FACTOR = 0.5

# Extra home-average PM2.5 (µg/m³, windows closed, no purifier) from indoor sources.
SOURCE_SMOKING = 30.0
SOURCE_INCENSE_OR_COILS = 15.0
COOKING_SOURCE: dict[CookingFuel, float] = {
    CookingFuel.ELECTRIC: 1.0,
    CookingFuel.LPG: 5.0,
    CookingFuel.KEROSENE: 25.0,
    CookingFuel.BIOMASS: 100.0,
}
HEATING_SOURCE: dict[HeatingType, float] = {
    HeatingType.NONE: 0.0,
    HeatingType.ELECTRIC: 0.0,
    HeatingType.GAS: 5.0,
    HeatingType.WOOD_COAL: 60.0,
}

# ---------------------------------------------------------------- masks
# Real-world reduction in inhaled PM2.5 including face-seal leakage.
MASK_PROTECTION: dict[MaskType, float] = {
    MaskType.NONE: 0.0,
    MaskType.CLOTH: 0.15,
    MaskType.SURGICAL: 0.4,
    MaskType.N95: 0.8,
}


# ---------------------------------------------------------------- travel
@dataclass(frozen=True, slots=True)
class ModeFactors:
    label: str
    speed_kmh: float
    exposure_multiplier: float  # in-vehicle / roadside PM2.5 relative to background air
    co2_kg_per_km: float  # per passenger-km
    private_vehicle: bool  # adds a vehicle to the road
    active: bool  # walking/cycling -> heavier breathing
    mask_friendly: bool  # realistic to wear a mask for the whole trip


COMMUTE_FACTORS: dict[CommuteMode, ModeFactors] = {
    CommuteMode.CAR_PETROL: ModeFactors("Petrol car", 22, 0.6, 0.15, True, False, False),
    CommuteMode.CAR_DIESEL: ModeFactors("Diesel car", 22, 0.6, 0.15, True, False, False),
    CommuteMode.CAR_CNG: ModeFactors("CNG car", 22, 0.6, 0.11, True, False, False),
    CommuteMode.CAR_EV: ModeFactors("Electric car", 22, 0.6, 0.10, True, False, False),
    CommuteMode.TWO_WHEELER: ModeFactors("Scooter or motorbike", 25, 1.3, 0.05, True, False, True),
    CommuteMode.AUTO_RICKSHAW: ModeFactors("Auto-rickshaw", 20, 1.3, 0.06, True, False, True),
    CommuteMode.BUS: ModeFactors("Bus", 15, 1.0, 0.03, False, False, True),
    CommuteMode.METRO: ModeFactors("Metro or suburban train", 30, 0.6, 0.03, False, False, True),
    CommuteMode.CYCLE: ModeFactors("Bicycle", 12, 1.2, 0.0, False, True, True),
    CommuteMode.WALK: ModeFactors("Walking", 5, 1.2, 0.0, False, True, True),
    CommuteMode.WFH: ModeFactors("Working or studying from home", 1, 0.0, 0.0, False, False, False),
}
CARPOOL_OCCUPANCY = 2
SHORT_TRIP_KM = 4.0


@dataclass(frozen=True, slots=True)
class Assumption:
    key: str
    value: float
    unit: str
    description: str
    source: str


_EPA_EFH = "US EPA Exposure Factors Handbook (2011), ch. 6"
_MASS_BALANCE = "Single-zone mass-balance model; US EPA 'Guide to Air Cleaners in the Home'"
_ILLUSTRATIVE = "Illustrative mid-range estimate from household air-pollution studies"
_FUEL = "IPCC fuel emission factors × typical Indian fuel economy and occupancy"

ASSUMPTIONS: tuple[Assumption, ...] = (
    Assumption(
        "cigarette_equivalent",
        22.0,
        "µg/m³ PM2.5 for 24 h",
        "Breathing this much PM2.5 for a day harms health about as much as one cigarette.",
        "Berkeley Earth (Muller & Muller, 2015)",
    ),
    Assumption("breathing_sleep", BREATHING_SLEEP, "m³/h", "Air breathed while asleep.", _EPA_EFH),
    Assumption(
        "breathing_indoor",
        BREATHING_INDOOR,
        "m³/h",
        "Air breathed during light indoor activity.",
        _EPA_EFH,
    ),
    Assumption(
        "breathing_exercise",
        BREATHING_EXERCISE,
        "m³/h",
        "Air breathed during moderate-to-vigorous exercise (5× resting).",
        _EPA_EFH,
    ),
    Assumption(
        "penetration",
        PENETRATION,
        "fraction",
        "Share of outdoor PM2.5 that leaks indoors.",
        _MASS_BALANCE,
    ),
    Assumption(
        "air_exchange_closed",
        AIR_EXCHANGE_CLOSED,
        "per hour",
        "Air changes per hour in a typical home with windows shut.",
        _MASS_BALANCE,
    ),
    Assumption(
        "air_exchange_sealed",
        AIR_EXCHANGE_SEALED,
        "per hour",
        "Air changes per hour after sealing gaps around doors and windows.",
        _MASS_BALANCE,
    ),
    Assumption(
        "purifier_cadr",
        PURIFIER_CADR_M3H,
        "m³/h",
        "Clean-air delivery rate of a typical HEPA purifier.",
        "AHAM CADR ratings of common home purifiers",
    ),
    Assumption(
        "real_world_cadr_factor",
        REAL_WORLD_CADR_FACTOR,
        "fraction",
        "Purifiers deliver about half their rated CADR at night-time fan speeds.",
        _MASS_BALANCE,
    ),
    Assumption(
        "bedroom_volume",
        ROOM_VOLUME_M3,
        "m³",
        "A 12.5 m² bedroom with a 2.8 m ceiling.",
        "Typical urban apartment",
    ),
    Assumption(
        "source_smoking",
        SOURCE_SMOKING,
        "µg/m³",
        "Extra PM2.5 when someone smokes indoors.",
        _ILLUSTRATIVE,
    ),
    Assumption(
        "source_incense",
        SOURCE_INCENSE_OR_COILS,
        "µg/m³",
        "Extra PM2.5 from daily incense or mosquito coils (one coil ≈ 75-137 cigarettes of PM).",
        "Liu et al., Environ. Health Perspect. 2003",
    ),
    Assumption(
        "source_biomass",
        COOKING_SOURCE[CookingFuel.BIOMASS],
        "µg/m³",
        "Extra PM2.5 from cooking with wood, coal or dung.",
        _ILLUSTRATIVE,
    ),
    Assumption(
        "source_wood_coal_heating",
        HEATING_SOURCE[HeatingType.WOOD_COAL],
        "µg/m³",
        "Extra PM2.5 from a wood or coal brazier (angithi) - also a carbon-monoxide risk.",
        _ILLUSTRATIVE,
    ),
    Assumption(
        "mask_n95",
        MASK_PROTECTION[MaskType.N95],
        "fraction",
        "Real-world reduction in inhaled PM2.5 with a well-fitted N95/FFP2.",
        "Mask fit-factor studies; conservative for face-seal leakage",
    ),
    Assumption(
        "mask_surgical",
        MASK_PROTECTION[MaskType.SURGICAL],
        "fraction",
        "Real-world reduction with a surgical mask (gaps at the sides).",
        "Mask fit-factor studies",
    ),
    Assumption(
        "co2_petrol_car",
        COMMUTE_FACTORS[CommuteMode.CAR_PETROL].co2_kg_per_km,
        "kg CO₂/passenger-km",
        "Petrol car, one occupant (2.31 kg CO₂/L at ~15 km/L).",
        _FUEL,
    ),
    Assumption(
        "co2_two_wheeler",
        COMMUTE_FACTORS[CommuteMode.TWO_WHEELER].co2_kg_per_km,
        "kg CO₂/passenger-km",
        "Scooter or motorbike at ~45 km/L.",
        _FUEL,
    ),
    Assumption(
        "co2_metro",
        COMMUTE_FACTORS[CommuteMode.METRO].co2_kg_per_km,
        "kg CO₂/passenger-km",
        "Metro or suburban rail at typical occupancy.",
        "Indian metro-rail sustainability reports",
    ),
    Assumption(
        "on_road_two_wheeler",
        COMMUTE_FACTORS[CommuteMode.TWO_WHEELER].exposure_multiplier,
        "× background",
        "On-road PM2.5 for open vehicles relative to city background levels.",
        "Delhi transport-microenvironment studies (e.g. Goel et al., 2015)",
    ),
    Assumption(
        "in_cabin_car",
        COMMUTE_FACTORS[CommuteMode.CAR_PETROL].exposure_multiplier,
        "× background",
        "In-cabin PM2.5 with windows up and air recirculation on.",
        "Delhi transport-microenvironment studies",
    ),
)
