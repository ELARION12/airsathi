// "Use my current location": ask the device for a fresh, high-accuracy fix and keep the best one.
// Browsers often answer first with a rough or cached position (Wi-Fi or IP based) and refine it
// over the next seconds, so we watch for a few seconds instead of taking the first answer.

export const GOOD_ENOUGH_METERS = 50; // stop as soon as a fix is this precise
export const ROUGH_METERS = 2_000; // beyond this, warn that the area may be wrong
const FIRST_FIX_MS = 15_000; // give up if no position arrives at all in this time
const IMPROVE_MS = 4_000; // after the first fix, wait this long for a better one

export class LocationError extends Error {
  constructor(code, message) {
    super(message);
    this.name = "LocationError";
    this.code = code; // the GeolocationPositionError codes: 1 denied, 2 unavailable, 3 timeout
  }
}

/**
 * Resolve with the most accurate position seen, as a plain {latitude, longitude, accuracy}.
 * `timers` lets tests drive time by hand.
 */
export function bestPosition(
  geolocation,
  { goodEnough = GOOD_ENOUGH_METERS, firstFixMs = FIRST_FIX_MS, improveMs = IMPROVE_MS, timers = globalThis } = {},
) {
  return new Promise((resolve, reject) => {
    let best = null;
    let watchId = null;
    let timer = null;
    let settled = false;

    const finish = (error) => {
      if (settled) return;
      settled = true;
      timers.clearTimeout(timer);
      if (watchId !== null) geolocation.clearWatch(watchId);
      if (best) resolve(best);
      else reject(error);
    };
    const wait = (ms) => {
      timers.clearTimeout(timer);
      timer = timers.setTimeout(() => finish(new LocationError(3, "timeout")), ms);
    };

    const onPosition = ({ coords }) => {
      const fix = { latitude: coords.latitude, longitude: coords.longitude, accuracy: coords.accuracy };
      const first = best === null;
      if (first || fix.accuracy < best.accuracy) best = fix;
      if (best.accuracy <= goodEnough) finish();
      else if (first) wait(improveMs);
    };
    const onError = (error) => {
      // A denied permission ends the search; other errors only matter if nothing came yet.
      if (error?.code === 1 || best === null) finish(new LocationError(error?.code ?? 2, error?.message ?? ""));
    };

    wait(firstFixMs);
    watchId = geolocation.watchPosition(onPosition, onError, { enableHighAccuracy: true, maximumAge: 0 });
  });
}

/** "within about 35 m" / "within about 1.4 km". */
export function accuracyText(meters) {
  const value = Number(meters);
  if (!Number.isFinite(value) || value <= 0) return "";
  if (value < 1000) return `within about ${Math.max(5, Math.round(value / 5) * 5)} m`;
  const km = value / 1000;
  return `within about ${km < 10 ? km.toFixed(1) : Math.round(km)} km`;
}

export function locationErrorMessage(error) {
  switch (error?.code) {
    case 1:
      return "Location access is blocked for this site. Allow it in your browser's site settings, or search for your area instead.";
    case 3:
      return "Finding your location took too long. Try again (near a window helps), or search for your area instead.";
    default:
      return "Your device couldn't work out where you are. Check that location services are on, or search for your area instead.";
  }
}

/** Round to 3 decimals (about 100 m): enough to name the neighbourhood, and more private. */
export function roundPoint({ latitude, longitude }) {
  return { latitude: Number(latitude.toFixed(3)), longitude: Number(longitude.toFixed(3)) };
}
