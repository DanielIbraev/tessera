// Tessera console: the server's picture on a CesiumJS globe, with a track table (left),
// an inspector for whatever is selected (right) and an event timeline (bottom).
// The server sends {"type": "site"} once, then {"type": "snapshot"} twice a second.
// Every element reads from a snapshot or does something when used (docs/interface.md).
"use strict";

const COLOR = {
  trusted: "#42d6c2", checking: "#f2b33d", suspect: "#ff4d4d", noid: "#8d99a6",
  sensor: "#6ea8fe", zone: "#c792ea", ink: "#e9eef2", bg: "#07090b",
};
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
const EVENT_KINDS = [["spoof_suspected", "Spoof"], ["cleared", "Cleared"], ["geofence", "Zone"], ["unidentified", "Unknown"]];
const EVENT_COLOR = { spoof_suspected: COLOR.suspect, cleared: COLOR.trusted, geofence: COLOR.zone, unidentified: COLOR.checking };
const LAYERS = [
  ["trails", "Trails", "Where each track was over the last 60 s"],
  ["leaders", "Heading lines", "Where each aircraft will be in 60 s"],
  ["labels", "Labels", "Callsign, altitude and speed"],
  ["rings", "Range rings", "Distance from the site"],
  ["coverage", "Camera coverage", "Field of view and what the camera sees"],
  ["zones", "Zones", "Geofences from the site config"],
];
const SENSOR_TYPES = { adsb: "ADS-B receiver", camera: "AI camera", remoteid: "Remote ID scanner" };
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
  viewer: null, cfg: null, site: null, cameraSensor: null, groundHeight: 0,
  snap: null, wall: 0, clockRate: 1, playback: null,
  tracks: new Map(),      // id -> map record {data, entity, mark, trail, leader, drop, ...}
  rays: [], ringEnts: [], zoneEnts: [], coverageEnts: [],
  sel: null,              // {kind: "track" | "sensor", id}
  hover: null, follow: false,
  filter: "all", sort: { key: "threat", asc: false }, query: "", visible: [],
  units: localStorage.getItem("tessera.units") || "aviation",
  layers: Object.assign(Object.fromEntries(LAYERS.map(([k]) => [k, true])),
    JSON.parse(localStorage.getItem("tessera.layers") || "{}")),
  answerKey: null, truth: false,
  history: null, historyFor: null, historyAt: 0,
  chartHover: {},         // chart key -> time under the mouse, so it survives re-renders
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
const rad = (d) => Cesium.Math.toRadians(d);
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
function glyph(key, size = 12) {
  const g = svg("svg", { class: `glyph g-${key}`, viewBox: "0 0 16 16", width: size, height: size, "aria-hidden": "true" });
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
function markIcon(frame, sel) {
  const key = `mark:${frame}:${sel}`;
  if (ICONS[key]) return ICONS[key];
  let body = "";
  if (frame === "suspect") body += `<path d="M32 2 62 32 32 62 2 32Z" fill="none" stroke="${COLOR.suspect}" stroke-width="3"/>`;
  if (frame === "noid") body += `<circle cx="32" cy="32" r="27" fill="none" stroke="${COLOR.noid}" stroke-width="3"/>`;
  if (sel) body += `<path d="M4 18V4h14M46 4h14v14M60 46v14H46M18 60H4V46" fill="none" stroke="${COLOR.ink}" stroke-width="3.5"/>`;
  return (ICONS[key] = dataUri(body || "<g/>"));
}

// Move from (lat, lon) by `meters` toward compass `bearing`. Flat earth, fine within 50 km.
function offsetLatLon(lat, lon, bearingDeg, meters) {
  const b = rad(bearingDeg);
  return [lat + (meters * Math.cos(b)) / 111320, lon + (meters * Math.sin(b)) / (111320 * Math.cos(rad(lat)))];
}

// ---------- start ----------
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
    try { v.scene.primitives.add(await Cesium.createOsmBuildingsAsync()); } catch (e) { console.warn(e); }
  }
  bindMap();
  bindControls();
  setSite({ mode: S.cfg.mode, ...S.cfg.site });
  renderAll();
  connect();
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
    const hit = pickId(move.endPosition);
    const onTrack = hit.kind === "trk" || hit.kind === "mark";
    v.scene.canvas.style.cursor = onTrack || hit.kind === "sensor" ? "pointer" : "";
    setHover(onTrack ? hit.id : null);
  }, Cesium.ScreenSpaceEventType.MOUSE_MOVE);
  // the north button turns with the map
  v.camera.percentageChanged = 0.005;
  v.camera.changed.addEventListener(() => {
    $("btn-north").querySelector("svg").style.transform = `rotate(${-Cesium.Math.toDegrees(v.camera.heading)}deg)`;
  });
  v.trackedEntityChanged.addEventListener(() => {
    if (!v.trackedEntity && S.follow) { S.follow = false; renderInspector(); renderNote(); }
  });
}

function setHover(id) {
  if (id === S.hover) return;
  S.hover = id;
  restyleAll();
  for (const row of $("track-list").children) row.classList.toggle("hover", row.dataset.id === id);
}

function bindControls() {
  for (const b of $("units").querySelectorAll("button")) {
    b.addEventListener("click", () => {
      S.units = b.dataset.units;
      localStorage.setItem("tessera.units", S.units);
      drawRings();
      restyleAll();
      renderAll();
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
    if (row) openEvent(row.dataset.kind, row.dataset.track);
  });
  $("tl").addEventListener("mouseleave", () => { $("tip").hidden = true; });

  // map controls
  $("btn-home").addEventListener("click", () => { stopFollow(); homeView(1.2); renderInspector(); renderNote(); });
  $("btn-north").addEventListener("click", northUp);
  $("btn-dim").addEventListener("click", () => {
    const scene = S.viewer.scene;
    stopFollow();
    if (scene.mode === Cesium.SceneMode.SCENE3D) scene.morphTo2D(0.8);
    else scene.morphTo3D(0.8);
  });
  S.viewer.scene.morphComplete.addEventListener(() => {
    $("btn-dim").querySelector("span").textContent = is2D() ? "2D" : "3D";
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
  for (const [key, label, hint] of LAYERS) {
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
    ? "Basemap: Cesium ion imagery and terrain."
    : "Basemap: OpenStreetMap. Add CESIUM_ION_TOKEN to .env for satellite imagery and 3D terrain."));

  $("btn-play").addEventListener("click", () => setPlayback({ paused: !(S.playback && S.playback.paused) }));
  if (S.cfg.has_answer_key) {
    const btn = $("truth");
    btn.hidden = false;
    btn.addEventListener("click", async () => {
      if (!S.answerKey) S.answerKey = await (await fetch("/api/answer-key")).json();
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
      else { if (typing) e.target.blur(); select(null); }
    } else if (e.key === " " && !typing && S.playback) { e.preventDefault(); $("btn-play").click(); }
    else if ((e.key === "ArrowDown" || e.key === "ArrowUp") && !typing && S.visible.length) {
      e.preventDefault();
      const i = S.sel && S.sel.kind === "track" ? S.visible.indexOf(S.sel.id) : -1;
      const j = Math.max(0, Math.min(S.visible.length - 1, i + (e.key === "ArrowDown" ? 1 : -1)));
      select("track", S.visible[j], { reveal: true });
    }
  });
  window.addEventListener("resize", renderTimeline);
}

// ---------- the site: drawn once ----------
function setSite(site) {
  if (S.site) return;
  S.site = site;
  const v = S.viewer;
  $("mode").textContent = { sim: "Simulation", replay: "Replay", live: "Live" }[site.mode] || site.mode;
  $("mode").className = `val ${site.mode}`;
  const o = site.origin;
  S.groundHeight = v.terrainProvider instanceof Cesium.EllipsoidTerrainProvider ? 0 : o.alt_m;
  homeView(0);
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
        label: { text: `ZONE  ${g.name.toUpperCase()}`, font: "10px Menlo, monospace",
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
      label: { text: group.map((x) => x.id.toUpperCase()).join("  "), font: "10px Menlo, monospace",
        fillColor: Cesium.Color.fromCssColorString(COLOR.sensor), showBackground: true,
        backgroundColor: Cesium.Color.fromCssColorString(COLOR.bg).withAlpha(0.75),
        horizontalOrigin: Cesium.HorizontalOrigin.LEFT, pixelOffset: new Cesium.Cartesian2(12, 0),
        distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 90000) },
    });
  }
  const cam = (site.sensors || []).find((s) => s.type === "camera");
  if (cam) {
    S.cameraSensor = cam;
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
}

function homeView(duration) {
  const o = S.site.origin;
  const c = S.viewer.camera;
  // wide enough to see the outer range ring and most traffic around the site
  if (is2D()) c.flyTo({ destination: Cesium.Cartesian3.fromDegrees(o.lon, o.lat, 140000), duration });
  else c.flyTo({ destination: Cesium.Cartesian3.fromDegrees(o.lon, o.lat - 0.31, 60000),
    orientation: { heading: 0, pitch: rad(-60), roll: 0 }, duration });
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
      label: { text, font: "10px Menlo, monospace", fillColor: color.withAlpha(0.75),
        verticalOrigin: Cesium.VerticalOrigin.BOTTOM, pixelOffset: new Cesium.Cartesian2(0, -3) } }));
  }
  applyLayers();
}

function applyLayers() {
  const L = S.layers;
  for (const e of S.ringEnts) e.show = L.rings;
  for (const e of S.coverageEnts) e.show = L.coverage;
  for (const z of S.zoneEnts) z.fill.show = z.edge.show = z.label.show = L.zones;
  for (const e of S.rays) e.show = L.coverage;
  restyleAll();
}

// ---------- live connection ----------
function connect() {
  const link = $("link");
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onopen = () => { link.classList.add("on"); link.lastChild.textContent = "Connected"; };
  ws.onclose = () => {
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
    S.tracks.delete(id);
    if (selected("track", id)) select(null);
  }
  drawRays(snap.bearings || []);
  const inZone = {};
  for (const t of snap.tracks) for (const z of t.zones || []) inZone[z] = (inZone[z] || 0) + 1;
  for (const z of S.zoneEnts) {
    const n = inZone[z.name] || 0;
    z.fill.polygon.material = Cesium.Color.fromCssColorString(COLOR.zone).withAlpha(n ? 0.2 : 0.07);
    z.label.label.text = `ZONE  ${z.name.toUpperCase()}${n ? `  ${n} INSIDE` : ""}`;
  }
  renderAll();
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
        rotation: new Cesium.CallbackProperty(() => -rad(rec.data.heading_deg) + (is2D() ? S.viewer.camera.heading : 0), false),
      },
      label: { font: "11px Menlo, monospace", fillColor: Cesium.Color.fromCssColorString(COLOR.ink),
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
        return [p, Cesium.Cartesian3.fromRadians(c.longitude, c.latitude, S.groundHeight)];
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
  b.image = planeIcon(key);
  b.color = Cesium.Color.WHITE.withAlpha(t.coasting ? 0.45 : 1);
  b.scale = hot ? 1.25 : 1;
  rec.mark.billboard.image = markIcon(key === "suspect" || key === "noid" ? key : "", sel);
  rec.mark.billboard.scale = hot ? 1.15 : 1;
  rec.entity.label.show = S.layers.labels || hot;
  rec.entity.label.text = `${name(t)}\n${fmt("alt", t.alt_m)}  ${fmt("spd", t.speed_mps)}`;
  rec.entity.label.fillColor = key === "suspect" ? color : Cesium.Color.fromCssColorString(COLOR.ink);
  rec.trail.show = S.layers.trails || sel;
  rec.trail.polyline.width = sel ? 2.5 : 1.5;
  rec.trail.polyline.material = color.withAlpha(sel ? 0.9 : 0.35);
  rec.leader.show = (S.layers.leaders || sel) && !t.coasting && t.speed_mps > 5;
  rec.leader.polyline.material = color.withAlpha(sel ? 0.9 : 0.5);
  rec.drop.show = sel && !is2D();
}
function restyleAll() { for (const rec of S.tracks.values()) restyle(rec); }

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
  const cam = S.cameraSensor;
  if (!cam) return;
  const origin = Cesium.Cartesian3.fromDegrees(cam.lon, cam.lat, cam.alt_m);
  const frame = Cesium.Transforms.eastNorthUpToFixedFrame(origin);
  for (const b of bearings) {
    if (b.bearing_deg == null) continue;
    const az = rad(b.bearing_deg), elev = rad(b.elevation_deg), r = 14000;
    const end = Cesium.Matrix4.multiplyByPoint(frame, new Cesium.Cartesian3(
      r * Math.cos(elev) * Math.sin(az), r * Math.cos(elev) * Math.cos(az), r * Math.sin(elev)), new Cesium.Cartesian3());
    const matched = !!b.track_id;
    S.rays.push(v.entities.add({ show: S.layers.coverage, polyline: {
      positions: [origin, end], width: matched ? 1 : 1.5, arcType: Cesium.ArcType.NONE,
      material: matched ? Cesium.Color.fromCssColorString(COLOR.sensor).withAlpha(0.45)
        : new Cesium.PolylineDashMaterialProperty({ color: Cesium.Color.fromCssColorString(COLOR.checking), dashLength: 10 }),
    } }));
  }
}

// ---------- selection and actions ----------
function select(kind, id, opts = {}) {
  const next = kind ? { kind, id } : null;
  if (!(next && selected(kind, id))) {
    stopFollow();
    S.history = null;
    S.historyFor = null;
    S.chartHover = {};
  }
  S.sel = next;
  $("right").hidden = !next;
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
    { offset: new Cesium.HeadingPitchRange(c.heading, is2D() ? -Math.PI / 2 : rad(-40), 14000), duration: 1.0 });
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
function openEvent(kind, trackId) {
  if (trackId && S.tracks.has(trackId)) select("track", trackId, { reveal: true });
  else if (kind === "unidentified" && S.cameraSensor) select("sensor", S.cameraSensor.id);
}

async function maybeFetchHistory() {
  if (!S.sel || S.sel.kind !== "track") return;
  const id = S.sel.id;
  if (S.historyFor === id && performance.now() - S.historyAt < 2000) return;
  S.historyAt = performance.now();
  try {
    const r = await fetch(`/api/tracks/${encodeURIComponent(id)}/history`);
    if (!r.ok || !selected("track", id)) return;
    S.history = await r.json();
    S.historyFor = id;
    renderInspector();
  } catch (e) { /* the next snapshot tries again */ }
}

async function setPlayback(change) {
  const r = await fetch("/api/playback", { method: "POST", headers: { "Content-Type": "application/json" },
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
  renderTop();
  renderList();
  renderInspector();
  renderEvents();
  renderPlayback();
  renderNote();
}

function renderTop() {
  for (const b of $("units").querySelectorAll("button")) b.classList.toggle("on", b.dataset.units === S.units);
  const snap = S.snap;
  if (!snap) return;
  $("clock").textContent = `${fmtTime(snap.ts)}Z`;
  const chips = (snap.sensors || []).map((s) => {
    const b = el("button", `chip${selected("sensor", s.id) ? " on" : ""}`);
    b.type = "button";
    b.title = `${s.id}: ${sensorStatusText(s)}. Click for details.`;
    b.append(el("i", `dot ${s.status}`), el("span", null, s.id.toUpperCase()),
      el("span", "st", s.status === "live" ? `${fmtNum(s.rate, s.rate < 10 ? 1 : 0)}/s` : sensorWord(s.status)));
    b.addEventListener("click", () => select("sensor", s.id));
    return b;
  });
  $("sensor-chips").replaceChildren(...chips);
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
  const all = S.snap ? S.snap.tracks : [];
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
    const li = el("li", `trk${selected("track", t.id) ? " sel" : ""}${S.hover === t.id ? " hover" : ""}${t.coasting ? " coast" : ""}`);
    li.dataset.id = t.id;
    li.title = `${STATUS[key]}${t.trust ? `, ${fmtPct(t.trust.p_genuine)} likely real` : ""}`;
    const who = el("span", "who");
    const cs = el("span", "cs", name(t));
    const truth = truthOf(t);
    if (truth) cs.append(el("span", `tag ${truth.fake ? "fake" : "real"}`, truth.fake ? "FAKE" : "REAL"));
    const sub = [t.icao && t.icao.toUpperCase(), t.type].filter(Boolean);
    if (t.coasting) sub.push(`no update ${Math.round(t.age_s)} s`);
    who.append(cs, el("span", "sub", sub.join(" · ") || "camera only"));
    const threat = el("span", "tbar");
    threat.title = t.threat.reasons.map((r) => `${r.text} (+${Math.round(r.points)})`).join("\n") || "Nothing unusual";
    const bar = el("span", "bar");
    const fill = el("i");
    fill.style.width = `${t.threat.score}%`;
    bar.append(fill);
    threat.append(bar, el("span", "v", Math.round(t.threat.score)));
    li.append(glyph(key, 12), who, el("span", "num", fmt("alt", t.alt_m).split(" ")[0]),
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
  note.hidden = !text;
  note.textContent = text;
}

// ---------- inspector ----------
function renderInspector() {
  const box = $("inspector");
  if (!S.sel || !S.snap) { box.replaceChildren(); return; }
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
  const out = [head(glyph(key, 20), name(t),
    [t.icao && t.icao.toUpperCase(), t.registration, t.type].filter(Boolean).join(" · ") || "No identity broadcast")];

  const st = el("div", `status ${key}`);
  st.append(el("b", null, STATUS[key]), el("span", null, t.coasting ? `no update for ${Math.round(t.age_s)} s`
    : t.trust ? `${fmtPct(t.trust.p_genuine)} likely real` : "nothing to check"));
  out.push(st);

  const actions = el("div", "actions");
  actions.append(
    button(S.follow ? "Unfollow" : "Follow", "Keep the map centered on this track", () => toggleFollow(t.id), S.follow),
    button("Zoom to", "Fly the map to this track", () => { stopFollow(); zoomTo(t.id); renderInspector(); renderNote(); }));
  out.push(actions);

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
      const bar = el("span", "bar");
      const fill = el("i");
      fill.style.width = `${Math.min(r.points / 40, 1) * 100}%`;
      bar.append(fill);
      li.append(el("span", "t", r.text), bar, el("span", "p", `+${Math.round(r.points)}`));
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
  const identity = [["Squawk", sq], ["Category", t.category], ["Seen by", t.sources.map((s) => SENSOR_TYPES[s] || s).join(", ")],
    ["Zones", (t.zones || []).join(", ")], ["Military", t.mil ? "yes" : null], ["On ground", t.on_ground ? "yes" : null]];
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
    out.push(section("Latest frame", null, kv([
      ["Objects seen", fmtNum(frame.length)], ["Matched", fmtNum(matched), "Lined up with an aircraft's broadcast position"],
      ["Unidentified", fmtNum(frame.length - matched), "Seen by the camera, but no broadcast explains it"]])));
    const sect = section("Calibration", site.calibrated ? "calibrated" : "not calibrated", kv([
      ["Aim heading", site.heading_deg != null ? `${fmtNum(site.heading_deg, 1)}°` : null],
      ["Tilt", site.tilt_deg != null ? `${fmtNum(site.tilt_deg, 1)}°` : null],
      ["Field of view", site.hfov_deg != null ? `${fmtNum(site.hfov_deg, 1)}°` : null],
      ["Median error", cal.median_error_deg != null ? `${fmtNum(cal.median_error_deg, 2)}°` : null,
        "How far calibrated sightings land from ADS-B positions"],
      ["Pairs used", cal.n_inliers != null ? fmtNum(cal.n_inliers) : null, "Camera sightings matched to ADS-B aircraft"],
    ]));
    if (!site.calibrated) sect.append(el("p", "note warn", "Uncalibrated, so the camera doesn't vote on trust. Record a day, then run python -m server.trust.cli calibrate-camera."));
    out.push(sect);
  } else if (s.type === "remoteid") {
    out.push(section("Scanner", null, kv([["Drones heard now", fmtNum(tracks.filter((t) => t.sources.includes("remoteid")).length)]], "kv list")));
  }
  return out;
}

// ---------- charts ----------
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
    g.append(svg("path", { class: "ln", d: inWin.map(([ms, v], i) => `${i ? "L" : "M"}${x(ms).toFixed(1)},${y(v).toFixed(1)}`).join("") }));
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
  const alerts = S.snap ? S.snap.alerts : [];
  const label = Object.fromEntries(EVENT_KINDS);
  const rows = alerts.map((a) => {
    const go = (a.track_id && S.tracks.has(a.track_id)) || (a.kind === "unidentified" && S.cameraSensor);
    const li = el("li", `evt${go ? " go" : ""}`);
    li.dataset.kind = a.kind;
    if (a.track_id) li.dataset.track = a.track_id;
    li.title = go ? "Click to open" : "This track is no longer in view";
    li.append(el("time", null, `${fmtTime(a.ts)}Z`), el("span", `kind k-${a.kind}`, label[a.kind] || a.kind),
      el("span", "msg", a.message));
    return li;
  });
  $("event-list").replaceChildren(...rows);
  $("event-empty").hidden = rows.length > 0;
  renderTimeline();
}

// The last 15 minutes, one lane per kind of event. Hover for the message, click to open it.
function renderTimeline() {
  const g = $("tl");
  if (!S.snap) return;
  const W = g.clientWidth, H = g.clientHeight;
  if (!W || !H) return;
  g.setAttribute("viewBox", `0 0 ${W} ${H}`);
  const L = 74, R = 8, B = 16, laneH = (H - B - 2) / EVENT_KINDS.length;
  const now = S.snap.ts;
  const x = (ms) => L + (W - L - R) * (1 - (now - ms) / TIMELINE_MS);
  const kids = [];
  EVENT_KINDS.forEach(([, label], i) => {
    const yc = 2 + laneH * (i + 0.5);
    kids.push(svg("line", { class: "lane", x1: L, x2: W - R, y1: yc, y2: yc }),
      svg("text", { class: "lane-name", x: 12, y: yc + 3 }, label));
  });
  kids.push(svg("line", { class: "axis", x1: L, x2: W - R, y1: H - B, y2: H - B }));
  for (const m of [15, 10, 5, 0]) {
    const xm = x(now - m * 60000);
    kids.push(svg("line", { class: "axis", x1: xm, x2: xm, y1: H - B, y2: H - B + 4 }),
      svg("text", { x: xm, y: H - 3, "text-anchor": m === 0 ? "end" : m === 15 ? "start" : "middle" }, m ? `-${m} min` : "now"));
  }
  const lane = Object.fromEntries(EVENT_KINDS.map(([k], i) => [k, i]));
  const tip = $("tip");
  for (const a of S.snap.alerts) {
    if (now - a.ts > TIMELINE_MS || !(a.kind in lane)) continue;
    const yc = 2 + laneH * (lane[a.kind] + 0.5);
    const mark = svg("rect", { class: "ev", x: x(a.ts) - 2, y: yc - 6, width: 4, height: 12, fill: EVENT_COLOR[a.kind] });
    mark.addEventListener("mousemove", (e) => {
      tip.replaceChildren(el("b", null, `${fmtTime(a.ts)}Z  `), document.createTextNode(a.message));
      tip.hidden = false;
      tip.style.left = `${Math.min(e.clientX + 12, innerWidth - 330)}px`;
      tip.style.top = `${e.clientY - 44}px`;
    });
    mark.addEventListener("click", () => { tip.hidden = true; openEvent(a.kind, a.track_id); });
    kids.push(mark);
  }
  g.replaceChildren(...kids);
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

init().catch((e) => {
  console.error(e);
  const note = $("map-note");
  note.hidden = false;
  note.textContent = `The map failed to start: ${e.message}`;
});
