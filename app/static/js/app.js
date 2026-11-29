// AirCompass UI controller: wires the forms to the API and keeps state in this browser only.
import { api } from "./api.js";
import {
  RTL_LANGUAGES,
  communitySentence,
  locationPayload,
  pickVoice,
  planSpeech,
  readLanguage,
  readProfile,
  searchSummary,
  speechParts,
  FIRST_SPEECH_CHARS,
  SPEECH_MAX_CHARS,
  languageForPlace,
  speechLocale,
} from "./format.js";
import { ROUGH_METERS, accuracyText, bestPosition, locationErrorMessage, roundPoint } from "./geo.js";
import {
  appendChat,
  renderAir,
  renderAssumptions,
  renderPlaces,
  renderPlan,
  setStatus,
} from "./render.js";

const STORAGE_KEY = "aircompass:v1";
const OLD_STORAGE_KEY = "airsathi:v1"; // the app's earlier name: moved over once, then removed
const MAX_HISTORY = 6;
const $ = (id) => document.getElementById(id);

const state = { place: null, plan: null, history: [], busy: false };

// ------------------------------------------------------------------ persistence (local only)

function migrateSaved() {
  try {
    const old = localStorage.getItem(OLD_STORAGE_KEY);
    if (old !== null && localStorage.getItem(STORAGE_KEY) === null) localStorage.setItem(STORAGE_KEY, old);
    localStorage.removeItem(OLD_STORAGE_KEY);
  } catch {
    // Storage can be disabled; nothing to move.
  }
}

function loadSaved() {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "{}") ?? {};
  } catch {
    return {};
  }
}

function save(partial) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ ...loadSaved(), ...partial }));
  } catch {
    // Storage can be disabled or full; the app works without it.
  }
}

function formValues(form) {
  const values = Object.fromEntries(new FormData(form).entries());
  for (const box of form.querySelectorAll('input[type="checkbox"]')) values[box.name] = box.checked;
  return values;
}

function fillForm(form, values) {
  for (const [name, value] of Object.entries(values ?? {})) {
    const field = form.elements.namedItem(name);
    if (!field || field instanceof RadioNodeList) continue;
    if (field.type === "checkbox") field.checked = Boolean(value);
    else field.value = String(value);
  }
}

function currentProfile() {
  return readProfile(formValues($("profile-form")));
}

function currentLanguage() {
  return readLanguage($("language").value);
}

// ------------------------------------------------------------------ helpers

/** Make a step's tab available: a step appears once there is something in it. */
function reveal(id) {
  $(`tab-${id}`).hidden = false;
}

// ------------------------------------------------------------------ tabs (WAI-ARIA tabs pattern)

/** Show the panel of `tab` and hide the other panels of its tab list. */
function selectTab(tab, { focus = false } = {}) {
  for (const other of tab.closest('[role="tablist"]').querySelectorAll('[role="tab"]')) {
    const selected = other === tab;
    other.setAttribute("aria-selected", String(selected));
    other.tabIndex = selected ? 0 : -1;
    $(other.getAttribute("aria-controls")).hidden = !selected;
  }
  if (focus) tab.focus();
}

/** Open a step. With `focus`, its heading takes focus, so keyboard and screen-reader users follow. */
function showStep(id, { focus = false } = {}) {
  reveal(id);
  selectTab($(`tab-${id}`));
  if (focus) $(`${id}-title`).focus();
}

function initTabs(tablist) {
  tablist.addEventListener("click", (event) => {
    const tab = event.target.closest('[role="tab"]');
    if (tab) selectTab(tab);
  });
  // Arrow keys move between tabs (the other way round in right-to-left text); Home and End jump.
  tablist.addEventListener("keydown", (event) => {
    const tabs = [...tablist.querySelectorAll('[role="tab"]:not([hidden])')];
    const index = tabs.indexOf(event.target);
    if (index < 0) return;
    const ahead = getComputedStyle(tablist).direction === "rtl" ? -1 : 1;
    const moves = { ArrowRight: index + ahead, ArrowLeft: index - ahead, Home: 0, End: tabs.length - 1 };
    if (!(event.key in moves)) return;
    event.preventDefault();
    selectTab(tabs[(moves[event.key] + tabs.length) % tabs.length], { focus: true });
  });
}

function setBusy(button, busy) {
  button.disabled = busy;
  button.setAttribute("aria-busy", String(busy));
}

// ------------------------------------------------------------------ location & air

async function searchPlaces(event) {
  event.preventDefault();
  const input = $("place-input");
  const query = input.value.trim();
  if (query.length < 2) {
    setStatus("location-status", "Type at least two letters of your city or area.", "error");
    input.focus();
    return;
  }
  setStatus("location-status", "Searching…");
  try {
    const places = await api.geocode(query);
    const first = renderPlaces(places, (place) => selectPlace(place, { note: useLocalLanguage(place) }));
    const summary = searchSummary(places, query);
    setStatus("location-status", summary.text, summary.tone);
    first?.focus();
  } catch (error) {
    setStatus("location-status", error.message, "error");
  }
}

/**
 * Set the plan language to the one spoken where a place the user chose is (by location or by
 * search), and return a note saying so. A place restored on reload leaves their choice alone.
 */
function useLocalLanguage(place) {
  const local = languageForPlace(place);
  if (!local || local === currentLanguage()) return "";
  $("language").value = local;
  save({ language: local });
  const note = `Language set to ${languageName(local)}, spoken in ${place.admin1}. Change it from the Language menu.`;
  setStatus("language-status", note);
  return ` ${note}`;
}

async function useMyLocation() {
  const geolocation = navigator.geolocation;
  if (!geolocation) {
    setStatus("location-status", "Location isn't available in this browser. Please search instead.", "error");
    return;
  }
  const button = $("geo-button");
  setBusy(button, true);
  setStatus("location-status", "Finding your location… this can take a few seconds.");
  try {
    const fix = await bestPosition(geolocation);
    const point = roundPoint(fix);
    setStatus("location-status", "Found you. Looking up the name of your area…");
    let place;
    try {
      place = await api.reverse(point);
    } catch {
      place = { ...point, name: "Your location", label: "Your location" }; // air data still works
    }
    const within = accuracyText(fix.accuracy);
    const note =
      fix.accuracy > ROUGH_METERS
        ? ` Your device could only place you ${within}, so this may not be your exact area. If it's wrong, search for it instead.`
        : within && ` Your device placed you ${within}.`;
    await selectPlace(place, { note: `${note || ""}${useLocalLanguage(place)}` });
  } catch (error) {
    setStatus("location-status", locationErrorMessage(error), "error");
  } finally {
    setBusy(button, false);
  }
}

async function selectPlace(place, { focus = true, note = "" } = {}) {
  state.place = locationPayload(place);
  state.history = [];
  $("chat-log").replaceChildren();
  $("place-results").hidden = true;
  setStatus("location-status", `Loading live air quality for ${state.place.name}…`);
  $("air").setAttribute("aria-busy", "true");
  try {
    const report = await api.air(state.place);
    renderAir(report);
    save({ place: state.place });
    ["household", "ask"].forEach(reveal);
    showStep("air", { focus });
    setStatus("location-status", `Showing live air quality for ${state.place.name}.${note}`, "ok");
    setStatus("air-status", note.trim()); // how precise a device location was, where it is seen
  } catch (error) {
    setStatus("location-status", error.message, "error");
  } finally {
    $("air").removeAttribute("aria-busy");
  }
}

// ------------------------------------------------------------------ plan

/**
 * Build the plan from the household form. A `rewrite` is a plan on screen being rewritten in a
 * newly picked language: it leaves the reader where they are, with focus still on the picker.
 */
async function buildPlan(event, { rewrite = false } = {}) {
  event?.preventDefault();
  const form = $("profile-form");
  if (!form.checkValidity()) {
    form.reportValidity();
    setStatus("plan-status", "Please fix the highlighted answers.", "error");
    return;
  }
  if (!state.place || state.busy) return;
  const button = $("plan-button");
  const profile = currentProfile();
  const language = currentLanguage();
  save({ profile, language });
  state.busy = true;
  setBusy(button, true);
  stopSpeaking(); // a new plan replaces the one being read
  const building = "Building your personalised plan. AI plans can take up to 30 seconds…";
  setStatus("plan-status", building);
  setStatus("plan-panel-status", building); // seen when a plan on screen is being rewritten
  if (rewrite) setStatus("language-status", `Rewriting your plan in ${languageName(language)}…`);
  try {
    const response = await api.plan({ location: state.place, profile, language });
    state.plan = response.plan;
    renderPlan(response, { requestedLanguage: language, rtl: RTL_LANGUAGES.includes(response.plan.language) });
    prefetchSpeech();
    state.lastImpact = response.impact;
    updateCommunity();
    if (!rewrite) {
      selectTab($("tab-routine"));
      showStep("plan", { focus: true });
    }
    setStatus("plan-panel-status", "");
    setStatus("plan-status", "Your plan is ready.", "ok");
    if (rewrite) setStatus("language-status", `Your plan is now in ${languageName(language)}.`);
  } catch (error) {
    setStatus("plan-status", error.message, "error");
    setStatus("plan-panel-status", error.message, "error");
    if (rewrite) setStatus("language-status", error.message, "error");
  } finally {
    state.busy = false;
    setBusy(button, false);
  }
  // The language was changed while this plan was being built: rewrite it in the latest choice.
  if (state.plan && currentLanguage() !== language) rewritePlan();
}

/** Rewrite the plan on screen in the language just picked. */
function rewritePlan() {
  if (state.plan && $("profile-form").checkValidity()) buildPlan(null, { rewrite: true });
}

function updateCommunity() {
  const slider = $("households");
  $("households-out").value = slider.value;
  if (state.lastImpact) $("community-result").textContent = communitySentence(state.lastImpact, slider.value);
}

// ------------------------------------------------------------------ read aloud & print

let speechRun = 0; // changes on every start and stop, so events from an older reading are ignored
let serverClip = null; // the clip playing when the server's voice reads

function stopSpeaking() {
  speechRun += 1;
  window.speechSynthesis?.cancel();
  serverClip?.pause();
  serverClip = null;
  setStatus("plan-panel-status", "");
  const button = $("speak-button");
  button.setAttribute("aria-pressed", "false");
  button.querySelector(".label").textContent = "Read aloud";
}

function showSpeaking() {
  const button = $("speak-button");
  button.setAttribute("aria-pressed", "true");
  button.querySelector(".label").textContent = "Stop reading";
}

function languageName(language) {
  const option = [...$("language").options].find((item) => item.value === language);
  return (option?.textContent.match(/\(([^)]+)\)/)?.[1] ?? option?.textContent ?? language).trim();
}

/** Play one clip; settles when it ends, is stopped, or fails. */
async function playClip(blob) {
  const url = URL.createObjectURL(blob);
  const clip = new Audio(url);
  serverClip = clip;
  try {
    await new Promise((resolve, reject) => {
      clip.addEventListener("pause", resolve, { once: true }); // fires when it ends, too
      clip.addEventListener("error", () => reject(new Error("The browser couldn't play the audio.")), {
        once: true,
      });
      clip.play().catch(reject);
    });
  } finally {
    URL.revokeObjectURL(url);
  }
}

/**
 * Read the plan with the server's voice (Gemini, or eSpeak NG as a backup), for browsers with none
 * for its language.
 * The plan goes in parts; the next part is fetched while one plays.
 */
// The first part's audio, fetched as soon as a plan appears when the browser has no voice for
// its language: the server's voice takes a few seconds, so Read aloud then starts at once.
let speechPrefetch = null;

// Chrome fills its voice list a moment after a page first asks for it, and until then the list is
// empty. Handed a language it has no voice for, Chrome may then read it in another language's voice,
// or never start; so the list is asked for when the page opens, and an empty one is waited for
// briefly before deciding. A language with no voice in the list is read by the server.
const VOICE_WAIT_MS = 1500;
let voicesLoading = null;
let voicesSettled = false;

function voicesKnown() {
  return !window.speechSynthesis || voicesSettled || window.speechSynthesis.getVoices().length > 0;
}

/** Settles when the browser's voice list has loaded, or after VOICE_WAIT_MS. */
function loadVoices() {
  const synth = window.speechSynthesis;
  if (voicesKnown()) return Promise.resolve();
  voicesLoading ??= new Promise((resolve) => {
    const done = () => {
      clearTimeout(timer);
      synth.removeEventListener("voiceschanged", done);
      voicesSettled = true;
      resolve();
    };
    const timer = setTimeout(done, VOICE_WAIT_MS);
    synth.addEventListener("voiceschanged", done);
  });
  return voicesLoading;
}

/** Run `then` once the browser's voices are known: at once (still inside a click) when they are. */
function withVoices(then) {
  if (voicesKnown()) then();
  else loadVoices().then(then);
}

/** The browser's own voice for a language, or null when the server should read it. */
function browserVoice(language) {
  return pickVoice(window.speechSynthesis?.getVoices() ?? [], speechLocale(language));
}

function prefetchSpeech() {
  speechPrefetch = null;
  const plan = state.plan;
  if (!plan?.language) return;
  withVoices(() => {
    if (state.plan !== plan || browserVoice(plan.language)) return;
    const [text] = speechParts(planSpeech(plan), SPEECH_MAX_CHARS, FIRST_SPEECH_CHARS);
    if (!text) return;
    const clip = api.speech({ text, language: plan.language });
    clip.catch(() => {}); // if it fails, Read aloud asks again
    speechPrefetch = { text, language: plan.language, clip };
  });
}

async function speakOnServer(language) {
  stopSpeaking();
  const run = speechRun;
  showSpeaking();
  setStatus(
    "plan-panel-status",
    `This browser has no ${languageName(language)} voice, so the server is reading it aloud.`,
  );
  const parts = speechParts(planSpeech(state.plan), SPEECH_MAX_CHARS, FIRST_SPEECH_CHARS);
  if (!parts.length) {
    stopSpeaking();
    return;
  }
  try {
    const ready = speechPrefetch;
    let next =
      ready?.text === parts[0] && ready.language === language
        ? ready.clip.catch(() => api.speech({ text: parts[0], language }))
        : api.speech({ text: parts[0], language });
    for (let index = 0; index < parts.length; index += 1) {
      const clip = await next;
      if (run !== speechRun) return;
      next = index + 1 < parts.length ? api.speech({ text: parts[index + 1], language }) : null;
      next?.catch(() => {}); // a failure is reported when that part's turn comes
      await playClip(clip);
      if (run !== speechRun) return;
    }
    stopSpeaking();
  } catch (error) {
    if (run !== speechRun) return;
    stopSpeaking();
    setStatus("plan-panel-status", `Read-aloud stopped: ${error.message}`, "error");
  }
}

function toggleSpeech() {
  if (!state.plan) return;
  if ($("speak-button").getAttribute("aria-pressed") === "true") {
    stopSpeaking();
    return;
  }
  const plan = state.plan;
  withVoices(() => {
    if (state.plan === plan) readAloud(plan);
  });
}

function readAloud(plan) {
  const { language } = plan;
  const voice = browserVoice(language);
  if (!voice) {
    speakOnServer(language);
    return;
  }
  stopSpeaking();
  const run = speechRun;
  let started = false;
  const utterance = new SpeechSynthesisUtterance(planSpeech(plan));
  utterance.lang = speechLocale(language);
  utterance.voice = voice;
  utterance.onstart = () => {
    started = true;
  };
  utterance.onend = () => {
    if (run !== speechRun) return;
    // A voice that ends at once, without starting or reporting an error, has failed quietly.
    if (!started) {
      speakOnServer(language);
      return;
    }
    stopSpeaking();
  };
  utterance.onerror = (event) => {
    if (run !== speechRun) return;
    stopSpeaking();
    if (event.error !== "interrupted" && event.error !== "canceled") {
      setStatus(
        "plan-panel-status",
        `Read-aloud stopped because the browser's voice failed (${event.error}). Please try again.`,
        "error",
      );
    }
  };
  window.speechSynthesis.speak(utterance);
  showSpeaking();
}

// ------------------------------------------------------------------ ask

async function ask(event) {
  event?.preventDefault();
  const textarea = $("question");
  const question = textarea.value.trim();
  if (question.length < 2) {
    setStatus("ask-status", "Please type a question first.", "error");
    textarea.focus();
    return;
  }
  if (!state.place) return;
  const button = $("ask-button");
  const language = currentLanguage();
  appendChat("user", question);
  textarea.value = "";
  setBusy(button, true);
  setStatus("ask-status", "AirCompass is thinking…");
  try {
    const response = await api.ask({
      location: state.place,
      question,
      profile: currentProfile(),
      language,
      history: state.history.slice(-MAX_HISTORY),
    });
    const answerLang = response.source === "ai" ? language : "en";
    appendChat("assistant", response.answer, { lang: answerLang, dir: RTL_LANGUAGES.includes(answerLang) ? "rtl" : "ltr" });
    state.history.push({ role: "user", content: question }, { role: "assistant", content: response.answer.slice(0, 1200) });
    state.history = state.history.slice(-MAX_HISTORY);
    setStatus("ask-status", "");
  } catch (error) {
    setStatus("ask-status", error.message, "error");
    textarea.value = question;
  } finally {
    setBusy(button, false);
    textarea.focus();
  }
}

// ------------------------------------------------------------------ boot

async function loadAssumptions() {
  try {
    renderAssumptions(await api.assumptions());
  } catch {
    // Non-critical: the methodology text above still explains the model.
  }
}

async function showAiStatus() {
  try {
    const health = await api.health();
    const names = { anthropic: "Claude (Anthropic)", gemini: "Gemini (Google)" };
    $("ai-status").textContent = health.llm_provider in names
      ? `AI assistant: ${names[health.llm_provider]}.`
      : "AI assistant: offline. Plans come from AirCompass's built-in rules.";
  } catch {
    $("ai-status").textContent = "";
  }
}

function init() {
  migrateSaved();
  const saved = loadSaved();
  fillForm($("profile-form"), saved.profile);
  if (saved.language) $("language").value = readLanguage(saved.language);

  document.querySelectorAll('[role="tablist"]').forEach(initTabs);
  for (const button of document.querySelectorAll("[data-step]")) {
    button.addEventListener("click", () => showStep(button.dataset.step, { focus: true }));
  }
  // The language picker sits beside the steps, so it can change on any step. A plan on
  // screen is rewritten in the new language; otherwise the next plan and answers use it.
  // Arrow keys on a closed list change the language one step at a time, so the rewrite waits
  // until the choice has settled: one plan is built, not one per language passed on the way.
  let languageTimer = 0;
  $("language").addEventListener("change", () => {
    save({ language: currentLanguage() });
    clearTimeout(languageTimer);
    if (state.plan) languageTimer = setTimeout(rewritePlan, 800);
  });
  $("search-form").addEventListener("submit", searchPlaces);
  $("geo-button").addEventListener("click", useMyLocation);
  $("profile-form").addEventListener("submit", buildPlan);
  $("speak-button").addEventListener("click", toggleSpeech);
  loadVoices(); // Chrome starts loading its voices when first asked; they are ready by the first plan
  $("print-button").addEventListener("click", () => window.print());
  $("households").addEventListener("input", updateCommunity);
  $("ask-form").addEventListener("submit", ask);
  $("question").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) ask(event);
  });
  for (const chip of document.querySelectorAll(".suggestions .chip-btn")) {
    chip.addEventListener("click", () => {
      $("question").value = chip.textContent;
      ask();
    });
  }
  $("assumptions-details").addEventListener("toggle", (event) => {
    if (event.target.open && !$("assumptions-table").tBodies[0].rows.length) loadAssumptions();
  });
  window.addEventListener("pagehide", stopSpeaking);
  // Chrome fills its voice list only after it is first asked; ask now so Read aloud can check it.
  window.speechSynthesis?.getVoices();

  showAiStatus();
  if (saved.place) selectPlace(saved.place, { focus: false });
}

init();
