// Tessera console: the server's picture on a CesiumJS globe, with a track table (left),
// an inspector for whatever is selected (right) and an event timeline (bottom).
// The server sends {"type": "site"} once, then {"type": "snapshot"} twice a second.
// Every element reads from a snapshot or does something when used (docs/interface.md).
"use strict";

const COLOR = {
  trusted: "#42d6c2", checking: "#f2b33d", suspect: "#ff4d4d", noid: "#8d99a6",
  sensor: "#6ea8fe", zone: "#c792ea", intake: "#ff8a3d", ink: "#e9eef2", bg: "#07090b",
};
// One monospace for everything that is data, in the panels and on the map alike. Read
// from the stylesheet so the two can't drift apart; the system sans is only for sentences.
const MONO = getComputedStyle(document.documentElement).getPropertyValue("--mono").trim() || "monospace";
const mapFont = (px, weight = "") => `${weight ? weight + " " : ""}${px}px ${MONO}`;
const REDUCED_MOTION = matchMedia("(prefers-reduced-motion: reduce)");  // the effects below skip themselves
const STATUS = { suspect: "Spoof suspected", checking: "Checking", trusted: "Trusted", noid: "No ID" };
const FILTERS = [
  ["all", "All"], ["suspect", "Suspect"], ["checking", "Checking"],
  ["trusted", "Trusted"], ["noid", "No ID"], ["zone", "In zone"],
];
const CHECKS = [
  ["signal_strength", "Signal", "Is the signal as strong as the claimed distance predicts?"],
  ["kinematics", "Movement", "Does it move like a real aircraft can?"],
  ["altitude", "Altitude", "Do its two altitude readings agree the way other planes' do?"],
  ["camera", "Camera", "Does the camera see it where it says it is?"],
];
// The plain-English reason shown when a check is what pulls a track's trust down.
const CHECK_REASON = {
  signal_strength: "its signal is far louder or weaker than an aircraft that far away should be, as if it were broadcast from somewhere else",
  kinematics: "its reported positions jump in ways a real aircraft can't fly",
  altitude: "its two altitude readings disagree far more than other aircraft's around it",
  camera: "the camera looked where it claims to be and saw nothing there",
};
const EVENT_KINDS = [["spoof_suspected", "Spoof"], ["cleared", "Cleared"], ["geofence", "Zone"], ["unidentified", "Unknown"],
  ["intake", "Intake"]];
const EVENT_COLOR = { spoof_suspected: COLOR.suspect, cleared: COLOR.trusted, geofence: COLOR.zone, unidentified: COLOR.checking,
  intake: COLOR.intake };
const LAYERS = [
  ["trails", "Trails", "Where each track was over the last 60 s"],
  ["leaders", "Heading lines", "Where each aircraft will be in 60 s"],
  ["labels", "Labels", "Full data block on tracks that need attention, callsign only on trusted ones"],
  ["rings", "Range and bearing rings", "Distance and compass bearing from the site"],
  ["reach", "Observed coverage", "How far each receiver has actually heard reports, by direction"],
  ["coverage", "Camera view", "Field of view, and what the camera sees right now"],
  ["zones", "Zones", "Geofences from the site config"],
];
// Only offered with a Cesium ion token, and off by default: Google's photorealistic 3D
// tiles look like the real campus but are heavy and count against the ion account's quota.
const PHOTOREAL_LAYER = ["photoreal", "Photoreal 3D", "Google's photorealistic 3D city model instead of the flat basemap"];
const SENSOR_TYPES = { adsb: "ADS-B receiver", camera: "AI camera", remoteid: "Remote ID scanner", acoustic: "Microphone" };
const SQUAWKS = { 7500: "hijack", 7600: "radio failure", 7700: "emergency" };
const TIMELINE_MS = 15 * 60 * 1000;
const HISTORY_MS = 5 * 60 * 1000;
const UNITS = {
  aviation: {
    alt: (m) => [m * 3.28084, "ft", 0], spd: (v) => [v * 1.943844, "kt", 0],
    rng: (m) => [m / 1852, "nm", 1], vs: (v) => [v * 196.8504, "ft/min", 0],
    rings: [2, 5, 10, 20].map((n) => [n * 1852, `${n} nm`]),
  },
  metric: {
    alt: (m) => [m, "m", 0], spd: (v) => [v * 3.6, "km/h", 0],
    rng: (m) => [m / 1000, "km", 1], vs: (v) => [v, "m/s", 1],
    rings: [5, 10, 20, 40].map((n) => [n * 1000, `${n} km`]),
  },
};

const S = {
  viewer: null, cfg: null, site: null, cameraSensor: null, cameras: {}, groundHeight: 0, wifiEnts: [], heardEnts: [],
  everHidden: new Set(),  // tracks masked out since privacy mode went on (their alerts stay hidden)
  snap: null, wall: 0, clockRate: 1, playback: null,
  tracks: new Map(),      // id -> map record {data, entity, mark, trail, leader, drop, ...}
  rays: [], ringEnts: [], zoneEnts: [], coverageEnts: [],
  sel: null,              // {kind: "track" | "sensor", id}
  hover: null, follow: false,
  filter: "all", sort: { key: "threat", asc: false }, query: "", visible: [],
  units: localStorage.getItem("tessera.units") || "aviation",
  layers: Object.assign(Object.fromEntries(LAYERS.map(([k]) => [k, true])), { photoreal: false },
    JSON.parse(localStorage.getItem("tessera.layers") || "{}")),
  answerKey: null, truth: false,
  history: null, historyFor: null, historyAt: 0,
  chartHover: {},         // chart key -> time under the mouse, so it survives re-renders
  privacy: false, masks: [], buildings: null, photoreal: null,
  fusionHist: [], fusionAt: null,
  picHist: [], tlScale: null, tlMouse: null,  // event timeline: picture history and hover   // fusion time of each update, for the top-bar sparkline
  flat: false,            // true in the 2D map and while morphing into it
  scopeIdx: +(localStorage.getItem("tessera.scope") || 3),  // which range ring the scope reaches
  reachKey: "", reachEnts: [], selEnts: null,
};

// ---------- small helpers ----------
const $ = (id) => document.getElementById(id);
function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = text;  // never innerHTML: feed data is untrusted
  return e;
}
function svg(tag, attrs = {}, ...kids) {
  const e = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  e.append(...kids);
  return e;
}
const fmtNum = (v, digits = 0) => v.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
function fmt(kind, v, signed = false) {
  if (v === null || v === undefined || Number.isNaN(v)) return "-";
  let [x, unit, digits] = UNITS[S.units][kind](v);
  if (Math.abs(x) < 0.5 * 10 ** -digits) x = 0;  // no "-0"
  return `${signed && x > 0 ? "+" : ""}${fmtNum(x, digits)} ${unit}`;
}
const unitOf = (kind) => UNITS[S.units][kind](0)[1];
const fmtPct = (p) => (p < 0.01 ? "<1%" : p > 0.99 ? ">99%" : `${Math.round(p * 100)}%`);
const fmtTime = (ms) => new Date(ms).toISOString().slice(11, 19);
const name = (t) => t.callsign || (t.icao ? t.icao.toUpperCase() : t.id);
const cardinal = (deg) => ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][Math.round(deg / 45) % 8];
const is2D = () => S.viewer.scene.mode === Cesium.SceneMode.SCENE2D;
const selected = (kind, id) => !!S.sel && S.sel.kind === kind && S.sel.id === id;

function status(t) {
  if (!t.trust) return "noid";
  const p = t.trust.p_genuine;
  if (t.trust.alert || p < 0.1) return "suspect";
  if (p < 0.9) return "checking";
  return "trusted";
}
function truthOf(t) {
  if (!S.truth || !S.answerKey || !t.icao) return null;
  return S.answerKey[t.icao] ? { fake: true, kind: S.answerKey[t.icao].kind.replace(/_/g, " ") } : { fake: false };
}

// Status glyphs: shape and color both carry the status, so it never rests on color alone.
function glyph(key, size = 12, drone = false) {
  const g = svg("svg", { class: `glyph g-${key}`, viewBox: "0 0 16 16", width: size, height: size, "aria-hidden": "true" });
  if (drone) {  // a quadcopter seen from above, inside the same status frames
    const framed = key === "suspect" || key === "noid";
    if (key === "suspect") g.append(svg("path", { d: "M8 .8 15.2 8 8 15.2 .8 8Z", fill: "none", stroke: "currentColor", "stroke-width": 1.3 }));
    if (key === "noid") g.append(svg("circle", { cx: 8, cy: 8, r: 7, fill: "none", stroke: "currentColor", "stroke-width": 1.3 }));
    const k = framed ? 2.6 : 4.2;
    g.append(svg("path", { d: `M${8 - k} ${8 - k} ${8 + k} ${8 + k}M${8 + k} ${8 - k} ${8 - k} ${8 + k}`, stroke: "currentColor", "stroke-width": 1.3 }));
    for (const [dx, dy] of [[-k, -k], [k, -k], [k, k], [-k, k]]) {
      g.append(svg("circle", { cx: 8 + dx, cy: 8 + dy, r: framed ? 1.4 : 2.1, "stroke-width": 1,
        fill: key === "checking" ? "none" : "currentColor", stroke: "currentColor" }));
    }
    return g;
  }
  const chevron = "M8 1.5 13.5 14 8 11 2.5 14Z";
  if (key === "trusted") g.append(svg("path", { d: chevron, fill: "currentColor" }));
  else if (key === "checking") g.append(svg("path", { d: chevron, fill: "none", stroke: "currentColor", "stroke-width": 1.5 }));
  else if (key === "suspect") {
    g.append(svg("path", { d: "M8 .8 15.2 8 8 15.2 .8 8Z", fill: "none", stroke: "currentColor", "stroke-width": 1.3 }),
      svg("path", { d: "M8 4.3 11 11.4 8 9.8 5 11.4Z", fill: "currentColor" }));
  } else if (key === "sensor") {
    g.append(svg("rect", { x: 3, y: 3, width: 10, height: 10, fill: "none", stroke: COLOR.sensor, "stroke-width": 1.5 }));
  } else {
    g.append(svg("circle", { cx: 8, cy: 8, r: 6, fill: "none", stroke: "currentColor", "stroke-width": 1.3 }),
      svg("path", { d: "M8 4.5 10.5 11 8 9.6 5.5 11Z", fill: "currentColor" }));
  }
  return g;
}

// Map symbols: a heading chevron per status, plus a frame that doesn't turn with the
// aircraft (diamond = suspect, circle = no ID, corner brackets = selected).
const ICONS = {};
function dataUri(body) {
  return "data:image/svg+xml;utf8," + encodeURIComponent(
    `<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="0 0 64 64">${body}</svg>`);
}
function planeIcon(key) {
  if (ICONS[key]) return ICONS[key];
  const d = "M32 5 L53 57 L32 45 L11 57 Z";
  const body = key === "checking"
    ? `<path d="${d}" fill="${COLOR.bg}" fill-opacity=".6" stroke="${COLOR[key]}" stroke-width="5" stroke-linejoin="round"/>`
    : `<path d="${d}" fill="${COLOR[key]}" stroke="${COLOR.bg}" stroke-width="3" stroke-linejoin="round"/>`;
  return (ICONS[key] = dataUri(body));
}
function droneIcon(key) {
  const id = `drone:${key}`;
  if (ICONS[id]) return ICONS[id];
  const c = COLOR[key], solid = key !== "checking";
  const rotors = [[16, 16], [48, 16], [48, 48], [16, 48]].map(([x, y]) =>
    `<circle cx="${x}" cy="${y}" r="9" fill="${solid ? c : COLOR.bg}" stroke="${solid ? COLOR.bg : c}" stroke-width="${solid ? 3 : 5}"/>`).join("");
  return (ICONS[id] = dataUri(`<path d="M16 16 48 48M48 16 16 48" stroke="${c}" stroke-width="6"/>${rotors}`));
}
function markIcon(frame, sel) {
  const key = `mark:${frame}:${sel}`;
  if (ICONS[key]) return ICONS[key];
  let body = "";
  if (frame === "suspect") body += `<path d="M32 2 62 32 32 62 2 32Z" fill="none" stroke="${COLOR.suspect}" stroke-width="3"/>`;
  if (frame === "noid") body += `<circle cx="32" cy="32" r="27" fill="none" stroke="${COLOR.noid}" stroke-width="3"/>`;
  if (sel) body += `<path d="M4 18V4h14M46 4h14v14M60 46v14H46M18 60H4V46" fill="none" stroke="${COLOR.ink}" stroke-width="3.5"/>`;
  return (ICONS[key] = dataUri(body || "<g/>"));
}

// Range (m) and bearing (deg) from the site to a point. Flat earth, fine within 100 km.
function fromSite(lat, lon) {
  const o = S.site.origin;
  const north = (lat - o.lat) * 111320, east = (lon - o.lon) * 111320 * Math.cos(rad(o.lat));
  return [Math.hypot(east, north), (Cesium.Math.toDegrees(Math.atan2(east, north)) + 360) % 360];
}
// Privacy mode hides aircraft near sensitive places (the project rule for posts).
function maskedOut(t) {
  if (!S.privacy) return false;
  return S.masks.some((m) => Math.hypot((t.lat - m.lat) * 111320,
    (t.lon - m.lon) * 111320 * Math.cos(rad(m.lat))) < m.radius_m);
}
const shownTracks = () => (S.snap ? S.snap.tracks.filter((t) => !maskedOut(t)) : []);

// An element's size, remembered. Reading clientWidth right after changing the page makes
// the browser lay out the whole page again on the spot; the panels used to do that five
// times per snapshot. A ResizeObserver hands over new sizes (after its own layout pass),
// so drawing never has to ask.
const SIZES = new WeakMap();
const sizeWatch = new ResizeObserver((entries) => {
  let changed = false;
  for (const e of entries) {
    const old = SIZES.get(e.target), now = [e.target.clientWidth, e.target.clientHeight];
    if (!old || old[0] !== now[0] || old[1] !== now[1]) changed = true;
    SIZES.set(e.target, now);
  }
  if (changed && S.snap) schedulePanels();  // redraw at the new size
});
function boxSize(el) {
  let s = SIZES.get(el);
  if (!s) {
    s = [el.clientWidth, el.clientHeight];  // the first time only
    SIZES.set(el, s);
    sizeWatch.observe(el);
  }
  return s;
}

// ---------- start ----------
// ---------- site: home, or a simulation somewhere else ----------
// The home site (Springfield College) is the server's own: live sensors once the
// hardware is up. Anyone can also simulate at another place: /?sim=lat,lon,ground&name=
// starts a simulation there on the server (POST /api/sim), and every request after that
// carries its session id. The link can be shared.
const SIM_AT = (() => {
  const q = new URLSearchParams(location.search), at = q.get("sim");
  if (!at) return null;
  const [lat, lon, ground] = at.split(",").map(Number);
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) return null;
  return { lat, lon, ground: Number.isFinite(ground) ? ground : null, name: (q.get("name") || "").slice(0, 80) };
})();
const api = (path) => S.session ? `${path}${path.includes("?") ? "&" : "?"}session=${encodeURIComponent(S.session)}` : path;

// Ground height above the ellipsoid from the map's terrain (0 without terrain), so
// drones fly above the ground in the mountains too.
async function terrainHeightAt(lat, lon) {
  const tp = S.viewer.terrainProvider;
  if (!tp || tp instanceof Cesium.EllipsoidTerrainProvider) return 0;
  try {
    const [c] = await Promise.race([Cesium.sampleTerrainMostDetailed(tp, [Cesium.Cartographic.fromDegrees(lon, lat)]),
      new Promise((_, no) => setTimeout(() => no(new Error("timeout")), 4000))]);
    return Number.isFinite(c.height) ? c.height : 0;
  } catch { return 0; }
}

async function startSim(at) {
  const ground = at.ground ?? await terrainHeightAt(at.lat, at.lon);
  try {
    const r = await fetch("/api/sim", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ lat: at.lat, lon: at.lon, ground_alt_m: ground, name: at.name }) });
    const body = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(body.detail || `the server said ${r.status}`);
    S.session = body.session;
    S.cfg = await (await fetch(api("/api/config"))).json();
    return true;
  } catch (e) {
    S.siteError = `Couldn't start the simulation: ${e.message}. Showing ${S.cfg.home ? S.cfg.home.name : "the home site"} instead.`;
    history.replaceState(null, "", "/");
    return false;
  }
}

function goSim(lat, lon, name) {
  $("site-msg").hidden = false;
  $("site-msg").textContent = "Starting the simulation...";
  terrainHeightAt(lat, lon).then((g) => {
    const q = new URLSearchParams({ sim: `${lat.toFixed(5)},${lon.toFixed(5)},${Math.round(g)}`, name });
    location.href = `/?${q}`;
  });
}

function bindSitePicker() {
  const btn = $("site-btn"), pop = $("site-pop"), msg = $("site-msg"), list = $("site-results");
  const toggle = (open = pop.hidden) => { pop.hidden = !open; btn.setAttribute("aria-expanded", String(open)); if (open) $("site-q").focus(); };
  btn.addEventListener("click", () => toggle());
  const home = S.cfg.home || { name: "Home site", mode: S.cfg.mode };
  const live = { sim: "simulation", replay: "a recording", live: "live sensors" };
  $("site-now").textContent = S.session
    ? `Simulation at ${S.cfg.site.name}. Everything here is made up by the simulator; nothing is real.`
    : `${home.name}: ${live[home.mode] || home.mode}.`;
  if (S.session) {
    $("site-home").hidden = false;
    $("site-home").textContent = `Back to ${home.name} (${live[home.mode] || home.mode})`;
    $("site-home").addEventListener("click", () => { location.href = "/"; });
  }
  if (!S.cfg.sim_anywhere) {
    $("site-sim").hidden = true;
    $("site-now").textContent += " Simulating elsewhere is turned off on this server.";
  }
  const say = (text) => { msg.hidden = !text; msg.textContent = text || ""; };
  if (S.siteError) { say(S.siteError); toggle(true); }
  $("site-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const q = $("site-q").value.trim();
    if (!q) return;
    list.replaceChildren();
    say("Searching...");
    try {
      const r = await fetch(`/api/geocode?q=${encodeURIComponent(q)}`);
      const body = await r.json();
      if (!r.ok) throw new Error(body.detail || r.status);
      say(body.length ? "" : "Nothing found. Try a city, an address or coordinates like 42.36, -71.06.");
      for (const p of body) {
        const b = el("button", null, p.name);
        b.type = "button";
        b.append(el("small", null, `${p.lat.toFixed(4)}, ${p.lon.toFixed(4)}`));
        b.addEventListener("click", () => goSim(p.lat, p.lon, p.name));
        const li = el("li");
        li.append(b);
        list.append(li);
      }
    } catch (err) { say(err.message); }
  });
  $("site-centre").addEventListener("click", () => {
    const c = S.viewer.camera.pickEllipsoid(new Cesium.Cartesian2(S.viewer.canvas.clientWidth / 2, S.viewer.canvas.clientHeight / 2));
    if (!c) { say("Point the map at the ground first."); return; }
    const g = Cesium.Cartographic.fromCartesian(c);
    const lat = Cesium.Math.toDegrees(g.latitude), lon = Cesium.Math.toDegrees(g.longitude);
    goSim(lat, lon, `${lat.toFixed(4)}, ${lon.toFixed(4)}`);
  });
  document.addEventListener("pointerdown", (e) => {
    if (!pop.hidden && !pop.contains(e.target) && !btn.contains(e.target)) toggle(false);
  });
}

async function init() {
  S.cfg = await (await fetch("/api/config")).json();
  const token = S.cfg.cesium_token;
  const opts = {
    animation: false, timeline: false, baseLayerPicker: false, geocoder: false, homeButton: false,
    sceneModePicker: false, navigationHelpButton: false, fullscreenButton: false,
    infoBox: false, selectionIndicator: false,
  };
  if (token) {
    Cesium.Ion.defaultAccessToken = token;  // satellite imagery, world terrain, 3D buildings
    opts.terrain = Cesium.Terrain.fromWorldTerrain();
  } else {
    // No token: OpenStreetMap's free tiles (light use only, credited bottom right),
    // turned grey and dark so the tracks stand out.
    opts.baseLayer = new Cesium.ImageryLayer(new Cesium.OpenStreetMapImageryProvider({
      url: "https://tile.openstreetmap.org/" }), { brightness: 0.3, contrast: 1.4, saturation: 0, gamma: 0.85 });
  }
  const v = new Cesium.Viewer("map", opts);
  S.viewer = v;
  v.scene.globe.baseColor = Cesium.Color.fromCssColorString(COLOR.bg);
  v.scene.backgroundColor = Cesium.Color.fromCssColorString(COLOR.bg);
  v.scene.globe.depthTestAgainstTerrain = false;
  v.scene.globe.showGroundAtmosphere = false;
  if (v.scene.skyAtmosphere) v.scene.skyAtmosphere.show = false;
  v.cesiumWidget.screenSpaceEventHandler.removeInputAction(Cesium.ScreenSpaceEventType.LEFT_DOUBLE_CLICK);
  if (token) {
    const base = v.imageryLayers.get(0);
    if (base) Object.assign(base, { brightness: 0.6, saturation: 0.35, contrast: 1.1 });
  }
  S.masks = S.cfg.privacy_masks || [];
  setupCamera();
  v.scene.postRender.addEventListener(placeBlocks);
  bindMap();
  bindControls();
  if (SIM_AT) {
    $("mode-text").textContent = "Preparing";
    await startSim(SIM_AT);
  }
  bindSitePicker();
  setSite({ mode: S.cfg.mode, ...S.cfg.site });
  makeSelectionOverlays();
  renderAll();
  connect();
}

// Zoom: mouse wheel, trackpad pinch (browsers send it as ctrl + wheel, which Cesium
// ignores by default), right-drag, the + and - buttons or keys. The limits keep the
// camera above the rooftops and within the region, so it can't end up inside the Earth
// or millions of km out where Cesium's maths breaks down.
const EYE_MIN_M = 30, EYE_MAX_M = 1500000;
function setupCamera() {
  const v = S.viewer, ssc = v.scene.screenSpaceCameraController, T = Cesium.CameraEventType;
  ssc.minimumZoomDistance = EYE_MIN_M;
  ssc.maximumZoomDistance = EYE_MAX_M;
  // Cesium's defaults move the camera at most 10% of the way per wheel step, which feels
  // slow on a trackpad. These roughly double each step.
  ssc.zoomFactor = 10;
  ssc.maximumMovementRatio = 0.22;
  ssc.zoomEventTypes = [T.RIGHT_DRAG, T.WHEEL, T.PINCH,
    { eventType: T.WHEEL, modifier: Cesium.KeyboardEventModifier.CTRL }];
  const canvas = v.scene.canvas;
  canvas.addEventListener("wheel", (e) => { if (e.ctrlKey) e.preventDefault(); }, { passive: false });  // not the page
  // a wheel over a data block zooms the map under it
  $("blocks").addEventListener("wheel", (e) => {
    e.preventDefault();
    canvas.dispatchEvent(new WheelEvent("wheel", e));
  }, { passive: false });
  // Safety net: if the camera ever ends up somewhere meaningless, go back to the site view
  // instead of letting Cesium stop rendering.
  v.scene.preRender.addEventListener(() => {
    const c = v.camera, h = c.positionCartographic.height;
    if (!S.site || v.scene.mode === Cesium.SceneMode.MORPHING) return;
    // (the start-up view is about 20,000 km out, so only far beyond that counts as lost)
    if (!Number.isFinite(h) || !Number.isFinite(c.heading) || h > 50000000) {
      console.warn("Map camera was lost; back to the site view");
      if (v.trackedEntity) v.trackedEntity = undefined;
      homeView(0);
    }
  });
}

// Zoom by a share of the current height, toward the middle of the screen.
function zoomStep(dir) {
  const v = S.viewer, c = v.camera;
  if (S.follow) {
    stopFollow();
    renderInspector();  // drop the "Unfollow" button and the "Following" note now
    renderNote();
  }
  if (is2D()) {
    const h = c.positionCartographic.height;
    const next = Math.min(EYE_MAX_M, Math.max(EYE_MIN_M * 10, h * (dir > 0 ? 0.35 : 2.8)));
    c.zoomIn(h - next);
    return;
  }
  const canvas = v.scene.canvas;
  const ray = c.getPickRay(new Cesium.Cartesian2(canvas.clientWidth / 2, canvas.clientHeight / 2));
  const hit = v.scene.pickPositionSupported && v.scene.pickPosition(new Cesium.Cartesian2(canvas.clientWidth / 2, canvas.clientHeight / 2))
    || v.scene.globe.pick(ray, v.scene);
  const dist = hit ? Cesium.Cartesian3.distance(c.positionWC, hit) : c.positionCartographic.height;
  const h = c.positionCartographic.height;
  if (dir > 0) c.zoomIn(Math.min(dist * 0.65, Math.max(0, h - EYE_MIN_M)));
  else c.zoomOut(Math.min(dist * 1.8, Math.max(0, EYE_MAX_M - h)));
}

// Heavy map work that would make the start-up fly-in stutter waits until it's over:
// the grey 3D buildings stream a lot of data, so they load once the camera has arrived.
async function afterIntro() {
  if (!S.cfg.cesium_token || S.buildings) return;
  S.buildings = "loading";
  try {
    S.buildings = S.viewer.scene.primitives.add(await Cesium.createOsmBuildingsAsync());
  } catch (e) {
    console.warn(e);
    S.buildings = null;
  }
  applyBasemap();
}

function bindMap() {
  const v = S.viewer;
  const handler = new Cesium.ScreenSpaceEventHandler(v.scene.canvas);
  const pickId = (pos) => {
    const p = v.scene.pick(pos);
    const id = p && p.id && typeof p.id.id === "string" ? p.id.id : "";
    const [kind, ...rest] = id.split(":");
    return { kind, id: rest.join(":") };
  };
  handler.setInputAction((click) => {
    const hit = pickId(click.position);
    if (hit.kind === "trk" || hit.kind === "mark") select("track", hit.id);
    else if (hit.kind === "sensor") select("sensor", hit.id);
    else select(null);
  }, Cesium.ScreenSpaceEventType.LEFT_CLICK);
  let last = 0;
  handler.setInputAction((move) => {
    const now = performance.now();
    if (now - last < 60) return;
    last = now;
    showCursor(move.endPosition);
    const hit = pickId(move.endPosition);
    const onTrack = hit.kind === "trk" || hit.kind === "mark";
    v.scene.canvas.style.cursor = onTrack || hit.kind === "sensor" ? "pointer" : "";
    setHover(onTrack ? hit.id : null);
  }, Cesium.ScreenSpaceEventType.MOUSE_MOVE);
  // the north button turns with the map
  v.camera.percentageChanged = 0.005;
  v.camera.changed.addEventListener(() => {
    $("btn-north").querySelector("svg").style.transform = `rotate(${-Cesium.Math.toDegrees(v.camera.heading)}deg)`;
    updateScale();
    updateView();
  });
  $("map").addEventListener("mouseleave", clearCursor);
  v.trackedEntityChanged.addEventListener(() => {
    if (!v.trackedEntity && S.follow) { S.follow = false; renderInspector(); renderNote(); }
  });
}

function setHover(id) {
  if (id === S.hover) return;
  S.hover = id;
  restyleAll();
  for (const row of $("track-list").children) row.classList.toggle("hover", row.dataset.id === id);
  if (S.snap && !$("overview").hidden) { renderScope(); renderProfile(); }
}

function bindControls() {
  for (const b of $("units").querySelectorAll("button")) {
    b.addEventListener("click", () => {
      S.units = b.dataset.units;
      S.scopeSeen = null;
      localStorage.setItem("tessera.units", S.units);
      drawRings();
      restyleAll();
      renderAll();
      if (S.snap) drawReach(S.snap.sensors || []);
      updateScale();
      renderScopeRange();
    });
  }
  $("search").addEventListener("input", (e) => { S.query = e.target.value.trim().toLowerCase(); renderList(); });
  for (const b of $("cols").querySelectorAll("button")) {
    b.addEventListener("click", () => {
      const key = b.dataset.sort;
      S.sort = S.sort.key === key ? { key, asc: !S.sort.asc } : { key, asc: key !== "threat" };
      renderList();
    });
  }
  // rows are rebuilt twice a second, so the list uses delegated handlers
  const list = $("track-list");
  list.addEventListener("click", (e) => {
    const row = e.target.closest(".trk");
    if (row) select("track", row.dataset.id, { reveal: true });
  });
  list.addEventListener("mouseover", (e) => {
    const row = e.target.closest(".trk");
    setHover(row ? row.dataset.id : null);
  });
  list.addEventListener("mouseleave", () => setHover(null));
  $("event-list").addEventListener("click", (e) => {
    const row = e.target.closest(".evt.go");
    if (row) openEvent(row.dataset.kind, row.dataset.track, row.dataset.sensor);
  });
  $("tl").addEventListener("mouseleave", () => { $("tip").hidden = true; S.tlMouse = null; moveTimelineCross(-1); });
  $("tl").addEventListener("mousemove", (e) => {
    S.tlMouse = e.clientX - $("tl").getBoundingClientRect().left;
    moveTimelineCross(S.tlMouse);
  });

  // map controls
  $("btn-home").addEventListener("click", () => { stopFollow(); homeView(1.2); renderInspector(); renderNote(); });
  $("btn-north").addEventListener("click", northUp);
  $("btn-zin").addEventListener("click", () => zoomStep(1));
  $("btn-zout").addEventListener("click", () => zoomStep(-1));
  $("btn-dim").addEventListener("click", () => {
    const scene = S.viewer.scene;
    stopFollow();
    if (scene.mode === Cesium.SceneMode.SCENE3D) {
      S.flat = true;
      applyBasemap();  // 3D models can't be flattened, so hide them before the morph starts
      scene.morphTo2D(0.8);
    } else scene.morphTo3D(0.8);
  });
  S.viewer.scene.morphComplete.addEventListener(() => {
    $("btn-dim").querySelector("span").textContent = is2D() ? "2D" : "3D";
    S.flat = S.viewer.scene.mode !== Cesium.SceneMode.SCENE3D;
    applyBasemap();
    restyleAll();
    homeView(0);
  });
  const layersBtn = $("btn-layers");
  layersBtn.addEventListener("click", () => {
    const open = $("layers").hidden;
    $("layers").hidden = !open;
    layersBtn.setAttribute("aria-expanded", String(open));
  });
  const box = $("layer-list");
  for (const [key, label, hint] of S.cfg.cesium_token ? [...LAYERS, PHOTOREAL_LAYER] : LAYERS) {
    const row = el("label");
    const input = el("input");
    input.type = "checkbox";
    input.checked = S.layers[key];
    input.dataset.layer = key;
    input.addEventListener("change", () => {
      S.layers[key] = input.checked;
      localStorage.setItem("tessera.layers", JSON.stringify(S.layers));
      applyLayers();
    });
    const text = el("span", null, label);
    text.append(el("small", null, hint));
    row.append(input, text);
    box.append(row);
  }
  box.append(el("p", "note", S.cfg.cesium_token
    ? "Basemap: Cesium ion imagery and terrain, or Photoreal 3D when ticked."
    : "Basemap: OpenStreetMap. Add CESIUM_ION_TOKEN to .env for satellite imagery, 3D terrain and Photoreal 3D."));

  $("btn-play").addEventListener("click", () => setPlayback({ paused: !(S.playback && S.playback.paused) }));
  $("privacy").addEventListener("click", () => setPrivacy(!S.privacy));
  $("alerts").addEventListener("click", () => { S.filter = "suspect"; renderList(); });
  bindOverview();
  const prof = $("profile-svg");
  prof.addEventListener("click", (e) => {
    const pt = e.target.closest("[data-id]");
    if (pt) select("track", pt.dataset.id, { reveal: true });
  });
  prof.addEventListener("mousemove", (e) => {
    const pt = e.target.closest("[data-id]");
    const t = pt && S.snap && S.snap.tracks.find((x) => x.id === pt.dataset.id);
    setHover(t ? t.id : null);
    if (t) showTip(e, name(t), `${fmt("alt", t.alt_m)} at ${fmt("rng", t.range_m)}, ${STATUS[status(t)].toLowerCase()}`);
    else $("tip").hidden = true;
  });
  prof.addEventListener("mouseleave", () => { $("tip").hidden = true; setHover(null); });
  if (S.cfg.has_answer_key) {
    const btn = $("truth");
    btn.hidden = false;
    btn.addEventListener("click", async () => {
      if (!S.answerKey) S.answerKey = await (await fetch(api("/api/answer-key"))).json();
      S.truth = !S.truth;
      btn.setAttribute("aria-pressed", String(S.truth));
      renderList();
      renderInspector();
    });
  }
  // keyboard: / search, Esc close, space pause, up/down walk the list
  document.addEventListener("keydown", (e) => {
    const typing = e.target.matches("input[type=search], input[type=text]");
    if (e.key === "/" && !typing) { e.preventDefault(); $("search").focus(); }
    else if (e.key === "Escape") {
      if (typing && e.target.value) { e.target.value = ""; S.query = ""; renderList(); }
      else if (!$("layers").hidden) $("btn-layers").click();
      else if (!$("site-pop").hidden) $("site-btn").click();
      else { if (typing) e.target.blur(); select(null); }
    } else if (e.key === " " && !typing && S.playback) { e.preventDefault(); $("btn-play").click(); }
    else if ((e.key === "p" || e.key === "P") && !typing && !e.metaKey && !e.ctrlKey) setPrivacy(!S.privacy);
    else if ((e.key === "+" || e.key === "=" || e.key === "-" || e.key === "_") && !typing && !e.metaKey && !e.ctrlKey) {
      zoomStep(e.key === "+" || e.key === "=" ? 1 : -1);
    }
    else if ((e.key === "ArrowDown" || e.key === "ArrowUp") && !typing && S.visible.length) {
      e.preventDefault();
      const i = S.sel && S.sel.kind === "track" ? S.visible.indexOf(S.sel.id) : -1;
      const j = Math.max(0, Math.min(S.visible.length - 1, i + (e.key === "ArrowDown" ? 1 : -1)));
      select("track", S.visible[j], { reveal: true });
    }
  });
  window.addEventListener("resize", () => { renderTimeline(); renderOverview(); updateScale(); });
}

// ---------- the site: drawn once ----------
function setSite(site) {
  if (S.site) return;
  S.site = site;
  const v = S.viewer;
  $("mode-text").textContent = { sim: "Simulation", replay: "Replay", live: "Live" }[site.mode] || site.mode;
  $("site-name").textContent = site.name || "Unnamed site";
  document.title = `Tessera · ${site.name || "Airspace picture"}`;
  $("mode").className = `val ${site.mode}`;
  const o = site.origin;
  S.groundHeight = v.terrainProvider instanceof Cesium.EllipsoidTerrainProvider ? 0 : o.alt_m;
  // intro.js: from the whole Earth down to the site (an old cached page may lack it)
  if (typeof introFly === "function") introFly(); else { homeView(0); afterIntro(); }
  const atGround = (pts) => Cesium.Cartesian3.fromDegreesArrayHeights(pts.flatMap(([lo, la]) => [lo, la, S.groundHeight]));

  for (const g of site.geofences || []) {
    const pts = g.polygon.map(([lat, lon]) => [lon, lat]);
    const c = g.polygon.reduce((a, [lat, lon]) => [a[0] + lat / g.polygon.length, a[1] + lon / g.polygon.length], [0, 0]);
    S.zoneEnts.push({
      name: g.name,
      fill: v.entities.add({ polygon: { hierarchy: Cesium.Cartesian3.fromDegreesArray(pts.flat()), height: S.groundHeight,
        material: Cesium.Color.fromCssColorString(COLOR.zone).withAlpha(0.07) } }),
      edge: v.entities.add({ polyline: { positions: atGround(pts.concat([pts[0]])), width: 1.5,
        material: new Cesium.PolylineDashMaterialProperty({ color: Cesium.Color.fromCssColorString(COLOR.zone), dashLength: 10 }) } }),
      label: v.entities.add({ position: Cesium.Cartesian3.fromDegrees(c[1], c[0], S.groundHeight),
        label: { text: `ZONE  ${g.name.toUpperCase()}`, font: mapFont(10),
          verticalOrigin: Cesium.VerticalOrigin.TOP, pixelOffset: new Cesium.Cartesian2(0, 14),
          fillColor: Cesium.Color.fromCssColorString(COLOR.zone), showBackground: true,
          backgroundColor: Cesium.Color.fromCssColorString(COLOR.bg).withAlpha(0.75),
          distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 60000) } }),
    });
  }

  // sensors that share a spot get one marker; clicking it opens the first one
  const spots = new Map();
  for (const s of site.sensors || []) {
    const key = `${s.lat.toFixed(5)},${s.lon.toFixed(5)}`;
    if (!spots.has(key)) spots.set(key, []);
    spots.get(key).push(s);
  }
  for (const group of spots.values()) {
    const s = group[0];
    v.entities.add({
      id: `sensor:${s.id}`,
      position: Cesium.Cartesian3.fromDegrees(s.lon, s.lat, s.alt_m),
      billboard: { image: dataUri(`<rect x="18" y="18" width="28" height="28" fill="${COLOR.bg}" stroke="${COLOR.sensor}" stroke-width="5"/>`),
        width: 14, height: 14 },
      label: { text: group.map((x) => x.id.toUpperCase()).join("  "), font: mapFont(10),
        fillColor: Cesium.Color.fromCssColorString(COLOR.sensor), showBackground: true,
        backgroundColor: Cesium.Color.fromCssColorString(COLOR.bg).withAlpha(0.75),
        horizontalOrigin: Cesium.HorizontalOrigin.LEFT, pixelOffset: new Cesium.Cartesian2(12, 0),
        distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 90000) },
    });
  }
  // every camera's field of view; the first camera is the one the trust layer uses
  const cams = (site.sensors || []).filter((s) => s.type === "camera" && s.heading_deg != null);
  S.cameraSensor = cams[0] || null;
  S.cameras = Object.fromEntries(cams.map((c) => [c.id, c]));
  for (const cam of cams) {
    const arc = [[cam.lon, cam.lat]];
    for (let b = cam.heading_deg - cam.hfov_deg / 2; b <= cam.heading_deg + cam.hfov_deg / 2 + 0.01; b += 2) {
      const [la, lo] = offsetLatLon(cam.lat, cam.lon, b, 9000);
      arc.push([lo, la]);
    }
    S.coverageEnts.push(
      v.entities.add({ polygon: { hierarchy: Cesium.Cartesian3.fromDegreesArray(arc.flat()), height: S.groundHeight,
        material: Cesium.Color.fromCssColorString(COLOR.sensor).withAlpha(0.06) } }),
      v.entities.add({ polyline: { width: 1, material: Cesium.Color.fromCssColorString(COLOR.sensor).withAlpha(0.6),
        positions: atGround(arc.concat([arc[0]])) } }));
  }
  drawRings();
  updateScale();
}

// The default view: wide enough to see the outer range ring and most traffic around the
// site. In 3D the camera sits 60 km up and 34 km south, tilted 60 degrees down, which
// puts the site in the middle of the screen.
function homeTarget() {
  const o = S.site.origin;
  if (is2D()) return { destination: Cesium.Cartesian3.fromDegrees(o.lon, o.lat, 140000) };
  return { destination: Cesium.Cartesian3.fromDegrees(o.lon, o.lat - 0.31, 60000),
    orientation: { heading: 0, pitch: rad(-60), roll: 0 } };
}
function homeView(duration) {
  S.viewer.camera.flyTo({ ...homeTarget(), duration });
}

// Turn the map to north-up around whatever is in the middle of the screen.
function northUp() {
  const v = S.viewer, c = v.camera, canvas = v.scene.canvas;
  if (is2D()) { c.flyTo({ destination: c.positionWC.clone(), orientation: { heading: 0 }, duration: 0.5 }); return; }
  const center = v.scene.globe.pick(c.getPickRay(new Cesium.Cartesian2(canvas.clientWidth / 2, canvas.clientHeight / 2)), v.scene);
  if (!center) { c.flyTo({ destination: c.positionWC.clone(), orientation: { heading: 0, pitch: c.pitch, roll: 0 }, duration: 0.5 }); return; }
  c.flyToBoundingSphere(new Cesium.BoundingSphere(center, 0), {
    offset: new Cesium.HeadingPitchRange(0, c.pitch, Cesium.Cartesian3.distance(c.positionWC, center)), duration: 0.5 });
}

function drawRings() {
  if (!S.site) return;
  const v = S.viewer;
  for (const e of S.ringEnts) v.entities.remove(e);
  S.ringEnts = [];
  const o = S.site.origin;
  const color = Cesium.Color.fromCssColorString(COLOR.ink).withAlpha(0.22);
  for (const [r, text] of UNITS[S.units].rings) {
    const pts = [];
    for (let b = 0; b <= 360; b += 3) {
      const [la, lo] = offsetLatLon(o.lat, o.lon, b, r);
      pts.push(lo, la, S.groundHeight);
    }
    S.ringEnts.push(v.entities.add({ polyline: { positions: Cesium.Cartesian3.fromDegreesArrayHeights(pts), width: 1, material: color } }));
    const [la, lo] = offsetLatLon(o.lat, o.lon, 0, r);
    S.ringEnts.push(v.entities.add({ position: Cesium.Cartesian3.fromDegrees(lo, la, S.groundHeight),
      label: { text, font: mapFont(10), fillColor: color.withAlpha(0.75),
        verticalOrigin: Cesium.VerticalOrigin.BOTTOM, pixelOffset: new Cesium.Cartesian2(0, -3) } }));
  }
  // compass ticks on the outer ring: every 10 degrees, labelled every 30, so a bearing
  // can be read straight off the map
  const R = UNITS[S.units].rings[UNITS[S.units].rings.length - 1][0];
  const at = (b, r) => { const [la, lo] = offsetLatLon(o.lat, o.lon, b, r); return [lo, la, S.groundHeight]; };
  for (let b = 0; b < 360; b += 10) {
    const major = b % 30 === 0;
    S.ringEnts.push(v.entities.add({ polyline: { width: 1, material: color,
      positions: Cesium.Cartesian3.fromDegreesArrayHeights([...at(b, R), ...at(b, R * (major ? 1.045 : 1.022))]) } }));
    if (!major) continue;
    S.ringEnts.push(v.entities.add({ position: Cesium.Cartesian3.fromDegrees(...at(b, R * 1.1)),
      label: { text: { 0: "N", 90: "E", 180: "S", 270: "W" }[b] || String(b).padStart(3, "0"), font: mapFont(10),
        fillColor: Cesium.Color.fromCssColorString(COLOR.ink).withAlpha(b % 90 ? 0.4 : 0.7) } }));
  }
  applyLayers();
}

function applyLayers() {
  const L = S.layers;
  for (const e of S.ringEnts) e.show = L.rings;
  for (const e of S.coverageEnts) e.show = L.coverage;
  for (const z of S.zoneEnts) z.fill.show = z.edge.show = z.label.show = L.zones;
  for (const e of S.rays) e.show = L.coverage;
  for (const e of S.reachEnts) e.show = L.reach;
  applyBasemap();
  restyleAll();
  renderProfile();
}

// Which ground to draw: the flat imagery with grey OSM buildings, or Google's photoreal
// 3D tiles. The photoreal tiles already contain the ground, so the globe is hidden under
// them. They load only the first time they are switched on, to save quota. Privacy mode
// hides both, so a screenshot can't be placed on a real map. The flat 2D map hides both
// too: Cesium can't project 3D models into 2D and stops rendering if it tries.
async function applyBasemap() {
  const v = S.viewer;
  const photo = !!(S.cfg.cesium_token && S.layers.photoreal) && !S.privacy && !S.flat;
  if (photo && !S.photoreal) {
    S.photoreal = "loading";
    (async () => {
      try {
        // No geocoder is used at all, which Google's terms allow.
        S.photoreal = v.scene.primitives.add(
          await Cesium.createGooglePhotorealistic3DTileset({ onlyUsingWithGoogleGeocoder: true }));
      } catch (e) {
        console.warn("Photoreal 3D tiles failed to load (is the asset on your ion account?)", e);
        S.photoreal = null;
        S.layers.photoreal = false;
        const box = document.querySelector('[data-layer="photoreal"]');
        if (box) box.checked = false;
      }
      applyBasemap();  // the toggles may have changed while it loaded
    })();
  }
  // Until the photoreal tiles have arrived, the ordinary map stays up; privacy and 2D
  // apply straight away either way.
  const ready = S.photoreal && S.photoreal !== "loading";
  if (ready) S.photoreal.show = photo;
  v.scene.globe.show = !(photo && ready);
  for (let i = 0; i < v.imageryLayers.length; i++) v.imageryLayers.get(i).show = !S.privacy;
  if (S.buildings && S.buildings !== "loading") S.buildings.show = !(photo && ready) && !S.privacy && !S.flat;
}

// ---------- map overlays ----------
// Ground point under a screen position (ignores terrain, plenty for a readout).
function groundAt(pos) {
  const v = S.viewer;
  const p = v.camera.pickEllipsoid(pos, v.scene.globe.ellipsoid);
  return p ? Cesium.Cartographic.fromCartesian(p) : null;
}
const CURSOR_IDLE = "RNG --  BRG --";
function clearCursor() { $("cursor").textContent = CURSOR_IDLE; $("cursor-ll").textContent = ""; }

// Readout in the map corner: range and bearing from the site to the mouse, the way a
// radar operator reads a position off the scope, plus coordinates unless privacy is on.
function showCursor(pos) {
  if (!S.site) return;
  const c = groundAt(pos);
  if (!c) { clearCursor(); return; }
  const lat = Cesium.Math.toDegrees(c.latitude), lon = Cesium.Math.toDegrees(c.longitude);
  const [r, b] = fromSite(lat, lon);
  $("cursor").textContent = `RNG ${fmt("rng", r)}  BRG ${bearingText(b)}`;
  $("cursor-ll").textContent = S.privacy ? ""
    : `${Math.abs(lat).toFixed(5)}°${lat >= 0 ? "N" : "S"}  ${Math.abs(lon).toFixed(5)}°${lon >= 0 ? "E" : "W"}`;
}

// Scale bar: the longest 1, 2 or 5 length that fits in 120 px at the bottom of the map.
function updateScale() {
  const canvas = S.viewer.scene.canvas, w = canvas.clientWidth, h = canvas.clientHeight;
  const bar = $("scale-bar"), label = $("scale-text");
  const a = w && groundAt(new Cesium.Cartesian2(w / 2 - 50, h - 40));
  const b = w && groundAt(new Cesium.Cartesian2(w / 2 + 50, h - 40));
  if (!a || !b) { bar.style.width = "0"; label.textContent = ""; return; }
  const mPerPx = new Cesium.EllipsoidGeodesic(a, b).surfaceDistance / 100;
  const perM = UNITS[S.units].rng(1)[0], unit = UNITS[S.units].rng(0)[1];
  const fit = 120 * mPerPx * perM;
  const p = 10 ** Math.floor(Math.log10(fit));
  const len = [5, 2, 1].map((m) => m * p).find((x) => x <= fit);
  bar.style.width = `${Math.round(len / perM / mPerPx)}px`;
  label.textContent = `${+len.toPrecision(2)} ${unit}`;
}

// For the selected track: a dashed circle of 2 sigma (where the tracker thinks it really
// is, with about 86% confidence) and dots where it will be in 15, 30, 45 and 60 s if it
// holds course and speed.
const AHEAD_S = [15, 30, 45, 60];
function selectedRec() {
  const rec = S.sel && S.sel.kind === "track" ? S.tracks.get(S.sel.id) : null;
  return rec && !rec.hidden ? rec : null;
}
function makeSelectionOverlays() {
  const v = S.viewer;
  const ring = v.entities.add({ show: false, polyline: { width: 1, arcType: Cesium.ArcType.NONE,
    material: new Cesium.PolylineDashMaterialProperty({ color: Cesium.Color.fromCssColorString(COLOR.ink).withAlpha(0.8), dashLength: 8 }),
    positions: new Cesium.CallbackProperty(() => {
      const rec = selectedRec();
      if (!rec) return [];
      const frame = Cesium.Transforms.eastNorthUpToFixedFrame(deadReckon(rec, 0));
      const r = 2 * Math.max(rec.data.sigma_m || 0, 1);
      const pts = [];
      for (let a = 0; a <= 360; a += 10) {
        pts.push(Cesium.Matrix4.multiplyByPoint(frame, new Cesium.Cartesian3(r * Math.sin(rad(a)), r * Math.cos(rad(a)), 0), new Cesium.Cartesian3()));
      }
      return pts;
    }, false) } });
  const ticks = AHEAD_S.map((sec) => v.entities.add({ show: false,
    position: new Cesium.CallbackProperty(() => { const rec = selectedRec(); return rec ? deadReckon(rec, sec) : undefined; }, false),
    point: { pixelSize: 5, color: Cesium.Color.fromCssColorString(COLOR.bg), outlineWidth: 1.5 },
    label: sec === 60 ? { text: "+60 s", font: mapFont(10), horizontalOrigin: Cesium.HorizontalOrigin.LEFT,
      pixelOffset: new Cesium.Cartesian2(8, 0), showBackground: true,
      backgroundColor: Cesium.Color.fromCssColorString(COLOR.bg).withAlpha(0.7) } : undefined }));
  S.selEnts = { ring, ticks };
}
function updateSelectionOverlays() {
  if (!S.selEnts) return;
  const rec = selectedRec();
  const t = rec ? rec.data : null;
  S.selEnts.ring.show = !!t;
  const moving = !!t && !t.coasting && t.speed_mps > 5;
  const color = Cesium.Color.fromCssColorString(t ? COLOR[status(t)] : COLOR.ink);
  for (const e of S.selEnts.ticks) {
    e.show = moving;
    e.point.outlineColor = color;
    if (e.label) e.label.fillColor = color;
  }
}

// Observed coverage: for each receiver, the farthest it has actually heard a report in
// each 10 degree slice. Real range depends on the antenna, terrain and buildings, so
// this is measured instead of drawn as a theoretical circle. Public feeds are skipped:
// their "range" is just how far we asked them to look.
function drawReach(sensors) {
  const shown = sensors.filter((s) => s.reach_m && s.reach_m.some((r) => r > 0) && !s.id.startsWith("net-"));
  const key = JSON.stringify([S.units, shown.map((s) => [s.id, s.reach_m.map((r) => Math.round(r / 100))])]);
  if (key === S.reachKey || !S.site) return;
  S.reachKey = key;
  const v = S.viewer;
  for (const e of S.reachEnts) v.entities.remove(e);
  S.reachEnts = [];
  const blue = Cesium.Color.fromCssColorString(COLOR.sensor);
  for (const s of shown) {
    const at = (S.site.sensors || []).find((x) => x.id === s.id);
    if (!at) continue;
    const step = 360 / s.reach_m.length;
    const pts = [];
    s.reach_m.forEach((r, i) => {
      for (const b of [i * step, (i + 1) * step]) {
        const [la, lo] = offsetLatLon(at.lat, at.lon, b, Math.max(r, 1));
        pts.push(lo, la);
      }
    });
    const far = s.reach_m.indexOf(Math.max(...s.reach_m));
    const [la, lo] = offsetLatLon(at.lat, at.lon, (far + 0.5) * step, s.reach_m[far]);
    const ring = [];
    for (let i = 0; i < pts.length; i += 2) ring.push(pts[i], pts[i + 1], S.groundHeight);
    ring.push(pts[0], pts[1], S.groundHeight);
    S.reachEnts.push(
      v.entities.add({ polygon: { hierarchy: Cesium.Cartesian3.fromDegreesArray(pts), height: S.groundHeight,
        material: blue.withAlpha(0.05) } }),
      v.entities.add({ polyline: { width: 1, material: blue.withAlpha(0.6), positions: Cesium.Cartesian3.fromDegreesArrayHeights(ring) } }),
      v.entities.add({ position: Cesium.Cartesian3.fromDegrees(lo, la, S.groundHeight),
        label: { text: `${s.id.toUpperCase()}  MAX ${fmt("rng", s.reach_m[far])}`, font: mapFont(10), fillColor: blue,
          showBackground: true, backgroundColor: Cesium.Color.fromCssColorString(COLOR.bg).withAlpha(0.75),
          pixelOffset: new Cesium.Cartesian2(0, -12), distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 200000) } }));
  }
  for (const e of S.reachEnts) e.show = S.layers.reach;
}

// Privacy mode, for screenshots and posts (project rule: blur sensor locations, never
// show live aircraft near Westover). Hides the basemap, 3D buildings and coordinates so
// the picture can't be placed on a real map, and drops every aircraft inside the masks.
function setPrivacy(on) {
  S.privacy = on;
  if (!on) S.everHidden.clear();
  applyBasemap();
  $("privacy").setAttribute("aria-pressed", String(on));
  $("privacy-badge").hidden = !on;
  clearCursor();
  restyleAll();
  const rec = S.sel && S.sel.kind === "track" && S.tracks.get(S.sel.id);
  if (rec && rec.hidden) select(null);
  if (S.snap) drawRays(S.snap.bearings || []);
  renderAll();
}
// In privacy mode an alert is hidden if its track was ever masked out, or is gone (we can
// no longer tell where it was). Zone names are left out of the text, as on the map.
const alertShown = (a) => !(S.privacy && a.track_id && (S.everHidden.has(a.track_id) || !S.tracks.has(a.track_id)));
function alertText(a) {
  if (!S.privacy) return a.message;
  let text = a.message;
  for (const g of S.site.geofences || []) text = text.split(g.name).join("a zone");
  return text;
}

// Side view: altitude against range from the site for every track, with a line to where
// each one will be in 60 s. Shows at a glance what is low, close and descending.
function renderProfile() {
  if (!S.snap || !S.site) return;
  const g = $("profile-svg");
  const [W, H] = boxSize(g);
  if (!W || !H) return;
  g.setAttribute("viewBox", `0 0 ${W} ${H}`);
  const U = UNITS[S.units];
  const tracks = shownTracks();
  const ahead = (t) => {  // range and altitude 60 s from now, holding course and speed
    const [la, lo] = offsetLatLon(t.lat, t.lon, t.heading_deg, t.speed_mps * 60);
    return [fromSite(la, lo)[0], t.alt_m + (t.vrate_mps || 0) * 60];
  };
  const outer = U.rings[U.rings.length - 1][0];
  const [, xMax, xTicks] = niceRange([0, outer, ...tracks.map((t) => t.range_m)].map((m) => U.rng(m)[0]), 1);
  const ground = S.site.origin.alt_m;
  const [yMin, yMax, yTicks] = niceRange([ground, ...tracks.map((t) => t.alt_m)].map((m) => U.alt(m)[0]),
    S.units === "aviation" ? 1000 : 300);
  const L = 46, R = 10, T = 10, B = 16;
  const x = (m) => L + (W - L - R) * Math.min(U.rng(m)[0] / xMax, 1.02);
  const y = (m) => T + (H - T - B) * (1 - (U.alt(m)[0] - yMin) / (yMax - yMin));
  const kids = [];
  for (const v of yTicks) {
    const yy = T + (H - T - B) * (1 - (v - yMin) / (yMax - yMin));
    kids.push(svg("line", { class: "grid", x1: L, x2: W - R, y1: yy, y2: yy }),
      svg("text", { x: L - 5, y: yy + 3, "text-anchor": "end" }, fmtNum(v)));
  }
  for (const v of xTicks) {
    const xx = L + (W - L - R) * (v / xMax);
    kids.push(svg("line", { class: "grid", x1: xx, x2: xx, y1: T, y2: H - B }),
      svg("text", { x: xx, y: H - 4, "text-anchor": v === 0 ? "start" : "middle" }, fmtNum(v)));
  }
  kids.push(svg("text", { class: "unit", x: W - R, y: H - 4, "text-anchor": "end" }, U.rng(0)[1]),
    svg("text", { class: "unit", x: L - 5, y: T - 1, "text-anchor": "end" }, U.alt(0)[1]),
    svg("line", { class: "ground", x1: L, x2: W - R, y1: y(ground), y2: y(ground) }));
  for (const t of tracks) {
    const key = status(t);
    const px = x(t.range_m), py = y(t.alt_m);
    const grp = svg("g", { "data-id": t.id, class: "pt" });
    if (!t.coasting && t.speed_mps > 5) {
      const [r2, a2] = ahead(t);
      grp.append(svg("line", { class: `vec s-${key}`, x1: px, y1: py, x2: x(r2), y2: y(a2) }));
    }
    const gl = glyph(key, 12, t.drone);
    gl.setAttribute("x", px - 6);
    gl.setAttribute("y", py - 6);
    grp.append(svg("circle", { class: "hit", cx: px, cy: py, r: 9 }), gl);
    if (selected("track", t.id) || S.hover === t.id) {
      grp.append(svg("path", { class: "sel", d: `M${px - 9} ${py - 4}v-5h5M${px + 4} ${py - 9}h5v5M${px + 9} ${py + 4}v5h-5M${px - 4} ${py + 9}h-5v-5` }));
    }
    kids.push(grp);
  }
  g.replaceChildren(...kids);
  $("profile-count").textContent = `${tracks.length} track${tracks.length === 1 ? "" : "s"}`;
}

function showTip(e, bold, rest) {
  const tip = $("tip");
  tip.replaceChildren(el("b", null, bold), document.createTextNode(`  ${rest}`));
  tip.hidden = false;
  tip.style.left = `${Math.min(e.clientX + 12, innerWidth - 330)}px`;
  tip.style.top = `${e.clientY - 44}px`;
}

// ---------- overview: the right column when nothing is selected ----------
function renderOverview() {
  if (!S.snap || !S.site || $("overview").hidden) return;
  renderScope();
  renderTiles();
  renderHist();
  renderProfile();
  renderRate();
  renderSensorRows();
}

// Small drawing helpers shared by the panels.
function cellBar(frac) {  // a bar cut into cells, filled to frac (0..1)
  const bar = el("span", "cells");
  const fill = el("i");
  fill.style.width = `${Math.max(0, Math.min(frac, 1)) * 100}%`;
  bar.append(fill);
  return bar;
}
const CELLS = 40;
function cellStrip(colorOf) {
  const g = svg("svg", { viewBox: `0 0 ${CELLS * 5} 12`, preserveAspectRatio: "none", "aria-hidden": "true" });
  for (let i = 0; i < CELLS; i++) g.append(svg("rect", { x: i * 5, y: 2, width: 3, height: 8, fill: colorOf(i) || "#1d2f3b" }));
  return g;
}
function mixBar(parts) {  // [[status, count], ...] as one strip of cells, in order
  const total = parts.reduce((a, [, n]) => a + n, 0);
  let acc = 0;
  const edges = parts.map(([key, n]) => [(acc += n) / (total || 1), COLOR[key]]);
  return cellStrip((i) => (total ? (edges.find(([x]) => (i + 0.5) / CELLS <= x) || [0, null])[1] : null));
}
function budgetBar(frac) {
  const color = frac > 0.9 ? COLOR.suspect : frac > 0.6 ? COLOR.checking : "#a3b3bd";
  return cellStrip((i) => ((i + 0.5) / CELLS <= frac ? color : null));
}
function sparkBars(vals) {
  const g = svg("svg", { viewBox: `0 0 ${Math.max(vals.length, 1) * 5} 12`, preserveAspectRatio: "none", "aria-hidden": "true" });
  const hi = Math.max(...vals, 1e-9);
  vals.forEach((v, i) => {
    const h = Math.max(1, (12 * v) / hi);
    g.append(svg("rect", { x: i * 5, y: 12 - h, width: 3, height: h, fill: COLOR.sensor }));
  });
  return g;
}
function ring(p, color) {  // trust as a ring gauge
  const r = 18, C = 2 * Math.PI * r;
  return svg("svg", { viewBox: "0 0 44 44", "aria-hidden": "true" },
    svg("circle", { cx: 22, cy: 22, r, fill: "none", stroke: "#1d2f3b", "stroke-width": 4 }),
    svg("circle", { cx: 22, cy: 22, r, fill: "none", stroke: color, "stroke-width": 4,
      "stroke-dasharray": `${(p * C).toFixed(1)} ${C.toFixed(1)}`, transform: "rotate(-90 22 22)" }),
    svg("text", { x: 22, y: 26, "text-anchor": "middle" }, fmtPct(p)));
}
const selBracket = (x, y, r) => svg("path", { class: "sel",
  d: `M${x - r} ${y - r + 5}v-5h5M${x + r - 5} ${y - r}h5v5M${x + r} ${y + r - 5}v5h-5M${x - r + 5} ${y + r}h-5v-5` });
// Messages per second from all sensors together, one value per 5 s bucket, oldest first.
function totalRate() {
  const hs = (S.snap.sensors || []).map((s) => s.rate_history || []);
  const n = Math.max(0, ...hs.map((h) => h.length));
  const out = new Array(n).fill(0);
  for (const h of hs) h.forEach((v, i) => { out[n - h.length + i] += v; });
  return out;
}

// Scope: every track by range and bearing from the site, north up, like a radar
// operator's display. The blue wedge is where the camera looks, the blue outline is how
// far the receivers have actually heard something, amber dashes are camera sightings no
// broadcast explains. Lines from each track show where it will be in 60 s, fading dots
// where it was over the last minute. The rotating sweep is decoration (style.css).
function renderScopeRange() {
  const rings = UNITS[S.units].rings;
  S.scopeIdx = Math.min(S.scopeIdx, rings.length - 1);
  $("scope-range").replaceChildren(...rings.map(([, label], i) => {
    const b = el("button", i === S.scopeIdx ? "on" : "", i === rings.length - 1 ? label : label.split(" ")[0]);
    b.type = "button";
    b.title = `Show the scope out to ${label}`;
    b.addEventListener("click", () => {
      S.scopeIdx = i;
      S.scopeSeen = null;  // a new range is not a sky full of new contacts
      localStorage.setItem("tessera.scope", String(i));
      renderScopeRange();
      renderScope();
    });
    return b;
  }));
}
function renderScope() {
  const g = $("scope");
  const [W] = boxSize(g);
  if (!W || !S.snap) return;
  const H = W, cx = W / 2, cy = H / 2, R = W / 2 - 24;
  g.setAttribute("viewBox", `0 0 ${W} ${H}`);
  const rings = UNITS[S.units].rings;
  const maxM = rings[S.scopeIdx][0], k = R / maxM;
  const xyRB = (r, b) => [cx + k * r * Math.sin(rad(b)), cy - k * r * Math.cos(rad(b))];
  const xyLL = (lat, lon) => xyRB(...fromSite(lat, lon));
  const path = (pts) => pts.map(([x, y], i) => `${i ? "L" : "M"}${x.toFixed(1)} ${y.toFixed(1)}`).join("");
  const kids = [svg("defs", {},
    svg("clipPath", { id: "scope-clip" }, svg("circle", { cx, cy, r: R })),
    svg("radialGradient", { id: "scope-beam", cx, cy, r: R, gradientUnits: "userSpaceOnUse" },
      svg("stop", { offset: "0", "stop-color": COLOR.sensor, "stop-opacity": "0.03" }),
      svg("stop", { offset: "1", "stop-color": COLOR.sensor, "stop-opacity": "0.32" })),
    svg("radialGradient", { id: "scope-disc", cx, cy, r: R, gradientUnits: "userSpaceOnUse" },
      svg("stop", { offset: "0", "stop-color": "#0e1d24" }),
      svg("stop", { offset: "0.75", "stop-color": "#08121a" }),
      svg("stop", { offset: "1", "stop-color": "#0b1820" }))),
  svg("circle", { class: "disc", cx, cy, r: R, fill: "url(#scope-disc)" })];
  const inner = svg("g", { "clip-path": "url(#scope-clip)" });
  if (S.layers.coverage) {
    const from = (cam) => {
      const [ox, oy] = xyLL(cam.lat, cam.lon);
      return [ox, oy, (b) => [ox + 2 * R * Math.sin(rad(b)), oy - 2 * R * Math.cos(rad(b))]];
    };
    for (const cam of Object.values(S.cameras)) {
      const [ox, oy, far] = from(cam);
      inner.append(svg("path", { class: "beam", fill: "url(#scope-beam)",
        d: `${path([[ox, oy], far(cam.heading_deg - cam.hfov_deg / 2), far(cam.heading_deg + cam.hfov_deg / 2)])}Z` }));
    }
    for (const b of S.snap.bearings || []) {
      const cam = S.cameras[b.sensor_id] || S.cameraSensor;
      if (!cam || b.track_id || b.bearing_deg == null) continue;
      const [ox, oy, far] = from(cam);
      const [ex, ey] = far(b.bearing_deg);
      inner.append(svg("line", { class: "unk", x1: ox, y1: oy, x2: ex, y2: ey }));
    }
  }
  for (const h of S.snap.heard || []) {  // a microphone array's direction to a rotor it hears
    const at = (S.site.sensors || []).find((x) => x.id === h.sensor_id);
    if (!at || h.bearing_deg == null) continue;
    const [ox, oy] = xyLL(at.lat, at.lon);
    inner.append(svg("line", { class: "unk heard", x1: ox, y1: oy,
      x2: ox + 2 * R * Math.sin(rad(h.bearing_deg)), y2: oy - 2 * R * Math.cos(rad(h.bearing_deg)) }));
  }
  if (S.layers.reach) {
    for (const sn of S.snap.sensors || []) {
      const at = (S.site.sensors || []).find((x) => x.id === sn.id);
      if (!at || !sn.reach_m || sn.id.startsWith("net-") || !sn.reach_m.some((r) => r > 0)) continue;
      const step = 360 / sn.reach_m.length, pts = [];
      sn.reach_m.forEach((r, i) => { for (const b of [i * step, (i + 1) * step]) pts.push(xyLL(...offsetLatLon(at.lat, at.lon, b, r))); });
      inner.append(svg("path", { class: "reach", d: `${path(pts)}Z` }));
    }
  }
  if (S.layers.zones) {
    for (const z of S.site.geofences || []) inner.append(svg("path", { class: "zone", d: `${path(z.polygon.map(([la, lo]) => xyLL(la, lo)))}Z` }));
  }
  kids.push(inner);
  // range rings, cross hairs and a compass
  rings.slice(0, S.scopeIdx + 1).forEach(([m, label], i) => {
    const r = k * m;
    kids.push(svg("circle", { class: `ring${i === S.scopeIdx ? " outer" : ""}`, cx, cy, r }),
      svg("text", { class: "rlbl", x: cx + r * 0.71 + 3, y: cy - r * 0.71 - 3 }, i === S.scopeIdx ? label : label.split(" ")[0]));
  });
  kids.push(svg("line", { class: "cross", x1: cx - R, x2: cx + R, y1: cy, y2: cy }),
    svg("line", { class: "cross", x1: cx, x2: cx, y1: cy - R, y2: cy + R }));
  kids.push(svg("circle", { class: "bezel", cx, cy, r: R + 7 }));
  for (let b = 0; b < 360; b += 5) {
    const major = b % 30 === 0, mid = b % 10 === 0, s = Math.sin(rad(b)), c = Math.cos(rad(b));
    const len = major ? 7 : mid ? 4 : 2;
    kids.push(svg("line", { class: `tick${major ? " major" : mid ? "" : " fine"}`, x1: cx + R * s, y1: cy - R * c,
      x2: cx + (R + len) * s, y2: cy - (R + len) * c }));
    if (!major) continue;
    const card = { 0: "N", 90: "E", 180: "S", 270: "W" }[b];
    kids.push(svg("text", { class: card ? "card" : "", x: cx + (R + 15) * s, y: cy - (R + 15) * c + 3.5, "text-anchor": "middle" },
      card || String(b).padStart(3, "0")));
  }
  kids.push(svg("rect", { class: "site", x: cx - 3.5, y: cy - 3.5, width: 7, height: 7 }));
  // tracks
  let beyond = 0;
  const onScope = new Set(), pings = [];
  for (const t of shownTracks()) {
    if (t.range_m > maxM) { beyond++; continue; }
    const key = status(t);
    const [px, py] = xyRB(t.range_m, t.bearing_deg);
    onScope.add(t.id);
    if (S.scopeSeen && !S.scopeSeen.has(t.id)) pings.push([px, py, COLOR[key]]);  // a new contact
    const grp = svg("g", { class: "blip", "data-id": t.id });
    // where it was over the last minute: about one dot every 8 s, fading with age
    const tr = t.trail || [];
    for (let i = tr.length - 1, n = 0; i >= 0 && n < 7; i -= Math.max(1, Math.round(tr.length / 7)), n++) {
      if (n === 0) continue;
      const [hx, hy] = xyLL(tr[i][0], tr[i][1]);
      grp.append(svg("circle", { class: `hist s-${key}`, cx: hx, cy: hy, r: 1.3, "fill-opacity": (0.75 - n * 0.1).toFixed(2) }));
    }
    if (!t.coasting && t.speed_mps > 5) {
      const [qx, qy] = xyLL(...offsetLatLon(t.lat, t.lon, t.heading_deg, t.speed_mps * 60));
      grp.append(svg("line", { class: `vec s-${key}`, x1: px, y1: py, x2: qx, y2: qy }));
    }
    const gl = glyph(key, 11, t.drone);
    gl.setAttribute("x", px - 5.5);
    gl.setAttribute("y", py - 5.5);
    grp.append(svg("circle", { class: "hit", cx: px, cy: py, r: 8 }),
      svg("g", { transform: `rotate(${t.drone ? 0 : Math.round(t.heading_deg)} ${px.toFixed(1)} ${py.toFixed(1)})` }, gl));
    const hot = selected("track", t.id) || S.hover === t.id;
    if (selected("track", t.id)) {
      // range and bearing from the site, read off like an operator would
      const U = UNITS[S.units], [rv, ru, rd] = U.rng(t.range_m);
      kids.push(svg("line", { class: "rbl", x1: cx, y1: cy, x2: px, y2: py }),
        svg("text", { class: "rbl-t", x: (cx + px) / 2 + 6, y: (cy + py) / 2 - 6 },
          `${rv.toFixed(rd)} ${ru}  ${bearingText(t.bearing_deg)}`));
    }
    if (hot) grp.append(selBracket(px, py, 9));
    if (hot || key === "suspect") grp.append(svg("text", { class: `bl ${key}`, x: px + 10, y: py - 7 }, name(t)));
    kids.push(grp);
  }
  g.replaceChildren(...kids);
  S.scopeSeen = onScope;
  for (const [x, y, color] of pings) burst("scope-fx", "ping", x, y, color, 1300);
  $("scope-note").textContent = `North up, centered on the site. ${beyond ? `${beyond} track${beyond === 1 ? "" : "s"} beyond ${rings[S.scopeIdx][1]}.` : `Every track is inside ${rings[S.scopeIdx][1]}.`}`;
}

// Picture: four numbers that say whether the system is healthy at a glance.
function tile(label, value, unit, sub, visual, title) {
  const d = el("div", "tile");
  d.title = title;
  const big = el("div", "big");
  big.append(el("b", null, value), el("span", null, unit));
  d.append(el("span", "lbl", label), big, el("div", "sub", sub), visual);
  return d;
}
function renderTiles() {
  const tracks = shownTracks();
  const by = { suspect: 0, checking: 0, trusted: 0, noid: 0 };
  for (const t of tracks) by[status(t)]++;
  const withId = tracks.length - by.noid;
  const sensors = S.snap.sensors || [];
  const live = sensors.filter((x) => x.status === "live").length;
  const rate = sensors.reduce((a, x) => a + (x.rate || 0), 0);
  const fus = S.snap.stats.fusion_ms;
  const drones = tracks.filter((t) => t.drone).length;
  $("tiles").replaceChildren(
    tile("Tracks", fmtNum(tracks.length), "", `${drones} drone${drones === 1 ? "" : "s"} · ${by.noid} no ID`,
      mixBar([["suspect", by.suspect], ["checking", by.checking], ["trusted", by.trusted], ["noid", by.noid]]),
      "Tracks on the picture now. The strip splits them by status: suspect, checking, trusted, no ID"),
    tile("Trusted", withId ? fmtNum((100 * by.trusted) / withId) : "-", "%", `${by.suspect} suspect · ${by.checking} checking`,
      mixBar([["trusted", by.trusted], ["checking", by.checking], ["suspect", by.suspect]]),
      "Share of tracks with a broadcast ID that the trust layer believes (P at least 90%)"),
    tile("Fusion", fus != null ? fmtNum(fus, 1) : "-", "ms", "of a 500 ms budget", budgetBar((fus || 0) / 500),
      "How long the server took for the last update: tracker, trust checks, threat scores and the snapshot. It has 500 ms before the next one"),
    tile("Messages", fmtNum(rate, rate < 10 ? 1 : 0), "/s", `${live} of ${sensors.length} sensors live`, sparkBars(totalRate().slice(-40)),
      "Messages per second from every sensor together, over the last 30 s. The bars are the last 200 s in 5 s steps"));
}

// Trust distribution: how many tracks sit at each level of P(genuine). A healthy picture
// piles up on the right; the dashed lines are the 10% and 90% status thresholds.
function renderHist() {
  const g = $("hist");
  const [W, H] = boxSize(g);
  if (!W) return;
  g.setAttribute("viewBox", `0 0 ${W} ${H}`);
  const ps = shownTracks().filter((t) => t.trust).map((t) => t.trust.p_genuine);
  const n = 10, counts = new Array(n).fill(0);
  for (const p of ps) counts[Math.min(n - 1, Math.floor(p * n))]++;
  S.histCounts = counts;
  const [, yMax, ticks] = niceRange(counts.concat([0]), 4);
  const L = 30, R = 10, T = 8, B = 18, bw = (W - L - R) / n;
  const y = (v) => T + (H - T - B) * (1 - v / yMax);
  const xp = (p) => L + (W - L - R) * p;
  const kids = [];
  for (const v of ticks) {
    kids.push(svg("line", { class: "grid", x1: L, x2: W - R, y1: y(v), y2: y(v) }),
      svg("text", { x: L - 5, y: y(v) + 3, "text-anchor": "end" }, fmtNum(v)));
  }
  counts.forEach((c, i) => {
    const key = i === 0 ? "suspect" : i === n - 1 ? "trusted" : "checking";
    const grp = svg("g", { class: "bar", "data-bin": i });
    grp.append(svg("rect", { class: "hit", x: L + i * bw, y: T, width: bw, height: H - T - B }));
    if (c) grp.append(svg("rect", { class: "v", x: L + i * bw + 1, y: y(c), width: bw - 2, height: H - B - y(c), fill: COLOR[key], rx: 1 }));
    kids.push(grp);
  });
  for (const p of [0.1, 0.9]) kids.push(svg("line", { class: "thr", x1: xp(p), x2: xp(p), y1: T, y2: H - B }));
  for (const p of [0, 0.1, 0.5, 0.9, 1]) {
    kids.push(svg("text", { x: xp(p), y: H - 5, "text-anchor": p === 0 ? "start" : p === 1 ? "end" : "middle" }, String(p)));
  }
  g.replaceChildren(...kids);
  $("hist-n").textContent = `P(genuine), ${ps.length} tracks`;
}

// Message rate: every sensor's messages per second added up, in 5 s steps.
function renderRate() {
  const g = $("rate");
  const [W, H] = boxSize(g);
  if (!W) return;
  g.setAttribute("viewBox", `0 0 ${W} ${H}`);
  const vals = totalRate();
  const [, yMax, ticks] = niceRange(vals.concat([0]), 1);
  const L = 30, R = 10, T = 8, B = 18, bw = (W - L - R) / Math.max(vals.length, 1);
  const y = (v) => T + (H - T - B) * (1 - v / yMax);
  S.rateGeom = { L, bw, vals };
  const kids = [];
  for (const v of ticks) {
    kids.push(svg("line", { class: "grid", x1: L, x2: W - R, y1: y(v), y2: y(v) }),
      svg("text", { x: L - 5, y: y(v) + 3, "text-anchor": "end" }, fmtNum(v)));
  }
  vals.forEach((v, i) => {
    if (v > 0) kids.push(svg("rect", { class: "v", x: L + i * bw + 0.5, y: y(v), width: Math.max(bw - 1, 1), height: H - B - y(v), fill: COLOR.sensor }));
  });
  kids.push(svg("line", { class: "cross", x1: 0, x2: 0, y1: T, y2: H - B, visibility: "hidden" }),
    svg("text", { x: L, y: H - 5 }, "-5 min"), svg("text", { x: W - R, y: H - 5, "text-anchor": "end" }, "now"));
  g.replaceChildren(...kids);
  $("rate-now").textContent = vals.length ? `${fmtNum(vals[vals.length - 1], 1)} msg/s latest` : "";
}

// Sensors: one row each, the same numbers as the chips but side by side.
function renderSensorRows() {
  const short = { adsb: "ADS-B", camera: "CAM", remoteid: "RID", acoustic: "MIC" };
  const head = el("div", "srow head");
  head.append(el("i"), el("div", null, "Sensor"), el("span", null, "Rate"), el("span", null, "Max reach"), el("span", null, "Last"));
  $("sensor-rows").replaceChildren(head, ...(S.snap.sensors || []).map((x) => {
    const b = el("button", "srow");
    b.type = "button";
    b.dataset.id = x.id;
    b.title = `${x.id}: ${sensorStatusText(x)}. Click for details.`;
    const reach = x.reach_m && !x.id.startsWith("net-") ? Math.max(...x.reach_m) : 0;
    const who = el("div");
    who.append(el("b", null, x.id.toUpperCase()), el("small", null, short[x.type] || x.type));
    b.append(el("i", `dot ${x.status}`), who,
      el("span", null, x.status === "live" ? `${fmtNum(x.rate, x.rate < 10 ? 1 : 0)}/s` : sensorWord(x.status)),
      el("span", null, reach ? fmt("rng", reach) : "-"),
      el("span", null, x.age_s == null ? "-" : `${fmtNum(x.age_s, x.age_s < 10 ? 1 : 0)} s`));
    return b;
  }));
}

function bindOverview() {
  renderScopeRange();
  const hoverTrack = (e) => {
    const b = e.target.closest("[data-id]");
    const t = b && S.snap && S.snap.tracks.find((x) => x.id === b.dataset.id);
    setHover(t ? t.id : null);
    if (t) showTip(e, name(t), `${fmt("rng", t.range_m)} at ${bearingText(t.bearing_deg)}, ${fmt("alt", t.alt_m)}, ${STATUS[status(t)].toLowerCase()}`);
    else $("tip").hidden = true;
  };
  const leave = () => { $("tip").hidden = true; setHover(null); };
  const scope = $("scope");
  scope.addEventListener("click", (e) => {
    const b = e.target.closest("[data-id]");
    if (b) select("track", b.dataset.id, { reveal: true });
  });
  scope.addEventListener("mousemove", hoverTrack);
  scope.addEventListener("mouseleave", leave);
  const hist = $("hist");
  hist.addEventListener("mousemove", (e) => {
    const b = e.target.closest("[data-bin]");
    if (!b || !S.histCounts) { $("tip").hidden = true; return; }
    const i = +b.dataset.bin, c = S.histCounts[i];
    const band = i === 0 ? "suspect" : i === 9 ? "trusted" : "checking";
    showTip(e, `P ${(i / 10).toFixed(1)} to ${((i + 1) / 10).toFixed(1)}`, `${c} track${c === 1 ? "" : "s"} (${band})`);
  });
  hist.addEventListener("mouseleave", () => { $("tip").hidden = true; });
  const rate = $("rate");
  rate.addEventListener("mousemove", (e) => {
    const gm = S.rateGeom;
    if (!gm || !gm.vals.length || !S.snap) return;
    const r = rate.getBoundingClientRect();
    const i = Math.floor((e.clientX - r.left - gm.L) / gm.bw);
    const cross = rate.querySelector(".cross");
    if (i < 0 || i >= gm.vals.length) { $("tip").hidden = true; cross.setAttribute("visibility", "hidden"); return; }
    const xc = gm.L + (i + 0.5) * gm.bw;
    cross.setAttribute("x1", xc);
    cross.setAttribute("x2", xc);
    cross.setAttribute("visibility", "visible");
    const ms = S.snap.ts - (gm.vals.length - i) * 5000;
    showTip(e, `${fmtTime(ms)}Z`, `${fmtNum(gm.vals[i], 1)} messages per second`);
  });
  rate.addEventListener("mouseleave", () => { $("tip").hidden = true; const c = rate.querySelector(".cross"); if (c) c.setAttribute("visibility", "hidden"); });
  $("sensor-rows").addEventListener("click", (e) => {
    const r = e.target.closest(".srow[data-id]");
    if (r) select("sensor", r.dataset.id);
  });
  const blocks = $("blocks");
  blocks.addEventListener("click", (e) => {
    const b = e.target.closest(".blk");
    if (b) select("track", b.dataset.id, { reveal: true });
  });
  blocks.addEventListener("mouseover", (e) => {
    const b = e.target.closest(".blk");
    if (b) setHover(b.dataset.id);
  });
  blocks.addEventListener("mouseout", (e) => {
    const to = e.relatedTarget;
    if (!(to && to.closest && to.closest(".blk"))) setHover(null);
  });
}

// ---------- data blocks on the map ----------
// Each track gets an HTML label tied to its symbol by a leader line, the way radar
// displays draw them. Anything that needs attention shows the full block (callsign,
// trust, altitude, speed, climb arrow); trusted traffic shows just the callsign. Each
// block takes one of four corners around its symbol and keeps it while it fits, so
// labels don't jump around or cover each other or other aircraft.
const toWindow = (scene, pos) => (Cesium.SceneTransforms.worldToWindowCoordinates
  || Cesium.SceneTransforms.wgs84ToWindowCoordinates)(scene, pos);
function updateBlock(rec) {
  const t = rec.data;
  if (!rec.blk) {
    const div = el("div", "blk");
    div.dataset.id = t.id;
    const line = svg("line", {});
    $("blocks").append(div);
    $("leaders").append(line);
    rec.blk = { div, line, slot: 0, w: 0, h: 0, sig: "", vis: true };
  }
  const b = rec.blk, key = status(t);
  const hot = selected("track", t.id) || S.hover === t.id;
  const full = hot || key !== "trusted";
  b.show = !rec.hidden && (S.layers.labels || hot);
  b.prio = hot ? 0 : { suspect: 1, checking: 2, noid: 3, trusted: 4 }[key];
  const st = key === "noid" ? "no ID" : t.trust ? `${{ suspect: "suspect", checking: "checking", trusted: "trusted" }[key]} ${fmtPct(t.trust.p_genuine)}` : "";
  const climb = (t.vrate_mps || 0) > 1 ? "  ↑" : (t.vrate_mps || 0) < -1 ? "  ↓" : "";
  const l2 = `${fmt("alt", t.alt_m)}  ${fmt("spd", t.speed_mps)}${climb}`;
  const sig = [full, hot, key, name(t), st, l2].join("|");
  const cls = `blk s-${key} ${full ? "full" : "compact"}${hot ? " hot" : ""}`;
  if (b.cls !== cls) {
    if (b.cls && key === "suspect" && !b.cls.includes("s-suspect")) lockOn(b);  // just turned suspect
    b.cls = cls;
    b.div.className = cls;
    b.line.setAttribute("stroke", COLOR[key]);
    b.line.setAttribute("stroke-opacity", full ? "0.85" : "0.35");
  }
  if (sig !== b.sig) {
    b.sig = sig;
    b.w = 0;  // measure again before the next placement
    if (full) {
      const l1 = el("div", "l1");
      l1.append(el("b", null, name(t)), el("span", "st", st));
      b.div.replaceChildren(l1, el("div", "l2", l2));
    } else {
      b.div.replaceChildren(document.createTextNode(name(t)));
    }
  }
}
// A "target lock" on a data block: brackets close in on it once, when the trust layer
// first calls that aircraft a suspected spoof. Only transform and opacity move.
function lockOn(b) {
  if (REDUCED_MOTION.matches) return;
  const fx = el("i", "lock");
  b.div.append(fx);
  setTimeout(() => fx.remove(), 1600);
}
// One-off effects. They only ever move transform and opacity, so the GPU draws them
// without the page being laid out or repainted, and they skip themselves for people who
// ask their system for less motion.
function burst(layerId, cls, x, y, color, ms) {  // a ring that grows and fades at (x, y)
  if (REDUCED_MOTION.matches) return;
  const fx = el("i", cls);
  fx.style.left = `${x}px`;
  fx.style.top = `${y}px`;
  fx.style.color = color;
  $(layerId).append(fx);
  setTimeout(() => fx.remove(), ms);
}
function flash(target, pseudoElement, ms) {  // a pseudo-element drawn in style.css, played once
  if (REDUCED_MOTION.matches || !target.animate) return;
  const frames = {
    "::before": [{ opacity: 0, transform: "scale(1.03)" }, { opacity: 1, offset: 0.25 }, { opacity: 0, transform: "scale(1)" }],
    "::after": [{ opacity: 0.9, transform: "translateY(0)" }, { opacity: 0, transform: "translateY(240px)" }],
  };
  target.animate(frames[pseudoElement], { duration: ms, easing: "cubic-bezier(.2, .7, .2, 1)", pseudoElement });
}
function hideBlock(b) {
  if (!b.vis) return;
  b.vis = false;
  b.div.style.display = "none";
  b.line.style.display = "none";
}
function showBlock(b) {
  if (b.vis) return;
  b.vis = true;
  b.div.style.display = "";
  b.line.style.display = "";
}
function placeBlocks() {
  if (!S.tracks.size) return;
  const v = S.viewer, scene = v.scene;
  const far = v.camera.positionCartographic.height > 400000;
  const occ = is2D() ? null : new Cesium.EllipsoidalOccluder(Cesium.Ellipsoid.WGS84, v.camera.positionWC);
  const W = scene.canvas.clientWidth, H = scene.canvas.clientHeight;
  const items = [];
  for (const rec of S.tracks.values()) {
    const b = rec.blk;
    if (!b) continue;
    let p = null;
    if (b.show && !far) {
      const pos = deadReckon(rec, 0);
      if (!occ || occ.isPointVisible(pos)) p = toWindow(scene, pos);
    }
    if (!p || p.x < 0 || p.y < 0 || p.x > W || p.y > H) { hideBlock(b); continue; }
    items.push({ rec, p, sym: { x: p.x - 9, y: p.y - 9, w: 18, h: 18 } });
  }
  const placed = items.map((it) => it.sym);  // symbols are obstacles too
  items.sort((a, c) => a.rec.blk.prio - c.rec.blk.prio);
  // Measure every block whose text changed first, then place them all: reading a size
  // between writes made the browser lay the page out again for each one.
  const unmeasured = items.map((it) => it.rec.blk).filter((b) => !b.w);
  for (const b of unmeasured) showBlock(b);
  for (const b of unmeasured) { b.w = b.div.offsetWidth; b.h = b.div.offsetHeight; }
  for (const { rec, p, sym } of items) {
    const b = rec.blk;
    let choice = null;
    for (const s of [b.slot, 0, 1, 2, 3]) {
      const r = slotRect(p, s, b);
      if (r.x < 0 || r.y < 0 || r.x + r.w > W || r.y + r.h > H) continue;
      if (!placed.some((q) => q !== sym && overlaps(q, r))) { choice = [s, r]; break; }
    }
    if (!choice) {
      if (b.prio >= 4) { hideBlock(b); continue; }  // a crowded trusted label can wait
      choice = [b.slot, slotRect(p, b.slot, b)];
    }
    const [slot, r] = choice;
    b.slot = slot;
    placed.push(r);
    showBlock(b);
    // Only touch the page when something moved: most frames nothing has, and every
    // write makes the browser restyle and repaint the labels.
    const tr = `translate(${Math.round(r.x)}px, ${Math.round(r.y)}px)`;
    if (tr !== b.tr) { b.tr = tr; b.div.style.transform = tr; }
    const [sx, sy] = SLOTS[slot];
    const ex = sx > 0 ? r.x : r.x + r.w, ey = sy < 0 ? r.y + r.h : r.y;  // the corner nearest the symbol
    const d = Math.hypot(ex - p.x, ey - p.y) || 1;
    const x1 = Math.round(p.x + ((ex - p.x) * 10) / d), y1 = Math.round(p.y + ((ey - p.y) * 10) / d);
    const lk = `${x1} ${y1} ${Math.round(ex)} ${Math.round(ey)}`;
    if (lk !== b.lk) {
      b.lk = lk;
      b.line.setAttribute("x1", x1);
      b.line.setAttribute("y1", y1);
      b.line.setAttribute("x2", Math.round(ex));
      b.line.setAttribute("y2", Math.round(ey));
    }
  }
}

// What the map camera is doing, under the range readout.
function updateView() {
  const c = S.viewer.camera;
  if (S.viewer.scene.mode === Cesium.SceneMode.MORPHING) { $("view-info").textContent = "VIEW switching"; return; }
  $("view-info").textContent = `VIEW ${is2D() ? "2D" : "3D"}  HDG ${bearingText(Cesium.Math.toDegrees(c.heading))}  EYE ${fmt("rng", c.positionCartographic.height)}`;
}

// ---------- live connection ----------
function connect() {
  const link = $("link");
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}${api("/ws")}`);
  ws.onopen = () => { link.classList.add("on"); link.lastChild.textContent = "Connected"; };
  ws.onclose = (e) => {
    // this simulation ended (the server restarted, or it sat unwatched): start it again
    if (e.code === 4404 && SIM_AT) { location.reload(); return; }
    link.classList.remove("on");
    link.lastChild.textContent = "Offline";
    setTimeout(connect, 2000);
  };
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.type === "site") setSite(msg);
    else if (msg.type === "snapshot") onSnapshot(msg);
  };
}

function onSnapshot(snap) {
  S.snap = snap;
  S.wall = performance.now();
  recordPicture(snap);
  S.playback = snap.playback || null;
  S.clockRate = S.playback ? (S.playback.paused ? 0 : S.playback.speed) : 1;
  const seen = new Set();
  for (const t of snap.tracks) {
    seen.add(t.id);
    upsertTrack(t);
  }
  for (const [id, rec] of S.tracks) {
    if (seen.has(id)) continue;
    for (const e of [rec.entity, rec.mark, rec.trail, rec.leader, rec.drop]) S.viewer.entities.remove(e);
    if (rec.blk) { rec.blk.div.remove(); rec.blk.line.remove(); }
    S.tracks.delete(id);
    if (selected("track", id)) select(null);
  }
  drawRays(snap.bearings || []);
  drawReach(snap.sensors || []);
  drawDroneWifi(snap.drone_wifi || []);
  drawHeard(snap.heard || []);
  const inZone = {};
  for (const t of snap.tracks) for (const z of t.zones || []) inZone[z] = (inZone[z] || 0) + 1;
  for (const z of S.zoneEnts) {
    const n = inZone[z.name] || 0;
    const text = `ZONE  ${S.privacy ? "" : z.name.toUpperCase()}${n ? `  ${n} INSIDE` : ""}`;
    if (z.shownText === text) continue;  // a new material makes Cesium rebuild the polygon
    z.shownText = text;
    z.fill.polygon.material = Cesium.Color.fromCssColorString(COLOR.zone).withAlpha(n ? 0.2 : 0.07);
    z.label.label.text = text;
  }
  updateSelectionOverlays();
  renderLive();
  schedulePanels();
  maybeFetchHistory();
}

// ---------- tracks on the map ----------
function upsertTrack(t) {
  const v = S.viewer;
  let rec = S.tracks.get(t.id);
  if (!rec) {
    rec = { data: t };
    const pos = new Cesium.CallbackProperty(() => deadReckon(rec, 0), false);
    rec.entity = v.entities.add({
      id: `trk:${t.id}`, position: pos,
      billboard: {
        image: planeIcon("noid"), width: 22, height: 22,
        alignedAxis: new Cesium.CallbackProperty(() => (is2D() ? Cesium.Cartesian3.ZERO : Cesium.Cartesian3.UNIT_Z), false),
        rotation: new Cesium.CallbackProperty(() => (rec.data.drone ? 0
          : -rad(rec.data.heading_deg) + (is2D() ? S.viewer.camera.heading : 0)), false),
      },
      label: { font: mapFont(11), fillColor: Cesium.Color.fromCssColorString(COLOR.ink),
        showBackground: true, backgroundColor: Cesium.Color.fromCssColorString(COLOR.bg).withAlpha(0.72),
        backgroundPadding: new Cesium.Cartesian2(5, 3), horizontalOrigin: Cesium.HorizontalOrigin.LEFT,
        verticalOrigin: Cesium.VerticalOrigin.CENTER, pixelOffset: new Cesium.Cartesian2(17, 0),
        distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 150000) },
    });
    rec.mark = v.entities.add({ id: `mark:${t.id}`, position: pos, billboard: { image: markIcon("", false), width: 34, height: 34 } });
    rec.trail = v.entities.add({ polyline: { width: 1.5, positions: [] } });
    rec.leader = v.entities.add({ polyline: { width: 1, arcType: Cesium.ArcType.NONE,
      positions: new Cesium.CallbackProperty(() => [deadReckon(rec, 0), deadReckon(rec, 60)], false) } });
    rec.drop = v.entities.add({ polyline: { width: 1, material: Cesium.Color.WHITE.withAlpha(0.35), arcType: Cesium.ArcType.NONE,
      positions: new Cesium.CallbackProperty(() => {
        const p = deadReckon(rec, 0);
        const c = Cesium.Cartographic.fromCartesian(p);
        return c ? [p, Cesium.Cartesian3.fromRadians(c.longitude, c.latitude, S.groundHeight)] : [p, p];
      }, false) } });
    S.tracks.set(t.id, rec);
  }
  rec.data = t;
  rec.receivedAt = S.wall;
  rec.base = Cesium.Cartesian3.fromDegrees(t.lon, t.lat, t.alt_m);
  rec.frame = Cesium.Transforms.eastNorthUpToFixedFrame(rec.base);
  rec.trail.polyline.positions = Cesium.Cartesian3.fromDegreesArrayHeights(t.trail.flatMap(([la, lo, al]) => [lo, la, al]));
  restyle(rec);
}

// Looks that depend on status, selection, hover, units and layers.
function restyle(rec) {
  const t = rec.data;
  const key = status(t);
  const sel = selected("track", t.id);
  const hot = sel || S.hover === t.id;
  const color = Cesium.Color.fromCssColorString(COLOR[key]);
  const b = rec.entity.billboard;
  b.image = t.drone ? droneIcon(key) : planeIcon(key);
  b.color = Cesium.Color.WHITE.withAlpha(t.coasting ? 0.45 : 1);
  b.scale = hot ? 1.25 : 1;
  rec.mark.billboard.image = markIcon(key === "suspect" || key === "noid" ? key : "", sel);
  rec.mark.billboard.scale = hot ? 1.15 : 1;
  rec.entity.label.show = false;  // labels are HTML data blocks (updateBlock)
  rec.trail.show = S.layers.trails || sel;
  rec.trail.polyline.width = sel ? 2.5 : 1.5;
  rec.trail.polyline.material = color.withAlpha(sel ? 0.9 : 0.35);
  rec.leader.show = (S.layers.leaders || sel) && !t.coasting && t.speed_mps > 5;
  rec.leader.polyline.material = color.withAlpha(sel ? 0.9 : 0.5);
  rec.drop.show = sel && !is2D();
  rec.hidden = maskedOut(t);
  if (rec.hidden) S.everHidden.add(t.id);
  rec.entity.show = rec.mark.show = !rec.hidden;
  if (rec.hidden) rec.trail.show = rec.leader.show = rec.drop.show = false;
  updateBlock(rec);
}
function restyleAll() { for (const rec of S.tracks.values()) restyle(rec); updateSelectionOverlays(); }

// Smooth motion between updates: slide each aircraft along its velocity at the playback
// speed. `ahead` adds seconds (the heading line looks 60 s ahead).
function deadReckon(rec, ahead) {
  const t = rec.data;
  if (t.coasting && !ahead) return rec.base;
  const dt = Math.min(t.age_s + S.clockRate * (performance.now() - rec.receivedAt) / 1000, 5) + ahead;
  const h = rad(t.heading_deg);
  const enu = new Cesium.Cartesian3(t.speed_mps * Math.sin(h) * dt, t.speed_mps * Math.cos(h) * dt,
    (t.vrate_mps || 0) * Math.min(dt, 10));
  return Cesium.Matrix4.multiplyByPoint(rec.frame, enu, new Cesium.Cartesian3());
}

// What the camera sees right now: solid blue lines to aircraft it matched, dashed amber
// lines to objects no broadcast explains.
function drawRays(bearings) {
  const v = S.viewer;
  for (const e of S.rays) v.entities.remove(e);
  S.rays = [];
  for (const b of bearings) {
    // each line starts at the camera that saw it (an unnamed frame: the first camera)
    const cam = S.cameras[b.sensor_id] || S.cameraSensor;
    if (!cam || b.bearing_deg == null) continue;
    const origin = Cesium.Cartesian3.fromDegrees(cam.lon, cam.lat, cam.alt_m);
    const frame = Cesium.Transforms.eastNorthUpToFixedFrame(origin);
    // A camera measures direction, not distance: a matched sighting ends at the aircraft
    // it was matched to, an unexplained one fades out along its bearing.
    const target = b.track_id && S.tracks.get(b.track_id);
    if (target && target.hidden) continue;
    const az = rad(b.bearing_deg), elev = rad(b.elevation_deg), r = 6000;
    const end = target ? target.base : Cesium.Matrix4.multiplyByPoint(frame, new Cesium.Cartesian3(
      r * Math.cos(elev) * Math.sin(az), r * Math.cos(elev) * Math.cos(az), r * Math.sin(elev)), new Cesium.Cartesian3());
    const matched = !!target;
    S.rays.push(v.entities.add({ show: S.layers.coverage, polyline: {
      positions: [origin, end], width: matched ? 1 : 1.5, arcType: Cesium.ArcType.NONE,
      material: matched ? Cesium.Color.fromCssColorString(COLOR.sensor).withAlpha(0.45)
        : new Cesium.PolylineDashMaterialProperty({ color: Cesium.Color.fromCssColorString(COLOR.checking), dashLength: 10 }),
    } }));
  }
}

// A drone's Wi-Fi heard by a scanner: a dashed amber ring around that scanner, since
// Wi-Fi says a drone is within a few hundred meters but not where.
function drawDroneWifi(list) {
  const key = JSON.stringify(list.map((d) => [d.sensor_id, d.make]));
  if (key === S.wifiKey) return;  // re-adding the same entities makes Cesium rebuild them
  S.wifiKey = key;
  const v = S.viewer;
  for (const e of S.wifiEnts) v.entities.remove(e);
  S.wifiEnts = [];
  const bySensor = {};
  for (const d of list) (bySensor[d.sensor_id] = bySensor[d.sensor_id] || []).push(d.make);
  for (const [sid, makes] of Object.entries(bySensor)) {
    const at = (S.site.sensors || []).find((x) => x.id === sid);
    if (!at) continue;
    const ring = [];
    for (let b = 0; b <= 360; b += 6) ring.push(offsetLatLon(at.lat, at.lon, b, 300));
    S.wifiEnts.push(v.entities.add({ polyline: { width: 1.5,
      positions: Cesium.Cartesian3.fromDegreesArrayHeights(ring.flatMap(([la, lo]) => [lo, la, S.groundHeight])),
      material: new Cesium.PolylineDashMaterialProperty({ color: Cesium.Color.fromCssColorString(COLOR.checking), dashLength: 12 }) } }),
    v.entities.add({ position: Cesium.Cartesian3.fromDegrees(...offsetLatLon(at.lat, at.lon, 0, 300).reverse(), S.groundHeight),
      label: { text: `DRONE WI-FI  ${[...new Set(makes)].join(", ").toUpperCase()}`, font: mapFont(10),
        fillColor: Cesium.Color.fromCssColorString(COLOR.checking), showBackground: true,
        backgroundColor: Cesium.Color.fromCssColorString(COLOR.bg).withAlpha(0.75),
        verticalOrigin: Cesium.VerticalOrigin.BOTTOM, disableDepthTestDistance: Number.POSITIVE_INFINITY,
        distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 60000) } }));
  }
}

// A microphone hearing a rotor: a dashed ring of how far a small drone can be heard
// (400 m), and with a mic array a line toward where the sound came from.
const HEARD_RANGE_M = 400;
function drawHeard(list) {
  const key = JSON.stringify(list.map((h) => [h.sensor_id, Math.round(h.fundamental_hz),
    h.bearing_deg == null ? null : Math.round(h.bearing_deg / 2) * 2]));  // 2° steps: no jitter rebuilds
  if (key === S.heardKey) return;
  S.heardKey = key;
  const v = S.viewer;
  for (const e of S.heardEnts) v.entities.remove(e);
  S.heardEnts = [];
  const amber = Cesium.Color.fromCssColorString(COLOR.checking);
  const ground = (pts) => Cesium.Cartesian3.fromDegreesArrayHeights(pts.flatMap(([la, lo]) => [lo, la, S.groundHeight]));
  for (const h of list) {
    const at = (S.site.sensors || []).find((x) => x.id === h.sensor_id);
    if (!at) continue;
    const ring = [];
    for (let b = 0; b <= 360; b += 6) ring.push(offsetLatLon(at.lat, at.lon, b, HEARD_RANGE_M));
    S.heardEnts.push(v.entities.add({ polyline: { width: 1.5, positions: ground(ring),
      material: new Cesium.PolylineDashMaterialProperty({ color: amber, dashLength: 6 }) } }));
    if (h.bearing_deg != null) {
      S.heardEnts.push(v.entities.add({ polyline: { width: 2.5,
        positions: ground([[at.lat, at.lon], offsetLatLon(at.lat, at.lon, h.bearing_deg, HEARD_RANGE_M)]),
        material: new Cesium.PolylineArrowMaterialProperty(amber) } }));
    }
    S.heardEnts.push(v.entities.add({ position: Cesium.Cartesian3.fromDegrees(...offsetLatLon(at.lat, at.lon, 180, HEARD_RANGE_M).reverse(), S.groundHeight),
      label: { text: `DRONE SOUND  ${fmtNum(h.fundamental_hz, 0)} HZ${h.bearing_deg != null ? `  ${fmtNum(h.bearing_deg, 0)}°` : ""}`,
        font: mapFont(10), fillColor: amber, showBackground: true,
        backgroundColor: Cesium.Color.fromCssColorString(COLOR.bg).withAlpha(0.75),
        verticalOrigin: Cesium.VerticalOrigin.TOP, disableDepthTestDistance: Number.POSITIVE_INFINITY,
        distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 60000) } }));
  }
}

// ---------- selection and actions ----------
function select(kind, id, opts = {}) {
  const next = kind ? { kind, id } : null;
  if (next && !selected(kind, id)) S.acquire = true;  // the inspector brackets close in once it's drawn
  if (!(next && selected(kind, id))) {
    stopFollow();
    S.history = null;
    S.historyFor = null;
    S.chartHover = {};
  }
  S.sel = next;
  $("overview").hidden = !!next;
  $("inspector").hidden = !next;
  restyleAll();
  renderAll();
  if (next && kind === "track") {
    maybeFetchHistory();
    if (opts.reveal) {
      const row = $("track-list").querySelector(`.trk[data-id="${CSS.escape(id)}"]`);
      if (row) row.scrollIntoView({ block: "nearest" });
      if (!onScreen(id)) zoomTo(id);
    }
  }
}

function onScreen(id) {
  const rec = S.tracks.get(id);
  if (!rec) return false;
  const T = Cesium.SceneTransforms;
  const p = (T.worldToWindowCoordinates || T.wgs84ToWindowCoordinates)(S.viewer.scene, deadReckon(rec, 0));
  const c = S.viewer.scene.canvas;
  return !!p && p.x > 0 && p.y > 0 && p.x < c.clientWidth && p.y < c.clientHeight;
}
function zoomTo(id) {
  const rec = S.tracks.get(id);
  if (!rec) return;
  const c = S.viewer.camera;
  c.flyToBoundingSphere(new Cesium.BoundingSphere(deadReckon(rec, 0), 1),
    // drones fly low and slow, so get much closer than for an airliner
    { offset: new Cesium.HeadingPitchRange(c.heading, is2D() ? -Math.PI / 2 : rad(-40), rec.data.drone ? 1500 : 14000), duration: 1.0 });
}
function toggleFollow(id) {
  const rec = S.tracks.get(id);
  if (!rec) return;
  S.follow = !S.follow;
  S.viewer.trackedEntity = S.follow ? rec.entity : undefined;
  renderInspector();
  renderNote();
}
function stopFollow() {
  if (S.follow) { S.follow = false; S.viewer.trackedEntity = undefined; }
}
// An alert opens its track, or for something with no track (an unknown object, a drone's
// Wi-Fi) the sensor that noticed it.
function openEvent(kind, trackId, sensorId) {
  if (trackId && S.tracks.has(trackId)) select("track", trackId, { reveal: true });
  else if (opensSensor(kind, sensorId)) select("sensor", sensorById(sensorId).id);
}
// An alert with no track opens the sensor it's about: the camera that saw something no
// broadcast explains, or the sensor whose messages the intake gate refused.
const opensSensor = (kind, sensorId) => (kind === "unidentified" || (kind === "intake" && !!sensorId))
  && !!sensorById(sensorId);
const sensorById = (id) => (S.site.sensors || []).find((s) => s.id === id)
  || (id === undefined || id === null ? S.cameraSensor : null);

async function maybeFetchHistory() {
  if (!S.sel || S.sel.kind !== "track") return;
  const id = S.sel.id;
  if (S.historyFor === id && performance.now() - S.historyAt < 2000) return;
  S.historyAt = performance.now();
  try {
    const r = await fetch(api(`/api/tracks/${encodeURIComponent(id)}/history`));
    if (!r.ok || !selected("track", id)) return;
    S.history = await r.json();
    S.historyFor = id;
    renderInspector();
  } catch (e) { /* the next snapshot tries again */ }
}

async function setPlayback(change) {
  const r = await fetch(api("/api/playback"), { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(change) });
  if (!r.ok) return;
  // re-anchor the smooth motion at the old speed before switching to the new one
  const now = performance.now();
  for (const rec of S.tracks.values()) {
    rec.data = { ...rec.data, age_s: rec.data.age_s + S.clockRate * (now - rec.receivedAt) / 1000 };
    rec.receivedAt = now;
  }
  S.playback = await r.json();
  S.clockRate = S.playback.paused ? 0 : S.playback.speed;
  renderPlayback();
  renderNote();
}

// ---------- panels ----------
function renderAll() {
  renderLive();
  renderEvents();
  renderOverview();
}

// What has to be right the moment a snapshot lands: the header, the track table, the
// open inspector. The heavier panels follow over the next few frames (schedulePanels).
function renderLive() {
  renderTop();
  renderList();
  renderInspector();
  renderPlayback();
  renderNote();
  // the map frame turns red while anything on screen is a suspected spoof
  $("mapwrap").classList.toggle("alarm", shownTracks().some((t) => status(t) === "suspect"));
}

// The event log and the overview panels, one step per task. Doing them all at once took
// about 15 ms, long enough to drop a frame twice a second; between tasks the browser can
// draw a frame. (A message channel, not requestAnimationFrame or setTimeout, because
// those slow to once a second in a background window and the panels would lag.)
const PANEL_STEPS = [
  () => renderEvents(),
  () => overviewShown() && renderScope(),
  () => overviewShown() && (renderTiles(), renderHist()),
  () => overviewShown() && (renderProfile(), renderRate(), renderSensorRows()),
];
const overviewShown = () => !!(S.snap && S.site && !$("overview").hidden);
let panelStep = -1;  // -1: nothing queued
const panelChannel = new MessageChannel();
panelChannel.port1.onmessage = () => {
  PANEL_STEPS[panelStep++]();
  if (panelStep < PANEL_STEPS.length) panelChannel.port2.postMessage(0);
  else panelStep = -1;
};
function schedulePanels() {
  const queued = panelStep >= 0;
  panelStep = 0;  // a newer snapshot starts the round again
  if (!queued) panelChannel.port2.postMessage(0);
}

function renderTop() {
  for (const b of $("units").querySelectorAll("button")) b.classList.toggle("on", b.dataset.units === S.units);
  const snap = S.snap;
  if (!snap) return;
  $("clock").textContent = `${fmtTime(snap.ts)}Z`;
  const ms = snap.stats.fusion_ms;
  $("fusion").textContent = ms != null ? `${fmtNum(ms, 1)}\u202Fms` : "-";  // thin no-break space: never wraps
  if (ms != null && snap.ts !== S.fusionAt) {
    S.fusionAt = snap.ts;
    S.fusionHist.push(ms);
    if (S.fusionHist.length > 120) S.fusionHist.shift();  // a minute at two updates a second
  }
  renderFusionSpark();
  renderIntakeBadge();
  const suspects = shownTracks().filter((t) => status(t) === "suspect").length;
  $("alerts").classList.toggle("hot", suspects > 0);
  if (S.lastSuspects != null && suspects > S.lastSuspects) flash($("alerts"), "::before", 900);
  S.lastSuspects = suspects;
  $("alert-n").textContent = suspects;
  $("alert-sub").textContent = suspects ? (suspects === 1 ? "suspect" : "suspects") : "clear";
  const intake = (snap.intake && snap.intake.sensors) || {};
  const chips = (snap.sensors || []).map((s) => {
    const warn = intakeWarning(intake[s.id]);
    const b = el("button", `chip${selected("sensor", s.id) ? " on" : ""}${warn ? " warn" : ""}`);
    b.type = "button";
    b.title = `${s.id}: ${sensorStatusText(s)}${warn ? `. ${warn}` : ""}. Click for details.`;
    b.append(el("i", `dot ${s.status}`), el("span", null, s.id.toUpperCase()),
      el("span", "st", s.status === "live" ? `${fmtNum(s.rate, s.rate < 10 ? 1 : 0)}/s` : sensorWord(s.status)));
    b.addEventListener("click", () => select("sensor", s.id));
    return b;
  });
  $("sensor-chips").replaceChildren(...chips);
}
// A minute of fusion times as a sparkline; the line turns amber past half the budget.
function renderFusionSpark() {
  const g = $("fusion-spark"), h = S.fusionHist;
  if (h.length < 2) { g.replaceChildren(); return; }
  const W = 64, H = 16, top = Math.max(20, ...h) * 1.15;
  const pts = h.map((v, i) => `${((i / 119) * W + (W - ((h.length - 1) / 119) * W)).toFixed(1)},${(H - 1 - (v / top) * (H - 2)).toFixed(1)}`);
  const hot = h[h.length - 1] > 250;
  g.replaceChildren(svg("polyline", { points: pts.join(" "), class: hot ? "hot" : "" }),
    svg("circle", { cx: W - 1.5, cy: pts[pts.length - 1].split(",")[1], r: 1.6, class: hot ? "hot" : "" }));
  $("fusion").classList.toggle("hot", hot);
}
// What the intake gate says is wrong with a sensor, in a few words, or null.
function intakeWarning(i) {
  if (!i) return null;
  if (i.clock_ok === false) return `Its clock is ${fmtNum(Math.abs(i.clock_offset_s), 1)} s ${i.clock_offset_s > 0 ? "fast" : "slow"}`;
  const refused = Object.values(i.rejected || {}).reduce((a, n) => a + n, 0);
  return refused ? `${fmtNum(refused)} of its messages were refused` : null;
}
// The source badge: whether live messages must be signed.
function renderIntakeBadge() {
  const i = S.snap && S.snap.intake, b = $("intake-badge");
  b.hidden = !(i && S.snap.mode === "live");
  if (b.hidden) return;
  b.textContent = i.signed ? "SIGNED" : "UNSIGNED";
  b.className = `badge ${i.signed ? "ok" : "warn"}`;
  b.title = i.signed ? "Only messages signed with a sensor's own key are accepted"
    : "No keys on file (config/node_keys.json): anyone who can reach the broker could send detections";
}
const sensorWord = (st) => ({ live: "Live", stale: "Stale", offline: "Offline", not_seen: "Not heard" }[st] || st);
function sensorStatusText(s) {
  if (s.status === "not_seen") return "no messages yet";
  return `${sensorWord(s.status).toLowerCase()}, last message ${fmtNum(s.age_s, 1)} s ago`;
}

function sortValue(t, key) {
  if (key === "threat") return t.threat.score;
  if (key === "alt") return t.alt_m;
  if (key === "range") return t.range_m;
  return name(t).toLowerCase();
}
function matches(t, f) {
  if (f === "all") return true;
  if (f === "zone") return (t.zones || []).length > 0;
  return status(t) === f;
}

function renderList() {
  const cols = $("cols").querySelectorAll("button");
  for (const b of cols) {
    b.classList.toggle("on", b.dataset.sort === S.sort.key);
    b.classList.toggle("asc", S.sort.asc);
  }
  cols[1].textContent = `Alt ${unitOf("alt")}`;
  cols[2].textContent = `Rng ${unitOf("rng")}`;
  const all = shownTracks();
  // the filter chips are also the legend, with live counts
  const chips = FILTERS.map(([key, label]) => {
    const b = el("button", S.filter === key ? "on" : "");
    b.type = "button";
    b.setAttribute("role", "radio");
    b.setAttribute("aria-checked", String(S.filter === key));
    if (STATUS[key]) b.append(glyph(key, 11));
    b.append(el("span", null, label), el("span", "n", all.filter((t) => matches(t, key)).length));
    b.addEventListener("click", () => { S.filter = key; renderList(); });
    return b;
  });
  $("filters").replaceChildren(...chips);

  const q = S.query;
  let rows = all.filter((t) => matches(t, S.filter));
  if (q) rows = rows.filter((t) => [t.callsign, t.icao, t.registration, t.type, t.id].some((x) => x && String(x).toLowerCase().includes(q)));
  const dir = S.sort.asc ? 1 : -1;
  rows.sort((a, b) => {
    const x = sortValue(a, S.sort.key), y = sortValue(b, S.sort.key);
    return (x < y ? -1 : x > y ? 1 : 0) * dir || (a.id < b.id ? -1 : 1);
  });
  S.visible = rows.map((t) => t.id);
  $("track-count").textContent = rows.length === all.length ? `${all.length}` : `${rows.length} / ${all.length}`;

  const items = rows.map((t) => {
    const key = status(t);
    const li = el("li", `trk st-${key}${selected("track", t.id) ? " sel" : ""}${S.hover === t.id ? " hover" : ""}${t.coasting ? " coast" : ""}`);
    li.dataset.id = t.id;
    li.title = `${STATUS[key]}${t.trust ? `, ${fmtPct(t.trust.p_genuine)} likely real` : ""}`;
    const who = el("span", "who");
    const cs = el("span", "cs", name(t));
    const truth = truthOf(t);
    if (truth) cs.append(el("span", `tag ${truth.fake ? "fake" : "real"}`, truth.fake ? "FAKE" : "REAL"));
    const sub = (t.drone ? [t.type || "Remote ID"] : [t.icao && t.icao.toUpperCase(), t.type]).filter(Boolean);
    if (t.coasting) sub.push(`no update ${Math.round(t.age_s)} s`);
    who.append(cs, el("span", "sub", sub.join(" · ") || "camera only"));
    const threat = el("span", `tbar${t.threat.score >= 50 ? " hi" : ""}`);
    threat.title = t.threat.reasons.map((r) => `${r.text} (+${Math.round(r.points)})`).join("\n") || "Nothing unusual";
    threat.append(cellBar(t.threat.score / 100), el("span", "v", Math.round(t.threat.score)));
    li.append(glyph(key, 12, t.drone), who, el("span", "num", fmt("alt", t.alt_m).split(" ")[0]),
      el("span", "num", fmt("rng", t.range_m).split(" ")[0]), threat);
    return li;
  });
  $("track-list").replaceChildren(...items);
  const empty = $("track-empty");
  empty.hidden = items.length > 0;
  empty.textContent = !S.snap ? "Waiting for data" : all.length ? "No tracks match" : "No aircraft in range";
}

function renderNote() {
  const note = $("map-note");
  const rec = S.follow && S.sel && S.tracks.get(S.sel.id);
  let text = "";
  if (S.playback && S.playback.paused) text = "Paused. Data time is frozen. Press space or Resume to continue.";
  else if (rec) text = `Following ${name(rec.data)}. Press Unfollow to stop.`;
  if (S.privacy) text = `Privacy on: no basemap or coordinates, and aircraft within ${S.masks.map((m) =>
    `${fmt("rng", m.radius_m)} of ${m.name}`).join(", ") || "sensitive places"} are hidden. Press P to turn off.${text ? " " + text : ""}`;
  note.hidden = !text;
  note.textContent = text;
}

// ---------- inspector ----------
function renderInspector() {
  const box = $("inspector");
  if (!S.sel || !S.snap) { box.replaceChildren(); return; }
  const typing = document.activeElement;
  if (typing && box.contains(typing) && typing.tagName === "INPUT") return;  // don't wipe what they're typing
  if (S.acquire && !box.hidden) {
    S.acquire = false;
    flash(box, "::before", 650);
    flash(box, "::after", 650);
  }
  if (S.sel.kind === "track") {
    const t = S.snap.tracks.find((x) => x.id === S.sel.id);
    if (t) box.replaceChildren(...trackInspector(t));
  } else {
    const s = (S.snap.sensors || []).find((x) => x.id === S.sel.id);
    if (s) box.replaceChildren(...sensorInspector(s));
  }
}

function head(g, title, sub) {
  const h = el("div", "insp-head");
  const titles = el("div");
  titles.append(el("div", "title", title), el("div", "sub", sub));
  const x = el("button", "x", "×");
  x.type = "button";
  x.title = "Close (Esc)";
  x.addEventListener("click", () => select(null));
  h.append(g, titles, x);
  return h;
}
function kv(pairs, cls = "kv") {
  const box = el("div", cls);
  for (const [k, v, title] of pairs) {
    if (v === null || v === undefined || v === "") continue;
    const d = el("div");
    if (title) d.title = title;
    d.append(el("span", "k", k), el("span", "v", v));
    box.append(d);
  }
  return box;
}
function section(title, right, ...kids) {
  const s = el("div", "sect");
  const h = el("h4", null, title);
  if (right !== null && right !== undefined) h.append(el("span", "mono", right));
  s.append(h, ...kids);
  return s;
}
function button(text, title, onClick, pressed) {
  const b = el("button", "btn", text);
  b.type = "button";
  b.title = title;
  if (pressed !== undefined) b.setAttribute("aria-pressed", String(pressed));
  b.addEventListener("click", onClick);
  return b;
}

function trackInspector(t) {
  const key = status(t);
  const out = [head(glyph(key, 20, t.drone), name(t), t.drone ? ["Drone, Remote ID", t.type].filter(Boolean).join(" · ")
    : [t.icao && t.icao.toUpperCase(), t.registration, t.type].filter(Boolean).join(" · ") || "No identity broadcast")];

  const st = el("div", `status ${key}${t.trust ? "" : " plain"}`);
  const words = el("div");
  words.append(el("b", null, STATUS[key]), el("span", null, t.coasting ? `no update for ${Math.round(t.age_s)} s`
    : t.trust ? `${fmtPct(t.trust.p_genuine)} likely real` : "nothing to check"));
  if (t.trust) st.append(ring(t.trust.p_genuine, COLOR[key]));
  st.append(words);
  out.push(st);

  const actions = el("div", "actions");
  actions.append(
    button(S.follow ? "Unfollow" : "Follow", "Keep the map centered on this track", () => toggleFollow(t.id), S.follow),
    button("Zoom to", "Fly the map to this track", () => { stopFollow(); zoomTo(t.id); renderInspector(); renderNote(); }));
  out.push(actions);
  const rv = reviewSection(S.snap.alerts.filter((a) => a.track_id === t.id && a.kind !== "cleared"));
  if (rv) out.push(rv);

  out.push(section("Kinematics", null, kv([
    ["Altitude", fmt("alt", t.alt_m)],
    ["Ground speed", fmt("spd", t.speed_mps)],
    ["Heading", `${Math.round(t.heading_deg)}° ${cardinal(t.heading_deg)}`],
    ["Vertical rate", fmt("vs", t.vrate_mps, true)],
    ["Range", fmt("rng", t.range_m), "Distance from the site origin"],
    ["Bearing", `${Math.round(t.bearing_deg)}° ${cardinal(t.bearing_deg)}`, "Direction from the site origin"],
    ["Position ±", fmt("alt", t.sigma_m), "How uncertain the tracker is about the position (1 sigma)"],
    ["Last update", `${t.age_s.toFixed(1)} s ago`],
  ])));

  // trust: how it changed, then the evidence from each check
  const trust = section("Trust", t.trust ? `${fmtPct(t.trust.p_genuine)} likely real` : null);
  if (t.trust) {
    const pts = (S.historyFor === t.id ? S.history.trust : []).map(([ms, p]) => [ms, p * 100]);
    trust.append(chart({ key: "trust", points: pts, yMin: 0, yMax: 100, ticks: [0, 50, 100], refs: [10, 90],
      fmtY: (v) => `${Math.round(v)}%`, empty: "Trust history appears after a few seconds" }));
    const why = el("div", "why");
    for (const [k, label, hint] of CHECKS) {
      const v = t.trust.why[k];
      const nameCell = el("span", "name", label);
      nameCell.title = hint;
      const track = el("span", "track");
      if (v !== undefined) {
        const fill = el("span", `fill ${v >= 0 ? "pos" : "neg"}`);
        fill.style.width = `${Math.min(Math.abs(v) / 8, 1) * 50}%`;
        track.append(fill);
      }
      // movement and altitude can only count against a track, so "nothing yet" is 0.0
      const penalizeOnly = k === "kinematics" || k === "altitude";
      const off = k === "signal_strength" && !S.snap.stats.signal_check;
      const text = v !== undefined ? `${v > 0 ? "+" : ""}${v.toFixed(1)}` : penalizeOnly ? "0.0" : off ? "off" : "n/a";
      const val = el("span", `val${v === undefined && !penalizeOnly ? " off" : ""}`, text);
      val.title = off ? "No signal model fitted yet (python -m server.trust.cli fit-rssi)"
        : v === undefined && !penalizeOnly ? "No evidence from this check yet" : "Evidence, in log-odds";
      why.append(nameCell, track, val);
    }
    const axis = el("div", "why-axis");
    axis.append(el("span"), el("span", null, "◂ spoof"), el("span", null, "real ▸"), el("span"));
    trust.append(why, axis);
    // the check that counts most against it, in words (only once it really counts)
    const [worstKey, worst] = Object.entries(t.trust.why).sort((a, b) => a[1] - b[1])[0] || [];
    if (t.trust.p_genuine < 0.9 && worst <= -2 && CHECK_REASON[worstKey]) {
      trust.append(el("p", `note${t.trust.alert ? " warn" : ""}`, `Main reason: ${CHECK_REASON[worstKey]}.`));
    }
    if (t.trust.integrity_degraded) trust.append(el("p", "note warn", "The aircraft reports degraded position integrity (low NIC or NACp)."));
  } else {
    trust.append(el("p", "note", "No broadcast to check: this contact has no ID."));
  }
  out.push(trust);

  // threat: every point of the score and where it came from
  const threat = section("Threat", `${Math.round(t.threat.score)} / 100`);
  if (t.threat.reasons.length) {
    const ol = el("ol", "reasons");
    for (const r of t.threat.reasons) {
      const li = el("li");
      li.append(el("span", "t", r.text), cellBar(r.points / 40), el("span", "p", `+${Math.round(r.points)}`));
      ol.append(li);
    }
    threat.append(ol);
  } else {
    threat.append(el("p", "note", "Nothing unusual: high, fast, identified and trusted."));
  }
  out.push(threat);

  const altPts = (S.historyFor === t.id ? S.history.altitude : []).map(([ms, m]) => [ms, UNITS[S.units].alt(m)[0]]);
  const [lo, hi, ticks] = niceRange(altPts.map((p) => p[1]), S.units === "aviation" ? 300 : 100);
  out.push(section("Altitude", unitOf("alt"), chart({ key: "alt", points: altPts, yMin: lo, yMax: hi, ticks,
    fmtY: (v) => fmtNum(v), readoutUnit: ` ${unitOf("alt")}`, empty: "Altitude history appears after a few seconds" })));

  const sq = t.squawk && SQUAWKS[+t.squawk] ? `${t.squawk} (${SQUAWKS[+t.squawk]})` : t.squawk;
  const identity = t.drone ? [["Remote ID", t.icao], ["ID type", t.id_type], ["Aircraft", t.type]] : [];
  identity.push(["Squawk", sq], ["Category", t.category], ["Seen by", t.sources.map((s) => SENSOR_TYPES[s] || s).join(", ")],
    ["Zones", (t.zones || []).join(", ")], ["Military", t.mil ? "yes" : null], ["On ground", t.on_ground ? "yes" : null]);
  const truth = truthOf(t);
  if (truth) identity.push(["Simulator truth", truth.fake ? `fake (${truth.kind})` : "real aircraft"]);
  out.push(section("Identity", null, kv(identity, "kv list")));
  return out;
}

function sensorInspector(s) {
  const site = (S.site.sensors || []).find((x) => x.id === s.id) || {};
  const isFeed = s.id.startsWith("net-");
  const out = [head(glyph("sensor", 20), s.id.toUpperCase(), isFeed ? "Public ADS-B feed" : SENSOR_TYPES[s.type] || s.type)];
  const st = el("div", `status ${s.status}`);
  st.append(el("b", null, sensorWord(s.status)),
    el("span", null, s.age_s == null ? "never heard" : `last message ${fmtNum(s.age_s, 1)} s ago`));
  out.push(st);

  const now = S.snap.ts;
  // one point per finished 5 s bucket, the newest ending about now
  const pts = s.rate_history.map((r, i) => [now - (s.rate_history.length - i) * 5000, r]);
  const [, hi, ticks] = niceRange(pts.map((p) => p[1]).concat([0]), 1);
  out.push(section("Messages", `${fmtNum(s.rate, 1)} / s`,
    chart({ key: `rate:${s.id}`, points: pts, yMin: 0, yMax: hi, ticks, fmtY: (v) => fmtNum(v, v < 10 && v % 1 ? 1 : 0),
      readoutUnit: " /s", empty: "No messages yet" }),
    kv([["Total", fmtNum(s.count)], ["Last 30 s", `${fmtNum(s.rate, 1)} per second`]])));

  const tracks = S.snap.tracks;
  if (s.type === "adsb") {
    const sect = section("Receiver", null, kv([
      ["Aircraft heard now", fmtNum(tracks.filter((t) => t.sources.includes("adsb")).length)],
      ["Signal check", S.snap.stats.signal_check ? "on" : "off"]], "kv list"));
    if (isFeed) sect.append(el("p", "note", "Reports from other people's receivers. They carry no signal strength, so the signal check can't use them."));
    else if (!S.snap.stats.signal_check) sect.append(el("p", "note", "Fit the signal model on a day of this receiver's data: python -m server.trust.cli fit-rssi"));
    out.push(sect);
  } else if (s.type === "camera") {
    const cal = site.calibration || {};
    const frame = (S.snap.bearings || []).filter((b) => b.sensor_id === s.id);
    const matched = frame.filter((b) => b.track_id).length;
    const dots = frame.filter((b) => b.label === "motion").length;
    out.push(section("Latest frame", null, kv([
      ["Objects seen", fmtNum(frame.length)], ["Matched", fmtNum(matched), "Lined up with an aircraft's broadcast position"],
      ["Unidentified", fmtNum(frame.length - matched), "Seen by the camera, but no broadcast explains it"],
      ["Moving dots", fmtNum(dots), "Found by sky motion detection: too small for the object detector"]])));
    const sect = section("Calibration", site.calibrated ? "calibrated" : "not calibrated", kv([
      ["Aim heading", site.heading_deg != null ? `${fmtNum(site.heading_deg, 1)}°` : null],
      ["Tilt", site.tilt_deg != null ? `${fmtNum(site.tilt_deg, 1)}°` : null],
      ["Field of view", site.hfov_deg != null ? `${fmtNum(site.hfov_deg, 1)}°` : null],
      ["Median error", cal.median_error_deg != null ? `${fmtNum(cal.median_error_deg, 2)}°` : null,
        "How far calibrated sightings land from ADS-B positions"],
      ["Pairs used", cal.n_inliers != null ? fmtNum(cal.n_inliers) : null, "Camera sightings matched to ADS-B aircraft"],
    ]));
    const first = S.cameraSensor && S.cameraSensor.id === s.id;
    if (!site.calibrated) sect.append(el("p", "note warn", first
      ? "Uncalibrated, so the camera doesn't vote on trust. Record a day, then run python -m server.trust.cli calibrate-camera."
      : `Uncalibrated, so it can't triangulate with the other camera. Record a day, then run python -m server.trust.cli calibrate-camera --camera ${s.id}.`));
    else if (!first) sect.append(el("p", "note", "A second camera: where its sightings cross the first camera's, an object with no ID becomes a track."));
    out.push(sect);
  } else if (s.type === "remoteid") {
    out.push(section("Scanner", null, kv([["Drones heard now", fmtNum(tracks.filter((t) => t.sources.includes("remoteid")).length)]], "kv list")));
    const wifi = (S.snap.drone_wifi || []).filter((d) => d.sensor_id === s.id);
    const sect = section("Drone Wi-Fi", wifi.length ? `${wifi.length} heard` : "none heard",
      kv(wifi.map((d) => [d.make, `${d.rssi_dbm != null ? `${fmtNum(d.rssi_dbm)} dBm, ` : ""}${fmtNum(d.age_s, 0)} s ago`,
        `Heard for ${fmtNum(d.since_s, 0)} s`]), "kv list"));
    sect.append(el("p", "note", "Drones flown from a phone over their own Wi-Fi network, recognised by the network's name or the maker's address. Wi-Fi says one is within a few hundred meters, not where."));
    out.push(sect);
  } else if (s.type === "acoustic") {
    const h = (S.snap.heard || []).find((x) => x.sensor_id === s.id);
    const sect = section("Listening", h ? "drone heard" : "no drone heard", kv(h ? [
      ["Rotor tone", `${fmtNum(h.fundamental_hz, 0)} Hz`, "The blade-pass frequency: how fast the propeller blades go by"],
      ["Overtones", fmtNum(h.harmonics), "How many steps of the tone's ladder stood out. More is surer"],
      ["Confidence", `${fmtNum(100 * h.confidence, 0)}%`],
      ["Direction", h.bearing_deg != null ? `${fmtNum(h.bearing_deg, 0)}°` : "needs a mic array"],
      ["Heard for", `${fmtNum(h.since_s, 0)} s`]] : [], "kv list"));
    sect.append(el("p", "note", "Listens for a rotor's whine: a tone with a ladder of overtones. It hears small drones a few hundred meters away, Remote ID or not. Only numbers leave the Pi, never the audio."));
    out.push(sect);
  }
  const i = S.snap.intake && S.snap.intake.sensors && S.snap.intake.sensors[s.id];
  if (i) out.push(intakeSection(i));
  const rv = reviewSection(S.snap.alerts.filter((a) => !a.track_id && a.sensor_id === s.id));
  if (rv) out.push(rv);
  return out;
}

// Review: an operator's decision on each alert about what's selected. Acknowledge
// (looking at it), Confirm (the alert was right) or Dismiss with a reason. Every
// decision goes to the audit log with the operator's name (server/audit.py); a spoof
// alert dismissed as a false alarm becomes a labelled example for the trust layer.
const NEEDS_REVIEW = new Set(["spoof_suspected", "intake"]);  // alerts someone should decide on
const REVIEW_WORD = { ack: "Acknowledged", confirm: "Confirmed", dismiss: "Dismissed" };
const DISMISS_REASONS = ["false alarm", "duplicate", "test or exercise", "known and expected", "other"];
function reviewSection(alerts) {
  if (!alerts.length) return null;
  const open = alerts.filter((a) => !a.review).length;
  const sect = section("Review", open ? `${open} to review` : "all reviewed");
  const who = el("input", "operator");
  who.placeholder = "Your name or initials";
  who.value = localStorage.getItem("tessera.operator") || "";
  who.maxLength = 40;
  who.setAttribute("aria-label", "Operator name, recorded with each decision");
  who.addEventListener("change", () => localStorage.setItem("tessera.operator", who.value.trim()));
  sect.append(who);
  for (const a of alerts.slice(0, 4)) {
    const row = el("div", `review${a.review ? ` done r-${a.review.action}` : ""}`);
    row.append(el("div", "what", `${fmtTime(a.ts)}Z  ${alertText(a)}`));
    if (a.review) {
      const r = a.review;
      row.append(el("div", "verdict", `${REVIEW_WORD[r.action]} by ${r.by} at ${fmtTime(r.at)}Z${r.reason ? `: ${r.reason}` : ""}${r.note ? `. ${r.note}` : ""}`));
    }
    const bar = el("div", "actions");
    const send = (action, reason) => submitReview(a, action, reason, row);
    bar.append(
      button("Acknowledge", "I'm looking at it", () => send("ack")),
      button("Confirm", a.kind === "spoof_suspected" ? "It really is a spoof" : "The alert was right", () => send("confirm")),
      button("Dismiss…", "The alert was wrong or not worth acting on: pick why", () => {
        S.reviewOpen = S.reviewOpen === a.id ? null : a.id;
        renderInspector();
      }, S.reviewOpen === a.id));
    row.append(bar);
    if (S.reviewError && S.reviewError.id === a.id) row.append(el("p", "note warn", S.reviewError.text));
    if (S.reviewOpen === a.id) {
      const why = el("div", "actions reasons");
      const note = el("input", "note-in");
      note.placeholder = "Note (optional)";
      note.maxLength = 500;
      for (const r of DISMISS_REASONS) why.append(button(r, r === "false alarm" ? "The aircraft was genuine: the trust layer got it wrong" : `Dismiss: ${r}`,
        () => send("dismiss", r)));
      row.append(note, why);
    }
    sect.append(row);
  }
  if (alerts.length > 4) sect.append(el("p", "note", `${alerts.length - 4} older alerts are in the event log.`));
  return sect;
}
async function submitReview(a, action, reason, row) {
  const by = (localStorage.getItem("tessera.operator") || "").trim();
  const err = (text) => { S.reviewError = { id: a.id, text }; renderInspector(); };  // kept across redraws
  if (!by) return err("Type your name or initials above first: every decision is recorded with who made it.");
  const noteIn = row.querySelector(".note-in");
  try {
    const res = await fetch(api(`/api/alerts/${encodeURIComponent(a.id)}/review`), { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action, by, reason, note: noteIn ? noteIn.value : null }) });
    const body = await res.json();
    if (!res.ok) return err(body.detail || `The server refused it (${res.status})`);
    a.review = body.review;  // shown now; the next snapshot carries it too
    S.reviewOpen = S.reviewError = null;
    S.eventsKey = null;
    renderInspector();
    renderEvents();
  } catch (e) {
    err("Couldn't reach the server");
  }
}

// What the intake gate (server/ingest/gate.py) let through and refused, and this
// sensor's clock against the server's.
const REFUSAL = { contract: "Broke the message contract", unsigned: "Not signed", "unknown sensor": "No key for this sensor",
  "bad signature": "Bad signature", replayed: "Replayed copy", clock: "Timestamp far off" };
function intakeSection(i) {
  const refused = Object.entries(i.rejected || {});
  const signed = S.snap.intake.signed;
  const sect = section("Intake", signed ? "signed" : "contract checked", kv([
    ["Accepted", fmtNum(i.accepted)],
    ...refused.map(([r, n]) => [REFUSAL[r] || r, fmtNum(n), "Refused, never reached the tracker"]),
    ["Clock offset", i.clock_offset_s == null ? (S.snap.mode === "live" ? "measuring" : "checked live only") : `${i.clock_offset_s >= 0 ? "+" : ""}${fmtNum(i.clock_offset_s * 1000, 0)} ms`,
      "This sensor's timestamps minus the time the server received them (network delay makes it a little negative)"],
    ["Clock jitter", i.clock_spread_s == null ? null : `±${fmtNum(i.clock_spread_s * 1000, 0)} ms`],
  ], "kv list"));
  if (i.clock_ok === false) sect.append(el("p", "note warn",
    "This sensor's clock is off. Fusion lines detections up by time, so its reports land in the wrong place. On the Pi: timedatectl, and check that NTP is on."));
  if (i.last_problem && refused.length) sect.append(el("p", "note warn", `Last refused: ${i.last_problem}`));
  return sect;
}

// ---------- charts ----------

// A small line chart of the last 5 minutes, with a hover crosshair and readout.
function chart({ key, points, yMin, yMax, ticks, refs = [], fmtY, readoutUnit = "", empty }) {
  const W = 312, H = 72, L = 34, R = 4, T = 4, B = 14;
  const now = S.snap.ts;
  const x = (ms) => L + (W - L - R) * (1 - (now - ms) / HISTORY_MS);
  const y = (v) => T + (H - T - B) * (1 - (v - yMin) / (yMax - yMin || 1));
  const wrap = el("div", "chart");
  const readout = el("span", "readout");
  const g = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img" });
  for (const v of ticks) {
    g.append(svg("line", { class: "grid", x1: L, x2: W - R, y1: y(v), y2: y(v) }),
      svg("text", { x: L - 4, y: y(v) + 3, "text-anchor": "end" }, fmtY(v)));
  }
  for (const v of refs) g.append(svg("line", { class: "ref", x1: L, x2: W - R, y1: y(v), y2: y(v) }));
  g.append(svg("text", { x: L, y: H - 2 }, "-5 min"), svg("text", { x: W - R, y: H - 2, "text-anchor": "end" }, "now"));
  const inWin = points.filter(([ms]) => now - ms <= HISTORY_MS);
  if (inWin.length < 2) {
    g.append(svg("text", { x: (L + W) / 2, y: H / 2, "text-anchor": "middle" }, empty));
  } else {
    const line = inWin.map(([ms, v], i) => `${i ? "L" : "M"}${x(ms).toFixed(1)},${y(v).toFixed(1)}`).join("");
    g.append(svg("path", { class: "area", d: `${line}L${x(inWin[inWin.length - 1][0]).toFixed(1)},${H - B}L${x(inWin[0][0]).toFixed(1)},${H - B}Z` }),
      svg("path", { class: "ln", d: line }));
    const cross = svg("line", { class: "cross", y1: T, y2: H - B, visibility: "hidden" });
    const dot = svg("circle", { class: "pt", r: 3, visibility: "hidden" });
    g.append(cross, dot);
    const show = (ms) => {
      const vis = ms == null ? "hidden" : "visible";
      cross.setAttribute("visibility", vis);
      dot.setAttribute("visibility", vis);
      if (ms == null) { readout.textContent = ""; return; }
      const p = inWin.reduce((a, b) => (Math.abs(b[0] - ms) < Math.abs(a[0] - ms) ? b : a));
      cross.setAttribute("x1", x(p[0]));
      cross.setAttribute("x2", x(p[0]));
      dot.setAttribute("cx", x(p[0]));
      dot.setAttribute("cy", y(p[1]));
      readout.textContent = `${fmtTime(p[0])}Z  ${fmtY(p[1])}${readoutUnit}`;
    };
    g.addEventListener("mousemove", (e) => {
      const r = g.getBoundingClientRect();
      const px = ((e.clientX - r.left) / r.width) * W;
      S.chartHover[key] = now - (1 - (px - L) / (W - L - R)) * HISTORY_MS;
      show(S.chartHover[key]);
    });
    g.addEventListener("mouseleave", () => { delete S.chartHover[key]; show(null); });
    show(S.chartHover[key]);
  }
  wrap.append(readout, g);
  return wrap;
}

// ---------- events ----------
function renderEvents() {
  const alerts = S.snap ? S.snap.alerts.filter(alertShown) : [];
  const label = Object.fromEntries(EVENT_KINDS);
  const canGo = (a) => !!((a.track_id && S.tracks.has(a.track_id)) || opensSensor(a.kind, a.sensor_id));
  // rebuilding 200 rows each snapshot was most of this panel's cost: only when they change
  const key = `${S.privacy}|${alerts.length}|${alerts.length ? alerts[0].ts : 0}|${alerts.map((a) => `${canGo(a) ? 1 : 0}${a.review ? a.review.action[0] + a.review.at : ""}`).join("")}`;
  if (key === S.eventsKey) {
    renderTimeline();
    return;
  }
  S.eventsKey = key;
  const newer = S.eventsNewest;  // undefined on the first draw: nothing animates then
  S.eventsNewest = alerts.length ? alerts[0].ts : newer;
  const rows = alerts.map((a, i) => {
    const go = canGo(a);
    const fresh = newer != null && a.ts > newer && i < 6;
    const li = el("li", `evt e-${a.kind}${go ? " go" : ""}${fresh ? " new" : ""}`);
    li.dataset.kind = a.kind;
    if (a.track_id) li.dataset.track = a.track_id;
    if (a.sensor_id) li.dataset.sensor = a.sensor_id;
    li.title = go ? "Click to open" : "This track is no longer in view";
    li.append(el("time", null, `${fmtTime(a.ts)}Z`), el("span", `kind k-${a.kind}`, label[a.kind] || a.kind),
      el("span", "msg", alertText(a)));
    if (a.review) {
      const r = a.review;
      const tag = el("span", `rv r-${r.action}`, REVIEW_WORD[r.action].toUpperCase());
      tag.title = `${REVIEW_WORD[r.action]} by ${r.by} at ${fmtTime(r.at)}Z${r.reason ? `: ${r.reason}` : ""}${r.note ? `. ${r.note}` : ""}`;
      li.append(tag);
    } else if (NEEDS_REVIEW.has(a.kind)) li.classList.add("open");
    return li;
  });
  $("event-list").replaceChildren(...rows);
  const toReview = alerts.filter((a) => NEEDS_REVIEW.has(a.kind) && !a.review).length;
  $("event-count").textContent = rows.length ? `${rows.length} kept${toReview ? ` · ${toReview} to review` : ""}` : "";
  $("event-empty").hidden = rows.length > 0;
  renderTimeline();
}

// A soft glow that keeps pulsing at the live end of each open spoof episode. It sits in an
// HTML layer over the SVG, so the pulse is a GPU transform and survives the SVG being
// redrawn; the same elements are moved, not remade, each redraw.
function syncGlows(points) {
  const layer = $("tl-fx");
  while (layer.children.length > points.length) layer.lastChild.remove();
  while (layer.children.length < points.length) layer.append(el("i", "glow"));
  points.forEach(([x, y], i) => {
    const tr = `translate(${Math.round(x)}px, ${Math.round(y)}px)`;
    if (layer.children[i].style.transform !== tr) layer.children[i].style.transform = tr;
  });
}

// The last 15 minutes of data time, in two parts.
//  - Picture band (top): how many tracks were trusted, checking, suspect or without ID at
//    each moment, stacked. Recorded from the snapshots since the page opened.
//  - Event lanes: one per kind, with its count. A spoof alert is drawn as a bar from the
//    moment the track was flagged until it was cleared, or up to now while it still is.
// Hover anywhere for a time crosshair, hover a mark or bar for the message, click to open.
const TL_ORDER = ["trusted", "checking", "noid", "suspect"];  // bottom to top in the band
function recordPicture(snap) {
  const h = S.picHist;
  if (h.length && h[h.length - 1][0] === snap.ts) return;
  if (h.length && snap.ts < h[h.length - 1][0]) {  // a restarted replay: start the history over
    h.length = 0;
    S.fusionHist.length = 0;
  }
  const n = { trusted: 0, checking: 0, noid: 0, suspect: 0 };
  for (const t of shownTracks()) n[status(t)]++;
  h.push([snap.ts, n]);
  while (h.length && snap.ts - h[0][0] > TIMELINE_MS) h.shift();
}

function renderTimeline() {
  const g = $("tl");
  if (!S.snap) return;
  const [W, H] = boxSize(g);
  if (!W || !H) return;
  g.setAttribute("viewBox", `0 0 ${W} ${H}`);
  const L = 96, R = 12, B = 17, T = 4;
  const bandH = Math.max(22, Math.min(36, (H - B - T) * 0.3));
  const laneTop = T + bandH + 8, laneH = (H - B - laneTop) / EVENT_KINDS.length;
  const now = S.snap.ts, x0 = now - TIMELINE_MS;
  const x = (ms) => L + (W - L - R) * ((ms - x0) / TIMELINE_MS);
  const alerts = S.snap.alerts.filter(alertShown).filter((a) => now - a.ts <= TIMELINE_MS);
  const kids = [svg("defs", {},
    svg("linearGradient", { id: "tl-now", x1: 0, x2: 1 },
      svg("stop", { offset: 0, "stop-color": "#7fa3ad", "stop-opacity": 0 }),
      svg("stop", { offset: 1, "stop-color": "#7fa3ad", "stop-opacity": 0.14 })))];

  // grid: a faint line each minute, a UTC time every 3 minutes
  for (let m = 0; m <= 15; m++) {
    const ms = Math.floor(now / 60000) * 60000 - m * 60000;
    if (ms < x0) break;
    const xm = x(ms), label = m % 3 === 0;
    kids.push(svg("line", { class: label ? "grid major" : "grid", x1: xm, x2: xm, y1: T, y2: H - B + (label ? 4 : 2) }));
    if (label && xm > L + 20 && xm < W - R - 60) kids.push(svg("text", { class: "tick", x: xm, y: H - 4, "text-anchor": "middle" }, fmtTime(ms).slice(0, 5)));
  }
  // the last minute glows a little, so "now" is easy to find
  kids.push(svg("rect", { x: x(now - 60000), y: T, width: x(now) - x(now - 60000), height: H - B - T, fill: "url(#tl-now)" }));

  // picture band
  kids.push(svg("text", { class: "lane-name", x: 12, y: T + bandH / 2 + 3 }, "Picture"));
  kids.push(svg("rect", { class: "band-bg", x: L, y: T, width: W - L - R, height: bandH }));
  const hist = S.picHist.filter(([ts]) => ts >= x0);
  if (hist.length > 1) {
    const top = Math.max(4, ...hist.map(([, n]) => n.trusted + n.checking + n.noid + n.suspect));
    const yOf = (v) => T + bandH - (v / top) * (bandH - 2);
    let below = hist.map(() => 0);
    for (const key of TL_ORDER) {
      const above = hist.map(([, n], i) => below[i] + n[key]);
      if (above.some((v, i) => v !== below[i])) {
        const up = hist.map(([ts], i) => `${x(ts).toFixed(1)},${yOf(above[i]).toFixed(1)}`);
        const down = hist.map(([ts], i) => `${x(ts).toFixed(1)},${yOf(below[i]).toFixed(1)}`).reverse();
        kids.push(svg("polygon", { class: `area a-${key}`, points: [...up, ...down].join(" ") }),
          svg("polyline", { class: `edge a-${key}`, points: up.join(" ") }));
      }
      below = above;
    }
    const last = hist[hist.length - 1][1];
    kids.push(svg("text", { class: "band-now", x: W - R - 4, y: T + 10, "text-anchor": "end" },
      `${last.trusted + last.checking + last.noid + last.suspect} tracks`));
  } else {
    kids.push(svg("text", { class: "tick", x: L + 8, y: T + bandH / 2 + 3 }, "Builds up from when the page opened"));
  }

  // lanes, with how many of each kind are in the window
  const laneOf = Object.fromEntries(EVENT_KINDS.map(([k], i) => [k, i]));
  const yc = (k) => laneTop + laneH * (laneOf[k] + 0.5);
  EVENT_KINDS.forEach(([k, label]) => {
    const n = alerts.filter((a) => a.kind === k).length;
    kids.push(svg("line", { class: "lane", x1: L, x2: W - R, y1: yc(k), y2: yc(k) }),
      svg("text", { class: `lane-name${n ? " has" : ""}`, x: 12, y: yc(k) + 3.5 }, label),
      svg("text", { class: `lane-n k-${k}${n ? " has" : ""}`, x: L - 10, y: yc(k) + 3.5, "text-anchor": "end" }, String(n)));
  });
  kids.push(svg("line", { class: "axis", x1: L, x2: W - R, y1: H - B, y2: H - B }));

  const tip = $("tip");
  const hover = (node, text) => {
    node.addEventListener("mousemove", (e) => {
      tip.replaceChildren(...text());
      tip.hidden = false;
      tip.style.left = `${Math.min(e.clientX + 12, innerWidth - 330)}px`;
      tip.style.top = `${e.clientY - 44}px`;
    });
    node.addEventListener("mouseleave", () => { tip.hidden = true; });
  };

  // spoof alerts as bars, stacked into rows when they overlap
  const rowsEnd = [];
  const rowH = Math.max(3, Math.min(6, laneH / 3 - 1));
  const glows = [];  // open spoof episodes: a glow that pulses, drawn over the SVG
  const trackInfo = (id) => {
    const t = S.snap.tracks.find((x) => x.id === id);
    return t ? { suspect: status(t) === "suspect", name: name(t) } : null;
  };
  for (const ep of spoofEpisodes(alerts, now, trackInfo)) {
    const xs = x(ep.a.ts), xe = ep.end != null ? x(ep.end) : xs;
    let row = rowsEnd.findIndex((end) => end < xs - 2);
    if (row < 0) { row = rowsEnd.length; rowsEnd.push(0); }
    rowsEnd[row] = Math.max(xe, xs + 40);
    if (row > 2) continue;
    const y = yc("spoof_suspected") - laneH / 2 + 2 + row * (rowH + 1.5);
    const grp = svg("g", { class: `ep${ep.open ? " open" : ""}` });
    if (xe - xs > 1) grp.append(svg("rect", { class: "bar", x: xs, y, width: xe - xs, height: rowH }));
    if (ep.open) {
      grp.append(svg("circle", { class: "pulse", cx: xe, cy: y + rowH / 2, r: 3 }));
      glows.push([xe, y + rowH / 2]);
    }
    if (xe - xs > 46) grp.append(svg("text", { class: "ep-name", x: xs + 4, y: y + rowH - 0.5 }, ep.name));
    hover(grp, () => [el("b", null, `${ep.name}  `), document.createTextNode(ep.end == null
      ? `flagged at ${fmtTime(ep.a.ts)}Z; no longer in view`
      : `flagged ${fmtTime(ep.a.ts)}Z, ${ep.open ? "still flagged" : `cleared ${fmtTime(ep.end)}Z`} (${fmtDur(ep.end - ep.a.ts)})`)]);
    grp.addEventListener("click", () => { tip.hidden = true; openEvent(ep.a.kind, ep.a.track_id, ep.a.sensor_id); });
    kids.push(grp);
  }

  // every event as a mark: diamond spoof, circle cleared, square zone, triangle unknown
  const shape = {
    spoof_suspected: (cx, cy) => `M${cx} ${cy - 5}L${cx + 4} ${cy}L${cx} ${cy + 5}L${cx - 4} ${cy}Z`,
    cleared: (cx, cy) => `M${cx - 3.5} ${cy}a3.5 3.5 0 1 0 7 0a3.5 3.5 0 1 0 -7 0`,
    geofence: (cx, cy) => `M${cx - 3.5} ${cy - 3.5}h7v7h-7Z`,
    unidentified: (cx, cy) => `M${cx} ${cy - 4.5}L${cx + 4.5} ${cy + 3.5}H${cx - 4.5}Z`,
    intake: (cx, cy) => `M${cx - 4} ${cy - 1.5}h8v3h-8Z`,  // a bar: a message refused at the door
  };
  for (const a of alerts) {
    if (!(a.kind in laneOf)) continue;
    const cy = a.kind === "spoof_suspected" ? yc(a.kind) + laneH / 2 - 4 : yc(a.kind);
    const mark = svg("path", { class: `ev k-${a.kind}`, d: shape[a.kind](x(a.ts), cy) });
    hover(mark, () => [el("b", null, `${fmtTime(a.ts)}Z  `), document.createTextNode(alertText(a))]);
    mark.addEventListener("click", () => { tip.hidden = true; openEvent(a.kind, a.track_id, a.sensor_id); });
    kids.push(mark);
  }

  // now, and the hover crosshair (moved by the mouse handler without a redraw)
  kids.push(svg("line", { class: "now", x1: x(now), x2: x(now), y1: T, y2: H - B }),
    svg("text", { class: "now-t", x: x(now) - 4, y: H - 4, "text-anchor": "end" }, `${fmtTime(now)}Z`));
  const cross = svg("g", { class: "cross", id: "tl-cross", visibility: "hidden" },
    svg("line", { y1: T, y2: H - B }), svg("text", { y: T + 9 }));
  kids.push(cross);
  g.replaceChildren(...kids);
  syncGlows(glows);
  S.tlScale = { L, R, W, x0 };
  if (S.tlMouse != null) moveTimelineCross(S.tlMouse);
}
// Charts are redrawn twice a second, which would restart a looping CSS animation each
// time. Starting it part-way through, by the clock, keeps it running smoothly.
function moveTimelineCross(px) {
  const c = $("tl-cross"), sc = S.tlScale;
  if (!c || !sc || px < sc.L || px > sc.W - sc.R) { if (c) c.setAttribute("visibility", "hidden"); return; }
  const ms = sc.x0 + ((px - sc.L) / (sc.W - sc.L - sc.R)) * TIMELINE_MS;
  const ago = S.snap.ts - ms;
  c.setAttribute("visibility", "visible");
  const [line, text] = c.children;
  line.setAttribute("x1", px); line.setAttribute("x2", px);
  text.setAttribute("x", px + (px > sc.W - 150 ? -6 : 6));
  text.setAttribute("text-anchor", px > sc.W - 150 ? "end" : "start");
  text.textContent = `${fmtTime(ms)}Z  -${fmtDur(ago)}`;
}

function renderPlayback() {
  const pb = S.playback;
  $("playback").hidden = !pb;
  if (!pb) return;
  $("btn-play").textContent = pb.paused ? "Resume" : "Pause";
  $("btn-play").setAttribute("aria-pressed", String(pb.paused));
  $("speeds").replaceChildren(...pb.speeds.map((sp) => {
    const b = el("button", sp === pb.speed ? "on" : "", `${sp}×`);
    b.type = "button";
    b.title = `Play at ${sp} times real time`;
    b.addEventListener("click", () => setPlayback({ speed: sp }));
    return b;
  }));
}

// Overview panels fold away when you click their title, so the right column fits the
// screen with the panels you actually use. The choice is saved in the browser.
function setupCollapse() {
  const closed = new Set(JSON.parse(localStorage.getItem("tessera.collapsed") || "[]"));
  for (const box of document.querySelectorAll("#overview > .box")) {
    const head = box.querySelector(".phead");
    const h2 = head.querySelector("h2");
    const name = h2.dataset.label || h2.textContent;  // intro.js may be decoding the text
    const apply = () => {
      box.classList.toggle("collapsed", closed.has(name));
      head.setAttribute("aria-expanded", String(!closed.has(name)));
    };
    head.classList.add("fold");
    head.tabIndex = 0;
    head.title = "Click to fold or unfold this panel";
    head.addEventListener("click", (e) => {
      if (e.target.closest("button")) return;  // the scope's range buttons do their own thing
      closed.has(name) ? closed.delete(name) : closed.add(name);
      localStorage.setItem("tessera.collapsed", JSON.stringify([...closed]));
      apply();
    });
    head.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && e.target === head) head.click();
    });
    apply();
  }
}
setupCollapse();

init().then(() => {
  sessionStorage.removeItem("tessera.refetched");
  if (location.search.includes("fresh=")) history.replaceState(null, "", location.pathname);
}).catch((e) => {
  console.error(e);
  // A browser that kept an older copy of index.html runs this newer script against it
  // and finds a button missing. Fetch a fresh copy of the page once before giving up.
  if (!sessionStorage.getItem("tessera.refetched")) {
    sessionStorage.setItem("tessera.refetched", "1");
    location.replace(`/?fresh=${Date.now()}`);
    return;
  }
  if (typeof endIntro === "function") endIntro(false);
  const note = $("map-note");
  note.hidden = false;
  note.textContent = `The map failed to start: ${e.message}. Try a hard reload (Cmd+Shift+R).`;
});
