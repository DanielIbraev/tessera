// Tessera map: draws the server's picture on a CesiumJS globe.
// The server sends {"type": "site"} once (sensors, geofences) and then
// {"type": "snapshot"} twice a second (tracks, camera sightings, alerts).
"use strict";

const COLORS = {
  trusted: "#00b894", checking: "#e0a325", suspect: "#f25a3c", unknown: "#9aa4b2",
  fence: "#e0a325", camera: "#257de0", ray: "#f47230",
};
const CHECKS = [
  ["signal_strength", "Signal strength", "is it as strong as its distance predicts?"],
  ["kinematics", "Movement", "does it fly like a real aircraft?"],
  ["altitude", "Altitude", "do its two altimeters agree like other planes'?"],
  ["camera", "Camera", "does the camera see it where it says it is?"],
];
const PLANE = svgIcon('<path d="M32 3 L35.5 22 L60 35 L60 40 L35.5 33 L34.5 50 L44 56.5 L44 60 L32 57.5 L20 60 L20 56.5 L29.5 50 L28.5 33 L4 40 L4 35 L28.5 22 Z" fill="white" stroke="#0b0f14" stroke-width="2.5" stroke-linejoin="round"/>');

const state = {
  viewer: null, site: null, cameraSensor: null, groundHeight: 0,
  tracks: new Map(),      // id -> {data, entity, trail, drop, base, frame, receivedAt}
  rays: [],
  selected: null,
  answerKey: null, showKey: false,
  lastSnap: null, rate: 0, clockRate: 1,
};

// ---------- small helpers ----------
function svgIcon(body) {
  return "data:image/svg+xml;utf8," + encodeURIComponent(
    `<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="0 0 64 64">${body}</svg>`);
}
function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = text;  // never innerHTML: feed data is untrusted
  return e;
}
const nf = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });
const fmtAlt = (m) => (m == null ? "-" : `${nf.format(m)} m`);
const fmtSpeed = (mps) => (mps == null ? "-" : `${nf.format(mps * 3.6)} km/h`);
const fmtPct = (p) => (p < 0.01 ? "<1%" : `${Math.round(p * 100)}%`);
const fmtTime = (ms) => new Date(ms).toISOString().slice(11, 19);
const name = (t) => t.callsign || (t.icao ? t.icao.toUpperCase() : t.id);

function trustLevel(t) {
  if (!t.trust) return { key: "unknown", label: "No ID data", icon: "·" };
  const p = t.trust.p_genuine;
  if (t.trust.alert || p < 0.1) return { key: "suspect", label: "Spoof suspected", icon: "!" };
  if (p < 0.9) return { key: "checking", label: "Checking", icon: "?" };
  return { key: "trusted", label: "Trusted", icon: "✓" };
}

// Move a point from (lat, lon) by `meters` toward compass `bearing` (flat-earth, fine for <20 km).
function offsetLatLon(lat, lon, bearingDeg, meters) {
  const b = Cesium.Math.toRadians(bearingDeg);
  return [lat + (meters * Math.cos(b)) / 111320,
          lon + (meters * Math.sin(b)) / (111320 * Math.cos(Cesium.Math.toRadians(lat)))];
}

// ---------- map setup ----------
async function init() {
  const cfg = await (await fetch("/api/config")).json();
  const token = cfg.cesium_token;
  const opts = {
    animation: false, timeline: false, baseLayerPicker: false, geocoder: false, homeButton: false,
    sceneModePicker: false, navigationHelpButton: false, fullscreenButton: false,
    infoBox: false, selectionIndicator: true,
  };
  if (token) {
    Cesium.Ion.defaultAccessToken = token;  // satellite imagery + world terrain + 3D buildings
    opts.terrain = Cesium.Terrain.fromWorldTerrain();
  } else {
    // No token yet: OpenStreetMap's free tiles (keyless, light use only, attribution
    // required), dimmed and desaturated so the aircraft stand out.
    opts.baseLayer = new Cesium.ImageryLayer(new Cesium.OpenStreetMapImageryProvider({
      url: "https://tile.openstreetmap.org/",
    }), { brightness: 0.38, contrast: 1.25, saturation: 0.15, gamma: 0.9 });
  }
  const viewer = new Cesium.Viewer("map", opts);
  state.viewer = viewer;
  viewer.scene.globe.baseColor = Cesium.Color.fromCssColorString("#0b0f14");
  viewer.scene.globe.depthTestAgainstTerrain = false;
  viewer.cesiumWidget.screenSpaceEventHandler.removeInputAction(Cesium.ScreenSpaceEventType.LEFT_DOUBLE_CLICK);
  if (token) {
    try { viewer.scene.primitives.add(await Cesium.createOsmBuildingsAsync()); } catch (e) { console.warn(e); }
  }

  const handler = new Cesium.ScreenSpaceEventHandler(viewer.scene.canvas);
  handler.setInputAction((click) => {
    const picked = viewer.scene.pick(click.position);
    const id = picked && picked.id && picked.id.id;
    select(id && id.startsWith("trk:") ? id.slice(4) : null);
  }, Cesium.ScreenSpaceEventType.LEFT_CLICK);

  if (cfg.has_answer_key) {
    const btn = document.getElementById("answer-key");
    btn.hidden = false;
    btn.addEventListener("click", async () => {
      if (!state.answerKey) state.answerKey = await (await fetch("/api/answer-key")).json();
      state.showKey = !state.showKey;
      btn.setAttribute("aria-pressed", String(state.showKey));
      render();
    });
  }
  setSite({ mode: cfg.mode, ...cfg.site });
  connect();
}

function setSite(site) {
  const v = state.viewer;
  if (state.site) return;  // drawn once
  state.site = site;
  const mode = document.getElementById("mode");
  mode.textContent = site.mode;
  mode.className = `pill ${site.mode}`;
  const o = site.origin;
  state.groundHeight = state.viewer.terrainProvider instanceof Cesium.EllipsoidTerrainProvider ? 0 : o.alt_m;
  v.camera.setView({
    destination: Cesium.Cartesian3.fromDegrees(o.lon, o.lat - 0.42, 38000),
    orientation: { heading: 0, pitch: Cesium.Math.toRadians(-42), roll: 0 },
  });

  for (const g of site.geofences || []) {
    const flat = g.polygon.flatMap(([lat, lon]) => [lon, lat]);
    v.entities.add({
      polygon: { hierarchy: Cesium.Cartesian3.fromDegreesArray(flat), height: state.groundHeight,
        material: Cesium.Color.fromCssColorString(COLORS.fence).withAlpha(0.14) },
      polyline: { positions: Cesium.Cartesian3.fromDegreesArray(flat.concat(flat.slice(0, 2))),
        width: 2, material: Cesium.Color.fromCssColorString(COLORS.fence), clampToGround: true },
    });
    const c = g.polygon.reduce((a, [lat, lon]) => [a[0] + lat / g.polygon.length, a[1] + lon / g.polygon.length], [0, 0]);
    v.entities.add({ position: Cesium.Cartesian3.fromDegrees(c[1], c[0], state.groundHeight),
      label: { text: g.name, font: "12px sans-serif", fillColor: Cesium.Color.fromCssColorString(COLORS.fence),
        showBackground: true, backgroundColor: Cesium.Color.fromCssColorString("#0b0f14").withAlpha(0.7),
        verticalOrigin: Cesium.VerticalOrigin.BOTTOM, pixelOffset: new Cesium.Cartesian2(0, -6),
        distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 60000) } });
  }

  (site.sensors || []).forEach((s, i) => {
    const color = s.type === "camera" ? COLORS.camera : s.type === "adsb" ? "#e6edf3" : "#b9a6ff";
    v.entities.add({
      position: Cesium.Cartesian3.fromDegrees(s.lon, s.lat, s.alt_m),
      point: { pixelSize: 8, color: Cesium.Color.fromCssColorString(color),
        outlineColor: Cesium.Color.BLACK, outlineWidth: 2 },
      label: { text: s.label || s.id, font: "11px sans-serif", fillColor: Cesium.Color.fromCssColorString("#c9d3de"),
        showBackground: true, backgroundColor: Cesium.Color.fromCssColorString("#0b0f14").withAlpha(0.7),
        horizontalOrigin: Cesium.HorizontalOrigin.LEFT, pixelOffset: new Cesium.Cartesian2(10, 14 * i - 7),
        distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 80000) },
    });
    if (s.type === "camera") {
      state.cameraSensor = s;
      // the camera's field of view, drawn as a wedge on the ground
      const arc = [s.lon, s.lat];
      for (let b = s.heading_deg - s.hfov_deg / 2; b <= s.heading_deg + s.hfov_deg / 2 + 0.01; b += 2) {
        const [la, lo] = offsetLatLon(s.lat, s.lon, b, 9000);
        arc.push(lo, la);
      }
      v.entities.add({ polygon: { hierarchy: Cesium.Cartesian3.fromDegreesArray(arc), height: state.groundHeight,
        material: Cesium.Color.fromCssColorString(COLORS.camera).withAlpha(0.12) } });
    }
  });
}

// ---------- live connection ----------
function connect() {
  const conn = document.getElementById("conn");
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onopen = () => { conn.classList.add("on"); conn.lastChild.textContent = "live"; };
  ws.onclose = () => {
    conn.classList.remove("on"); conn.lastChild.textContent = "offline";
    setTimeout(connect, 2000);
  };
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.type === "site") setSite(msg);
    else if (msg.type === "snapshot") onSnapshot(msg);
  };
}

function onSnapshot(snap) {
  const wall = performance.now();
  const prev = state.lastSnap;
  if (prev) {
    const dWall = (wall - prev.wall) / 1000;
    const count = (s) => Object.values(s.stats.messages).reduce((a, b) => a + b, 0);
    if (dWall > 0) {
      state.rate = 0.7 * state.rate + 0.3 * Math.max(0, count(snap) - count(prev.snap)) / dWall;
      const speed = (snap.ts - prev.snap.ts) / 1000 / dWall;  // data seconds per wall second
      if (speed > 0 && speed < 50) state.clockRate = 0.7 * state.clockRate + 0.3 * speed;
    }
  }
  state.lastSnap = { snap, wall };

  const seen = new Set();
  for (const t of snap.tracks) {
    seen.add(t.id);
    upsertTrack(t, wall);
  }
  for (const [id, rec] of state.tracks) {
    if (!seen.has(id)) {
      state.viewer.entities.remove(rec.entity);
      state.viewer.entities.remove(rec.trail);
      state.viewer.entities.remove(rec.drop);
      state.tracks.delete(id);
      if (state.selected === id) select(null);
    }
  }
  drawRays(snap.bearings || []);
  render();
}

// ---------- aircraft on the map ----------
function upsertTrack(t, wall) {
  const v = state.viewer;
  let rec = state.tracks.get(t.id);
  if (!rec) {
    rec = { data: t };
    rec.entity = v.entities.add({
      id: `trk:${t.id}`,
      position: new Cesium.CallbackProperty(() => deadReckon(rec), false),
      billboard: { image: PLANE, width: 26, height: 26, alignedAxis: Cesium.Cartesian3.UNIT_Z },
      label: { font: "600 11px ui-monospace, Menlo, monospace", fillColor: Cesium.Color.WHITE,
        showBackground: true, backgroundColor: Cesium.Color.fromCssColorString("#0b0f14").withAlpha(0.75),
        backgroundPadding: new Cesium.Cartesian2(5, 3),
        horizontalOrigin: Cesium.HorizontalOrigin.LEFT, pixelOffset: new Cesium.Cartesian2(16, -12),
        distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 120000) },
    });
    rec.trail = v.entities.add({ polyline: { width: 2, positions: [] } });
    rec.drop = v.entities.add({ polyline: {
      width: 1, material: Cesium.Color.WHITE.withAlpha(0.22),
      positions: new Cesium.CallbackProperty(() => {
        const p = deadReckon(rec);
        const c = Cesium.Cartographic.fromCartesian(p);
        return [p, Cesium.Cartesian3.fromRadians(c.longitude, c.latitude, state.groundHeight)];
      }, false) } });
    state.tracks.set(t.id, rec);
  }
  rec.data = t;
  rec.receivedAt = wall;
  rec.base = Cesium.Cartesian3.fromDegrees(t.lon, t.lat, t.alt_m);
  rec.frame = Cesium.Transforms.eastNorthUpToFixedFrame(rec.base);

  const level = trustLevel(t);
  const color = Cesium.Color.fromCssColorString(COLORS[level.key]);
  const selected = state.selected === t.id;
  rec.entity.billboard.color = t.coasting ? color.withAlpha(0.45) : color;
  rec.entity.billboard.rotation = -Cesium.Math.toRadians(t.heading_deg);
  rec.entity.billboard.scale = selected ? 1.35 : 1.0;
  rec.entity.label.text = `${name(t)}  ${nf.format(t.alt_m)} m${level.key === "suspect" ? "  !" : ""}`;
  rec.entity.label.fillColor = level.key === "suspect" ? color : Cesium.Color.WHITE;
  const flat = t.trail.flatMap(([lat, lon, alt]) => [lon, lat, alt]);
  rec.trail.polyline.positions = Cesium.Cartesian3.fromDegreesArrayHeights(flat);
  rec.trail.polyline.material = color.withAlpha(selected ? 0.9 : 0.5);
}

// Smooth motion between 2 Hz updates: slide the plane along its velocity.
function deadReckon(rec) {
  const t = rec.data;
  if (t.coasting) return rec.base;
  const dt = Math.min(t.age_s + state.clockRate * (performance.now() - rec.receivedAt) / 1000, 5);
  const h = Cesium.Math.toRadians(t.heading_deg);
  const enu = new Cesium.Cartesian3(t.speed_mps * Math.sin(h) * dt, t.speed_mps * Math.cos(h) * dt,
                                    (t.vrate_mps || 0) * dt);
  return Cesium.Matrix4.multiplyByPoint(rec.frame, enu, new Cesium.Cartesian3());
}

// Camera sightings: dashed orange lines for objects no broadcast explains.
function drawRays(bearings) {
  const v = state.viewer;
  for (const e of state.rays) v.entities.remove(e);
  state.rays = [];
  const cam = state.cameraSensor;
  if (!cam) return;
  const origin = Cesium.Cartesian3.fromDegrees(cam.lon, cam.lat, cam.alt_m);
  const frame = Cesium.Transforms.eastNorthUpToFixedFrame(origin);
  for (const b of bearings) {
    if (b.bearing_deg == null) continue;
    const az = Cesium.Math.toRadians(b.bearing_deg), el = Cesium.Math.toRadians(b.elevation_deg);
    const r = 14000;
    const end = Cesium.Matrix4.multiplyByPoint(frame, new Cesium.Cartesian3(
      r * Math.cos(el) * Math.sin(az), r * Math.cos(el) * Math.cos(az), r * Math.sin(el)), new Cesium.Cartesian3());
    const matched = !!b.track_id;
    state.rays.push(v.entities.add({ polyline: {
      positions: [origin, end], width: matched ? 1 : 2,
      material: matched ? Cesium.Color.fromCssColorString(COLORS.camera).withAlpha(0.5)
        : new Cesium.PolylineDashMaterialProperty({ color: Cesium.Color.fromCssColorString(COLORS.ray), dashLength: 12 }),
    } }));
  }
}

// ---------- sidebar, details, header ----------
function select(id) {
  state.selected = id;
  const rec = id && state.tracks.get(id);
  state.viewer.selectedEntity = rec ? rec.entity : undefined;
  render();
}

function render() {
  const snap = state.lastSnap && state.lastSnap.snap;
  if (!snap) return;
  const tracks = snap.tracks;
  const suspects = tracks.filter((t) => trustLevel(t).key === "suspect").length;
  document.getElementById("st-tracks").textContent = tracks.length;
  const sEl = document.getElementById("st-suspect");
  sEl.textContent = suspects;
  sEl.classList.toggle("bad", suspects > 0);
  document.getElementById("st-rate").textContent = nf.format(state.rate);
  document.getElementById("st-camera").textContent =
    !state.cameraSensor ? "none" : snap.stats.camera_calibrated ? "calibrated" : "uncalibrated";
  document.getElementById("st-signal").textContent = snap.stats.signal_check ? "on" : "off";
  document.getElementById("clock").textContent = `${fmtTime(snap.ts)} UTC`;

  // track list, highest threat first (the server already sorted it)
  const list = document.getElementById("track-list");
  const rows = tracks.map((t) => {
    const level = trustLevel(t);
    const li = el("li", `trk${state.selected === t.id ? " sel" : ""}`);
    li.addEventListener("click", () => select(t.id));
    li.addEventListener("dblclick", () => {
      const rec = state.tracks.get(t.id);
      if (rec) state.viewer.flyTo(rec.entity, { offset: new Cesium.HeadingPitchRange(0, -0.5, 9000), duration: 1.2 });
    });
    const badge = el("span", `badge ${level.key}`);
    badge.title = level.label;
    badge.append(el("span", null, level.icon), el("span", null, t.trust ? fmtPct(t.trust.p_genuine) : "--"));
    const threat = el("span", "threat");
    const bar = el("span", "bar");
    const fill = el("i");
    fill.style.width = `${t.threat.score}%`;
    bar.append(fill);
    threat.append(bar, el("span", null, Math.round(t.threat.score)));
    threat.title = t.threat.reasons.join("; ") || "nothing unusual";
    const meta = el("span", "meta",
      [t.type, fmtAlt(t.alt_m), fmtSpeed(t.speed_mps), `${Math.round(t.heading_deg)}°`].filter(Boolean).join(" · "));
    const tags = el("span", "tags");
    if (state.showKey && state.answerKey && t.icao && state.answerKey[t.icao]) {
      tags.append(el("span", "tag key", `SIM: ${state.answerKey[t.icao].kind.replace("_", " ")}`));
    }
    if (t.coasting) tags.append(el("span", "tag stale", `no update ${Math.round(t.age_s)} s`));
    if (t.mil) tags.append(el("span", "tag", "military"));
    li.append(badge, el("span", "who", name(t)), threat, meta, tags);
    return li;
  });
  list.replaceChildren(...rows);
  document.getElementById("no-tracks").hidden = rows.length > 0;

  // alerts
  const alerts = document.getElementById("alert-list");
  const items = snap.alerts.map((a) => {
    const li = el("li", `alert ${a.kind}`);
    if (a.track_id && state.tracks.has(a.track_id)) {
      li.dataset.track = a.track_id;
      li.addEventListener("click", () => select(a.track_id));
    }
    const body = el("span", "msg");
    body.append(el("span", "kind", a.kind.replace("_", " ")), document.createTextNode(a.message));
    li.append(el("time", null, fmtTime(a.ts)), body);
    return li;
  });
  alerts.replaceChildren(...items);
  document.getElementById("no-alerts").hidden = items.length > 0;

  renderDetails(tracks.find((t) => t.id === state.selected));
}

function renderDetails(t) {
  const box = document.getElementById("details");
  if (!t) { box.hidden = true; return; }
  box.hidden = false;
  const level = trustLevel(t);
  const h = el("h3", null, name(t));
  const close = el("button", "close", "×");
  close.setAttribute("aria-label", "Close details");
  close.addEventListener("click", () => select(null));
  h.append(close);
  const sub = el("p", "subtitle", [t.registration, t.type, t.icao && `ICAO ${t.icao.toUpperCase()}`,
    t.squawk && `squawk ${t.squawk}`, t.sources.join(" + ")].filter(Boolean).join(" · "));

  const facts = el("div", "facts");
  const fact = (k, v) => { const d = el("div"); d.append(el("span", "k", k), el("span", "v", v)); facts.append(d); };
  fact("Altitude", fmtAlt(t.alt_m));
  fact("Speed", fmtSpeed(t.speed_mps));
  fact("Heading", `${Math.round(t.heading_deg)}°`);
  fact("Climb", `${t.vrate_mps > 0 ? "+" : ""}${t.vrate_mps.toFixed(1)} m/s`);
  fact("Accuracy", `±${nf.format(t.sigma_m)} m`);
  fact("Last update", `${t.age_s.toFixed(1)} s ago`);

  const parts = [h, sub, facts];
  parts.push(el("h4", null, "Trust"));
  if (t.trust) {
    const big = el("div", "pbig");
    big.append(el("span", `num ${level.key}`, fmtPct(t.trust.p_genuine)), el("span", "lbl", `${level.label} · chance it's a real aircraft`));
    parts.push(big);
    const why = el("div", "why");
    for (const [key, label, hint] of CHECKS) {
      const v = t.trust.why[key];
      const nameCell = el("span", "name", label);
      nameCell.append(el("small", null, hint));
      const track = el("span", "track");
      if (v !== undefined) {
        const fill = el("span", `fill ${v >= 0 ? "pos" : "neg"}`);
        fill.style.width = `${Math.min(Math.abs(v) / 8, 1) * 50}%`;
        track.append(fill);
      }
      // movement and altitude only ever subtract evidence, so "nothing yet" means 0.0
      const penalizeOnly = key === "kinematics" || key === "altitude";
      const off = key === "signal_strength" && !state.lastSnap.snap.stats.signal_check;
      const text = v !== undefined ? `${v > 0 ? "+" : ""}${v.toFixed(1)}`
        : penalizeOnly ? "0.0" : off ? "off" : "no data";
      const val = el("span", `val${v === undefined && !penalizeOnly ? " off" : ""}`, text);
      why.append(nameCell, track, val);
    }
    parts.push(why);
    parts.push(el("p", "note", "Bars are evidence: right (blue) supports a real aircraft, left (orange) points to a spoof."));
    if (t.trust.integrity_degraded) parts.push(el("p", "note", "The aircraft itself reports degraded position integrity (low NIC/NACp)."));
  } else {
    parts.push(el("p", "note", "No broadcast to check: this contact has no ID."));
  }
  parts.push(el("h4", null, `Threat ${Math.round(t.threat.score)} / 100`));
  if (t.threat.reasons.length) {
    const ul = el("ul", "reasons");
    for (const r of t.threat.reasons) ul.append(el("li", null, r));
    parts.push(ul);
  } else {
    parts.push(el("p", "note", "Nothing unusual: high, fast, identified and trusted."));
  }
  box.replaceChildren(...parts);
}

init().catch((e) => {
  console.error(e);
  document.getElementById("no-tracks").textContent = `Map failed to start: ${e.message}`;
});
