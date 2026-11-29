// Pure, DOM-free helpers. Unit-tested with `node --test tests/js`.

/** US EPA AQI bands; colours are the official EPA palette. */
export const AQI_BANDS = Object.freeze([
  { max: 50, key: "good", label: "Good", color: "#00e400" },
  { max: 100, key: "moderate", label: "Moderate", color: "#ffff00" },
  { max: 150, key: "usg", label: "Unhealthy for Sensitive Groups", color: "#ff7e00" },
  { max: 200, key: "unhealthy", label: "Unhealthy", color: "#ff0000" },
  { max: 300, key: "very_unhealthy", label: "Very Unhealthy", color: "#8f3f97" },
  { max: Infinity, key: "hazardous", label: "Hazardous", color: "#7e0023" },
]);

export function aqiBand(aqi) {
  const value = Number.isFinite(aqi) ? Math.max(0, aqi) : 0;
  return AQI_BANDS.find((band) => value <= band.max);
}

function channel(hex, offset) {
  const value = parseInt(hex.slice(offset, offset + 2), 16) / 255;
  return value <= 0.03928 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
}

/** WCAG relative luminance of a #rrggbb colour. */
export function luminance(hex) {
  if (!/^#[0-9a-f]{6}$/i.test(hex)) throw new TypeError(`Expected #rrggbb, got ${hex}`);
  return 0.2126 * channel(hex, 1) + 0.7152 * channel(hex, 3) + 0.0722 * channel(hex, 5);
}

export function contrastRatio(a, b) {
  const [light, dark] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (light + 0.05) / (dark + 0.05);
}

/** Black or white, whichever reads better on the given background. */
export function textColorFor(background) {
  return contrastRatio(background, "#000000") >= contrastRatio(background, "#ffffff")
    ? "#000000"
    : "#ffffff";
}

/** "2026-11-29T14:00" -> "2 PM" (local wall-clock time, no timezone conversion). */
export function hourLabel(isoLocal) {
  const match = /T(\d{2}):/.exec(isoLocal ?? "");
  if (!match) return "";
  const hour = Number(match[1]);
  return `${hour % 12 || 12} ${hour < 12 ? "AM" : "PM"}`;
}

/** "1–3 PM" or "11 AM–1 PM", plus " tomorrow" when it starts on a later day than `reference`. */
export function windowLabel(window, reference) {
  const start = hourLabel(window.start);
  const end = hourLabel(window.end);
  const [startNumber, startHalf] = start.split(" ");
  let text = startHalf === end.split(" ")[1] ? `${startNumber}–${end}` : `${start}–${end}`;
  if (reference && window.start.slice(0, 10) > reference.slice(0, 10)) text += " tomorrow";
  return text;
}

/** "2026-11-29T15:30" -> "3:30 PM". */
export function timeLabel(isoLocal) {
  const match = /T(\d{2}):(\d{2})/.exec(isoLocal ?? "");
  if (!match) return "";
  const hour = Number(match[1]);
  return `${hour % 12 || 12}:${match[2]} ${hour < 12 ? "AM" : "PM"}`;
}

export function formatNumber(value, digits = 0) {
  if (!Number.isFinite(value)) return "-";
  return value.toLocaleString("en-IN", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

/** Lowest and highest forecast hours, for the chart description and screen readers. */
export function summariseForecast(points) {
  if (!Array.isArray(points) || points.length === 0) return null;
  let min = points[0];
  let max = points[0];
  for (const point of points) {
    if (point.aqi < min.aqi) min = point;
    if (point.aqi > max.aqi) max = point;
  }
  return { min, max };
}

export function forecastDescription(points) {
  const summary = summariseForecast(points);
  if (!summary) return "No forecast available.";
  const { min, max } = summary;
  return (
    `Over the next ${points.length} hours the AQI ranges from ${min.aqi} ` +
    `(${aqiBand(min.aqi).label}) at ${hourLabel(min.time)} to ${max.aqi} ` +
    `(${aqiBand(max.aqi).label}) at ${hourLabel(max.time)}.`
  );
}

/** Round an axis maximum up to a tidy AQI value. */
export function niceAxisMax(maxValue) {
  const steps = [100, 150, 200, 300, 400, 500];
  return steps.find((step) => maxValue <= step) ?? 500;
}

function toInt(value, min, max, fallback) {
  const number = Number.parseInt(value, 10);
  return Number.isFinite(number) ? Math.min(max, Math.max(min, number)) : fallback;
}

function toFloat(value, min, max, fallback) {
  const number = Number.parseFloat(value);
  return Number.isFinite(number) ? Math.min(max, Math.max(min, number)) : fallback;
}

const CHOICES = Object.freeze({
  commute_mode: ["car_petrol", "car_diesel", "car_cng", "car_ev", "two_wheeler",
    "auto_rickshaw", "bus", "metro", "cycle", "walk", "wfh"],
  mask: ["none", "cloth", "surgical", "n95"],
  exercise_time: ["none", "morning", "afternoon", "evening", "indoor"],
  cooking_fuel: ["lpg", "electric", "biomass", "kerosene"],
  heating: ["none", "electric", "gas", "wood_coal"],
});
export const LANGUAGES = Object.freeze(["en", "hi", "bn", "mr", "ta", "te", "kn", "gu", "pa", "ml", "ur"]);
export const RTL_LANGUAGES = Object.freeze(["ur"]);

function choice(value, options, fallback) {
  return options.includes(value) ? value : fallback;
}

/** Build a schema-exact HouseholdProfile from form values (a plain object of strings). */
export function readProfile(values) {
  const get = (key) => values[key];
  const flag = (key) => get(key) === true || get(key) === "on" || get(key) === "true";
  return {
    adults: toInt(get("adults"), 1, 20, 2),
    children: toInt(get("children"), 0, 20, 0),
    seniors: toInt(get("seniors"), 0, 20, 0),
    respiratory_condition: flag("respiratory_condition"),
    pregnant: flag("pregnant"),
    commute_mode: choice(get("commute_mode"), CHOICES.commute_mode, "bus"),
    commute_km: toFloat(get("commute_km"), 0, 150, 8),
    commute_days: toInt(get("commute_days"), 0, 7, 5),
    mask: choice(get("mask"), CHOICES.mask, "none"),
    exercise_minutes: toInt(get("exercise_minutes"), 0, 300, 30),
    exercise_time: choice(get("exercise_time"), CHOICES.exercise_time, "morning"),
    cooking_fuel: choice(get("cooking_fuel"), CHOICES.cooking_fuel, "lpg"),
    heating: choice(get("heating"), CHOICES.heating, "none"),
    purifiers: toInt(get("purifiers"), 0, 10, 0),
    smoking_indoors: flag("smoking_indoors"),
    incense_or_coils: flag("incense_or_coils"),
  };
}

export function readLanguage(value) {
  return choice(value, LANGUAGES, "en");
}

const PLACE_KINDS = {
  state: "State",
  district: "District",
  "sub-district": "Sub-district",
  city: "City",
  town: "Town",
  village: "Village",
  area: "Area",
};

/** A short tag for a search result: "District", "Sub-district", "State / UT"... or "". */
export function placeKindName(place) {
  if (place?.kind === "state" && place.country_code === "IN") return "State / UT";
  return PLACE_KINDS[place?.kind] ?? "";
}

/** The name plus the next larger area, so "Haveli" becomes "Haveli, Pune district". */
export function shortPlaceName(place) {
  const parts = String(place?.label || place?.name || "").split(",").map((part) => part.trim()).filter(Boolean);
  return parts.slice(0, 2).join(", ") || "Your location";
}

/**
 * The status line after a search. Results that only resemble the query (the server marks how
 * each one matched) are introduced as the closest matches, so nobody mistakes them for the name.
 */
export function searchSummary(places, query) {
  const count = places.length;
  if (!count) {
    return { text: "No places found. Check the spelling, or try the district or a nearby town.", tone: "error" };
  }
  const asTyped = places.filter((place) => place.match === "name" || place.match === "other-name").length;
  if (!asTyped) {
    return { text: `Nothing is spelled exactly “${query}”. Here are the closest matches: choose the one you meant.`, tone: "info" };
  }
  const found = `${count} place${count > 1 ? "s" : ""} found`;
  return { text: asTyped < count ? `${found}, including similar spellings. Choose yours.` : `${found}. Choose yours.`, tone: "info" };
}

/** Only the fields the API's Location model accepts. */
export function locationPayload(place) {
  const payload = {
    latitude: Number(place.latitude),
    longitude: Number(place.longitude),
    name: shortPlaceName(place).slice(0, 120),
  };
  if (typeof place.country_code === "string" && /^[A-Z]{2}$/.test(place.country_code)) {
    payload.country_code = place.country_code;
  }
  return payload;
}

/** What N households making the same commute switch would achieve together. */
export function communityImpact(impact, households) {
  const count = toInt(households, 1, 100000, 1);
  const co2Week = (impact?.co2_saved_kg_week ?? 0) * count;
  return {
    households: count,
    co2KgWeek: co2Week,
    co2TonnesYear: (co2Week * 52) / 1000,
    vehicleKmWeek: (impact?.vehicle_km_avoided_week ?? 0) * count,
  };
}

export function communitySentence(impact, households) {
  const result = communityImpact(impact, households);
  const homes = result.households === 1 ? "1 household" : `${formatNumber(result.households)} households`;
  return (
    `If ${homes} made the same switch, together you would save ` +
    `${formatNumber(result.co2KgWeek)} kg of CO₂ a week (${formatNumber(result.co2TonnesYear, 1)} tonnes a year) ` +
    `and take ${formatNumber(result.vehicleKmWeek)} vehicle-km of exhaust off local roads every week.`
  );
}

/** Friendly message for a failed API call. */
export function errorMessage(status, data) {
  if (status === 429) return "You're going a bit fast. Please wait a minute and try again.";
  if (status === 422) return "Some of the details look invalid. Please check them and try again.";
  if (data && typeof data.detail === "string") return data.detail;
  if (status >= 500) return "The server had a problem. Please try again in a moment.";
  return `Something went wrong (HTTP ${status}).`;
}

export const SPEECH_MAX_CHARS = 1500; // the most /api/speech accepts in one request
const SENTENCE_END = /[.!?।॥؟۔]$/u;

/**
 * The plan's speech text in parts of at most `max` characters, for the server's voice. Parts
 * break between items and sentences (a very long sentence at a space), and every item ends
 * with a full stop so the voice pauses between them.
 */
export function speechParts(text, max = SPEECH_MAX_CHARS, first = max) {
  const pieces = String(text ?? "")
    .split(/\n+|(?<=[.!?।॥؟۔])\s+/u)
    .map((piece) => piece.trim())
    .filter(Boolean)
    .map((piece) => (SENTENCE_END.test(piece) ? piece : `${piece}.`));
  const parts = [];
  let current = "";
  const flush = () => {
    if (current) parts.push(current);
    current = "";
  };
  // A short first part starts the speech sooner. Each later part is fetched while the one before
  // plays, and making speech takes about a third of its playing time plus a few seconds, so a
  // part at most twice as long as the one before is ready about when that one ends.
  const limit = () =>
    parts.length ? Math.min(max, Math.max(first, 2 * parts[parts.length - 1].length)) : first;
  for (let piece of pieces) {
    if (current && current.length + 1 + piece.length > limit()) flush();
    while (piece.length > limit()) {
      const size = limit();
      const space = piece.lastIndexOf(" ", size);
      const cut = space > 0 ? space : size;
      parts.push(piece.slice(0, cut).trim());
      piece = piece.slice(cut).trim();
    }
    current = current ? `${current} ${piece}` : piece;
  }
  flush();
  return parts;
}

/** The first part read aloud: a sentence or two, so the server's voice starts in seconds. */
export const FIRST_SPEECH_CHARS = 200;

// The plan language most people speak in each Indian state or union territory.
const STATE_LANGUAGES = [
  [/tamil nadu|puducherry|pondicherry/i, "ta"],
  [/kerala|lakshadweep/i, "ml"],
  [/karnataka/i, "kn"],
  [/telangana|andhra/i, "te"],
  [/maharashtra/i, "mr"],
  [/gujarat|dadra|daman/i, "gu"],
  [/punjab/i, "pa"],
  [/west bengal|tripura/i, "bn"],
  [/jammu|kashmir/i, "ur"],
  [/delhi|uttar pradesh|bihar|madhya pradesh|rajasthan|haryana|himachal|uttarakhand|jharkhand|chhattisgarh|chandigarh/i, "hi"],
];

/** The local plan language for a place in India, or null (outside India, or no match). */
export function languageForPlace(place) {
  const inIndia = String(place?.country_code ?? "").toUpperCase() === "IN" || /^india$/i.test(place?.country ?? "");
  if (!inIndia) return null;
  const state = String(place?.admin1 ?? "");
  return STATE_LANGUAGES.find(([pattern]) => pattern.test(state))?.[1] ?? null;
}

/** Strip light markdown an LLM may add, keeping line breaks. */
export function plainText(text) {
  return String(text ?? "")
    .replace(/\*\*(.+?)\*\*/g, "$1")
    .replace(/__(.+?)__/g, "$1")
    .replace(/^#{1,6}\s+/gm, "")
    .trim();
}

const SPEECH_LOCALES = Object.freeze({
  en: "en-IN", hi: "hi-IN", bn: "bn-IN", mr: "mr-IN", ta: "ta-IN", te: "te-IN",
  kn: "kn-IN", gu: "gu-IN", pa: "pa-IN", ml: "ml-IN", ur: "ur-IN",
});

export function speechLocale(language) {
  return SPEECH_LOCALES[language] ?? "en-IN";
}

/**
 * The best installed voice for a locale such as "hi-IN": an exact match, else another voice for
 * the same language (the browser's default first), else null when the browser has none for it.
 * Chrome on a desktop, for example, has an English and a Hindi voice but no Tamil one.
 */
export function pickVoice(voices, locale) {
  const langOf = (voice) => String(voice?.lang ?? "").replace("_", "-").toLowerCase();
  const wanted = String(locale).toLowerCase();
  const base = wanted.split("-")[0];
  const sameLanguage = (voices ?? []).filter((voice) => langOf(voice).split("-")[0] === base);
  return (
    sameLanguage.find((voice) => langOf(voice) === wanted) ??
    sameLanguage.find((voice) => voice.default) ??
    sameLanguage[0] ??
    null
  );
}

/** A natural script for reading the plan aloud. */
export function planSpeech(plan) {
  const parts = [plan.headline, plan.risk_note];
  for (const item of plan.daily_routine ?? []) {
    parts.push(`${item.time ? `${item.time}: ` : ""}${item.title}. ${item.detail}`);
  }
  for (const item of [...(plan.indoor_hacks ?? []), ...(plan.sustainable_swaps ?? [])]) {
    parts.push(`${item.title}. ${item.detail}`);
  }
  parts.push(plan.community_action);
  return parts.filter(Boolean).map((part) => plainText(part)).join(" \n");
}
