// Start-up sequence, about five seconds, then out of the way.
//  1. bootPanels(), as soon as the page is parsed (before the 4 MB map engine arrives):
//     every panel powers on in turn, top to bottom. It opens like an old screen from a
//     bright line, a scan line sweeps down it, its frame glows, and its title decodes
//     from random characters. The map shows a HUD while the engine loads.
//  2. introFly(), once the map and the site are ready: the map starts on the whole Earth
//     and flies down to the site the sensors watch (the origin in config/site.json). The
//     HUD counts the sensor nodes, reads out the point under the reticle and the camera
//     height, then pings when it arrives.
// Pure decoration: Esc or the Skip button ends it, and it never runs for people whose
// system asks for reduced motion.
// Smoothness: every animation moves only transform and opacity, which the graphics card
// handles without redrawing the page, and the heavy map work (3D buildings, sharp tiles)
// waits until the camera has arrived (afterIntro() in app.js).
// Loaded before Cesium and app.js; uses app.js's S and homeTarget() only once they exist.

const INTRO = {
  on: !matchMedia("(prefers-reduced-motion: reduce)").matches,
  hud: null, timer: 0, done: false, live: null, flying: false,
};
const STEP_MS = 60;      // delay between one panel and the next
const START_MS = 80;     // pause before the first panel
const GLYPHS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789#/<>+*";
const byId = (id) => document.getElementById(id);

// Replace a node's characters with random ones that settle left to right. About 25
// updates a second is plenty for the eye and keeps the page free for the map.
function decode(node, delayMs, durMs = 420) {
  const final = node.textContent;
  const t0 = performance.now() + delayMs;
  const token = (node.decodeToken = {});  // a newer decode, or setText(), takes over
  const step = () => {
    if (node.decodeToken !== token) return;
    const k = (performance.now() - t0) / durMs;
    if (k >= 1) { node.textContent = final; return; }
    if (k >= 0) {
      const n = Math.floor(k * final.length);
      node.textContent = final.slice(0, n) + [...final.slice(n)]
        .map((ch) => (ch === " " ? " " : GLYPHS[(Math.random() * GLYPHS.length) | 0])).join("");
    }
    setTimeout(step, 40);
  };
  setTimeout(step, Math.max(0, delayMs));
}

function bootPanels() {
  if (!INTRO.on) return;
  let i = 0;
  // the top bar first, quickly, left to right
  for (const el of document.querySelectorAll("#topbar > *")) el.style.setProperty("--i", (i++ * 0.35).toFixed(2));
  i = Math.ceil(i * 0.35);
  // then the panels, in reading order
  const parts = [...document.querySelectorAll("main .box, footer .box")]
    .filter((el) => !el.closest("[hidden]"))
    .map((el) => [el, el.getBoundingClientRect()])
    .sort((a, b) => a[1].top - b[1].top || a[1].left - b[1].left);
  for (const [el] of parts) el.style.setProperty("--i", i++);
  document.body.classList.add("boot");
  for (const h of document.querySelectorAll(".phead h2, #topbar .lbl")) {
    h.dataset.label = h.textContent;  // the real title, for code that reads it mid-decode
    const host = h.closest(".box, #topbar > *");
    const n = parseFloat(host && host.style.getPropertyValue("--i")) || 0;
    decode(h, START_MS + n * STEP_MS + 200);
  }
  setTimeout(() => document.body.classList.remove("boot"), START_MS + i * STEP_MS + 1200);
  showIntroHud();
  addLine("TESSERA  //  AIRSPACE PICTURE", 150);
  INTRO.engine = addLine("LOADING MAP ENGINE", 500);
  // if the server never answers, don't leave the HUD spinning over the map
  INTRO.timer = setTimeout(() => endIntro(false), 15000);
}

function introFly() {
  const v = S.viewer, c = v.camera, o = S.site.origin;
  if (!INTRO.on || INTRO.done) {
    endIntro(false);
    c.flyTo({ ...homeTarget(), duration: 0 });
    afterIntro();  // endIntro may have run before the map existed (Esc during loading)
    return;
  }
  clearTimeout(INTRO.timer);
  if (!INTRO.hud) showIntroHud();
  INTRO.flying = true;
  if (INTRO.engine) {
    INTRO.engine.decodeToken = null;  // stop its decode so it can't write the old text back
    INTRO.engine.textContent = "LOADING MAP ENGINE ....  READY";
  }
  const sensors = (S.site.sensors || []).length;
  const types = new Set((S.site.sensors || []).map((s) => s.type)).size;
  addLine(`LINKING SENSOR GRID ....  ${sensors} NODE${sensors === 1 ? "" : "S"}, ${types} TYPE${types === 1 ? "" : "S"}`, 0);
  // coarser map tiles while flying: far fewer downloads, so the frame rate holds up
  v.scene.globe.maximumScreenSpaceError = 6;
  // start over the Atlantic side of the planet so the globe turns as it comes in
  c.setView({ destination: Cesium.Cartesian3.fromDegrees(o.lon + 50, o.lat - 10, 20000000) });
  INTRO.live = addLine("", 0);
  const tick = () => {
    if (INTRO.done) return;
    updateLive();
    setTimeout(tick, 80);
  };
  tick();
  const cancel = () => endIntro(false);
  // a short hold on the whole Earth while the panels finish and the first tiles arrive
  setTimeout(() => {
    if (INTRO.done) return;
    c.flyTo({
      destination: Cesium.Cartesian3.fromDegrees(o.lon, o.lat - 3, 3000000), duration: 2.0,
      easingFunction: Cesium.EasingFunction.QUADRATIC_IN_OUT, cancel,
      complete: () => c.flyTo({
        ...homeTarget(), duration: 2.4, easingFunction: Cesium.EasingFunction.QUINTIC_IN_OUT, cancel,
        complete: () => endIntro(true),
      }),
    });
  }, 700);
}

function showIntroHud() {
  const wrap = byId("mapwrap");
  if (!wrap || INTRO.hud) return;
  const hud = document.createElement("div");
  hud.id = "intro";
  hud.setAttribute("aria-hidden", "true");
  hud.innerHTML = `
    <div class="scan"><i></i></div>
    <svg class="reticle" viewBox="-100 -100 200 200">
      <g class="spin r1"><circle r="88"/></g>
      <g class="spin r2"><circle r="66"/></g>
      <circle class="r3" r="42"/>
      <path class="cross" d="M-100 0h26M74 0h26M0 -100v26M0 74v26"/>
      <circle class="dot" r="2.5"/>
    </svg>
    <i class="ping"></i><i class="ping p2"></i>
    <div class="lines"></div>`;
  const skip = document.createElement("button");
  skip.type = "button";
  skip.className = "skip";
  skip.textContent = "Skip  ▸  Esc";
  skip.addEventListener("click", skipIntro);
  hud.append(skip);
  wrap.append(hud);
  INTRO.hud = hud;
  addEventListener("keydown", onIntroKey, true);  // before the console's own keys
}

function addLine(text, delayMs, cls = "") {
  if (!INTRO.hud) return null;
  const line = document.createElement("div");
  line.className = cls;
  line.textContent = text;
  INTRO.hud.querySelector(".lines").append(line);
  if (text) decode(line, delayMs, 360);
  return line;
}

// The point under the reticle and the camera height, while flying in.
function updateLive() {
  const v = S.viewer, c = v.camera, canvas = v.scene.canvas;
  const mid = new Cesium.Cartesian2(canvas.clientWidth / 2, canvas.clientHeight / 2);
  const hit = c.pickEllipsoid(mid, v.scene.globe.ellipsoid);
  let where = "--.----°  ---.----°";
  if (S.privacy) where = "position hidden";
  else if (hit) {
    const g = Cesium.Cartographic.fromCartesian(hit);
    const lat = Cesium.Math.toDegrees(g.latitude), lon = Cesium.Math.toDegrees(g.longitude);
    where = `${Math.abs(lat).toFixed(4)}°${lat >= 0 ? "N" : "S"}  ${Math.abs(lon).toFixed(4)}°${lon >= 0 ? "E" : "W"}`;
  }
  const km = c.positionCartographic.height / 1000;
  INTRO.live.textContent = `ACQUIRING SITE ....  ${where}   EYE ${km.toLocaleString("en-US", { maximumFractionDigits: km < 100 ? 1 : 0 })} km`;
}

function onIntroKey(e) {
  if (e.key === "Escape") { e.stopImmediatePropagation(); skipIntro(); }
}

function skipIntro() {
  if (INTRO.done) return;
  const flying = INTRO.flying;
  endIntro(false);
  document.body.classList.remove("boot");
  if (flying) {
    S.viewer.camera.cancelFlight();
    S.viewer.camera.flyTo({ ...homeTarget(), duration: 0 });
  }
}

function endIntro(arrived) {
  if (INTRO.done) return;
  INTRO.done = true;
  clearTimeout(INTRO.timer);
  removeEventListener("keydown", onIntroKey, true);
  if (typeof S !== "undefined" && S.viewer) {
    S.viewer.scene.globe.maximumScreenSpaceError = 2;  // back to sharp tiles
    if (typeof afterIntro === "function") afterIntro();
  }
  const hud = INTRO.hud;
  if (!hud) return;
  if (arrived) {
    updateLive();
    addLine("SITE ACQUIRED  //  SENSORS ONLINE", 0, "ok");
    hud.classList.add("lock");
    setTimeout(() => hud.classList.add("out"), 1500);
    setTimeout(() => hud.remove(), 2100);
  } else {
    hud.classList.add("out");
    setTimeout(() => hud.remove(), 500);
  }
}

bootPanels();
