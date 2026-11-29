# AirCompass: your family's smog-season companion

[![CI](https://github.com/ELARION12/airsathi/actions/workflows/ci.yml/badge.svg)](https://github.com/ELARION12/airsathi/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![Coverage 99%](https://img.shields.io/badge/coverage-99%25-brightgreen)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

**AirCompass** is a GenAI-powered assistant that helps families and communities find their way
through severe winter smog. It reads **live air quality for your exact location**, learns
**how your household lives**, and writes a **personalised low-emission daily routine, indoor air
hacks and sustainable swaps**. Every recommendation carries a **computed measure of its direct
impact**: how much smog it keeps out of your lungs, in cigarette equivalents, and how much CO₂
and traffic exhaust it keeps out of your city.

> On a Delhi winter day with US AQI 229, a family of four (with a child, a grandparent and
> asthma) who commute 12 km by petrol car breathes the equivalent of **≈5.8 cigarettes a day**.
> Their AirCompass plan cuts that to **≈3.3 (−43%)** and saves **14.4 kg CO₂ and 120 vehicle-km a
> week**. If 25 households on their street did the same, that adds up to **18.7 tonnes of CO₂
> a year**.

---

## Contents

- [Chosen vertical](#chosen-vertical) · [Problem statement → features](#problem-statement--features)
- [Approach and logic](#approach-and-logic)
- [How the solution works](#how-the-solution-works)
- [The impact model](#the-impact-model)
- [GenAI design](#genai-design)
- [Assumptions](#assumptions)
- [Evaluation criteria](#evaluation-criteria): [code quality](#code-quality) ·
  [security](#security) · [efficiency](#efficiency) · [testing](#testing) ·
  [accessibility](#accessibility)
- [Run it](#run-it) · [Configuration](#configuration) · [API](#api) ·
  [Project layout](#project-layout) · [Limitations](#limitations-and-next-steps)

## Chosen vertical

**[Challenge 6] Urban Air Quality Assistant**: *"Create a GenAI-powered assistant that helps
families and communities navigate severe winter smog and urban air pollution. The application
should suggest low-emission daily routines, indoor air quality hacks, and sustainable
alternatives tailored to their location and lifestyle, while clearly explaining the direct
impact of their choices."*

**The persona.** A family in a smog-hit city in winter, such as Delhi in November: parents who
commute, children who want to play outside, a grandparent, and often someone with asthma. They
already know the AQI is bad. What they lack is a plan: what to change today, at what time,
which change is worth the effort, and how much it actually helps. AirCompass is designed around
that family. It asks about their home and routine, decides which actions apply to them, and
shows what each choice does for their lungs and for their city's air.

It works for any place in the world. Plans come in 11 languages, and Indian users also get
India's National AQI and a community step built around resident welfare associations (RWAs)
and the CPCB *Sameer* app.

## Problem statement → features

| The challenge asks for… | AirCompass delivers |
|---|---|
| A **GenAI-powered assistant** | Claude (`claude-opus-5-5`, structured outputs) or Gemini writes the plan and answers follow-up questions, grounded in live data. If no key is set, a deterministic planner takes over so the app always works. |
| Help **navigating severe winter smog and urban air pollution** | Live US AQI and India's National AQI (CPCB), PM2.5/PM10/NO₂/O₃/SO₂/CO, a 24-hour forecast chart (plus a data table), the **cleanest hours** for going out or airing the home, and the **smoggiest hours** to stay in. |
| **Low-emission daily routines** | A time-stamped, chronological routine: when to keep windows shut, when to mask up, when to exercise, when to ventilate, when to stay in, how to sleep in clean air. |
| **Indoor air-quality hacks** | Bedroom HEPA purifier or a low-cost DIY box-fan filter, sealing gaps, wet cleaning, and removing indoor sources: smoking, incense or mosquito coils, solid-fuel cooking and heating. |
| **Sustainable alternatives** | Commute switches (metro, cycling for short trips when the air allows), carpooling, trip chaining and no idling, clean cooking and heating, never burning leaves or rubbish. |
| Tailored to their **location** | Place search that covers every Indian state and union territory, district and sub-district (tehsil, taluk, mandal, block) down to towns and villages, and understands common spellings, old names and typos (*Madhurai*, *Bombay*, *Banglore*, *Mannarkudi*), each place listed once. Or *Use my current location*, which waits for a precise fix and names the neighbourhood. Times are in the local time zone. Indian users get NAQI and a community step that uses the CPCB *Sameer* app and their RWA. |
| Tailored to their **lifestyle** | Household make-up (children, seniors, asthma/COPD/heart disease, pregnancy), commute mode, distance and days, mask, exercise time, cooking fuel, heating, purifiers, smoking and incense. |
| **Clearly explaining the direct impact of their choices** | Each action shows a badge such as *"−16% daily PM2.5 dose · ≈0.9 fewer cigarettes/day"* or *"−14.4 kg CO₂/week"*, plus a plain-words *"Why it matters"*. A before/after dose meter shows the effect of the whole plan, a table lists every action assessed, and the methodology lists every constant with its source. |
| For **families and communities** | 11 Indian languages, read-aloud and print, a follow-up chat, and a *"Do it together"* slider that multiplies one household's savings across the neighbourhood. |

## Approach and logic

**Compute first, then write.** Every decision and every number comes from deterministic,
tested Python in [`app/domain/`](app/domain). The AI never decides what is safe and never
produces a figure. It turns the computed facts into a clear, friendly plan in the family's
language, and answers their follow-up questions from the same facts. When no AI is available,
the same facts drive a rules-based plan, so the assistant works with or without an API key.

The logic runs in four steps:

1. **Read the context.**
   - *Air:* the live AQI and the next 24 hours of forecast for the chosen place, including its
     two cleanest 2-hour windows between 6 AM and 10 PM and its smoggiest 3-hour stretch.
   - *Household:* who lives there, and how they commute, cook, heat, exercise and filter their
     air.
2. **Pick candidate actions.** The rules below decide which actions apply to this family
   today.
3. **Measure each one.** The impact model simulates the household's day with and without each
   action. An action that lowers neither the family's PM2.5 dose nor their CO₂ is dropped, and
   the rest are ranked by measured effect.
4. **Explain.** The AI (or the rules engine) turns the remaining actions into a time-stamped
   routine, indoor hacks and sustainable swaps, each carrying its computed impact.

### Decision rules

| When the context shows… | AirCompass decides to… |
|---|---|
| Outdoor exercise, and even today's cleanest hours stay above US AQI 200 | Move the workout indoors today |
| Outdoor exercise, and the cleanest window is at least 5% cleaner than the usual time | Move the workout to the cleanest window |
| A commute where a mask is practical (two-wheeler, auto-rickshaw, bus, metro, cycling or walking), AQI above 100, and no N95 yet | Recommend a well-fitted N95 for the trip |
| A commute by car, two-wheeler or auto-rickshaw | Suggest cycling if the trip is 4 km or less and the AQI is 150 or below. Otherwise suggest the metro, a suburban train or a bus, with an N95 above AQI 100 |
| A car commute | Also offer carpooling, shown with its own impact but not added to the plan total |
| Any private-vehicle commute | Combine errands into one trip and stop idling |
| No air purifier at home | Suggest a HEPA purifier in the bedroom, or a low-cost DIY box-fan filter |
| Smoking indoors, incense or mosquito coils, wood or coal heating, or biomass or kerosene cooking | Remove that indoor source: a smoke-free home, no incense or coils, safer heating, LPG or induction cooking |
| Any home | Seal gaps (kept only when it lowers the dose), wet-mop instead of sweeping, air out only in the cleanest hours, and never burn leaves or rubbish |
| Children, seniors, someone with asthma, COPD or heart disease, or a pregnancy | Name who is most at risk and give the sensitive-group advice for today's AQI category |
| A smoggiest stretch in the forecast | Add a "stay in during the smoggiest hours" step at that time |
| A place in India | Add India's National AQI and a community step: a no-burning pledge with the RWA or school, and reporting fires through CPCB's *Sameer* app |

The thresholds are named constants in [`app/domain/impact.py`](app/domain/impact.py), and the
rules are unit-tested in `tests/test_impact.py` and `tests/test_rules_plan.py`.

## How the solution works

```mermaid
flowchart LR
    UI["Browser UI<br/>(vanilla JS, no build step)"] -- "GET /api/geocode, /api/reverse, /api/air" --> API["FastAPI<br/>+ security middleware"]
    UI -- "POST /api/plan, /api/ask" --> API
    API --> GEO["Place search<br/>OpenStreetMap Nominatim + Photon (India)<br/>+ Open-Meteo geocoding (world)"]
    API --> AQ["Open-Meteo Air Quality<br/>(CAMS forecasts)"]
    API --> TTS["Read aloud<br/>Gemini TTS, eSpeak NG backup"]
    API --> REPORT["Air report<br/>AQI · NAQI · clean/peak windows"]
    REPORT --> IMPACT["Impact engine<br/>exposure + CO₂ model"]
    IMPACT --> PLANNER["Planner"]
    PLANNER -- "<facts> JSON" --> LLM{{"Claude or Gemini"}}
    LLM -- "structured plan + impact_ref ids" --> PLANNER
    PLANNER -. "no key / error" .-> RULES["Deterministic rules plan"]
```

**Finding the place.** India has 36 states and union territories, about 780 districts and
thousands of sub-districts, and many districts are only a few years old. One name is spelled
many ways, and people make typos. A search follows five fixed rules, which are also written in
[`geocoding.py`](app/services/geocoding.py) and each covered by tests:

1. **Ask two free services at once.** **OpenStreetMap's Nominatim**, limited to India, knows
   every administrative level: states, districts (including recent ones such as Balotra, 2023)
   and sub-districts (tehsil, taluk, mandal, block), as well as cities, villages and
   neighbourhoods, with their old and other names. **Open-Meteo's geocoder** (GeoNames data)
   covers towns worldwide. Either service can fail without breaking search.
2. **Compare spellings, not letters.** Names are compared by a spelling key that common
   romanisations share. Case and accents are ignored; *ee* reads as *i* and *oo* as *u*; an *h*
   after a consonant is dropped (*th* = *t*); *g* = *k*, *d* = *t*, *b* = *p*, *w* = *v* and
   *z* = *j*; and a doubled letter counts once. So *Thiruvarur* = *Tiruvarur*, *Mannarkudi* =
   *Mannargudi* and *tamilnadu* = *Tamil Nadu*. A query may add where the place is
   (*mannargudi tamil nadu*).
3. **Retry when the name isn't found.** If no town or larger place has the name, the search
   tries the plainer spelling that maps use (*Madhurai* → Madurai, *Tirupathi* → Tirupati). If
   there is still none, the name is probably misspelled, so it asks **Photon**, a typo-tolerant
   search over the same OpenStreetMap data.
4. **Keep what was meant.** Places whose name, or one of their other names, has the query's
   spelling key are kept. If none of them is a town or larger, the closest spellings are added,
   first: at most one letter off for every four letters typed (a letter added, dropped or
   changed, or two swapped), towns and larger places before villages, and the fewest letters
   off. The page then says *"Nothing is spelled exactly “banglore”. Here are the closest
   matches"*, and shows the other name that matched, as in *Bengaluru (Bangalore)*. If nothing
   is that close, everything the services found is listed.
5. **List each place once.** A place both services know appears once, with Nominatim's district
   and sub-district. A town and the taluk or district named after it, within 25 km of each other,
   appear as the town, since the air data cannot tell them apart.

Each result is tagged *State / UT*, *District*, *Sub-district*, *City*, *Town*, *Village* or
*Area*, and labelled with the areas it sits in, such as *"Haveli, Pune district, Maharashtra,
India"*. Checked live against the real services on 29 November 2026:

| Typed | Listed first |
|---|---|
| *mannargudi*, *mannarkudi*, *manargudi*, *mannargudi tamilnadu* | Mannargudi, Thiruvarur district (town and taluk, once), then the village of that name in Cuddalore district |
| *tamilnadu*, *karnatka*, *west bengol* | Tamil Nadu, Karnataka, West Bengal |
| *banglore*, *bombay*, *ooty*, *trichy*, *mayavaram* | Bengaluru (Bangalore), Mumbai (Bombay), Udhagamandalam (Ooty), Tiruchirappalli (Trichy), Mayiladuthurai (Mayavaram) |
| *gurugaon*, *vadodra* | Gurugram (Gurgaon) and Vadodara, before the hamlets that really have those names |
| *tirupathi*, *madurei*, *coimbatur*, *hydrabad*, *vishakapatnam*, *kolkatta*, *chenai* | Tirupati, Madurai, Coimbatore, Hyderabad, Visakhapatnam, Kolkata, Chennai |

**Use my current location** asks the device for a fresh, high-accuracy fix. It watches for up to
four seconds after the first answer and keeps the most precise one, because browsers often answer
first with a rough Wi-Fi or IP position. It stops early at 50 m or better. The point is rounded to
about 100 m in the browser, and `/api/reverse` names the neighbourhood, sub-district, district and
state. The app then says how precise the fix was (*"within about 30 m"*), and warns when the
device could only place you within kilometres.

A plan request flows through these steps:

1. **Fetch.** One Open-Meteo call returns current conditions plus 72 hourly values (24 h back
   for daily means and 48 h ahead for the forecast). Coordinates are rounded to about 1 km
   before they leave the server, which protects privacy and lets neighbours share cache entries.
2. **Interpret.** `app/domain/report.py` computes the US AQI (EPA breakpoints, 2024 revision),
   India's NAQI, cigarette equivalence, and the cleanest and smoggiest forecast windows. It
   limits these to waking hours and never lets a window cross midnight.
3. **Quantify.** `app/domain/impact.py` models the household's daily inhaled PM2.5 dose. It
   then re-runs the model once per candidate action to measure that action's direct effect, and
   once for the whole plan.
4. **Write.** The LLM receives only computed facts and writes the narrative in the chosen
   language. Each item cites a candidate action by id (`impact_ref`), and **the server attaches
   the computed numbers**, so the model cannot invent a figure.
5. **Guard.** The model's output is sanitised and length-bounded, empty sections are filled
   from the rules engine, and AI plans are cached for 30 minutes.

## The impact model

All constants live in [`app/domain/factors.py`](app/domain/factors.py). The app serves them at
`GET /api/assumptions` and lists them in the UI under *"How AirCompass calculates impact"*.

| Quantity | Model | Source |
|---|---|---|
| Daily dose (µg/day) | Σ concentration × breathing rate × hours, over sleep, home, commute and exercise | US EPA *Exposure Factors Handbook* (2011), ch. 6 |
| Breathing rates | sleep 0.3, indoors 0.5, seated travel 0.6, walking/cycling 1.6, exercise 2.5 m³/h | US EPA EFH |
| Indoor PM2.5 | Steady-state single-zone mass balance: `C_in = (P·a·C_out + S·(a₀+k)) / (a + k + η·CADR/V)` with P = 0.8, a = 1.0 h⁻¹ (0.5 sealed), k = 0.2 h⁻¹, η = 0.5, V = 35 m³ | US EPA *Guide to Air Cleaners in the Home* |
| Indoor sources | Increments with windows shut: smoking +30, incense/coils +15, biomass cooking +100, wood/coal heating +60 µg/m³ | Mid-range estimates from household air-pollution studies |
| Masks | Real-world reduction including leakage: N95 80%, surgical 40%, cloth 15% | Mask fit-factor studies (conservative for face-seal leakage) |
| Commute exposure | In-cabin or roadside PM2.5 relative to ambient air, per mode (e.g. car with recirculation 0.6×, two-wheeler 1.3×) | Delhi transport-microenvironment studies (e.g. Goel et al., 2015) |
| CO₂ | kg per passenger-km by mode (petrol car 0.15, metro 0.03…); carpooling divides by occupancy | IPCC fuel factors × typical Indian fuel economy and occupancy |
| Cigarettes | Breathing 22 µg/m³ of PM2.5 for 24 h ≈ smoking one cigarette | Berkeley Earth (Muller & Muller, 2015) |

Choosing between alternatives (for example the DIY filter versus a purifier, or carpooling
versus transit) never double-counts: the alternatives are shown with their own impact, but only
one is folded into the plan total.

## GenAI design

- **Two providers, one interface.** `app/services/llm.py` defines a small `LLMClient` protocol
  with two implementations:
  - **Claude** through the official `anthropic` SDK. It calls `beta.messages.parse` with a
    Pydantic output schema, `effort: low` for fast responses, and server-side fallbacks enabled.
  - **Gemini** through `google-genai` with a `response_schema`. If the main model is
    overloaded, out of quota or retired, the request is retried once on a backup model with a
    shorter time limit, so the whole request still fits in the browser's 90-second limit.

  `LLM_PROVIDER=auto` uses whichever key is configured.
- **Grounded generation.** Every dynamic value goes into one `<facts>` JSON block: air, household
  and impact, including the list of *candidate actions* that already passed the impact filter.
  The system prompt tells the model to quote numbers only from those facts.
- **Numbers the model cannot fake.** The model picks actions by `impact_ref`. The server then
  attaches each action's computed `ActionImpact`, crediting it at most once, and ignores any
  citation of an action the household was never offered.
- **Prompt-injection hardening.** User text (place names, questions, chat history) has its angle
  brackets neutralised so it cannot close the `<facts>` or `<question>` delimiters. The system
  prompts treat all of it as data, the chat history is normalised and capped at 6 turns, and
  inputs are length-bounded.
- **Safe output.** LLM text is stripped of control and bidi-override characters, clipped on word
  boundaries, rendered with `textContent` only, and accompanied by a medical disclaimer.
- **Graceful degradation.** If the key is missing, the provider fails, the model refuses or the
  output is invalid, the user still gets a complete, sensible plan from the rules engine. That
  fallback is not cached, so the next request retries the AI.

## Assumptions

- **The forecast stands in for the air at home.** Open-Meteo's CAMS forecasts, on a roughly
  10–40 km grid, represent the air outside the family's home. They are model estimates, not
  readings from the nearest street sensor.
- **The AQI shown.** The headline US AQI is Open-Meteo's own index when it is available.
  Otherwise AirCompass computes it from the 24-hour mean PM2.5, using the EPA breakpoints in force
  since May 2024. India's NAQI uses CPCB's breakpoints for 24-hour PM2.5 and PM10.
- **A typical day.** Eight hours asleep in the bedroom, the commute (round trip, averaged over
  the week and capped at 6 hours), any exercise, and the rest of the day at home with the
  windows shut, as families do in smog season.
- **One representative adult.** Doses use adult breathing rates. Children, seniors and people
  with a condition change the advice and the risk note, but their doses are not modelled
  separately.
- **Homes.** Rooms are 35 m³, purifiers deliver half their rated CADR in real use, and indoor
  sources take mid-range values from household air-pollution studies.
- **Masks.** A mask counts only while travelling in a mode where wearing one is realistic (not
  inside a car). Real-world protection allows for leakage: N95 80%, surgical 40%, cloth 15%.
- **Commutes.** Each mode has a typical city speed and in-cabin exposure. CO₂ per passenger-km
  comes from IPCC fuel factors with typical Indian fuel economy and occupancy.
- **Cigarettes are a yardstick.** Breathing 22 µg/m³ of PM2.5 for 24 hours ≈ one cigarette
  (Berkeley Earth). The comparison helps people grasp the dose; it is not a medical
  equivalence.
- **Community totals.** The *"Do it together"* slider assumes every household makes the same
  commute switch and saves the same CO₂ and vehicle-km as yours. Yearly totals use 52 weeks.
- **Self-reported answers.** The app trusts what the family enters. Answers are saved only in
  the browser (`localStorage`). The server has no database or accounts. It keeps only
  short-lived in-memory caches: air data for 15 minutes, plans for 30 minutes and place searches
  for a day.
- **Not medical advice.** Advice follows public AQI-category guidance. Anyone with asthma, COPD,
  heart disease or a pregnancy should follow their own doctor's plan, and the app says so.

[Limitations and next steps](#limitations-and-next-steps) lists what these assumptions leave
out.

## Evaluation criteria

### Code quality

- **Clear layers.**
  - `app/domain/`: pure logic with no I/O. AQI science, forecast windows, the impact engine and
    the rules plan.
  - `app/services/`: I/O. Upstream APIs, LLMs, caching and orchestration.
  - `app/main.py`: the HTTP layer.
  - `app/static/`: the UI.
- **Typed throughout.** Pydantic v2 models define every API contract and the LLM output schema.
  `mypy` runs with `disallow_untyped_defs`, `warn_return_any` and the pydantic plugin.
- **Consistent style.** `ruff` handles linting (pycodestyle, pyflakes, bugbear, bandit `S`
  rules, pyupgrade, simplify) and formatting. CI enforces it.
- **Readable.** Functions are small, and docstrings explain *why*. Each number traces back to a
  named constant with its source.

### Security

| Area | Control |
|---|---|
| Secrets | API keys come only from the environment or `.env` (git- and docker-ignored). They are held as `SecretStr` so they never reach logs or reprs, and never reach the browser. |
| Input validation | Strict Pydantic models: unknown fields are rejected, numbers are bounded, NaN and ∞ are refused, and text is NFC-normalised with control, zero-width and bidi-override characters stripped. A 422 response states where and why but **never echoes the submitted values**. |
| HTTP hardening | Strict **CSP** with no inline script or style, `frame-ancestors 'none'`, `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy`, a locked-down `Permissions-Policy` (only geolocation, same-origin), COOP/CORP, **HSTS** in production, and `Cache-Control: no-store` on the API. |
| Abuse limits | Per-client sliding-window **rate limits**: 60/min overall and 8/min for GenAI endpoints, with `Retry-After`. A **16 KB body cap** also applies to streamed bodies. `TrustedHost` validates the Host header. Read-aloud runs of eSpeak NG are capped at 1,500 characters, 20 s and two at once, and cached; the text goes in on stdin, never as an argument, with markup off. |
| XSS | The UI builds the DOM with `textContent` and `createElement` only. A test fails the build if `innerHTML`, `eval` or similar appear. |
| Privacy | No accounts, cookies, analytics or third-party scripts and fonts. The household profile stays in the browser's `localStorage`. Coordinates are rounded to about 1 km before any air-quality call, and to about 100 m before *Use my current location* asks OpenStreetMap to name the area. **Logs never hold searches or coordinates**: access-log lines lose their query string, and upstream request URLs are not logged. With a GenAI key set, a plan or question sends the provider the place name (never coordinates), the air data and the household's make-up, such as a child with asthma. Gemini's free tier lets Google use requests to improve its products, so real households should use a paid key or rules only (`LLM_PROVIDER=none`). |
| Supply chain | Dependencies are pinned, and `pip-audit` checks them for known vulnerabilities on every CI run. The container runs as a non-root user without a server banner. |

See [SECURITY.md](SECURITY.md) for reporting.

### Efficiency

- **Caching at every layer.**
  - Air data: 15 min per ~1 km cell.
  - Place search and reverse lookups: 24 h. Nominatim is called at most once a second, as its
    usage policy asks. When it is busier than that, Open-Meteo answers alone. Photon is asked
    only for names that were not found, and only when a Nominatim lookup can follow, which keeps
    it at the same pace.
  - Plans: 30 min, keyed by location cell, household, language and observation time.
- **In-flight de-duplication.** N identical concurrent requests trigger exactly one upstream or
  LLM call. This is tested.
- **Minimal upstream calls.** One air-quality call returns current conditions plus the 72-hour
  series, and all requests share one pooled HTTP client.
- **Low latency and cost.** Claude runs with `effort: low`. Gemini defaults to
  `gemini-3.5-flash-lite`, which wrote our test plan in 3.3 s (versus 35 s for
  `gemini-4-hydrogen`) at the lowest price. The deterministic engine never waits on the
  network.
- **Small frontend.** The UI has no framework and no build step. Its JS, CSS and HTML total
  about 25 KB gzipped, and responses are gzip-compressed.

### Testing

- **273 pytest tests** with **99% branch coverage**. CI fails below 90%. No test touches the
  network or a real LLM: upstreams run on `httpx.MockTransport`, and providers are replaced by
  fakes that record their calls. The real Claude and Gemini SDKs are also exercised offline,
  against a local port with nothing listening, to prove a provider outage falls back to rules.
- **30 `node:test` tests** cover the frontend logic: contrast maths, form parsing and clamping,
  window labels, the community calculator, speech text, the choice of voice, place labels, the
  search message, splitting a plan for the server's voice, and the location logic, which is driven by a fake device and hand-cranked
  timers.
- **Coverage spans every layer.**
  - Domain: AQI breakpoints, NAQI, windows and the impact physics.
  - Services: caching and de-duplication, upstream errors, and the Claude and Gemini adapters.
  - Place search: all three services' formats, labels, the spelling key and letter limit,
    which close spellings are kept and in what order, the retry and Photon fallback, listing a
    town and its namesake taluk once, one service failing, and Nominatim's once-a-second limit.
  - Prompts and planner: prompt-injection containment, and the merging and fallbacks.
  - HTTP stack: validation, rate limits, body limits, host checks and headers.
  - UI: static accessibility and XSS checks.
- **Regression tests for real bugs found along the way**, for example a `NaN` body that used to
  cause a 500, a Gemini network error that escaped the fallback (the SDK raises `httpx2`
  errors, not `httpx` ones), and text clipping that dropped a whole word.

```bash
pip install -r requirements-dev.txt
ruff check . && ruff format --check . && mypy && pytest --cov=app
npm test
```

### Accessibility

Built to WCAG 2.2 AA practices, and checked by automated tests in
[`tests/test_frontend_static.py`](tests/test_frontend_static.py):

- **Structure.** Semantic landmarks, a skip link, a single `h1` with ordered headings, and a
  `<label>` for every control.
- **Announcements.** Live regions announce status and errors, and the chat is a `role="log"`.
- **One screen, step by step.** The steps (place, air now, household, plan, ask, how it works)
  are tabs that follow the WAI-ARIA tabs pattern (arrow keys, Home and End). On a laptop or
  desktop the page fits the window and doesn't scroll: one step shows at a time, laid out
  across the width, and the plan's lists are tabs of their own. Only a panel whose content is
  taller than the window (a long plan, or a page zoomed in) scrolls, inside itself. Phones and
  small windows get the ordinary scrolling page, so nothing is ever cut off.
- **Focus.** Focus moves to each step's heading as it opens, and focus styles are visible.
- **Charts.** The forecast chart has an SVG `<title>` and `<desc>` that summarise it, plus a
  full data table.
- **Contrast.** AQI badge text colour is computed to meet ≥ 4.5:1 contrast for every band.
- **Display.** 44 px touch targets, light and dark themes, and a print stylesheet. Every text
  colour in both themes was checked at ≥ 4.5:1.
- **Motion.** Small animations only: sections rise into view, the compass needle settles once,
  and the AQI ring fills. They all switch off with `prefers-reduced-motion`.
- **Language.** The language picker sits beside the steps, so it can change on any step; a plan
  on screen is rewritten in the new language. Choosing a place in India, by your current
  location or by search, sets it to the language spoken in that state (Tamil in Tamil Nadu,
  Bengali in West Bengal, and so on). Plans come in 11 languages with correct `lang` and
  `dir` (Urdu is right-to-left), and
  **read aloud in every one of them**. The app uses the browser's own voice when it has one for
  the plan's language. When it hasn't (desktop Chrome has no Tamil voice, for one), the server
  reads it with Gemini's speech model (`gemini-3.8-flash-tts`), which sends the plan text to
  Google as the plan request already did. If Gemini fails, runs out of quota or has no key,
  [eSpeak NG](https://github.com/espeak-ng/espeak-ng), a free offline speech engine, reads it
  instead. The page fetches the first part (a sentence or two, up to 200 characters) as soon as
  the plan appears, so Read aloud starts at once. Each later part is fetched while the one
  before plays, and is at most twice as long as that one (and at most 1,500 characters), so it
  is ready about when that one ends.

## Run it

Requires Python 3.12+. Node 20+ is only needed for the frontend unit tests.

```bash
git clone https://github.com/ELARION12/airsathi.git && cd airsathi
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # optional: add ANTHROPIC_API_KEY or GEMINI_API_KEY
uvicorn app.main:app --reload
# open http://localhost:8000
```

Without an API key everything works except the AI-written text. The plan then comes from the
built-in rules engine, and the footer shows which mode is active.

With Docker:

```bash
docker build -t aircompass .
docker run --rm -p 8000:8000 --env-file .env aircompass
```

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `LLM_PROVIDER` | `auto` | `auto` (Claude, then Gemini, then rules), `anthropic`, `gemini` or `none` |
| `ANTHROPIC_API_KEY` | none | Enables Claude |
| `ANTHROPIC_MODEL` / `ANTHROPIC_EFFORT` | `claude-opus-5-5` / `low` | Claude model and effort level |
| `GEMINI_API_KEY` (or `GOOGLE_API_KEY`) | none | Enables Gemini |
| `GEMINI_MODEL` / `GEMINI_FALLBACK_MODEL` | `gemini-3.5-flash-lite` / `gemini-3.1-flash-lite` | Gemini model, and the backup tried once if it fails (blank turns the backup off) |
| `ENVIRONMENT` | `development` | `production` enables HSTS |
| `ALLOWED_HOSTS` | `*` | Comma-separated Host header allow-list |
| `RATE_LIMIT_PER_MINUTE` / `GENAI_RATE_LIMIT_PER_MINUTE` | `60` / `8` | Per-client request budgets |
| `MAX_BODY_BYTES` | `16384` | Request body cap |
| `AIR_CACHE_TTL_SECONDS` / `GEOCODE_CACHE_TTL_SECONDS` / `PLAN_CACHE_TTL_SECONDS` | `900` / `86400` / `1800` | Cache lifetimes |
| `HTTP_TIMEOUT_SECONDS` / `LLM_TIMEOUT_SECONDS` | `10` / `60` | Upstream timeouts |
| `FORWARDED_ALLOW_IPS` (container) | `127.0.0.1` | Proxies trusted for `X-Forwarded-For`; set this to your load balancer so rate limits are per visitor |

## API

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/health` | Status, version and active GenAI provider |
| `GET` | `/api/geocode?q=Chengalpattu` | Place search: states, districts, sub-districts, cities, towns, villages |
| `GET` | `/api/reverse?latitude=12.925&longitude=80.099` | Names the area around a point (neighbourhood, sub-district, district, state) |
| `GET` | `/api/air?latitude=28.65&longitude=77.23&name=Delhi&country_code=IN` | Air report: AQI, NAQI, pollutants, 24 h forecast, clean and peak windows |
| `POST` | `/api/plan` | `{location, profile, language}` → plan, impact report, air report and disclaimer |
| `POST` | `/api/ask` | `{location, question, profile?, language?, history?}` → answer |
| `POST` | `/api/speech` | `{text, language}` → the text read aloud (WAV), for browsers with no voice for that language |
| `GET` | `/api/assumptions` | Every model constant, its unit and its source |
| `GET` | `/api/openapi.json` | OpenAPI 3 schema |

## Project layout

```text
app/
├── main.py              # FastAPI app factory, routes, error handlers
├── config.py            # typed settings (env / .env)
├── schemas.py           # API + LLM contracts (Pydantic)
├── security.py          # CSP & headers, body limit, rate limiting (pure ASGI)
├── textutil.py          # sanitising and clipping text
├── domain/              # pure logic with no I/O
│   ├── aqi.py           #   US AQI, India NAQI, cigarette equivalence
│   ├── windows.py       #   cleanest / smoggiest forecast windows
│   ├── report.py        #   upstream snapshot → AirReport
│   ├── factors.py       #   every model constant, with sources
│   ├── impact.py        #   exposure + CO₂ model, per-action impact
│   └── rules_plan.py    #   deterministic plan and answers
├── services/            # I/O and orchestration
│   ├── air_quality.py   #   Open-Meteo air quality (cached)
│   ├── geocoding.py     #   place search + reverse lookup (Nominatim, Open-Meteo, Photon; cached)
│   ├── cache.py         #   TTL + LRU cache with in-flight de-duplication
│   ├── llm.py           #   Claude / Gemini adapters, provider selection
│   ├── prompts.py       #   grounded, injection-hardened prompts
│   ├── speech.py        #   read-aloud audio: Gemini TTS, eSpeak NG backup (cached)
│   └── planner.py       #   data → impact → AI or rules plan
└── static/              # accessible single-page UI (no build step)
tests/                   # pytest suite + tests/js (node:test)
```

## Limitations and next steps

- **Data resolution.** Forecasts come from CAMS models on a roughly 10–40 km grid, not
  street-level sensors. A next step is blending in CPCB station data where it is available.
- **Estimates, not measurements.** Impact figures are averages for an adult in the household,
  not personal measurements, and not medical advice.
- **Single process.** Caches and rate limits live in memory, per process. Run several instances
  behind Redis to scale out.
- **English fallback.** The rules-engine fallback is English-only, and the UI says so when the
  AI translation is unavailable.
- **Device location.** Precision depends on the device. Phones with GPS place you within
  metres; desktops use Wi-Fi or IP and can be kilometres off. The app reports the precision and
  warns when it is rough, so people can search instead.
- **Place-search capacity.** The public Nominatim server allows about one request a second, and
  Photon's public server asks for fair use. A busy deployment should run its own Nominatim and
  Photon or use a commercial geocoder.
- **Names no map knows.** Close spellings can only come from names the services know.
  *Chengalpet*, an everyday name for Chengalpattu, is in none of them, so it suggests Chintalpet
  in Telangana instead (the page says nothing is spelled exactly that). Searching *Chengalpattu*
  works. Adding `alt_name=Chengalpet` to Chengalpattu in OpenStreetMap would fix it for everyone.
- **Read-aloud voices.** Browsers often lack Indian voices: in a live check, Chrome on a Linux
  desktop had only English and Hindi. The server reads those with Gemini's speech model, which
  counts against the Gemini key's quota. When that runs out, eSpeak NG reads instead (the Docker
  image has it), and it sounds robotic.

## Credits and licence

Air quality data comes from [Open-Meteo](https://open-meteo.com/) (CC BY 4.0) and is based on
Copernicus Atmosphere Monitoring Service forecasts. Place names are © [OpenStreetMap
contributors](https://www.openstreetmap.org/copyright) (ODbL), via Nominatim and komoot's
[Photon](https://photon.komoot.io/), and from
[GeoNames](https://www.geonames.org/) (CC BY 4.0), via Open-Meteo. Speech comes from [eSpeak
NG](https://github.com/espeak-ng/espeak-ng) (GPL-3.0), run as a separate program. The code is
released under the [MIT licence](LICENSE).
