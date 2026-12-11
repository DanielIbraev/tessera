// Tessera console: the pure helpers (math, layout, formatting, the timeline's spoof
// episodes). No page, no map engine, no shared state, so tests/js/lib.test.mjs can test
// them in Node. Loaded before app.js, which uses them as globals.
"use strict";

const rad = (d) => (d * Math.PI) / 180;

// Move from (lat, lon) by `meters` toward compass `bearingDeg` (flat-earth: fine for the
// few kilometres the console draws).
function offsetLatLon(lat, lon, bearingDeg, meters) {
  const b = rad(bearingDeg);
  return [lat + (meters * Math.cos(b)) / 111320, lon + (meters * Math.sin(b)) / (111320 * Math.cos(rad(lat)))];
}

// A chart's axis: [low, high, ticks] covering the values in 2 to 3 round steps, at least
// minSpan wide. Never below zero for values that can't be.
function niceRange(values, minSpan) {
  if (!values.length) return [0, minSpan, [0, minSpan]];
  const vmin = Math.min(...values);
  let lo = vmin, hi = Math.max(...values);
  if (hi - lo < minSpan) { const mid = (lo + hi) / 2; lo = mid - minSpan / 2; hi = mid + minSpan / 2; }
  const raw = (hi - lo) / 2;
  const p = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map((m) => m * p).find((x) => x >= raw);
  lo = Math.floor(lo / step) * step;
  hi = Math.ceil(hi / step) * step;
  if (lo < 0 && vmin >= 0) lo = 0;
  const ticks = [];
  for (let v = lo; v <= hi + step / 2; v += step) ticks.push(Math.round(v / step) * step);
  return [lo, hi, ticks];
}

// Data blocks: each label takes one of four corners around its symbol.
const SLOTS = [[1, -1], [1, 1], [-1, -1], [-1, 1]];  // NE, SE, NW, SW of the symbol
function slotRect(p, s, b) {
  const [sx, sy] = SLOTS[s];
  return { x: sx > 0 ? p.x + 16 : p.x - 16 - b.w, y: sy < 0 ? p.y - 12 - b.h : p.y + 12, w: b.w, h: b.h };
}
const overlaps = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

const bearingText = (deg) => `${String(Math.round(deg) % 360).padStart(3, "0")}°`;
const fmtDur = (ms) => {
  const s = Math.round(ms / 1000);
  return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${s % 60} s`;
};

// The timeline's spoof bars: one per "spoof suspected" alert, from when the track was
// flagged until it was cleared, or up to now while it still is. trackInfo(id) gives
// {suspect, name} for a track still on screen, or null for one that has gone.
function spoofEpisodes(alerts, now, trackInfo) {
  const eps = [];
  const sorted = [...alerts].sort((a, b) => a.ts - b.ts);
  for (const a of sorted) {
    if (a.kind !== "spoof_suspected" || !a.track_id) continue;  // a bar needs its track
    const clear = sorted.find((c) => c.kind === "cleared" && c.track_id === a.track_id && c.ts > a.ts);
    const t = trackInfo(a.track_id);
    const open = !clear && !!t && t.suspect;
    eps.push({ a, end: clear ? clear.ts : open ? now : null, open, name: t ? t.name : a.track_id });
  }
  return eps;
}

if (typeof module !== "undefined") {
  module.exports = { rad, offsetLatLon, niceRange, SLOTS, slotRect, overlaps, bearingText, fmtDur, spoofEpisodes };
}
