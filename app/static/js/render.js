// DOM rendering. Untrusted text is only ever assigned via textContent (never innerHTML),
// so API or AI output can't inject markup.
import {
  aqiBand,
  forecastDescription,
  formatNumber,
  hourLabel,
  niceAxisMax,
  placeKindName,
  plainText,
  textColorFor,
  timeLabel,
  windowLabel,
} from "./format.js";

const SVG_NS = "http://www.w3.org/2000/svg";
const $ = (id) => document.getElementById(id);

export function el(tag, { className, text, attrs } = {}, children = []) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  for (const [name, value] of Object.entries(attrs ?? {})) node.setAttribute(name, String(value));
  for (const child of children) if (child) node.append(child);
  return node;
}

function svg(tag, attrs = {}, text) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, String(value));
  if (text !== undefined) node.textContent = text;
  return node;
}

export function setText(id, text) {
  $(id).textContent = text ?? "";
}

export function setStatus(id, message, tone = "info") {
  const node = $(id);
  node.textContent = message ?? "";
  node.dataset.tone = tone;
}

// ------------------------------------------------------------------ location

export function renderPlaces(places, onSelect) {
  const list = $("place-results");
  list.replaceChildren();
  for (const place of places) {
    const kind = placeKindName(place);
    const button = el("button", { className: "place-btn", attrs: { type: "button" } }, [
      el("span", { className: "place-label", text: place.label }),
      kind ? el("span", { className: "place-kind", text: kind }) : null,
    ]);
    button.addEventListener("click", () => onSelect(place));
    list.append(el("li", {}, [button]));
  }
  list.hidden = places.length === 0;
  return list.querySelector("button");
}

// ------------------------------------------------------------------ air

const POLLUTANT_NAMES = {
  pm2_5: "Fine particles (PM2.5)",
  pm10: "Coarse particles (PM10)",
  nitrogen_dioxide: "Nitrogen dioxide (NO₂)",
  ozone: "Ozone (O₃)",
  sulphur_dioxide: "Sulphur dioxide (SO₂)",
  carbon_monoxide: "Carbon monoxide (CO)",
};

function windowText(window, kind, reference) {
  const range = windowLabel(window, reference);
  return kind === "peak"
    ? `Avoid ${range}: smoggiest (AQI ${window.aqi}, ${window.label})`
    : `Best ${range}: cleanest (AQI ${window.aqi}, ${window.label})`;
}

export function renderAir(report) {
  const band = aqiBand(report.us_aqi);
  setText("air-place", report.location.name);
  setText("aqi-value", report.us_aqi);
  setText("aqi-label", report.category.label);
  const badge = $("aqi-badge");
  badge.style.setProperty("--aqi-bg", report.category.color || band.color);
  badge.style.setProperty("--aqi-fg", textColorFor(report.category.color || band.color));
  // The ring fills as the AQI rises; 300 ("hazardous" begins) and above fill it.
  badge.style.setProperty("--aqi-pct", String(Math.min(100, Math.round((report.us_aqi / 300) * 100))));
  setText("pm25-mean", `${formatNumber(report.pm2_5_24h_mean, 1)} µg/m³`);
  setText("cigarettes", `≈ ${formatNumber(report.cigarettes_per_day, 1)} cigarettes a day`);
  setText("observed", timeLabel(report.observed_at));
  const naqi = report.india_naqi;
  $("naqi-row").hidden = !naqi;
  if (naqi) setText("naqi", `${naqi.value} (${naqi.category})`);
  setText("aqi-advice", report.category.advice);
  setText("attribution", report.attribution);

  const windows = $("window-list");
  windows.replaceChildren(
    ...report.clean_windows.map((w) =>
      el("li", { className: "chip good", text: windowText(w, "clean", report.observed_at) }),
    ),
    ...(report.peak_window
      ? [el("li", { className: "chip bad", text: windowText(report.peak_window, "peak", report.observed_at) })]
      : []),
  );

  renderForecastChart($("forecast-chart"), report.next_hours);
  $("forecast-table").tBodies[0].replaceChildren(
    ...report.next_hours.map((p) =>
      el("tr", {}, [
        el("th", { text: hourLabel(p.time), attrs: { scope: "row" } }),
        el("td", { text: formatNumber(p.pm2_5, 1) }),
        el("td", { text: p.aqi }),
        el("td", { text: aqiBand(p.aqi).label }),
      ]),
    ),
  );
  $("pollutant-table").tBodies[0].replaceChildren(
    ...Object.entries(report.pollutants)
      .filter(([, value]) => value !== null)
      .map(([key, value]) =>
        el("tr", {}, [
          el("th", { text: POLLUTANT_NAMES[key] ?? key, attrs: { scope: "row" } }),
          el("td", { text: formatNumber(value, 1) }),
        ]),
      ),
  );
}

// The chart is drawn at its box's own width, so its labels keep their real size on a phone as on a
// wide screen. It is drawn again when that width changes by more than a scrollbar (its step shown,
// a phone turned); a browser without ResizeObserver keeps the first drawing, scaled to fit.
const drawnCharts = new WeakMap();
const chartResizes =
  typeof ResizeObserver === "function"
    ? new ResizeObserver((entries) => {
        for (const entry of entries) {
          const drawn = drawnCharts.get(entry.target);
          const width = Math.round(entry.contentRect.width);
          if (drawn && width > 0 && Math.abs(width - drawn.width) > 24) {
            drawForecastChart(entry.target, drawn.points, width);
          }
        }
      })
    : null;

export function renderForecastChart(container, points) {
  const style = getComputedStyle(container);
  const width = container.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
  drawForecastChart(container, points, Math.round(width));
  chartResizes?.observe(container);
}

function drawForecastChart(container, points, boxWidth) {
  container.replaceChildren();
  if (!points.length) {
    drawnCharts.delete(container);
    container.append(el("p", { text: "No forecast available." }));
    return;
  }
  drawnCharts.set(container, { points, width: Math.max(boxWidth, 0) });
  const width = boxWidth > 0 ? boxWidth : 720; // a hidden step has no width yet: drawn again once shown
  const height = Math.max(180, Math.round(width / 3));
  const pad = { top: 12, right: 8, bottom: 30, left: 40 };
  const innerW = width - pad.left - pad.right;
  const innerH = height - pad.top - pad.bottom;
  const yMax = niceAxisMax(Math.max(...points.map((p) => p.aqi)));
  const y = (value) => pad.top + innerH - (Math.min(value, yMax) / yMax) * innerH;
  const slot = innerW / points.length;
  const labelEvery = slot * 3 >= 42 ? 3 : 6; // an hour label such as "11 PM" needs about 40px

  const root = svg("svg", {
    viewBox: `0 0 ${width} ${height}`,
    role: "img",
    "aria-labelledby": "chart-svg-title chart-svg-desc",
    class: "forecast-svg",
    preserveAspectRatio: "xMidYMid meet",
  });
  root.append(svg("title", { id: "chart-svg-title" }, "Hourly AQI forecast"));
  root.append(svg("desc", { id: "chart-svg-desc" }, forecastDescription(points)));

  for (const level of [50, 100, 150, 200, 300, 400, 500].filter((v) => v <= yMax)) {
    root.append(svg("line", { x1: pad.left, x2: width - pad.right, y1: y(level), y2: y(level), class: "grid" }));
    root.append(svg("text", { x: pad.left - 6, y: y(level) + 4, class: "axis", "text-anchor": "end" }, String(level)));
  }
  points.forEach((point, index) => {
    const band = aqiBand(point.aqi);
    const x = pad.left + index * slot + slot * 0.15;
    const top = y(point.aqi);
    const bar = svg("rect", {
      x, y: top, width: slot * 0.7, height: Math.max(1, pad.top + innerH - top),
      fill: band.color, class: "bar", rx: 2,
    });
    bar.append(svg("title", {}, `${hourLabel(point.time)}: AQI ${point.aqi} (${band.label})`));
    root.append(bar);
    if (index % labelEvery === 0) {
      root.append(svg("text", { x: x + slot * 0.35, y: height - 10, class: "axis", "text-anchor": "middle" }, hourLabel(point.time)));
    }
  });
  container.append(root);
}

// ------------------------------------------------------------------ plan

function planItem(item, { showTime }) {
  const children = [];
  if (showTime && item.time) children.push(el("p", { className: "item-time", text: item.time }));
  children.push(el("h4", { className: "item-title", text: item.title }));
  children.push(el("p", { className: "item-detail", text: item.detail }));
  if (item.why) {
    children.push(el("p", { className: "item-why" }, [el("strong", { text: "Why it matters: " }), item.why]));
  }
  if (item.impact?.metric) {
    children.push(el("p", { className: "impact-badge", text: item.impact.metric }));
  }
  return el("li", { className: "plan-item" }, children);
}

function renderList(id, items, options) {
  $(id).replaceChildren(...items.map((item) => planItem(item, options)));
}

const PROVIDER_NAMES = { anthropic: "Claude", gemini: "Gemini" };

export function renderPlan(response, { requestedLanguage, rtl }) {
  const { plan, impact } = response;
  const body = $("plan-body");
  body.lang = plan.language;
  body.dir = rtl ? "rtl" : "ltr";

  setText(
    "plan-source",
    plan.source === "ai"
      ? `Written by AI (${PROVIDER_NAMES[plan.provider] ?? plan.provider}); numbers by AirCompass's model`
      : "Rule-based plan (AI unavailable); numbers by AirCompass's model",
  );
  setText("plan-headline", plan.headline);
  setText("plan-risk", plan.risk_note);
  const note = $("plan-language-note");
  note.hidden = plan.language === requestedLanguage;
  note.textContent = note.hidden ? "" : "AI translation is unavailable right now, so this plan is in English.";

  renderImpact(impact);
  renderList("routine-list", plan.daily_routine, { showTime: true });
  renderList("indoor-list", plan.indoor_hacks, { showTime: false });
  renderList("swaps-list", plan.sustainable_swaps, { showTime: false });
  setText("community-action", plan.community_action);
  $("community-calc").hidden = !(impact.co2_saved_kg_week > 0);
  renderActionsTable(impact.actions);
  setText("disclaimer", response.disclaimer);
}

function renderImpact(impact) {
  const before = impact.baseline;
  const after = impact.with_plan;
  setText("impact-before", `≈ ${formatNumber(before.cigarettes_per_day, 1)} cigarettes`);
  setText("impact-before-sub", `${formatNumber(before.daily_dose_ug)} µg of PM2.5 inhaled per adult per day`);
  setText("impact-after", `≈ ${formatNumber(after.cigarettes_per_day, 1)} cigarettes`);
  setText("impact-after-sub", `${formatNumber(impact.reduction_pct)}% less smog in your lungs`);
  if (impact.co2_saved_kg_week > 0) {
    setText("impact-co2", `−${formatNumber(impact.co2_saved_kg_week, 1)} kg CO₂/week`);
    setText("impact-co2-sub", `${formatNumber(impact.vehicle_km_avoided_week)} fewer vehicle-km of exhaust on your roads each week`);
  } else {
    setText("impact-co2", "Already low-emission");
    setText("impact-co2-sub", "Your commute adds little to the smog. Keep it up and share the habit!");
  }
  const ratio = before.daily_dose_ug > 0 ? after.daily_dose_ug / before.daily_dose_ug : 1;
  $("bar-before-fill").style.width = "100%";
  $("bar-after-fill").style.width = `${Math.max(2, Math.round(ratio * 100))}%`;
  $("dose-meter").setAttribute(
    "aria-label",
    `Daily smog dose falls from about ${formatNumber(before.cigarettes_per_day, 1)} to ` +
      `${formatNumber(after.cigarettes_per_day, 1)} cigarette equivalents, a ${formatNumber(impact.reduction_pct)}% cut.`,
  );
}

function renderActionsTable(actions) {
  $("actions-table").tBodies[0].replaceChildren(
    ...actions.map((action) =>
      el("tr", {}, [
        el("th", { text: action.title, attrs: { scope: "row" } }),
        el("td", { text: action.quantified ? `${formatNumber(action.dose_reduction_pct, 1)}%` : "Not quantified" }),
        el("td", { text: action.quantified ? formatNumber(action.cigarettes_avoided, 2) : "-" }),
        el("td", { text: action.co2_saved_kg_week > 0 ? `${formatNumber(action.co2_saved_kg_week, 1)} kg` : "-" }),
      ]),
    ),
  );
}

// ------------------------------------------------------------------ chat & methodology

export function appendChat(role, text, { lang, dir } = {}) {
  const log = $("chat-log");
  const message = el("div", { className: `chat-msg ${role}` }, [
    el("p", { className: "chat-who", text: role === "user" ? "You" : "AirCompass" }),
    el("p", { className: "chat-text", text: plainText(text), attrs: lang ? { lang, dir: dir ?? "ltr" } : {} }),
  ]);
  log.append(message);
  message.scrollIntoView({ block: "nearest" });
}

export function renderAssumptions(assumptions) {
  $("assumptions-table").tBodies[0].replaceChildren(
    ...assumptions.map((a) =>
      el("tr", {}, [
        el("th", { text: a.description, attrs: { scope: "row" } }),
        el("td", { text: `${a.value} ${a.unit}` }),
        el("td", { text: a.source }),
      ]),
    ),
  );
}
