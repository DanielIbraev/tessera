"""The fusion pipeline: detections in, map-ready picture out.

    detection messages --> tracker (where is everything?)
                       --> trust engine (should we believe it?)
                       --> threat score (what deserves a look first?)
                       --> snapshot for the map, alerts

The same Pipeline runs live (fed from MQTT), on a recording, or on the simulator, so
what you see in a replay is exactly what the live system would have shown.
"""

from __future__ import annotations

import time
from collections import deque

import numpy as np

from server.common.site import Site
from server.fusion.threat import threat_score
from server.fusion.tracker import Tracker, TrackerConfig, measurement_from_detection
from server.fusion.triangulate import MAX_DT_S, triangulate
from server.trust.camera import CameraModel
from server.trust.engine import AdsbObservation, TrustConfig, TrustEngine
from server.trust.evidence import RssiModel


class SensorStats:
    """Message count, last-heard time and a 5-minute rate history for one sensor, so the
    console can show whether each node is alive."""
    BUCKET_S = 5
    KEEP = 60  # buckets: 5 minutes
    SECTORS = 36  # observed coverage, in 10-degree slices

    def __init__(self, sensor_type: str, en=(0.0, 0.0)):
        self.type = sensor_type
        self.en = en  # where the sensor is (east, north meters from the origin)
        self.reach_m = [0.0] * self.SECTORS  # farthest report heard in each direction
        self.count = 0
        self.last_ts: float | None = None
        self.buckets: deque = deque()  # [bucket index, count], oldest first

    def add(self, ts: float) -> None:
        self.count += 1
        self.last_ts = ts if self.last_ts is None else max(self.last_ts, ts)
        b = int(ts // self.BUCKET_S)
        if self.buckets and self.buckets[-1][0] == b:
            self.buckets[-1][1] += 1
        elif not self.buckets or b > self.buckets[-1][0]:
            self.buckets.append([b, 1])
        else:  # a late message: add it to its own bucket if we still keep it
            for item in self.buckets:
                if item[0] == b:
                    item[1] += 1
                    break
        while self.buckets and self.buckets[0][0] <= self.buckets[-1][0] - self.KEEP:
            self.buckets.popleft()

    def note_position(self, east: float, north: float) -> None:
        """Observed coverage: how far away this sensor has heard something, by direction.
        A receiver's real range depends on its antenna, the terrain and the buildings
        around it, so we measure it instead of drawing a theoretical circle."""
        de, dn = east - self.en[0], north - self.en[1]
        sector = int((np.degrees(np.arctan2(de, dn)) % 360) // (360 / self.SECTORS)) % self.SECTORS
        self.reach_m[sector] = max(self.reach_m[sector], float(np.hypot(de, dn)))

    def rate_history(self, now: float) -> list:
        """Messages per second in each finished 5 s bucket, oldest first. The bucket
        still filling up is left out, so the line doesn't dip at the end."""
        end = int(now // self.BUCKET_S)
        counts = {b: c for b, c in self.buckets}
        return [round(counts.get(b, 0) / self.BUCKET_S, 2) for b in range(end - self.KEEP, end)]

    def rate(self, now: float) -> float:
        """Messages per second over the last 30 s."""
        hist = self.rate_history(now)[-6:]
        return round(sum(hist) / len(hist), 2)

    def status(self, now: float) -> str:
        if self.last_ts is None:
            return "not_seen"
        age = now - self.last_ts
        return "live" if age < 10 else "stale" if age < 60 else "offline"


def compass_word(bearing_deg: float) -> str:
    """0 -> "north", 135 -> "southeast": the nearest of the eight compass points."""
    words = ["north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest"]
    return words[int(((bearing_deg % 360) + 22.5) // 45) % 8]


class Pipeline:
    HISTORY_STEP_S = 2.0
    HISTORY_KEEP = 150  # samples: 5 minutes

    def __init__(self, site: Site, *, rssi_model: RssiModel | None = None,
                 camera: CameraModel | None = None, camera_calibrated: bool = False,
                 extra_cameras: dict | None = None,
                 mode: str = "live", tracker_cfg: TrackerConfig | None = None,
                 trust_cfg: TrustConfig | None = None, batch_s: float = 0.5, audit=None):
        self.site = site
        self.audit = audit  # server.audit.AuditLog: where operators' reviews are kept
        self.frame = site.frame
        self.mode = mode
        self.tracker = Tracker(tracker_cfg)
        adsb = site.sensor("adsb")
        receiver = site.sensor_enu(adsb) if adsb else np.zeros(3)
        # Only a calibrated camera may vote on trust: an uncalibrated one "misses" real
        # aircraft and raises false alarms (see docs/results).
        self.camera = camera
        self.camera_calibrated = camera_calibrated
        # Every camera by sensor id, as (model, calibrated?). The first one in the site
        # config is the one the trust layer uses; the others only find and triangulate
        # objects. Frames from a camera nobody configured are matched with the first
        # camera's model only when it's the only one (old recordings, the simulator).
        first = site.sensor("camera")
        self.camera_id = first["id"] if first and first.get("id") else "cam-1"
        self.cameras: dict[str, tuple] = {}
        if camera is not None:
            self.cameras[self.camera_id] = (camera, camera_calibrated)
        self.cameras.update(extra_cameras or {})
        self._sightings: deque = deque()  # (ts, camera id, origin, ray) not explained by an ID
        self.drone_wifi: dict[str, dict] = {}  # drone Wi-Fi networks heard (kind "presence")
        self.heard: dict[str, dict] = {}  # microphone id -> the drone it hears (kind "sound")
        self.calibration_info: dict | None = None  # how well the camera calibration fit
        self.trust = TrustEngine(rssi_model, receiver_enu=receiver,
                                 camera=camera if camera_calibrated else None, config=trust_cfg)
        self.batch_s = batch_s
        self._batch: list = []
        self._batch_start: float | None = None
        self.now = 0.0
        self.alerts: deque = deque(maxlen=200)  # enough for the console's 15-minute timeline
        self.new_alerts: list = []  # drained by whoever publishes alerts (live mode)
        self._alert_n = 0  # alerts get ids so an operator's review can name one
        self._trust_events_seen = 0
        self._inside: set = set()  # (track_id, fence name) currently inside
        self.bearings: list = []
        self._unknown: deque = deque()  # recent unmatched camera rays (ts, ray)
        self._unknown_alert_ts = -1e9
        self.counts = {"adsb": 0, "camera": 0, "remoteid": 0, "acoustic": 0, "other": 0}
        self.callsigns: dict = {}  # id_hint -> callsign, for readable alerts
        # every sensor the site expects, plus any that turn up (like a public feed)
        self.sensors: dict[str, SensorStats] = {
            sd["id"]: SensorStats(sd.get("type", "other"), tuple(site.sensor_enu(sd)[:2]))
            for sd in site.sensors if sd.get("id")}
        self.history: dict[str, deque] = {}  # track id -> (ts, p_genuine, alt_m) samples
        self._history_ts = -1e9

    # ---- input ----------------------------------------------------------------------
    def ingest(self, det: dict) -> None:
        ts = det["ts"] / 1000.0
        self.now = max(self.now, ts)
        st = det.get("sensor_type", "other")
        self.counts[st if st in self.counts else "other"] += 1
        sid = det.get("sensor_id") or st
        self.sensors.setdefault(sid, SensorStats(st)).add(ts)
        if det.get("kind") == "position":
            if self._batch_start is None or ts - self._batch_start >= self.batch_s:
                self._flush()
                self._batch_start = ts
            m = measurement_from_detection(det, self.frame)
            self._batch.append(m)
            self.sensors[sid].note_position(float(m.enu[0]), float(m.enu[1]))
            if det.get("id_hint") and det.get("callsign"):
                self.callsigns[det["id_hint"]] = det["callsign"]
            if st in ("adsb", "remoteid") and det.get("id_hint"):
                self.trust.observe_adsb(AdsbObservation.from_detection(det, self.frame))
        elif det.get("kind") == "bearings":
            self._flush()
            self._camera_frame(det, ts)
        elif det.get("kind") == "presence":
            self._presence(det, ts)
        elif det.get("kind") == "sound":
            self._sound(det, ts, sid)

    # A drone's own Wi-Fi network heard by the scanner: no position, so no track, but
    # worth knowing. Reported again if it goes quiet for 10 minutes and comes back.
    PRESENCE_FORGET_S = 600.0

    def _presence(self, det: dict, ts: float) -> None:
        key = det.get("id_hint") or f"{det.get('sensor_id')}:{det.get('make')}"
        seen = self.drone_wifi.get(key)
        if seen is None or ts - seen["last"] > self.PRESENCE_FORGET_S:
            rssi = det.get("rssi_dbm")
            signal = f", signal {rssi:.0f} dBm" if isinstance(rssi, (int, float)) else ""
            self._alert(ts, None, "unidentified",
                        f"Drone Wi-Fi heard by {det.get('sensor_id')}: {det.get('make', 'a drone')}{signal}. "
                        "Wi-Fi gives no position, only that it's within a few hundred meters",
                        sensor_id=det.get("sensor_id"))
            seen = {"first": ts}
        seen.update(last=ts, make=det.get("make"), rssi_dbm=det.get("rssi_dbm"),
                    sensor_id=det.get("sensor_id"))
        self.drone_wifi[key] = seen

    # A microphone hearing a rotor: like drone Wi-Fi, no position. With a mic array it
    # gives a direction, which we compare with the tracks we have. The alert waits until
    # the sound has lasted 5 s: a drone's Remote ID track needs a few seconds to confirm,
    # and a short noise shouldn't alert at all. Alerted again after two quiet minutes,
    # because sound only carries a few hundred meters.
    HEARD_SETTLE_S = 5.0
    HEARD_FORGET_S = 120.0
    HEARD_RANGE_M = 400.0  # about as far as a small drone can be heard
    HEARD_MATCH_DEG = 20.0

    def _sound(self, det: dict, ts: float, sid: str) -> None:
        if not det.get("drone"):
            return
        seen = self.heard.get(sid)
        if seen is None or ts - seen["last"] > self.HEARD_FORGET_S:
            seen = {"first": ts, "alerted": False}
        if not seen["alerted"] and ts - seen["first"] >= self.HEARD_SETTLE_S:
            self._alert(ts, None, "unidentified", self._heard_message(det, sid), sensor_id=sid)
            seen["alerted"] = True
        seen.update(last=ts, confidence=det.get("confidence"), fundamental_hz=det.get("fundamental_hz"),
                    harmonics=det.get("harmonics"), bearing_deg=det.get("bearing_deg"))
        self.heard[sid] = seen

    def _tracks_heard(self, sid: str, bearing_deg) -> list[str]:
        """Names of tracks close enough to the microphone to be heard, and in the
        direction it heard the sound from, when it knows one."""
        st = self.sensors.get(sid)
        mic = np.array(st.en if st else (0.0, 0.0))
        names = []
        for tr in self.tracker.confirmed():
            east, north = tr.x[0] - mic[0], tr.x[1] - mic[1]
            if np.hypot(east, north) > self.HEARD_RANGE_M:
                continue
            if bearing_deg is not None:
                off = (np.degrees(np.arctan2(east, north)) - bearing_deg + 180) % 360 - 180
                if abs(off) > self.HEARD_MATCH_DEG:
                    continue
            names.append(self._name(tr.id, tr.id_hint))
        return names

    def _heard_message(self, det: dict, sid: str) -> str:
        pitch = det.get("fundamental_hz")
        text = f"Drone sound heard by {sid}" + (f": rotor tone {pitch:.0f} Hz" if pitch else "")
        bearing = det.get("bearing_deg")
        names = self._tracks_heard(sid, bearing)
        if bearing is not None:
            text += f", coming from the {compass_word(bearing)} ({bearing:.0f}°). "
            text += (f"Lines up with {', '.join(names)}" if names else
                     "No tracked aircraft that way, so it may be a drone without Remote ID")
        else:
            text += ". One microphone gives no direction, only that it's within a few hundred meters. "
            text += f"Tracked nearby: {', '.join(names)}" if names else "Nothing tracked that close"
        return text

    def _flush(self) -> None:
        if self._batch:
            self.tracker.process(self._batch)
        self._batch, self._batch_start = [], None

    def _camera_for(self, sensor_id):
        """(model, calibrated?, primary?) for a camera frame, or (None, False, False)."""
        if sensor_id in self.cameras:
            model, calibrated = self.cameras[sensor_id]
            return model, calibrated, sensor_id == self.camera_id
        if len(self.cameras) <= 1 and self.camera is not None:
            return self.camera, self.camera_calibrated, True
        return None, False, False

    def _camera_frame(self, msg: dict, ts: float) -> None:
        dets = msg.get("detections", [])
        uv = np.array([[d["u_px"], d["v_px"]] for d in dets], float).reshape(-1, 2)
        sid = msg.get("sensor_id") or "camera"
        camera, calibrated, primary = self._camera_for(sid)
        if primary or camera is None:
            self.trust.observe_camera(ts, uv)  # the trust layer knows one camera only
        if camera is not None and len(uv):
            rays = camera.pixel_to_ray_enu(uv)
        else:
            rays = None
        tracks = self.tracker.confirmed()
        dirs, ids, has_id = [], [], []
        cam_pos = camera.position_enu if camera is not None else np.zeros(3)
        gates = []
        for tr in tracks:
            x, _ = tr.predicted(ts)
            d = x[:3] - cam_pos
            dist = float(np.linalg.norm(d))
            dirs.append(d / dist)
            ids.append(tr.id)
            has_id.append(bool(tr.id_hint))
            # 1 degree, or 15 m of position error at this range if that's wider: it only
            # widens for things closer than about 900 m, i.e. drones
            gates.append(max(1.0, float(np.degrees(np.arctan(15.0 / dist)))))
        # one camera's frame replaces that camera's lines, not the others'
        self.bearings = [b for b in self.bearings if b["sensor_id"] != msg.get("sensor_id")]
        for k, d in enumerate(dets):
            match, matched_id = None, False
            if rays is not None and dirs:
                ang = np.degrees(np.arccos(np.clip(np.array(dirs) @ rays[k], -1, 1)))
                j = int(np.argmin(ang))
                if ang[j] < (gates[j] if calibrated else 8.0):
                    match, matched_id = ids[j], has_id[j]
            if rays is not None:
                b = float(np.degrees(np.arctan2(rays[k][0], rays[k][1])) % 360)
                e = float(np.degrees(np.arcsin(rays[k][2])))
            else:
                b, e = d.get("bearing_deg"), d.get("elevation_deg")
            self.bearings.append({"sensor_id": msg.get("sensor_id"), "bearing_deg": b,
                                  "elevation_deg": e, "track_id": match, "label": d.get("label"),
                                  "ts": int(ts * 1000)})
            if match is None and rays is not None:
                self._note_unknown(ts, sid, rays[k], b, e, d.get("label"))
            # Anything not explained by a broadcast ID may be seen by another camera too:
            # including sightings that already match a camera-only track, which is how
            # that track keeps getting fixes.
            if rays is not None and calibrated and not matched_id:
                self._triangulate(ts, sid, cam_pos, rays[k])

    def _note_unknown(self, ts, sid, ray, bearing, elevation, label=None) -> None:
        """Something a camera keeps seeing that no transponder explains."""
        while self._unknown and ts - self._unknown[0][0] > 10:
            self._unknown.popleft()
        self._unknown.append((ts, sid, ray))
        near = sum(1 for _, s, r in self._unknown
                   if s == sid and np.degrees(np.arccos(np.clip(r @ ray, -1, 1))) < 2.0)
        if near >= 3 and ts - self._unknown_alert_ts > 60:
            self._unknown_alert_ts = ts
            what = "a moving dot" if label == "motion" else "an object"
            who = "Camera" if len(self.cameras) <= 1 else f"Camera {sid}"
            self._alert(ts, None, "unidentified",
                        f"{who} sees {what} with no ID broadcast at bearing {bearing:.0f}°, "
                        f"elevation {elevation:.0f}°", sensor_id=sid)

    def _triangulate(self, ts, sid, origin, ray) -> None:
        """Pair this sighting with the closest one from another camera in the last
        second. Where the two lines of sight cross becomes a position measurement for
        the tracker, with no ID: a drone that broadcasts nothing gets a real track."""
        while self._sightings and ts - self._sightings[0][0] > MAX_DT_S:
            self._sightings.popleft()
        best = None
        for k, (t2, sid2, origin2, ray2) in enumerate(self._sightings):
            if sid2 == sid:
                continue
            fix = triangulate(origin, ray, origin2, ray2)
            if fix is not None and (best is None or fix.miss_m < best[1].miss_m):
                best = (k, fix, sid2)
        if best is None:
            self._sightings.append((ts, sid, np.asarray(origin, float), np.asarray(ray, float)))
            return
        k, fix, sid2 = best
        del self._sightings[k]  # each sighting is used once
        lat, lon, alt = self.frame.to_geodetic(fix.point)
        det = {"sensor_id": f"{sid2}+{sid}", "sensor_type": "camera", "kind": "position",
               "ts": int(ts * 1000), "lat": float(lat), "lon": float(lon), "alt_m": float(alt),
               "source": "triangulation"}
        m = measurement_from_detection(det, self.frame)
        # about how far off the point can be: the miss, or half a degree at that range
        m.sigma_h = m.sigma_v = max(5.0, fix.miss_m, 0.009 * max(fix.range_m))
        if self._batch_start is None:
            self._batch_start = ts
        self._batch.append(m)

    # ---- housekeeping ---------------------------------------------------------------
    def tick(self, now: float | None = None) -> None:
        # a replay clock can run ahead of the last message (quiet sky); time still passes
        now = self.now = self.now if now is None else max(self.now, now)
        self._flush()
        for key in [k for k, v in self.drone_wifi.items() if now - v["last"] > self.PRESENCE_FORGET_S]:
            del self.drone_wifi[key]
        for key in [k for k, v in self.heard.items() if now - v["last"] > self.HEARD_FORGET_S]:
            del self.heard[key]
        for tr in self.tracker.prune(now):
            self._inside = {k for k in self._inside if k[0] != tr.id}
            self.history.pop(tr.id, None)
        self.trust.prune(now, max_age_s=120)
        events = self.trust.events[self._trust_events_seen:]
        self._trust_events_seen = len(self.trust.events)
        for ev in events:
            tid = self.tracker.by_id_hint.get(ev["icao"])
            if ev["type"] == "alert":
                why = ", ".join(f"{k.replace('_', ' ')} {v:+.1f}" for k, v in ev["why"].items() if v < 0)
                self._alert(ev["ts"], tid, "spoof_suspected",
                            f"{self._name(tid, ev['icao'])} may be spoofed "
                            f"({ev['p_genuine']:.0%} genuine; {why})", icao=ev["icao"])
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
        if now - self._history_ts >= self.HISTORY_STEP_S:
            self._history_ts = now
            self._sample_history(now)

    def _sample_history(self, now: float) -> None:
        """Every 2 s of data time, note each track's trust and altitude so the console
        can draw how they changed (the snapshot itself only has the current values)."""
        for tr in self.tracker.confirmed():
            tt = self.trust.tracks.get(tr.id_hint) if tr.id_hint else None
            alt = float(self.frame.to_geodetic(tr.x[:3])[2])
            h = self.history.setdefault(tr.id, deque(maxlen=self.HISTORY_KEEP))
            h.append((now, round(tt.p_genuine, 4) if tt else None, round(alt, 1)))

    def track_history(self, track_id: str) -> dict | None:
        if track_id not in self.history:
            return None
        rows = list(self.history[track_id])
        return {"id": track_id,
                "trust": [[int(t * 1000), p] for t, p, _ in rows if p is not None],
                "altitude": [[int(t * 1000), a] for t, _, a in rows]}

    def _name(self, tid, icao) -> str:
        tr = self.tracker.tracks.get(tid) if tid else None
        if tr is not None and tr.meta.get("callsign"):
            return tr.meta["callsign"]
        if icao and icao in self.callsigns:
            return self.callsigns[icao]
        return (icao or tid or "unknown").upper()

    def _alert(self, ts, track_id, kind, message, sensor_id=None, icao=None) -> None:
        self._alert_n += 1
        alert = {"id": f"{int(ts * 1000)}-{self._alert_n}", "ts": int(ts * 1000), "track_id": track_id,
                 "kind": kind, "message": message}
        if sensor_id:
            alert["sensor_id"] = sensor_id  # the sensor to open when there's no track
        if icao:
            alert["icao"] = icao  # who it was about, even after the track is gone
        self.alerts.appendleft(alert)
        self.new_alerts.append(alert)

    def review(self, alert_id: str, action: str, *, by: str, reason: str | None = None,
               note: str | None = None, at_ms: int | None = None) -> dict:
        """An operator's decision on one alert: acknowledge, confirm or dismiss (with a
        reason). The alert carries the latest decision; the audit log keeps every one.
        Raises KeyError for an unknown alert, ValueError for a bad request."""
        from server.audit import ACTIONS, DISMISS_REASONS
        alert = next((a for a in self.alerts if a.get("id") == alert_id), None)
        if alert is None:
            raise KeyError(alert_id)
        if action not in ACTIONS:
            raise ValueError(f"action must be one of {', '.join(ACTIONS)}")
        by = (by or "").strip()
        if not by:
            raise ValueError("say who is deciding (by)")
        if action == "dismiss" and reason not in DISMISS_REASONS:
            raise ValueError(f"a dismissal needs a reason: {', '.join(DISMISS_REASONS)}")
        note = (note or "").strip()[:500] or None
        at_ms = int(time.time() * 1000) if at_ms is None else at_ms
        review = {"action": action, "by": by[:40], "reason": reason if action == "dismiss" else None,
                  "note": note, "at": at_ms}
        alert["review"] = review
        if self.audit is not None:
            tr = self.tracker.tracks.get(alert["track_id"]) if alert.get("track_id") else None
            self.audit.append({"mode": self.mode, "alert_id": alert_id, "alert_ts": alert["ts"],
                               "alert_kind": alert["kind"], "alert_message": alert["message"],
                               "track_id": alert.get("track_id"), "sensor_id": alert.get("sensor_id"),
                               "icao": alert.get("icao") or (tr.id_hint if tr is not None else None),
                               **review})
        return alert

    def intake_alert(self, event: dict) -> None:
        """Messages the intake gate refused (bad signature, replay, broken contract, a
        clock far off): worth an operator's attention, since it may be an attack."""
        self._alert(event["ts"] / 1000.0, None, "intake", event["message"], event.get("sensor_id"))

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
            east, north = float(tr.x[0]), float(tr.x[1])
            tracks.append({
                "id": tr.id, "icao": tr.id_hint, "callsign": tr.meta.get("callsign"),
                "registration": tr.meta.get("registration"),
                "type": tr.meta.get("aircraft_type") or tr.meta.get("ua_type"),
                "drone": "remoteid" in tr.sources, "id_type": tr.meta.get("id_type"),
                "category": tr.meta.get("category"), "squawk": tr.meta.get("squawk"),
                "mil": bool(tr.meta.get("mil")), "on_ground": bool(tr.meta.get("on_ground")),
                "lat": round(float(lat), 6), "lon": round(float(lon), 6), "alt_m": round(float(alt), 1),
                "speed_mps": round(tr.speed_mps, 1), "heading_deg": round(tr.heading_deg, 1),
                "vrate_mps": round(float(tr.x[5]), 1), "sigma_m": round(tr.position_sigma_m, 1),
                "age_s": round(self.now - tr.last_update, 1),
                "coasting": self.now - tr.last_update > 10, "sources": sorted(tr.sources),
                "trust": trust, "threat": {"score": score, "reasons": reasons},
                "range_m": round(float(np.hypot(east, north)), 0),
                "bearing_deg": round(float(np.degrees(np.arctan2(east, north)) % 360), 1),
                "zones": [g.name for g in self.site.geofences if g.contains_en(east, north)],
                "trail": [[round(float(a), 6), round(float(b), 6), round(float(c), 1)]
                          for a, b, c in zip(tlat, tlon, talt)],
            })
        tracks.sort(key=lambda t: -t["threat"]["score"])
        fresh_bearings = [b for b in self.bearings if self.now - b["ts"] / 1000 < 3]
        sensors = [{"id": sid, "type": st.type, "status": st.status(self.now), "count": st.count,
                    "age_s": None if st.last_ts is None else round(self.now - st.last_ts, 1),
                    "rate": st.rate(self.now), "rate_history": st.rate_history(self.now),
                    "reach_m": [round(r, -1) for r in st.reach_m]}
                   for sid, st in self.sensors.items()]
        return {
            "type": "snapshot", "ts": int(self.now * 1000), "mode": self.mode,
            "tracks": tracks, "bearings": fresh_bearings, "alerts": list(self.alerts),
            # drone Wi-Fi networks heard in the last minute
            "drone_wifi": [{"id": k, "make": v["make"], "rssi_dbm": v["rssi_dbm"],
                            "sensor_id": v["sensor_id"], "age_s": round(self.now - v["last"], 1),
                            "since_s": round(self.now - v["first"], 1)}
                           for k, v in sorted(self.drone_wifi.items(), key=lambda kv: -kv[1]["last"])
                           if self.now - v["last"] < 60],
            # microphones hearing a rotor right now (in the last 5 s)
            "heard": [{"sensor_id": k, "confidence": v["confidence"], "fundamental_hz": v["fundamental_hz"],
                       "harmonics": v["harmonics"], "bearing_deg": v["bearing_deg"],
                       "age_s": round(self.now - v["last"], 1), "since_s": round(self.now - v["first"], 1)}
                      for k, v in sorted(self.heard.items()) if self.now - v["last"] < 5],
            "sensors": sensors,
            "stats": {"tracks": len(tracks), "messages": dict(self.counts),
                      "alerts_active": sum(1 for t in tracks if t["trust"] and t["trust"]["alert"]),
                      "camera_calibrated": self.camera_calibrated,
                      "signal_check": self.trust.rssi_model is not None},
        }
