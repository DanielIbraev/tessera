// Start-up sequence, about five seconds, then out of the way.
//  1. bootPanels(): every panel powers on in turn, top to bottom. It opens from a thin
//     bright line, a scan line sweeps down it, its corner brackets glow, and its title
//     decodes from random characters.
//  2. introFly(): the map starts on the whole Earth and flies down to the site the
//     sensors watch (the origin in config/site.json), with a HUD that counts the sensor
//     nodes, reads out the point under the reticle and the camera height, then pings
//     when it arrives.
// Pure decoration: Esc or the Skip button ends it, and it never runs for people whose
// system asks for reduced motion. Loaded before app.js; uses its S, $ and homeTarget().

const INTRO = {
  on: !matchMedia("(prefers-reduced-motion: reduce)").matches,
  hud: null, raf: 0, done: false, live: null,
};
const STEP_MS = 70;      // delay between one panel and the next
const START_MS = 150;    // pause before the first panel
const GLYPHS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789#/<>+*";

// Replace a text node's characters with random ones that settle left to right.
function decode(node, delayMs, durMs = 450) {
  const final = node.textContent;
  const t0 = performance.now() + delayMs;
  const frame = (now) => {
    const k = (now - t0) / durMs;
    if (k >= 1) { node.textContent = final; return; }
    const n = Math.max(0, Math.floor(k * final.length));
    node.textContent = final.slice(0, n) + [...final.slice(n)]
      .map((ch) => (ch === " " ? " " : GLYPHS[(Math.random() * GLYPHS.length) | 0])).join("");
    requestAnimationFrame(frame);
  };
  requestAnimationFrame(frame);
}

function bootPanels() {
  if (!INTRO.on) return;
  let i = 0;
  // the top bar first, quickly, left to right
  for (const el of document.querySelectorAll("#topbar > *")) el.style.setProperty("--i", (i++ * 0.4).toFixed(1));
  i = Math.ceil(i * 0.4);
  // then the panels and the map, in reading order
  const parts = [...document.querySelectorAll("main .box, footer .box, #mapwrap")]
    .filter((el) => !el.closest("[hidden]"))
    .map((el) => [el, el.getBoundingClientRect()])
    .sort((a, b) => a[1].top - b[1].top || a[1].left - b[1].left);
  for (const [el] of parts) el.style.setProperty("--i", i++);
  document.body.classList.add("boot");
  for (const h of document.querySelectorAll(".phead h2, #topbar .lbl")) {
    const host = h.closest(".box, #topbar > *");
    const n = parseFloat(host && host.style.getPropertyValue("--i")) || 0;
    decode(h, START_MS + n * STEP_MS + 250);
  }
  setTimeout(() => document.body.classList.remove("boot"), START_MS + i * STEP_MS + 1300);
}

function introFly() {
  const v = S.viewer, c = v.camera, o = S.site.origin;
  if (!INTRO.on) { c.flyTo({ ...homeTarget(), duration: 0 }); return; }
  // start over the Atlantic side of the planet so the globe turns as it comes in
  c.setView({ destination: Cesium.Cartesian3.fromDegrees(o.lon + 55, o.lat - 12, 24000000) });
  showIntroHud();
  const cancel = () => endIntro(false);
  c.flyTo({
    destination: Cesium.Cartesian3.fromDegrees(o.lon, o.lat - 3, 3200000), duration: 2.4,
    easingFunction: Cesium.EasingFunction.QUADRATIC_IN_OUT, cancel,
    complete: () => c.flyTo({
      ...homeTarget(), duration: 2.8, easingFunction: Cesium.EasingFunction.QUINTIC_IN_OUT, cancel,
      complete: () => endIntro(true),
    }),
  });
}

function showIntroHud() {
  const hud = document.createElement("div");
  hud.id = "intro";
  hud.setAttribute("aria-hidden", "true");
  hud.innerHTML = `
    <div class="scan"></div>
    <svg class="reticle" viewBox="-100 -100 200 200">
      <circle class="r1" r="88"/><circle class="r2" r="66"/><circle class="r3" r="42"/>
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
  $("mapwrap").append(hud);
  INTRO.hud = hud;
  addEventListener("keydown", onIntroKey, true);  // before the console's own keys

  const sensors = (S.site.sensors || []).length;
  const types = new Set((S.site.sensors || []).map((s) => s.type));
  addLine("TESSERA  //  AIRSPACE PICTURE", 0);
  addLine(`LINKING SENSOR GRID ....  ${sensors} NODE${sensors === 1 ? "" : "S"}, ${types.size} TYPE${types.size === 1 ? "" : "S"}`, 450);
  setTimeout(() => {
    if (INTRO.done) return;
    INTRO.live = addLine("", 0);
    const tick = () => { updateLive(); INTRO.raf = requestAnimationFrame(tick); };
    tick();
  }, 1000);
}

function addLine(text, delayMs, cls = "") {
  const line = document.createElement("div");
  line.className = cls;
  line.textContent = text;
  INTRO.hud.querySelector(".lines").append(line);
  if (text) decode(line, delayMs, 380);
  return line;
}

// The point under the reticle and the camera height, every frame while flying in.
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
  S.viewer.camera.cancelFlight();  // calls the flight's cancel, which ends the HUD
  endIntro(false);
  S.viewer.camera.flyTo({ ...homeTarget(), duration: 0 });
  document.body.classList.remove("boot");
}

function endIntro(arrived) {
  if (INTRO.done) return;
  INTRO.done = true;
  cancelAnimationFrame(INTRO.raf);
  removeEventListener("keydown", onIntroKey, true);
  const hud = INTRO.hud;
  if (!hud) return;
  if (arrived) {
    updateLive();
    addLine("SITE ACQUIRED  //  SENSORS ONLINE", 0, "ok");
    hud.classList.add("lock");
    setTimeout(() => hud.classList.add("out"), 1600);
    setTimeout(() => hud.remove(), 2200);
  } else {
    hud.classList.add("out");
    setTimeout(() => hud.remove(), 500);
  }
}
