"""Simulations anywhere: the home site (Springfield College, live when the hardware is up)
plus short-lived simulated sessions at any place a visitor picks.

One simulated day is built once, in the home site's local east-north-up frame, and
moved to each place asked for: every position keeps its offset from the site, so the
traffic, the spoofs and the drones are the same anywhere, only the coordinates change.
Camera calibration and the signal-strength model don't depend on where the site is, so
they are reused too. A new place starts in well under a second.

Each session has its own pipeline and play clock (one visitor pausing doesn't pause
another), keeps operators' reviews in memory only (visitors' clicks never reach the
audit log on disk), and ends two minutes after its last viewer leaves. At most
`max_sessions` run at once, so a public server can't be made to run hundreds.
"""

from __future__ import annotations

import asyncio
import copy
import itertools
import secrets
import time
from dataclasses import dataclass, field

import numpy as np

from server.common.site import Site


@dataclass
class SimBase:
    """One simulated day at the home site, ready to be moved anywhere."""
    site: Site
    detections: list
    answer_key: dict
    rssi: object
    camera: object
    calibration_info: dict
    start_ms: int  # wall-clock ms the day was built to start at


def build_sim_base(seed: int, site: Site, start_at_s: float) -> SimBase:
    """A simulated day, with a camera calibrated on a *different* simulated day and a
    signal model fitted on a clean day, the way it will work for real."""
    from server.sources import camera_from_site, sim_detections, sim_truth
    from server.trust.calibrate import auto_calibrate
    from server.trust.evaluate import fit_rssi_on_clean_day
    from server.trust.sim import simulate
    from server.trust.sim_drones import add_drones

    sim = simulate(seed)
    start_ms = int(time.time() * 1000) - int(start_at_s * 1000)
    drone_detections, drone_key = add_drones(sim, site, start_ms, seed)  # before sim_detections
    print("calibrating the simulated camera on a previous simulated day...")
    phone_camera, _ = camera_from_site(site)
    calib = auto_calibrate(simulate(seed + 100).frames, phone_camera)
    print(f"  camera: {calib.summary()}")
    rssi = fit_rssi_on_clean_day(seed)
    detections = sorted(sim_detections(sim, site, start_ms) + drone_detections, key=lambda d: d["ts"])
    callsign_of = {d["id_hint"]: d.get("callsign") for d in detections if d.get("id_hint")}
    key = {icao: {"kind": kind, "callsign": callsign_of.get(icao)} for icao, kind in sim_truth(sim).items()}
    key.update(drone_key)
    return SimBase(site=site, detections=detections, answer_key=key, rssi=rssi, camera=calib.camera,
                   calibration_info=calib.summary(), start_ms=start_ms)


def sim_pipeline(base: SimBase, site: Site | None = None):
    from server.pipeline import Pipeline
    p = Pipeline(site or base.site, rssi_model=base.rssi, camera=copy.deepcopy(base.camera),
                 camera_calibrated=True, mode="sim")
    p.calibration_info = base.calibration_info
    return p


def public_site(site: Site, pipeline) -> dict:
    """The site as the console gets it, with the camera drawn where it really points."""
    out = site.public_dict()
    if pipeline.camera is not None:
        h, t, r = pipeline.camera.angles
        info = pipeline.calibration_info or {}
        for s in out["sensors"]:
            if s.get("type") == "camera":
                s.update(heading_deg=round(h, 2), tilt_deg=round(t, 2),
                         hfov_deg=round(pipeline.camera.hfov_deg, 2),
                         calibrated=pipeline.camera_calibrated,
                         calibration={k: info[k] for k in ("median_error_deg", "n_inliers", "rms_px")
                                      if k in info} or None)
    return out


def relocate(detections: list, home: Site, there: Site, shift_ms: int = 0) -> list:
    """The same detections at another site: each position keeps its east-north-up offset
    from the site origin. Barometric and GPS altitudes move with it, so their difference
    (which the altitude check uses) is unchanged. Bearings, sounds and Wi-Fi sightings
    are relative to the sensors, so only their times shift."""
    idx = [i for i, d in enumerate(detections) if "lat" in d and "lon" in d and "alt_m" in d]
    out = [{**d, "ts": d["ts"] + shift_ms} for d in detections]
    if not idx:
        return out
    lat = np.array([detections[i]["lat"] for i in idx], dtype=float)
    lon = np.array([detections[i]["lon"] for i in idx], dtype=float)
    alt = np.array([detections[i]["alt_m"] for i in idx], dtype=float)
    nlat, nlon, nalt = there.frame.to_geodetic(home.frame.to_enu(lat, lon, alt))
    for k, i in enumerate(idx):
        d = out[i]
        delta = float(nalt[k]) - float(alt[k])
        d["lat"], d["lon"], d["alt_m"] = round(float(nlat[k]), 7), round(float(nlon[k]), 7), round(float(nalt[k]), 1)
        for f in ("alt_baro_m", "alt_geom_m"):
            if d.get(f) is not None:
                d[f] = round(d[f] + delta, 1)
    return out


class Busy(Exception):
    """Every simulation slot is in use by someone watching."""


@dataclass
class Session:
    id: str
    state: object  # server.api.app.AppState
    pipeline: object
    tasks: list = field(default_factory=list)
    idle_since: float | None = None


class SimSessions:
    def __init__(self, home: Site, *, seed: int = 0, start_at_s: float = 300.0, max_sessions: int = 3,
                 idle_s: float = 120.0, cesium_token: str = ""):
        self.home, self.seed, self.start_at_s = home, seed, start_at_s
        self.max_sessions, self.idle_s, self.cesium_token = max_sessions, idle_s, cesium_token
        self.base: SimBase | None = None
        self.sessions: dict[str, Session] = {}
        self._lock = asyncio.Lock()
        self._n = itertools.count(1)

    async def ready(self) -> SimBase:
        """The simulated day, built the first time it's needed (in a thread: it takes
        several seconds and the live picture must keep flowing meanwhile)."""
        async with self._lock:
            if self.base is None:
                self.base = await asyncio.to_thread(build_sim_base, self.seed, self.home, self.start_at_s)
            return self.base

    def get(self, session_id: str | None) -> Session | None:
        return self.sessions.get(session_id) if session_id else None

    def _make_room(self, now: float) -> None:
        if len(self.sessions) < self.max_sessions:
            return
        idle = [s for s in self.sessions.values() if not s.state.clients]
        if not idle:
            raise Busy(f"all {self.max_sessions} simulation slots are in use; try again in a few minutes")
        self.stop(min(idle, key=lambda s: s.idle_since or now).id)

    async def open(self, lat: float, lon: float, ground_alt_m: float, name: str) -> Session:
        from server.api.app import AppState
        from server.audit import AuditLog
        from server.ingest.gate import Gate
        from server.playback import PlayClock
        from server.run import play, ticker

        if self.max_sessions <= 0:
            raise Busy("simulating elsewhere is turned off on this server")
        base = await self.ready()
        now = time.time()
        self._make_room(now)
        site = self.home.moved_to(lat, lon, ground_alt_m, name)
        shift = int(now * 1000) - int(self.start_at_s * 1000) - base.start_ms
        detections = relocate(base.detections, self.home, site, shift)
        pipeline = sim_pipeline(base, site)
        pipeline.audit = AuditLog(directory=None)  # visitors' reviews stay in memory
        clock = PlayClock(detections[0]["ts"] / 1000.0 + self.start_at_s, speed=1.0, loop=True)
        gate = Gate(check_clock=False)
        state = AppState(site_public=public_site(site, pipeline), mode="sim", cesium_token=self.cesium_token,
                         answer_key=base.answer_key, clock=clock, track_history=pipeline.track_history,
                         review=pipeline.review, audit=pipeline.audit)
        sid = f"s{next(self._n)}-{secrets.token_hex(4)}"
        s = Session(sid, state, pipeline, idle_since=now)
        s.tasks = [asyncio.create_task(play(detections, pipeline, clock, gate)),
                   asyncio.create_task(ticker(state, pipeline, None, clock, gate))]
        self.sessions[sid] = s
        print(f"simulation {sid} started at {name} ({lat:.4f}, {lon:.4f}); {len(self.sessions)} running")
        return s

    def stop(self, session_id: str) -> None:
        s = self.sessions.pop(session_id, None)
        if s is not None:
            for t in s.tasks:
                t.cancel()
            print(f"simulation {session_id} ended; {len(self.sessions)} running")

    def sweep(self, now: float | None = None) -> None:
        """End sessions nobody has watched for idle_s."""
        now = time.time() if now is None else now
        for s in list(self.sessions.values()):
            if s.state.clients:
                s.idle_since = None
            elif s.idle_since is None:
                s.idle_since = now
            elif now - s.idle_since > self.idle_s:
                self.stop(s.id)

    async def sweep_forever(self, every_s: float = 10.0) -> None:
        while True:
            await asyncio.sleep(every_s)
            self.sweep()
