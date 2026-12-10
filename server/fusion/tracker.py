"""The tracker: turns a stream of position reports into stable tracks.

Each track is a constant-velocity Kalman filter in the local east-north-up frame:
  state  x = [east, north, up, v_east, v_north, v_up]   (meters, m/s)
  predict: move the state forward by its velocity; grow the uncertainty P a little
           (the aircraft may have turned or sped up: "process noise")
  update:  blend the prediction with a new measurement, weighted by how uncertain
           each one is (the Kalman gain)

New reports are matched to tracks with the Hungarian algorithm (the cheapest overall
one-to-one assignment). The cost is the Mahalanobis distance: how many standard
deviations the report is from where the track expected it, given both uncertainties.
Reports farther than the gate can't match. A report carrying an ID (ICAO address or
Remote ID serial) can't match a track holding a different ID.

Tracks start "tentative" and become "confirmed" after confirm_hits updates, so a single
glitch never shows up on the map. A track is dropped after drop_after_s seconds without
an update (drop_after_id_s when it carries an ID: it can safely coast through gaps).

This is written with plain numpy (no filterpy) so every line can be explained.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import linear_sum_assignment

from server.trust.evidence import position_sigma_m


@dataclass
class TrackerConfig:
    accel_noise_h: float = 3.0  # m/s^2: how hard an aircraft may maneuver horizontally
    accel_noise_v: float = 1.5  # m/s^2 vertically
    default_sigma_h_m: float = 30.0  # position noise when a report gives no accuracy
    default_sigma_v_m: float = 30.0
    gate_chi2: float = 16.27  # 3 degrees of freedom, 99.9%: farther than this can't match
    reset_chi2: float = 400.0  # same ID but 20+ standard deviations off: restart the filter
    confirm_hits: int = 3
    drop_after_s: float = 10.0
    tentative_drop_after_s: float = 5.0
    # A track holding an ID (ICAO / Remote ID) can't be confused with another aircraft,
    # so it may coast through coverage gaps; public feeds often go quiet for 15-60 s.
    drop_after_id_s: float = 60.0
    init_speed_sigma: float = 150.0  # m/s, velocity uncertainty for a brand-new track
    trail_s: float = 60.0
    trail_step_s: float = 2.0


@dataclass
class Measurement:
    ts: float  # seconds
    enu: np.ndarray  # (3,)
    sigma_h: float
    sigma_v: float
    id_hint: str | None = None
    velocity: np.ndarray | None = None  # (3,) reported velocity, used to start a track
    sensor_type: str = "adsb"
    sensor_id: str = ""
    meta: dict = field(default_factory=dict)

    @property
    def R(self) -> np.ndarray:
        return np.diag([self.sigma_h**2, self.sigma_h**2, self.sigma_v**2])


def measurement_from_detection(det: dict, frame) -> Measurement:
    """Detection message (see CLAUDE.md) -> Measurement in the local frame."""
    enu = frame.to_enu(det["lat"], det["lon"], det.get("alt_m", 0.0))
    sigma_h = position_sigma_m(det.get("nac_p")) if det.get("nac_p") is not None else 30.0
    vel = None
    if det.get("gs_mps") is not None and det.get("track_deg") is not None:
        t = np.radians(det["track_deg"])
        vel = np.array([det["gs_mps"] * np.sin(t), det["gs_mps"] * np.cos(t),
                        det.get("vrate_mps", 0.0) or 0.0])
    meta = {k: det[k] for k in ("callsign", "registration", "aircraft_type", "category",
                                "squawk", "on_ground", "mil", "source", "ua_type", "id_type")
            if k in det}
    return Measurement(ts=det["ts"] / 1000.0, enu=np.asarray(enu, float), sigma_h=sigma_h,
                       sigma_v=max(sigma_h, 15.0), id_hint=det.get("id_hint"), velocity=vel,
                       sensor_type=det.get("sensor_type", "adsb"),
                       sensor_id=det.get("sensor_id", ""), meta=meta)


def _F(dt: float) -> np.ndarray:
    F = np.eye(6)
    F[0, 3] = F[1, 4] = F[2, 5] = dt
    return F


def _Q(dt: float, qh: float, qv: float) -> np.ndarray:
    """Process noise for a constant-velocity model driven by random acceleration."""
    Q = np.zeros((6, 6))
    for axis, q in ((0, qh), (1, qh), (2, qv)):
        s = q**2
        Q[axis, axis] = s * dt**4 / 4
        Q[axis, axis + 3] = Q[axis + 3, axis] = s * dt**3 / 2
        Q[axis + 3, axis + 3] = s * dt**2
    return Q


H = np.hstack([np.eye(3), np.zeros((3, 3))])


class Track:
    def __init__(self, m: Measurement, cfg: TrackerConfig, track_id: str):
        self.id = track_id
        self.cfg = cfg
        self.x = np.zeros(6)
        self.x[:3] = m.enu
        P = np.zeros((6, 6))
        P[:3, :3] = m.R
        if m.velocity is not None:
            self.x[3:] = m.velocity
            P[3:, 3:] = np.diag([5.0**2, 5.0**2, 3.0**2])
        else:
            s = cfg.init_speed_sigma
            P[3:, 3:] = np.diag([s**2, s**2, 20.0**2])
        self.P = P
        self.t = m.ts
        self.created = m.ts
        self.hits = 1
        self.confirmed = cfg.confirm_hits <= 1
        self.id_hint = m.id_hint
        self.meta = dict(m.meta)
        self.sources = {m.sensor_type}
        self.last_update = m.ts
        self.trail: deque = deque()
        self._trail_point(m.ts)

    # -- Kalman filter --------------------------------------------------------------
    def predicted(self, t: float) -> tuple[np.ndarray, np.ndarray]:
        dt = max(0.0, t - self.t)
        F = _F(dt)
        return F @ self.x, F @ self.P @ F.T + _Q(dt, self.cfg.accel_noise_h, self.cfg.accel_noise_v)

    def mahalanobis2(self, m: Measurement) -> float:
        x, P = self.predicted(m.ts)
        y = m.enu - H @ x
        S = H @ P @ H.T + m.R
        return float(y @ np.linalg.solve(S, y))

    def update(self, m: Measurement) -> None:
        if m.ts < self.t:  # stale, out-of-order report: ignore rather than rewind
            return
        x, P = self.predicted(m.ts)
        y = m.enu - H @ x
        S = H @ P @ H.T + m.R
        K = P @ H.T @ np.linalg.inv(S)
        self.x = x + K @ y
        # Joseph form: numerically safer than (I - KH) P
        I_KH = np.eye(6) - K @ H
        self.P = I_KH @ P @ I_KH.T + K @ m.R @ K.T
        self.t = self.last_update = m.ts
        self.hits += 1
        if self.hits >= self.cfg.confirm_hits:
            self.confirmed = True
        if m.id_hint and not self.id_hint:
            self.id_hint = m.id_hint
        self.meta.update(m.meta)
        self.sources.add(m.sensor_type)
        self._trail_point(m.ts)

    def reset_to(self, m: Measurement) -> None:
        """Same ID but impossibly far from the prediction: restart the filter there."""
        hits, created, trail = self.hits, self.created, self.trail
        self.__init__(m, self.cfg, self.id)
        self.hits, self.created, self.trail = hits + 1, created, trail
        self.confirmed = self.hits >= self.cfg.confirm_hits

    def _trail_point(self, ts: float) -> None:
        if not self.trail or ts - self.trail[-1][0] >= self.cfg.trail_step_s:
            self.trail.append((ts, self.x[:3].copy()))
        while self.trail and ts - self.trail[0][0] > self.cfg.trail_s:
            self.trail.popleft()

    # -- readable outputs -------------------------------------------------------------
    @property
    def speed_mps(self) -> float:
        return float(np.hypot(self.x[3], self.x[4]))

    @property
    def heading_deg(self) -> float:
        return float(np.degrees(np.arctan2(self.x[3], self.x[4])) % 360)

    @property
    def position_sigma_m(self) -> float:
        return float(np.sqrt(self.P[0, 0] + self.P[1, 1]))


class Tracker:
    def __init__(self, cfg: TrackerConfig | None = None):
        self.cfg = cfg or TrackerConfig()
        self.tracks: dict[str, Track] = {}
        self.by_id_hint: dict[str, str] = {}
        self.created_count = 0
        self.resets = 0

    def process(self, measurements: list[Measurement]) -> list[tuple[Measurement, Track]]:
        """Match a batch of reports (e.g. one feed poll) to tracks, update, start new
        tracks for the leftovers. Returns (measurement, track) pairs."""
        if not measurements:
            return []
        measurements = sorted(measurements, key=lambda m: m.ts)
        # One aircraft can report twice in the same batch. A one-to-one assignment
        # would match only one of them and start a duplicate track for the other, so
        # repeats wait for a second pass.
        first, repeats, seen = [], [], set()
        for m in measurements:
            if m.id_hint and m.id_hint in seen:
                repeats.append(m)
            else:
                first.append(m)
                if m.id_hint:
                    seen.add(m.id_hint)
        pairs = self._assign(first)
        if repeats:
            pairs += self.process(repeats)
        return pairs

    def _assign(self, measurements: list[Measurement]) -> list[tuple[Measurement, Track]]:
        tracks = list(self.tracks.values())
        pairs: list[tuple[Measurement, Track]] = []
        unmatched = list(range(len(measurements)))

        if tracks:
            big = 1e9
            cost = np.full((len(measurements), len(tracks)), big)
            for i, m in enumerate(measurements):
                for j, tr in enumerate(tracks):
                    if m.id_hint and tr.id_hint and m.id_hint != tr.id_hint:
                        continue  # different aircraft, by their own ID
                    d2 = tr.mahalanobis2(m)
                    same_id = bool(m.id_hint) and m.id_hint == tr.id_hint
                    if d2 <= self.cfg.gate_chi2:
                        cost[i, j] = d2 - (1000.0 if same_id else 0.0)
                    elif same_id:
                        cost[i, j] = -500.0  # same ID, but it jumped: keep the ID, reset
            rows, cols = linear_sum_assignment(cost)
            matched_rows = set()
            for i, j in zip(rows, cols):
                if cost[i, j] >= big:
                    continue
                m, tr = measurements[i], tracks[j]
                if tr.mahalanobis2(m) > self.cfg.reset_chi2:
                    tr.reset_to(m)
                    self.resets += 1
                else:
                    tr.update(m)
                pairs.append((m, tr))
                matched_rows.add(i)
            unmatched = [i for i in range(len(measurements)) if i not in matched_rows]

        for i in unmatched:
            m = measurements[i]
            self.created_count += 1
            tr = Track(m, self.cfg, f"T{self.created_count:04d}")
            self.tracks[tr.id] = tr
            if m.id_hint:
                self.by_id_hint[m.id_hint] = tr.id
            pairs.append((m, tr))
        return pairs

    def prune(self, now: float) -> list[Track]:
        dropped = []
        for tid, tr in list(self.tracks.items()):
            if tr.id_hint:
                limit = self.cfg.drop_after_id_s
            else:
                limit = self.cfg.drop_after_s if tr.confirmed else self.cfg.tentative_drop_after_s
            if now - tr.last_update > limit:
                dropped.append(self.tracks.pop(tid))
                if tr.id_hint and self.by_id_hint.get(tr.id_hint) == tid:
                    del self.by_id_hint[tr.id_hint]
        return dropped

    def confirmed(self) -> list[Track]:
        return [t for t in self.tracks.values() if t.confirmed]


def replay_metrics(detections, frame, cfg: TrackerConfig | None = None, batch_s: float = 1.0) -> dict:
    """Run the tracker over recorded detections and report how stable it was.

    ID switches: how often the same aircraft (by ICAO address) ended up on a different
    track than before, while its old track still existed. Fragments: how many tracks
    each aircraft was split into over the recording (1.0 is perfect; gaps in coverage
    longer than drop_after_s legitimately add fragments).
    """
    tracker = Tracker(cfg)
    owner: dict[str, str] = {}
    switches = 0
    fragments: dict[str, set] = {}
    batch, batch_start = [], None
    max_tracks = 0

    def flush(batch):
        nonlocal switches, max_tracks
        for m, tr in tracker.process(batch):
            if not m.id_hint:
                continue
            prev = owner.get(m.id_hint)
            if prev is not None and prev != tr.id and prev in tracker.tracks:
                switches += 1
            owner[m.id_hint] = tr.id
            fragments.setdefault(m.id_hint, set()).add(tr.id)
        tracker.prune(batch[-1].ts)
        max_tracks = max(max_tracks, len(tracker.confirmed()))

    for det in detections:
        if det.get("kind") != "position":
            continue
        m = measurement_from_detection(det, frame)
        if batch_start is None or m.ts - batch_start >= batch_s:
            if batch:
                flush(batch)
            batch, batch_start = [], m.ts
        batch.append(m)
    if batch:
        flush(batch)
    n_aircraft = len(fragments)
    return {"aircraft": n_aircraft, "tracks_created": tracker.created_count,
            "id_switches": switches, "filter_resets": tracker.resets,
            "max_confirmed_tracks": max_tracks,
            "fragments_per_aircraft": round(sum(len(v) for v in fragments.values()) / max(n_aircraft, 1), 3)}
