"""The trust engine: one running P(genuine) per track, built from the physics checks.

Each track carries a log-odds score. It starts at the prior (most traffic is real) and
every check adds its log-likelihood ratio. The score is clipped at both ends, which
turns the running sum into a CUSUM-style detector: a long honest history can't bank so
much trust that a spoof starting mid-flight takes forever to flag, and a brief glitch
can't bury a real aircraft forever.

    P(genuine) = 1 / (1 + exp(-log_odds))

An alert is raised when P(genuine) drops below alert_below and cleared when it climbs
back above clear_above (two thresholds, so alerts don't flicker).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np

from server.common.geo import LocalFrame
from server.trust.camera import CameraModel
from server.trust.evidence import (
    DetectionModel, RssiEvidence, RssiModel, altitude_consensus_llr, camera_llr,
    kinematic_llr, position_sigma_m)


# A small drone is a few pixels across at a couple of hundred meters, so the camera's
# chance of seeing one falls off far sooner than for an airliner. Assumed, not measured:
# fit it from the first days of real footage, like the aircraft model.
# A drone's broadcast position is also good to only a few meters, which is a few degrees
# at 100 m, so a sighting can sit further from where it claims to be.
DRONE_DETECTION = DetectionModel(pd_max=0.8, range_50_m=150.0, width_m=40.0, sigma_deg=2.0)


@dataclass
class AdsbObservation:
    icao: str
    ts: float  # seconds, UTC epoch
    enu: np.ndarray  # claimed position in the local frame, meters
    alt_baro_m: float | None = None
    alt_geom_m: float | None = None
    gs_mps: float | None = None
    track_deg: float | None = None
    rssi_dbfs: float | None = None
    nic: int | None = None
    nac_p: int | None = None
    sil: int | None = None
    # "adsb" or "remoteid". Both are unauthenticated broadcasts, so both get the same
    # checks; drones only differ in how far away the camera can see them.
    source: str = "adsb"
    sensor_id: str = ""

    @property
    def public_feed(self) -> bool:
        """Relayed from other people's receivers over the internet ("net-<provider>")."""
        return self.sensor_id.startswith("net-")

    @property
    def velocity_en(self) -> np.ndarray | None:
        if self.gs_mps is None or self.track_deg is None:
            return None
        t = np.radians(self.track_deg)
        return np.array([self.gs_mps * np.sin(t), self.gs_mps * np.cos(t)])

    @classmethod
    def from_detection(cls, msg: dict, frame: LocalFrame) -> "AdsbObservation":
        """Build from a tessera/detections/adsb MQTT message (see CLAUDE.md)."""
        alt = msg.get("alt_geom_m", msg.get("alt_m"))
        enu = frame.to_enu(msg["lat"], msg["lon"], alt if alt is not None else 0.0)
        return cls(icao=str(msg.get("id_hint") or msg["sensor_id"]), ts=msg["ts"] / 1000.0,
                   enu=np.asarray(enu, float), alt_baro_m=msg.get("alt_baro_m"),
                   alt_geom_m=msg.get("alt_geom_m"), gs_mps=msg.get("gs_mps"),
                   track_deg=msg.get("track_deg"), rssi_dbfs=msg.get("rssi_dbfs"),
                   nic=msg.get("nic"), nac_p=msg.get("nac_p"), sil=msg.get("sil"),
                   source=msg.get("sensor_type", "adsb"), sensor_id=msg.get("sensor_id", ""))


@dataclass
class TrustConfig:
    prior_genuine: float = 0.95
    max_log_odds: float = 5.0  # P = 0.993
    min_log_odds: float = -8.0
    alert_below: float = 0.10
    clear_above: float = 0.50
    # signal strength
    rssi_interval_s: float = 5.0  # average readings over this window, then score once
    rssi_llr_clip: tuple = (-3.0, 2.0)
    rssi_saturation_dbfs: float = -3.0  # stronger readings are clipped by the receiver
    spoof_emitter_range_m: float = 3000.0  # where a spoofer's transmitter is assumed to be
    spoof_level_sd_db: float = 20.0
    # kinematics
    kin_llr_clip: tuple = (-2.5, 0.0)
    # Timestamp error between two messages, in seconds. A public feed pools many
    # volunteer receivers' clocks. On the Dec 10, 2026 adsb.lol recording, comparing
    # distance flown with ground speed gave a typical error of 0.13 s with a long tail:
    # 1 pair in 10 was off by more than 0.47 s. A normal curve with that tail has
    # sigma = 0.47 / 1.645 = 0.29 s. Our own receiver stamps each message to the
    # millisecond, so only the aircraft's own position latency is left: 0.1 s is an
    # assumption until it is measured on the receiver's first day.
    kin_time_sigma_feed_s: float = 0.3
    kin_time_sigma_own_s: float = 0.1
    # altitude
    alt_interval_s: float = 10.0
    alt_llr_clip: tuple = (-3.0, 0.0)  # penalize only: a spoofer can copy it
    alt_peer_max_age_s: float = 60.0
    # camera
    cam_interval_s: float = 3.0
    cam_max_age_s: float = 3.0  # only predict from fresh ADS-B
    cam_min_pd: float = 0.25  # below this a miss says nothing
    cam_llr_clip: tuple = (-3.0, 2.0)
    # integrity
    degraded_nic_below: int = 6
    degraded_nacp_below: int = 7


@dataclass
class TrackTrust:
    icao: str
    log_odds: float
    contributions: dict = field(default_factory=lambda: defaultdict(float))
    alert: bool = False
    alerts_raised: int = 0
    first_alert_ts: float | None = None
    integrity_degraded: bool = False
    last: AdsbObservation | None = None
    rssi: RssiEvidence | None = None
    rssi_buf: list = field(default_factory=list)  # (rssi, range) in the current window
    rssi_window_start: float | None = None
    last_alt_ts: float = -np.inf
    last_cam_ts: float = -np.inf
    n_messages: int = 0
    history: list = field(default_factory=list)  # (ts, p_genuine), if recording

    @property
    def p_genuine(self) -> float:
        return float(1.0 / (1.0 + np.exp(-self.log_odds)))

    def explain(self) -> dict:
        """Total evidence per check, most damning first."""
        return dict(sorted(((k, round(v, 2)) for k, v in self.contributions.items()),
                           key=lambda kv: kv[1]))


class TrustEngine:
    def __init__(self, rssi_model: RssiModel | None, *, receiver_enu=(0.0, 0.0, 0.0),
                 camera: CameraModel | None = None,
                 detection_model: DetectionModel | None = None,
                 drone_detection_model: DetectionModel | None = None,
                 config: TrustConfig | None = None, record_history: bool = False):
        self.rssi_model = rssi_model
        self.receiver_enu = np.asarray(receiver_enu, float)
        self.camera = camera
        self.detection_model = detection_model or DetectionModel()
        self.drone_detection_model = drone_detection_model or DRONE_DETECTION
        self.cfg = config or TrustConfig()
        self.record_history = record_history
        self.tracks: dict[str, TrackTrust] = {}
        self.events: list[dict] = []  # alert raised / cleared
        p = self.cfg.prior_genuine
        self._prior_log_odds = float(np.log(p / (1 - p)))
        # No fitted signal model yet (e.g. a public feed, or before a day of our own
        # receiver's data): the signal-strength check simply stays off.
        self._spoof_level = (float(rssi_model.expected(self.cfg.spoof_emitter_range_m))
                             if rssi_model is not None else None)

    # ---- bookkeeping ----------------------------------------------------------------
    def _track(self, icao: str) -> TrackTrust:
        tr = self.tracks.get(icao)
        if tr is None:
            tr = TrackTrust(icao=icao, log_odds=self._prior_log_odds)
            if self.rssi_model is not None:
                tr.rssi = RssiEvidence(self.rssi_model, self._spoof_level,
                                       self.cfg.spoof_level_sd_db)
            self.tracks[icao] = tr
        return tr

    def _add(self, tr: TrackTrust, check: str, llr: float, clip: tuple, ts: float):
        llr = float(np.clip(llr, *clip))
        if llr == 0.0:
            return
        tr.contributions[check] += llr
        tr.log_odds = float(np.clip(tr.log_odds + llr, self.cfg.min_log_odds,
                                    self.cfg.max_log_odds))
        p = tr.p_genuine
        if not tr.alert and p < self.cfg.alert_below:
            tr.alert = True
            tr.alerts_raised += 1
            if tr.first_alert_ts is None:
                tr.first_alert_ts = ts
            self.events.append({"ts": ts, "icao": tr.icao, "type": "alert",
                                "p_genuine": p, "why": tr.explain()})
        elif tr.alert and p > self.cfg.clear_above:
            tr.alert = False
            self.events.append({"ts": ts, "icao": tr.icao, "type": "clear", "p_genuine": p})

    # ---- inputs ---------------------------------------------------------------------
    def observe_adsb(self, obs: AdsbObservation) -> TrackTrust:
        cfg = self.cfg
        tr = self._track(obs.icao)
        tr.n_messages += 1
        enu = np.asarray(obs.enu, float)

        # Self-reported integrity: a quality flag, not spoof evidence (spoofers tend to
        # claim perfect integrity; low values usually mean real GPS trouble).
        tr.integrity_degraded = bool(
            (obs.nic is not None and obs.nic < cfg.degraded_nic_below)
            or (obs.nac_p is not None and obs.nac_p < cfg.degraded_nacp_below))

        # 1. kinematics. Both messages must state their accuracy: NACp 0 or missing
        # (MLAT, radar relays, old transponders) means "unknown", and an unknown error
        # can't make movement look wrong, so that pair gives no evidence.
        if tr.last is not None and tr.last.nac_p and obs.nac_p:
            sigma_t = cfg.kin_time_sigma_feed_s if obs.public_feed else cfg.kin_time_sigma_own_s
            llr = kinematic_llr(np.asarray(tr.last.enu, float), tr.last.velocity_en, enu,
                                obs.velocity_en, obs.ts - tr.last.ts,
                                sigma_pos_m=position_sigma_m(obs.nac_p), sigma_time_s=sigma_t)
            self._add(tr, "kinematics", llr, cfg.kin_llr_clip, obs.ts)

        # 2. signal strength, averaged over a window
        if (tr.rssi is not None and obs.rssi_dbfs is not None
                and obs.rssi_dbfs < cfg.rssi_saturation_dbfs):
            rng = float(np.linalg.norm(enu - self.receiver_enu))
            if tr.rssi_window_start is None:
                tr.rssi_window_start = obs.ts
            tr.rssi_buf.append((obs.rssi_dbfs, rng))
            if obs.ts - tr.rssi_window_start >= cfg.rssi_interval_s:
                buf = np.asarray(tr.rssi_buf)
                # average in the log-range domain, matching the model
                mean_rssi = float(buf[:, 0].mean())
                mean_range = float(10 ** np.log10(buf[:, 1]).mean())
                self._add(tr, "signal_strength", tr.rssi.update(mean_rssi, mean_range),
                          cfg.rssi_llr_clip, obs.ts)
                tr.rssi_buf, tr.rssi_window_start = [], None

        # 3. GPS vs barometric altitude, against trusted neighbors. Aircraft only: a
        # drone's barometer is a different instrument, so it isn't held to the planes' pattern.
        if (obs.source == "adsb" and obs.alt_baro_m is not None and obs.alt_geom_m is not None
                and obs.ts - tr.last_alt_ts >= cfg.alt_interval_s):
            peers_baro, peers_off = [], []
            for other in self.tracks.values():
                o = other.last
                if (other is tr or o is None or o.source != "adsb"
                        or o.alt_baro_m is None or o.alt_geom_m is None
                        or other.p_genuine < 0.5 or obs.ts - o.ts > cfg.alt_peer_max_age_s):
                    continue
                peers_baro.append(o.alt_baro_m)
                peers_off.append(o.alt_geom_m - o.alt_baro_m)
            llr, _ = altitude_consensus_llr(obs.alt_baro_m, obs.alt_geom_m,
                                            peers_baro, peers_off)
            self._add(tr, "altitude", llr, cfg.alt_llr_clip, obs.ts)
            tr.last_alt_ts = obs.ts

        tr.last = obs
        if self.record_history:
            tr.history.append((obs.ts, tr.p_genuine))
        return tr

    def observe_camera(self, ts: float, detections_uv) -> None:
        """Check every fresh track the camera should be able to see right now."""
        if self.camera is None:
            return
        cfg, cam, dm = self.cfg, self.camera, self.detection_model
        det = np.atleast_2d(np.asarray(detections_uv, float)).reshape(-1, 2)
        rays = cam.pixel_to_ray_enu(det) if len(det) else np.empty((0, 3))

        # Where every fresh track should be right now.
        fresh = {}
        for icao, tr in self.tracks.items():
            o = tr.last
            if o is None or ts - o.ts > cfg.cam_max_age_s:
                continue
            pred = np.asarray(o.enu, float).copy()
            v = o.velocity_en
            if v is not None:
                pred[:2] += v * (ts - o.ts)
            fresh[icao] = pred
        if not fresh:
            return
        ids = list(fresh)
        dirs = cam.directions_to(np.array([fresh[i] for i in ids]))
        if len(rays):
            cross = np.linalg.norm(np.cross(rays[:, None, :], dirs[None, :, :]), axis=2)
            ang = np.degrees(np.arctan2(cross, np.einsum("ik,jk->ij", rays, dirs)))
        else:
            ang = np.empty((0, len(ids)))
        # A detection sitting on a trusted track's predicted spot is "explained" by it,
        # so it can't count as an offset sighting for some other track.
        models = [self.drone_detection_model if self.tracks[i].last.source == "remoteid" else dm
                  for i in ids]
        explained_by = np.full(len(rays), -1)
        for d in range(len(rays)):
            j = int(np.argmin(ang[d]))
            if (ang[d, j] <= 3 * models[j].sigma_deg
                    and self.tracks[ids[j]].p_genuine >= 0.5):
                explained_by[d] = j

        for j, icao in enumerate(ids):
            tr = self.tracks[icao]
            if ts - tr.last_cam_ts < cfg.cam_interval_s:
                continue
            pred = fresh[icao]
            if not cam.in_view(pred[None], margin_px=-20)[0]:
                continue
            model = models[j]
            pd = model.pd(float(np.linalg.norm(pred - cam.position_enu)))
            if pd < cfg.cam_min_pd:
                continue
            usable = (explained_by == -1) | (explained_by == j)
            nearest = float(ang[usable, j].min()) if usable.any() else None
            self._add(tr, "camera", camera_llr(nearest, pd, model), cfg.cam_llr_clip, ts)
            tr.last_cam_ts = ts

    # ---- outputs --------------------------------------------------------------------
    def snapshot(self) -> dict:
        """What the API sends to the map: trust per track and why."""
        return {icao: {"p_genuine": round(tr.p_genuine, 4), "alert": tr.alert,
                       "integrity_degraded": tr.integrity_degraded, "why": tr.explain()}
                for icao, tr in self.tracks.items()}

    def jamming_suspected(self, now: float, *, window_s=60.0, min_tracks=5,
                          fraction=0.3) -> bool:
        """Many aircraft reporting degraded GPS integrity at once points at jamming."""
        recent = [t for t in self.tracks.values()
                  if t.last is not None and now - t.last.ts <= window_s]
        if len(recent) < min_tracks:
            return False
        return sum(t.integrity_degraded for t in recent) / len(recent) >= fraction

    def prune(self, now: float, max_age_s: float = 60.0) -> None:
        for icao in [i for i, t in self.tracks.items()
                     if t.last is not None and now - t.last.ts > max_age_s]:
            del self.tracks[icao]
