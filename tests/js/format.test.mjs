// Unit tests for the DOM-free frontend helpers. Run with `npm test` (node --test).
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  AQI_BANDS,
  aqiBand,
  communityImpact,
  communitySentence,
  contrastRatio,
  errorMessage,
  forecastDescription,
  formatNumber,
  hourLabel,
  locationPayload,
  luminance,
  niceAxisMax,
  pickVoice,
  placeKindName,
  searchSummary,
  speechParts,
  languageForPlace,
  plainText,
  planSpeech,
  readLanguage,
  readProfile,
  shortPlaceName,
  speechLocale,
  summariseForecast,
  textColorFor,
  timeLabel,
  windowLabel,
} from "../../app/static/js/format.js";

describe("AQI bands and colour contrast", () => {
  it("maps AQI values to EPA bands", () => {
    assert.equal(aqiBand(0).key, "good");
    assert.equal(aqiBand(50).key, "good");
    assert.equal(aqiBand(51).key, "moderate");
    assert.equal(aqiBand(229).label, "Very Unhealthy");
    assert.equal(aqiBand(999).key, "hazardous");
    assert.equal(aqiBand(Number.NaN).key, "good");
    assert.equal(aqiBand(-5).key, "good");
  });

  it("computes WCAG contrast", () => {
    assert.equal(luminance("#ffffff"), 1);
    assert.equal(luminance("#000000"), 0);
    assert.ok(Math.abs(contrastRatio("#ffffff", "#000000") - 21) < 1e-9);
    assert.throws(() => luminance("red"), TypeError);
  });

  it("chooses readable text for every AQI badge (WCAG AA, 4.5:1)", () => {
    for (const band of AQI_BANDS) {
      const text = textColorFor(band.color);
      assert.ok(contrastRatio(band.color, text) >= 4.5, `${band.key}: ${text} on ${band.color}`);
    }
    assert.equal(textColorFor("#ffff00"), "#000000");
    assert.equal(textColorFor("#7e0023"), "#ffffff");
  });
});

describe("time labels", () => {
  it("formats hours and minutes", () => {
    assert.equal(hourLabel("2026-11-29T00:00"), "12 AM");
    assert.equal(hourLabel("2026-11-29T12:00"), "12 PM");
    assert.equal(hourLabel("2026-11-29T14:00"), "2 PM");
    assert.equal(hourLabel("garbage"), "");
    assert.equal(timeLabel("2026-11-29T15:30"), "3:30 PM");
    assert.equal(timeLabel(undefined), "");
  });

  it("formats windows like the server", () => {
    const today = "2026-11-29T15:30";
    assert.equal(windowLabel({ start: "2026-11-29T15:00", end: "2026-11-29T17:00" }, today), "3–5 PM");
    assert.equal(windowLabel({ start: "2026-11-29T11:00", end: "2026-11-29T13:00" }), "11 AM–1 PM");
    assert.equal(
      windowLabel({ start: "2026-11-30T13:00", end: "2026-11-30T15:00" }, today),
      "1–3 PM tomorrow",
    );
  });
});

describe("numbers and forecast summaries", () => {
  it("formats numbers for Indian locales", () => {
    assert.equal(formatNumber(18700), "18,700");
    assert.equal(formatNumber(1234567), "12,34,567");
    assert.equal(formatNumber(6.98, 1), "7.0");
    assert.equal(formatNumber(Number.NaN), "-");
  });

  it("summarises a forecast for screen readers", () => {
    const points = [
      { time: "2026-11-29T15:00", aqi: 165 },
      { time: "2026-11-29T21:00", aqi: 308 },
      { time: "2026-11-30T13:00", aqi: 158 },
    ];
    assert.deepEqual(summariseForecast(points), { min: points[2], max: points[1] });
    assert.equal(summariseForecast([]), null);
    assert.match(forecastDescription(points), /from 158 \(Unhealthy\) at 1 PM to 308 \(Hazardous\) at 9 PM/);
    assert.equal(forecastDescription([]), "No forecast available.");
  });

  it("rounds chart axes up to tidy values", () => {
    assert.equal(niceAxisMax(80), 100);
    assert.equal(niceAxisMax(308), 400);
    assert.equal(niceAxisMax(9999), 500);
  });
});

describe("form handling", () => {
  it("builds a schema-exact, clamped profile from form values", () => {
    const profile = readProfile({
      adults: "0",
      children: "3",
      commute_mode: "car_petrol",
      commute_km: "999",
      mask: "gas-mask",
      purifiers: "abc",
      smoking_indoors: "on",
      incense_or_coils: undefined,
    });
    assert.equal(profile.adults, 1);
    assert.equal(profile.children, 3);
    assert.equal(profile.commute_mode, "car_petrol");
    assert.equal(profile.commute_km, 150);
    assert.equal(profile.mask, "none");
    assert.equal(profile.purifiers, 0);
    assert.equal(profile.smoking_indoors, true);
    assert.equal(profile.incense_or_coils, false);
    assert.equal(Object.keys(profile).length, 16);
  });

  it("validates language and location payloads", () => {
    assert.equal(readLanguage("hi"), "hi");
    assert.equal(readLanguage("klingon"), "en");
    assert.deepEqual(
      locationPayload({ latitude: "28.65", longitude: 77.23, name: "Delhi", country_code: "IN", admin1: "x" }),
      { latitude: 28.65, longitude: 77.23, name: "Delhi", country_code: "IN" },
    );
    assert.deepEqual(locationPayload({ latitude: 1, longitude: 2, country_code: "india" }), {
      latitude: 1,
      longitude: 2,
      name: "Your location",
    });
  });

  it("names a search result by itself and the next larger area", () => {
    const haveli = { latitude: 18.5, longitude: 73.9, name: "Haveli", label: "Haveli, Pune district, Maharashtra, India" };
    assert.equal(locationPayload(haveli).name, "Haveli, Pune district");
    assert.equal(shortPlaceName({ name: "Delhi" }), "Delhi");
    assert.equal(shortPlaceName({}), "Your location");
  });

  it("tags each kind of place", () => {
    assert.equal(placeKindName({ kind: "state", country_code: "IN" }), "State / UT");
    assert.equal(placeKindName({ kind: "state", country_code: "US" }), "State");
    assert.equal(placeKindName({ kind: "sub-district" }), "Sub-district");
    assert.equal(placeKindName({ kind: "place" }), "");
  });

  it("says when results only resemble what was typed", () => {
    const named = { match: "name" };
    const spelled = { match: "spelling" };
    assert.deepEqual(searchSummary([named], "Pune"), { text: "1 place found. Choose yours.", tone: "info" });
    assert.equal(searchSummary([named, { match: "other-name" }], "x").text, "2 places found. Choose yours.");
    assert.equal(
      searchSummary([named, spelled], "vadodra").text,
      "2 places found, including similar spellings. Choose yours.",
    );
    assert.equal(
      searchSummary([spelled, { match: null }], "mannarkudi").text,
      "Nothing is spelled exactly “mannarkudi”. Here are the closest matches: choose the one you meant.",
    );
    assert.equal(searchSummary([], "zzz").tone, "error");
  });
});

describe("community impact", () => {
  const impact = { co2_saved_kg_week: 14.4, vehicle_km_avoided_week: 120 };

  it("multiplies one household's savings", () => {
    const result = communityImpact(impact, "25");
    assert.equal(result.households, 25);
    assert.ok(Math.abs(result.co2KgWeek - 360) < 1e-9);
    assert.ok(Math.abs(result.co2TonnesYear - 18.72) < 1e-9);
    assert.equal(result.vehicleKmWeek, 3000);
    assert.equal(communityImpact(null, 0).households, 1);
  });

  it("describes the result in words", () => {
    assert.equal(
      communitySentence(impact, 25),
      "If 25 households made the same switch, together you would save 360 kg of CO₂ a week " +
        "(18.7 tonnes a year) and take 3,000 vehicle-km of exhaust off local roads every week.",
    );
    assert.match(communitySentence(impact, 1), /^If 1 household made/);
  });
});

describe("messages and speech", () => {
  it("maps API errors to friendly text", () => {
    assert.match(errorMessage(429, null), /bit fast/);
    assert.match(errorMessage(422, { detail: [] }), /look invalid/);
    assert.equal(errorMessage(502, { detail: "Upstream down." }), "Upstream down.");
    assert.match(errorMessage(500, null), /server had a problem/);
    assert.equal(errorMessage(404, {}), "Something went wrong (HTTP 404).");
  });

  it("strips light markdown", () => {
    assert.equal(plainText("## Tips\n**Stay in** and __rest__ "), "Tips\nStay in and rest");
    assert.equal(plainText(null), "");
  });

  it("reads the plan aloud in the right voice", () => {
    assert.equal(speechLocale("ta"), "ta-IN");
    assert.equal(speechLocale("zz"), "en-IN");
    const speech = planSpeech({
      headline: "**Smoggy** day.",
      risk_note: "Kids stay in.",
      daily_routine: [{ time: "7 AM", title: "Shut windows", detail: "Keep smog out." }],
      indoor_hacks: [{ title: "Run purifier", detail: "Bedroom." }],
      sustainable_swaps: [],
      community_action: "Talk to your RWA.",
    });
    assert.equal(
      speech,
      "Smoggy day. \nKids stay in. \n7 AM: Shut windows. Keep smog out. \nRun purifier. Bedroom. \nTalk to your RWA.",
    );
  });

  // The voices Chrome on a Linux desktop offered in a live check: English and Hindi, no Tamil.
  const chromeVoices = [
    { name: "Google US English", lang: "en-US" },
    { name: "Google UK English Female", lang: "en-GB" },
    { name: "Google हिन्दी", lang: "hi-IN" },
    { name: "Google Deutsch", lang: "de-DE", default: true },
  ];

  it("picks a voice that speaks the plan's language", () => {
    assert.equal(pickVoice(chromeVoices, "hi-IN").name, "Google हिन्दी");
    assert.equal(pickVoice(chromeVoices, "en-IN").name, "Google US English");
    assert.equal(pickVoice(chromeVoices, "ta-IN"), null);
    assert.equal(pickVoice([], "en-IN"), null);
    assert.equal(pickVoice(undefined, "en-IN"), null);
  });

  it("prefers an exact locale, then the browser's default for that language", () => {
    const voices = [
      { name: "US", lang: "en-US" },
      { name: "UK", lang: "en-GB", default: true },
      { name: "Android India", lang: "en_IN" },
    ];
    assert.equal(pickVoice(voices, "en-IN").name, "Android India");
    assert.equal(pickVoice(voices.slice(0, 2), "en-IN").name, "UK");
  });
});

describe("speechParts", () => {
  it("joins the plan's items into sentences, so the voice pauses between them", () => {
    assert.deepEqual(speechParts("Bad air today\n7:00: Walk early. It is cleaner.\nUse a purifier"), [
      "Bad air today. 7:00: Walk early. It is cleaner. Use a purifier.",
    ]);
    // Hindi's danda ends a sentence too.
    assert.deepEqual(speechParts("मौसम खराब है। घर पर रहें"), ["मौसम खराब है। घर पर रहें."]);
    assert.deepEqual(speechParts(""), []);
  });

  it("keeps every part within the limit, breaking between sentences, then at spaces", () => {
    assert.deepEqual(speechParts("One two. Three four. Five six.", 12), ["One two.", "Three four.", "Five six."]);
    assert.deepEqual(speechParts("abcdefghijkl", 5), ["abcde", "fghij", "kl."]);
    const long = Array.from({ length: 300 }, (_, i) => `காற்று ${i}`).join(" ");
    const parts = speechParts(long, 100);
    assert.ok(parts.length > 1);
    assert.ok(parts.every((part) => part.length <= 100));
    assert.equal(parts.join(" "), `${long}.`);
  });
});

describe("speechParts with a short first part", () => {
  it("keeps the first part short and packs the rest, each up to twice the part before", () => {
    assert.deepEqual(speechParts("One two. Three four. Five six. Seven eight.", 100, 12), [
      "One two.",
      "Three four.",
      "Five six. Seven eight.",
    ]);
    const parts = speechParts("word ".repeat(200), 300, 50);
    assert.ok(parts[0].length <= 50);
    assert.ok(parts.slice(1).every((part) => part.length <= 300));
    assert.equal(parts.join(" ").split(/\s+/).filter((w) => w.startsWith("word")).length, 200);
  });

  it("lets each later part be up to twice as long as the one before, up to the limit", () => {
    const text = "Air. ".repeat(600); // 3,000 characters in 4-character sentences
    const parts = speechParts(text, 1000, 50);
    assert.deepEqual(
      parts.map((part) => part.length),
      [49, 94, 184, 364, 724, 999, 579],
    );
    assert.equal(parts.join(" "), text.trim());
  });
});

describe("languageForPlace", () => {
  it("picks the language spoken in an Indian state", () => {
    assert.equal(languageForPlace({ country_code: "IN", admin1: "Tamil Nadu" }), "ta");
    assert.equal(languageForPlace({ country_code: "in", admin1: "West Bengal" }), "bn");
    assert.equal(languageForPlace({ country: "India", admin1: "National Capital Territory of Delhi" }), "hi");
    assert.equal(languageForPlace({ country_code: "IN", admin1: "Jammu and Kashmir" }), "ur");
  });
  it("leaves the language alone elsewhere or when unsure", () => {
    assert.equal(languageForPlace({ country_code: "GB", admin1: "England" }), null);
    assert.equal(languageForPlace({ country_code: "IN", admin1: "Odisha" }), null);
    assert.equal(languageForPlace({ country_code: "IN" }), null);
    assert.equal(languageForPlace(null), null);
  });
});
