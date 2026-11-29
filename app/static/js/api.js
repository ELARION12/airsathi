// Thin, typed-by-convention client for the AirCompass JSON API.
import { errorMessage, locationPayload } from "./format.js";

const DEFAULT_TIMEOUT_MS = 20_000;
const GENAI_TIMEOUT_MS = 90_000;

export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function request(path, { method = "GET", body, timeout = DEFAULT_TIMEOUT_MS, as = "json" } = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeout);
  try {
    const response = await fetch(path, {
      method,
      headers: body === undefined
        ? { Accept: "application/json" }
        : { Accept: "application/json", "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: controller.signal,
      credentials: "same-origin",
    });
    if (as === "blob" && response.ok) return await response.blob();
    const data = await response.json().catch(() => null);
    if (!response.ok) throw new ApiError(errorMessage(response.status, data), response.status);
    return data;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    if (error?.name === "AbortError") {
      throw new ApiError("That took too long. Please check your connection and try again.", 0);
    }
    throw new ApiError("Couldn't reach AirCompass. Please check your connection and try again.", 0);
  } finally {
    clearTimeout(timer);
  }
}

export const api = {
  health: () => request("/api/health"),
  geocode: (query) => request(`/api/geocode?${new URLSearchParams({ q: query })}`),
  reverse: ({ latitude, longitude }) => request(`/api/reverse?${new URLSearchParams({ latitude, longitude })}`),
  air: (place) => request(`/api/air?${new URLSearchParams(locationPayload(place))}`),
  plan: (payload) => request("/api/plan", { method: "POST", body: payload, timeout: GENAI_TIMEOUT_MS }),
  ask: (payload) => request("/api/ask", { method: "POST", body: payload, timeout: GENAI_TIMEOUT_MS }),
  assumptions: () => request("/api/assumptions"),
  /** WAV audio of `text`, read by the server's voice, as a Blob. */
  // Gemini can take a while to read a long part aloud.
  speech: (payload) => request("/api/speech", { method: "POST", body: payload, as: "blob", timeout: GENAI_TIMEOUT_MS }),
};
