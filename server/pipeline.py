"""The fusion pipeline: detections in, map-ready picture out.

    detection messages --> tracker (where is everything?)
                       --> trust engine (should we believe it?)
                       --> threat score (what deserves a look first?)
                       --> snapshot for the map, alerts

The same Pipeline runs live (fed from MQTT), on a recording, or on the simulator, so
what you see in a replay is exactly what the live system would have shown.
"""

from __future__ import annotations

from collections import deque

import numpy as np

from server.common.site import Site
from server.fusion.threat import threat_score
from server.fusion.tracker import Tracker, TrackerConfig, measurement_from_detection
from server.trust.camera import CameraModel
from server.trust.engine import AdsbObservation, TrustConfig, TrustEngine
from server.trust.evidence import RssiModel


class Pipeline:
    def __init__(self, site: Site, *, rssi_model: RssiModel | None = None,
                 camera: CameraModel | None = None, camera_calibrated: bool = False,
                 mode: str = "live", tracker_cfg: TrackerConfig | None = None,
                 trust_cfg: TrustConfig | None = None, batch_s: float = 0.5):
        self.site = site
        self.frame = site.frame
        self.mode = mode
        self.tracker = Tracker(tracker_cfg)
        adsb = site.sensor("adsb")
        receiver = site.sensor_enu(adsb) if adsb else np.zeros(3)
        # Only a calibrated camera may vote on trust: an uncalibrated one "misses" real
        # aircraft and raises false alarms (see docs/results).
        self.camera = camera
        self.camera_calibrated = camera_calibrated
        self.trust = TrustEngine(rssi_model, receiver_enu=receiver,
                                 camera=camera if camera_calibrated else None, config=trust_cfg)
        self.batch_s = batch_s
        self._batch: list = []
        self._batch_start: float | None = None
        self.now = 0.0
        self.alerts: deque = deque(maxlen=50)
        self.new_alerts: list = []  # drained by whoever publishes alerts (live mode)
        self._trust_events_seen = 0
        self._inside: set = set()  # (track_id, fence name) currently inside
        self.bearings: list = []
        self._bearings_ts = 0.0
        self._unknown: deque = deque()  # recent unmatched camera rays (ts, ray)
        self._unknown_alert_ts = -1e9
        self.counts = {"adsb": 0, "camera": 0, "remoteid": 0, "other": 0}
        self.callsigns: dict = {}  # id_hint -> callsign, for readable alerts

    # ---- input ----------------------------------------------------------------------
    def ingest(self, det: dict) -> None:
        ts = det["ts"] / 1000.0
        self.now = max(self.now, ts)
        st = det.get("sensor_type", "other")
        self.counts[st if st in self.counts else "other"] += 1
        if det.get("kind") == "position":
            if self._batch_start is None or ts - self._batch_start >= self.batch_s:
                self._flush()
                self._batch_start = ts
            self._batch.append(measurement_from_detection(det, self.frame))
            if det.get("id_hint") and det.get("callsign"):
                self.callsigns[det["id_hint"]] = det["callsign"]
            if st == "adsb" and det.get("id_hint"):
                self.trust.observe_adsb(AdsbObservation.from_detection(det, self.frame))
        elif det.get("kind") == "bearings":
            self._flush()
            self._camera_frame(det, ts)

    def _flush(self) -> None:
        if self._batch:
            self.tracker.process(self._batch)
        self._batch, self._batch_start = [], None

    def _camera_frame(self, msg: dict, ts: float) -> None:
        dets = msg.get("detections", [])
        uv = np.array([[d["u_px"], d["v_px"]] for d in dets], float).reshape(-1, 2)
        self.trust.observe_camera(ts, uv)
        if self.camera is not None and len(uv):
            rays = self.camera.pixel_to_ray_enu(uv)
        else:
            rays = None
        tracks = self.tracker.confirmed()
        dirs, ids = [], []
        cam_pos = self.camera.position_enu if self.camera is not None else np.zeros(3)
        for tr in tracks:
            x, _ = tr.predicted(ts)
            d = x[:3] - cam_pos
            dirs.append(d / np.linalg.norm(d))
            ids.append(tr.id)
        self.bearings = []
        for k, d in enumerate(dets):
            match = None
            if rays is not None and dirs:
                ang = np.degrees(np.arccos(np.clip(np.array(dirs) @ rays[k], -1, 1)))
                j = int(np.argmin(ang))
                if ang[j] < (1.0 if self.camera_calibrated else 8.0):
                    match = ids[j]
            if rays is not None:
                b = float(np.degrees(np.arctan2(rays[k][0], rays[k][1])) % 360)
                e = float(np.degrees(np.arcsin(rays[k][2])))
            else:
                b, e = d.get("bearing_deg"), d.get("elevation_deg")
            self.bearings.append({"sensor_id": msg.get("sensor_id"), "bearing_deg": b,
                                  "elevation_deg": e, "track_id": match, "label": d.get("label")})
            if match is None and rays is not None:
                self._note_unknown(ts, rays[k], b, e)
        self._bearings_ts = ts

    def _note_unknown(self, ts, ray, bearing, elevation) -> None:
        """Something the camera keeps seeing that no transponder explains."""
        while self._unknown and ts - self._unknown[0][0] > 10:
            self._unknown.popleft()
        self._unknown.append((ts, ray))
        near = sum(1 for _, r in self._unknown if np.degrees(np.arccos(np.clip(r @ ray, -1, 1))) < 2.0)
        if near >= 3 and ts - self._unknown_alert_ts > 60:
            self._unknown_alert_ts = ts
            self._alert(ts, None, "unidentified",
                        f"Camera sees an object with no ID broadcast at bearing {bearing:.0f}°, "
                        f"elevation {elevation:.0f}°")

    # ---- housekeeping ---------------------------------------------------------------
    def tick(self, now: float | None = None) -> None:
        now = self.now if now is None else now
        self._flush()
        for tr in self.tracker.prune(now):
            self._inside = {k for k in self._inside if k[0] != tr.id}
        self.trust.prune(now, max_age_s=120)
        events = self.trust.events[self._trust_events_seen:]
        self._trust_events_seen = len(self.trust.events)
        for ev in events:
            tid = self.tracker.by_id_hint.get(ev["icao"])
            if ev["type"] == "alert":
                why = ", ".join(f"{k.replace('_', ' ')} {v:+.1f}" for k, v in ev["why"].items() if v < 0)
                self._alert(ev["ts"], tid, "spoof_suspected",
                            f"{self._name(tid, ev['icao'])} may be spoofed "
                            f"({ev['p_genuine']:.0%} genuine; {why})")
            else:
                self._alert(ev["ts"], tid, "cleared",
                            f"{self._name(tid, ev['icao'])} looks genuine again")
        for tr in self.tracker.confirmed():
            for g in self.site.geofences:
                key = (tr.id, g.name)
                inside = g.contains_en(tr.x[0], tr.x[1])
                if inside and key not in self._inside:
                    self._inside.add(key)
                    self._alert(now, tr.id, "geofence", f"{self._name(tr.id, tr.id_hint)} entered {g.name}")
                elif key in self._inside and g.distance_en(tr.x[0], tr.x[1]) > 100:
                    self._inside.discard(key)  # 100 m margin so edge jitter can't re-alert

    def _name(self, tid, icao) -> str:
        tr = self.tracker.tracks.get(tid) if tid else None
        if tr is not None and tr.meta.get("callsign"):
            return tr.meta["callsign"]
        if icao and icao in self.callsigns:
            return self.callsigns[icao]
        return (icao or tid or "unknown").upper()

    def _alert(self, ts, track_id, kind, message) -> None:
        alert = {"ts": int(ts * 1000), "track_id": track_id, "kind": kind, "message": message}
        self.alerts.appendleft(alert)
        self.new_alerts.append(alert)

    # ---- output ---------------------------------------------------------------------
    def snapshot(self) -> dict:
        tracks = []
        for tr in self.tracker.confirmed():
            lat, lon, alt = self.frame.to_geodetic(tr.x[:3])
            trail = np.array([p for _, p in tr.trail] + [tr.x[:3]])
            tlat, tlon, talt = self.frame.to_geodetic(trail)
            tt = self.trust.tracks.get(tr.id_hint) if tr.id_hint else None
            trust = None
            if tt is not None:
                trust = {"p_genuine": round(tt.p_genuine, 4), "alert": tt.alert,
                         "why": tt.explain(), "integrity_degraded": tt.integrity_degraded}
            score, reasons = threat_score(
                tr.x[:3], tr.speed_mps, self.site.geofences, has_id=bool(tr.id_hint),
                p_genuine=trust["p_genuine"] if trust else None, trail=list(tr.trail),
                on_ground=bool(tr.meta.get("on_ground")))
            tracks.append({
                "id": tr.id, "icao": tr.id_hint, "callsign": tr.meta.get("callsign"),
                "registration": tr.meta.get("registration"), "type": tr.meta.get("aircraft_type"),
                "category": tr.meta.get("category"), "squawk": tr.meta.get("squawk"),
                "mil": bool(tr.meta.get("mil")), "on_ground": bool(tr.meta.get("on_ground")),
                "lat": round(float(lat), 6), "lon": round(float(lon), 6), "alt_m": round(float(alt), 1),
                "speed_mps": round(tr.speed_mps, 1), "heading_deg": round(tr.heading_deg, 1),
                "vrate_mps": round(float(tr.x[5]), 1), "sigma_m": round(tr.position_sigma_m, 1),
                "age_s": round(self.now - tr.last_update, 1),
                "coasting": self.now - tr.last_update > 10, "sources": sorted(tr.sources),
                "trust": trust, "threat": {"score": score, "reasons": reasons},
                "trail": [[round(float(a), 6), round(float(b), 6), round(float(c), 1)]
                          for a, b, c in zip(tlat, tlon, talt)],
            })
        tracks.sort(key=lambda t: -t["threat"]["score"])
        fresh_bearings = self.bearings if self.now - self._bearings_ts < 3 else []
        return {
            "type": "snapshot", "ts": int(self.now * 1000), "mode": self.mode,
            "tracks": tracks, "bearings": fresh_bearings, "alerts": list(self.alerts)[:20],
            "stats": {"tracks": len(tracks), "messages": dict(self.counts),
                      "alerts_active": sum(1 for t in tracks if t["trust"] and t["trust"]["alert"]),
                      "camera_calibrated": self.camera_calibrated,
                      "signal_check": self.trust.rssi_model is not None},
        }
