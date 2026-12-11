// Tests for the console's pure helpers (web/lib.js). Run: node --test tests/js/*.test.mjs
// No packages: Node's own test runner.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { test } from "node:test";

const lib = createRequire(import.meta.url)("../../web/lib.js");

test("offsetLatLon moves the right distance in the right direction", () => {
  const [lat, lon] = [42.1, -72.56];
  const [nLat, nLon] = lib.offsetLatLon(lat, lon, 0, 1000);
  assert.ok(Math.abs((nLat - lat) * 111320 - 1000) < 1e-6);
  assert.equal(nLon, lon);
  const [eLat, eLon] = lib.offsetLatLon(lat, lon, 90, 1000);
  assert.ok(Math.abs(eLat - lat) < 1e-12);
  assert.ok(Math.abs((eLon - lon) * 111320 * Math.cos(lib.rad(lat)) - 1000) < 1e-6);
});

test("niceRange covers the values in round steps and never dips below zero for positive data", () => {
  const [lo, hi, ticks] = lib.niceRange([3, 47], 1);
  assert.ok(lo <= 3 && hi >= 47);
  assert.equal(lo, 0);
  const step = ticks[1] - ticks[0];
  assert.ok([1, 2, 5, 10, 20, 50].includes(step));
  assert.equal(ticks[0], lo);
  assert.equal(ticks.at(-1), hi);
  assert.deepEqual(lib.niceRange([], 10), [0, 10, [0, 10]]);
  const [flatLo, flatHi] = lib.niceRange([5, 5], 4);  // a flat line still gets minSpan
  assert.ok(flatHi - flatLo >= 4);
});

test("data block slots sit on four sides of the symbol and overlap is detected", () => {
  const p = { x: 100, y: 100 }, b = { w: 50, h: 20 };
  const ne = lib.slotRect(p, 0, b), sw = lib.slotRect(p, 3, b);
  assert.ok(ne.x > p.x && ne.y + ne.h < p.y);
  assert.ok(sw.x + sw.w < p.x && sw.y > p.y);
  assert.ok(!lib.overlaps(ne, sw));
  assert.ok(lib.overlaps(ne, { x: ne.x + 10, y: ne.y + 5, w: 5, h: 5 }));
  assert.ok(!lib.overlaps(ne, { x: ne.x + ne.w, y: ne.y, w: 5, h: 5 }));  // touching is not overlapping
});

test("formatting", () => {
  assert.equal(lib.bearingText(5.4), "005°");
  assert.equal(lib.bearingText(359.6), "000°");
  assert.equal(lib.fmtDur(42_000), "42 s");
  assert.equal(lib.fmtDur(125_000), "2 min 5 s");
});

test("spoof episodes: cleared, still open, and gone", () => {
  const alerts = [
    { kind: "spoof_suspected", track_id: "A", ts: 100 },
    { kind: "cleared", track_id: "A", ts: 160 },
    { kind: "spoof_suspected", track_id: "B", ts: 120 },
    { kind: "spoof_suspected", track_id: "C", ts: 130 },
    { kind: "geofence", track_id: "B", ts: 125 },
    { kind: "spoof_suspected", track_id: null, ts: 140 },  // no track: no bar
  ];
  const tracks = { A: { suspect: false, name: "TSR1" }, B: { suspect: true, name: "TSR2" } };
  const eps = lib.spoofEpisodes(alerts, 200, (id) => tracks[id] || null);
  const by = Object.fromEntries(eps.map((e) => [e.a.track_id, e]));
  assert.equal(eps.length, 3);
  assert.deepEqual([by.A.end, by.A.open, by.A.name], [160, false, "TSR1"]);  // cleared
  assert.deepEqual([by.B.end, by.B.open], [200, true]);                        // still flagged: up to now
  assert.deepEqual([by.C.end, by.C.open, by.C.name], [null, false, "C"]);      // track gone
});
