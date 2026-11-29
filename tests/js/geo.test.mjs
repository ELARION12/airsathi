// "Use my current location" logic, driven by a fake device and hand-cranked timers.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { LocationError, accuracyText, bestPosition, locationErrorMessage, roundPoint } from "../../app/static/js/geo.js";

function fakeDevice() {
  const device = { cleared: [], options: null };
  device.watchPosition = (onPosition, onError, options) => {
    Object.assign(device, { onPosition, onError, options });
    return 7;
  };
  device.clearWatch = (id) => device.cleared.push(id);
  device.fix = (accuracy, latitude = 12.9249, longitude = 80.1) =>
    device.onPosition({ coords: { latitude, longitude, accuracy } });
  return device;
}

function fakeTimers() {
  const timers = { pending: new Map(), next: 1 };
  timers.setTimeout = (callback, ms) => {
    timers.pending.set(timers.next, { callback, ms });
    return timers.next++;
  };
  timers.clearTimeout = (id) => timers.pending.delete(id);
  timers.fire = () => {
    const [id, { callback }] = [...timers.pending][0];
    timers.pending.delete(id);
    callback();
  };
  return timers;
}

describe("bestPosition", () => {
  it("asks for a fresh, high-accuracy fix and stops at a precise one", async () => {
    const device = fakeDevice();
    const timers = fakeTimers();
    const found = bestPosition(device, { timers });
    assert.deepEqual(device.options, { enableHighAccuracy: true, maximumAge: 0 });
    device.fix(30);
    assert.deepEqual(await found, { latitude: 12.9249, longitude: 80.1, accuracy: 30 });
    assert.deepEqual(device.cleared, [7]);
    assert.equal(timers.pending.size, 0);
  });

  it("keeps the best of several rough fixes until the wait is over", async () => {
    const device = fakeDevice();
    const timers = fakeTimers();
    const found = bestPosition(device, { timers, improveMs: 4000 });
    device.fix(1500, 1, 1);
    assert.equal([...timers.pending.values()][0].ms, 4000); // the first fix starts a short wait
    device.fix(400, 2, 2);
    device.fix(900, 3, 3); // worse: ignored
    timers.fire();
    assert.deepEqual(await found, { latitude: 2, longitude: 2, accuracy: 400 });
    assert.deepEqual(device.cleared, [7]);
  });

  it("times out when no position arrives", async () => {
    const device = fakeDevice();
    const timers = fakeTimers();
    const found = bestPosition(device, { timers });
    timers.fire();
    await assert.rejects(found, (error) => error instanceof LocationError && error.code === 3);
  });

  it("stops at once when permission is denied", async () => {
    const device = fakeDevice();
    const found = bestPosition(device, { timers: fakeTimers() });
    device.onError({ code: 1, message: "User denied Geolocation" });
    await assert.rejects(found, (error) => error.code === 1);
    assert.deepEqual(device.cleared, [7]);
  });

  it("ignores a later glitch once it has a position", async () => {
    const device = fakeDevice();
    const timers = fakeTimers();
    const found = bestPosition(device, { timers });
    device.fix(800);
    device.onError({ code: 2 });
    timers.fire();
    assert.equal((await found).accuracy, 800);
  });
});

describe("location wording", () => {
  it("describes accuracy in metres or kilometres", () => {
    assert.equal(accuracyText(33), "within about 35 m");
    assert.equal(accuracyText(2), "within about 5 m");
    assert.equal(accuracyText(1430), "within about 1.4 km");
    assert.equal(accuracyText(25000), "within about 25 km");
    assert.equal(accuracyText(undefined), "");
  });

  it("explains each kind of failure", () => {
    assert.match(locationErrorMessage({ code: 1 }), /blocked/);
    assert.match(locationErrorMessage({ code: 3 }), /too long/);
    assert.match(locationErrorMessage(new Error("x")), /location services/);
  });

  it("rounds points to about 100 m", () => {
    assert.deepEqual(roundPoint({ latitude: 12.92491, longitude: 80.09912 }), { latitude: 12.925, longitude: 80.099 });
  });
});
