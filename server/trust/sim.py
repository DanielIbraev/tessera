"""Simulated campus airspace with software-injected spoofs, for testing the trust layer
before any hardware arrives.

Nothing here transmits anything: spoofed aircraft are rows of fake data.

The simulator deliberately does NOT match the detector's assumptions exactly, so the
results aren't flattering by construction:
- signal noise is heavy-tailed (Student-t) and slowly drifting, not Gaussian;
- transponder power comes in discrete classes, not a smooth spread;
- the receiver antenna loses gain toward overhead, which the RSSI model ignores;
- messages get dropped, and weak ones fall below the receiver's floor;
- the camera's true detection range differs from the detector's assumed one.

Spoof types:
  ghost          a fake aircraft broadcast from a transmitter on the ground nearby
  ghost_matched  the same, but the attacker turned the power down so the starting
                 signal strength matches the claimed range
  drift          a real aircraft whose GPS is spoofed: its reported position slowly
                 walks away from where it really is
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from server.trust.calibrate import Frame
from server.trust.camera import CameraModel
from server.trust.engine import AdsbObservation
from server.trust.evidence import DetectionModel

EARTH_R = 6371000.0


@dataclass
class SimConfig:
    duration_s: int = 1800
    n_genuine: int = 30
    n_fov_crossers: int = 10  # genuine low aircraft that cross the camera's view
    n_ghost: int = 4
    n_ghost_matched: int = 4
    n_drift: int = 6
    drop_prob: float = 0.15
    rssi_a: float = 0.0  # dBFS for a typical aircraft at 1 km
    rssi_floor: float = -45.0
    rssi_saturation: float = -1.0
    width: int = 1280
    height: int = 960
    cam_position: tuple = (0.0, 0.0, 15.0)
    cam_true: tuple = (200.0, 35.0, 1.5, 66.0, -0.05)  # heading, tilt, roll, hfov, k1
    cam_believed: tuple = (207.0, 32.5, 0.0, 68.6, 0.0)  # phone compass + spec sheet
    pixel_noise_px: float = 2.0
    false_alarms_per_frame: float = 0.1
    true_detection: DetectionModel = field(
        default_factory=lambda: DetectionModel(pd_max=0.85, range_50_m=4500, width_m=900))
    alt_offset_a: float = 40.0  # GPS-minus-baro altitude today: a + b * altitude
    alt_offset_b: float = 0.02
    spoofs: bool = True


@dataclass
class SimTrack:
    icao: str
    kind: str  # genuine | ghost | ghost_matched | drift
    t: np.ndarray
    true_enu: np.ndarray  # where it really is (NaN rows for ghosts' nonexistent body)
    claimed_enu: np.ndarray
    claimed_vel: np.ndarray
    onset: float | None = None  # when the attack starts (drift); first message for ghosts
    real: bool = True


@dataclass
class SimResult:
    config: SimConfig
    tracks: dict
    adsb: list  # AdsbObservation, time-ordered
    frames: list  # calibrate.Frame with claimed ADS-B positions
    det_truth: list  # per frame: (k, 3) true position behind each detection, NaN = false alarm
    true_camera: CameraModel
    believed_camera: CameraModel

    def events(self):
        """ADS-B messages and camera frames merged in time order."""
        ev = [(o.ts, 0, o) for o in self.adsb] + [(f.ts, 1, f) for f in self.frames]
        ev.sort(key=lambda e: (e[0], e[1]))
        return ev


def _camera(c, cfg):
    h, t, r, hfov, k1 = c
    return CameraModel.from_angles(h, t, r, width=cfg.width, height=cfg.height,
                                   hfov_deg=hfov, position_enu=cfg.cam_position, k1=k1)


def _fly(rng, n, start, heading, speed, vrate, turns=True):
    pos = np.array(start, float)
    hdg = heading
    turn, seg = 0.0, int(rng.integers(30, 120))
    P, V = np.zeros((n, 3)), np.zeros((n, 2))
    for k in range(n):
        if turns:
            seg -= 1
            if seg <= 0:
                turn = float(rng.choice([0, 0, 0, 1.5, -1.5, 3.0, -3.0]))
                seg = int(rng.integers(20, 120))
            hdg += turn
        v = speed * np.array([np.sin(np.radians(hdg)), np.cos(np.radians(hdg))])
        P[k], V[k] = pos, v
        pos = pos + np.array([v[0], v[1], vrate])
        if not 300 <= pos[2] <= 12000:
            vrate = 0.0
    return P, V


def _random_flight(rng, cfg, r_km):
    r = rng.uniform(*r_km) * 1000
    a = rng.uniform(0, 2 * np.pi)
    alt = rng.uniform(600, 11000)
    speed = 70 + alt / 11000 * 170 + rng.normal(0, 15)
    vrate = float(rng.choice([0, 0, 0, 1]) * rng.choice([-1, 1]) * rng.uniform(3, 10))
    n = int(rng.integers(240, 900))
    t0 = float(rng.integers(0, max(1, cfg.duration_s - 240)))
    start = [r * np.sin(a), r * np.cos(a), alt]
    P, V = _fly(rng, n, start, rng.uniform(0, 360), speed, vrate)
    return t0, P, V


def _fov_flight(rng, cfg, cam):
    """A straight, low flight that passes through the camera's view 1.5-6 km away."""
    for _ in range(1000):
        uv = [rng.uniform(0.1, 0.9) * cfg.width, rng.uniform(0.1, 0.9) * cfg.height]
        ray = cam.pixel_to_ray_enu(uv)[0]
        if ray[2] <= 0.05:
            continue
        lo, hi = max(1500, 300 / ray[2]), min(6000, 3000 / ray[2])
        if lo < hi:
            break
    point = cam.position_enu + rng.uniform(lo, hi) * ray
    hdg = rng.uniform(0, 360)
    speed = rng.uniform(50, 110)
    v = speed * np.array([np.sin(np.radians(hdg)), np.cos(np.radians(hdg)), 0.0])
    t_cross = float(rng.integers(150, cfg.duration_s - 150))
    start = point - v * 150
    P, V = _fly(rng, 300, start, hdg, speed, 0.0, turns=False)
    return t_cross - 150, P, V


def _altitude(enu):
    """Height above the ground: ENU 'up' plus the Earth's curvature drop."""
    horiz2 = enu[..., 0] ** 2 + enu[..., 1] ** 2
    return enu[..., 2] + horiz2 / (2 * EARTH_R)


def simulate(seed: int = 0, cfg: SimConfig | None = None) -> SimResult:
    cfg = cfg or SimConfig()
    rng = np.random.default_rng(seed)
    true_cam, believed_cam = _camera(cfg.cam_true, cfg), _camera(cfg.cam_believed, cfg)
    tracks, extra = {}, {}

    def add(kind, t0, P, V, real=True):
        icao = f"{rng.integers(0, 0xFFFFFF):06x}"
        t = t0 + np.arange(len(P), dtype=float)
        keep = t < cfg.duration_s
        tr = SimTrack(icao, kind, t[keep], P[keep].copy(), P[keep].copy(), V[keep].copy(),
                      real=real)
        tracks[icao] = tr
        return tr

    def power_class():
        return float(rng.choice([0.0, -4.0, 3.0], p=[0.6, 0.25, 0.15]))

    for _ in range(cfg.n_genuine):
        tr = add("genuine", *_random_flight(rng, cfg, (5, 70)))
        extra[tr.icao] = {"class_db": power_class()}
    for _ in range(cfg.n_fov_crossers):
        tr = add("genuine", *_fov_flight(rng, cfg, true_cam))
        extra[tr.icao] = {"class_db": power_class()}

    if cfg.spoofs:
        for kind, n in (("ghost", cfg.n_ghost), ("ghost_matched", cfg.n_ghost_matched)):
            for i in range(n):
                if rng.random() < 0.35:
                    t0, P, V = _fov_flight(rng, cfg, true_cam)
                else:
                    t0, P, V = _random_flight(rng, cfg, (8, 50))
                tr = add(kind, t0, P, V, real=False)
                tr.true_enu[:] = np.nan
                tr.onset = float(tr.t[0])
                a = rng.uniform(0, 2 * np.pi)
                d = rng.uniform(500, 3000)
                emitter = np.array([d * np.sin(a), d * np.cos(a), 10.0])
                if kind == "ghost":
                    tx = rng.uniform(-6, 6)
                else:  # attacker matches the signal level to the claimed starting range
                    tx = 20 * np.log10(d / np.linalg.norm(P[0])) + rng.normal(0, 2)
                naive_alt = rng.random() < 0.5
                extra[tr.icao] = {"emitter": emitter, "tx_db": tx,
                                  "naive_alt": (float(rng.choice([0.0, rng.uniform(-250, 250)]))
                                                if naive_alt else None)}
        for i in range(cfg.n_drift):
            if i % 2:
                t0, P, V = _fov_flight(rng, cfg, true_cam)
            else:
                t0, P, V = _random_flight(rng, cfg, (5, 50))
            tr = add("drift", t0, P, V)
            extra[tr.icao] = {"class_db": power_class()}
            onset_idx = int(rng.integers(30, 100))
            if onset_idx >= len(tr.t) - 30:
                onset_idx = max(1, len(tr.t) // 3)
            tr.onset = float(tr.t[onset_idx])
            ang = rng.uniform(0, 2 * np.pi)
            vd = rng.uniform(3, 15) * np.array([np.sin(ang), np.cos(ang)])
            dt = np.clip(tr.t - tr.onset, 0, None)[:, None]
            tr.claimed_enu[:, :2] += vd * dt
            tr.claimed_vel[onset_idx:] += vd

    # ---- ADS-B messages ---------------------------------------------------------------
    adsb = []
    for icao, tr in tracks.items():
        ex = extra[icao]
        slow_fade = 0.0
        nac_p = 9 if rng.random() > 0.1 else 8
        for k, t in enumerate(tr.t):
            slow_fade = 0.98 * slow_fade + rng.normal(0, 1.5 * np.sqrt(1 - 0.98**2))
            if rng.random() < cfg.drop_prob:
                continue
            if tr.real:
                src = tr.true_enu[k]
                rng_km = np.linalg.norm(src) / 1000
                el = np.arcsin(np.clip(src[2] / max(np.linalg.norm(src), 1), -1, 1))
                rssi = (cfg.rssi_a - 20 * np.log10(rng_km) + ex["class_db"]
                        - 8 * max(np.sin(el), 0) ** 3)
            else:
                rng_km = np.linalg.norm(ex["emitter"]) / 1000
                rssi = cfg.rssi_a - 20 * np.log10(rng_km) + ex["tx_db"]
            rssi += slow_fade + 2.0 * rng.standard_t(4)
            if rssi < cfg.rssi_floor:
                continue  # too weak for the receiver to decode
            rssi = min(rssi, cfg.rssi_saturation)
            jitter = rng.uniform(0, 0.99)  # message time within the second
            claimed = tr.claimed_enu[k].copy()
            claimed[:2] += tr.claimed_vel[k] * jitter + rng.normal(0, 5, 2)
            alt_true = float(_altitude(tr.claimed_enu[k]))
            offset = cfg.alt_offset_a + cfg.alt_offset_b * alt_true
            alt_baro = round((alt_true - offset) / 7.62) * 7.62  # 25 ft steps
            if not tr.real and ex["naive_alt"] is not None:
                alt_geom = alt_baro + ex["naive_alt"]
            else:
                alt_geom = alt_true + rng.normal(0, 8)
            v = tr.claimed_vel[k] + rng.normal(0, 0.5, 2)
            adsb.append(AdsbObservation(
                icao=icao, ts=float(t + jitter), enu=claimed,
                alt_baro_m=float(alt_baro), alt_geom_m=float(alt_geom),
                gs_mps=float(np.hypot(*v)),
                track_deg=float(np.degrees(np.arctan2(v[0], v[1])) % 360),
                rssi_dbfs=float(rssi), nic=8, nac_p=nac_p, sil=3))
    adsb.sort(key=lambda o: o.ts)

    # ---- camera frames ----------------------------------------------------------------
    frames, det_truth = [], []
    for sec in range(cfg.duration_s):
        uv, truth, claimed, ids = [], [], [], []
        for icao, tr in tracks.items():
            k = sec - int(tr.t[0]) if len(tr.t) else -1
            if not 0 <= k < len(tr.t):
                continue
            nxt = min(k + 1, len(tr.t) - 1)  # frames are at sec + 0.5: use the midpoint
            claimed.append(0.5 * (tr.claimed_enu[k] + tr.claimed_enu[nxt]))
            ids.append(icao)
            if not tr.real:
                continue
            p = 0.5 * (tr.true_enu[k] + tr.true_enu[nxt])
            if not true_cam.in_view(p[None])[0]:
                continue
            if rng.random() < cfg.true_detection.pd(np.linalg.norm(p - true_cam.position_enu)):
                px, _ = true_cam.project(p[None])
                uv.append(px[0] + rng.normal(0, cfg.pixel_noise_px, 2))
                truth.append(p)
        for _ in range(rng.poisson(cfg.false_alarms_per_frame)):
            uv.append([rng.uniform(0, cfg.width), rng.uniform(0, cfg.height)])
            truth.append([np.nan] * 3)
        frames.append(Frame(ts=sec + 0.5, detections_uv=np.asarray(uv, float).reshape(-1, 2),
                            aircraft_enu=np.asarray(claimed, float).reshape(-1, 3),
                            aircraft_ids=ids))
        det_truth.append(np.asarray(truth, float).reshape(-1, 3))

    return SimResult(cfg, tracks, adsb, frames, det_truth, true_cam, believed_cam)
