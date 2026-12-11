"""Field test: score what the system saw against a drone's own GPS flight log.

    python -m server.trust.field_eval --recording rec.jsonl.gz --truth flight.csv \
        [--site config/site.json] [--id-hint <drone serial>] [--truth-offset-s 0] \
        [--out docs/results/field-test.md]

The owner flies their own drone past the sensors while everything the system receives
is recorded. The drone's flight log is the ground truth. This replays the recording
through the same Pipeline the live system runs (like real_eval.py), finds the track
that is the drone, and measures how close and how continuous it was. It also scores
each sensor on its own raw messages: Remote ID positions, camera bearings and
microphone detections. docs/field-test.md is the day-of procedure.

Flight log formats (ground truth):
- CSV with a header row. Columns (case-insensitive; common aliases accepted):
    time    UTC ISO-8601 ("2026-12-20T15:04:05.2Z"; no zone means UTC) or epoch
            seconds or epoch milliseconds (numbers above 1e11 are taken as ms)
    lat, lon  degrees
    alt_m   meters above the WGS84 ellipsoid (what Remote ID reports). Logs that give
            altitude above mean sea level need --alt-offset-m set to the local geoid
            height (about -28 m in western Massachusetts; GeoidEval gives it exactly).
    height_m (optional) meters above the takeoff point. Used only when there is no
            alt_m column: then alt_m = --takeoff-alt-m (default: the site origin's
            alt_m) + height_m.
- GPX 1.0/1.1 track points (<trkpt lat lon><ele/><time/></trkpt>), read with the
  standard library. <ele> is treated like alt_m (so usually needs --alt-offset-m).

The log's clock may disagree with the sensors' clocks: --truth-offset-s is added to
every log time to put it on the recording's clock.

Everything here only reads files. Nothing transmits.
"""

from __future__ import annotations

import argparse
import csv
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from server.common.geo import az_el_range, wrap_deg
from server.common.recording import load_sorted
from server.common.site import ROOT, Site, load_site
from server.pipeline import Pipeline
from server.trust.camera import CameraModel
from server.trust.real_eval import ui_status

TICK_S = 0.5  # pipeline tick, as in run.py and real_eval.py
SAMPLE_S = 1.0  # how often the map (snapshot) is compared with the truth
MATCH_M = 100.0  # without --id-hint, a track this close (horizontally) may be the drone
CAMERA_MATCH_DEG = 10.0  # a camera detection this close to the truth direction is the drone
# How far each sensor is expected to see a small drone (slant range, meters). A sensor
# entry in site.json may set its own "range_m"; --range TYPE=M overrides both.
DEFAULT_RANGE_M = {"remoteid": 1000.0, "camera": 300.0, "acoustic": 400.0}
OUT_PATH = ROOT / "docs" / "results" / "field-test.md"


# ---- ground truth -------------------------------------------------------------------

TIME_COLS = ("time", "timestamp", "datetime", "time_utc", "utc", "datetime_utc")
LAT_COLS = ("lat", "latitude")
LON_COLS = ("lon", "lng", "long", "longitude")
ALT_COLS = ("alt_m", "alt", "altitude", "altitude_m", "ele", "elevation")
HEIGHT_COLS = ("height_m", "height", "alt_above_takeoff_m", "rel_alt_m", "relative_alt_m",
               "height_above_takeoff_m")


@dataclass
class Truth:
    """The drone's logged path: times (epoch seconds, sorted) and positions."""
    t: np.ndarray
    lat: np.ndarray
    lon: np.ndarray
    alt: np.ndarray  # meters above the WGS84 ellipsoid

    def at(self, ts) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Linear interpolation in time; NaN outside the logged span."""
        ts = np.atleast_1d(np.asarray(ts, float))
        out = [np.interp(ts, self.t, col) for col in (self.lat, self.lon, self.alt)]
        outside = (ts < self.t[0]) | (ts > self.t[-1])
        for col in out:
            col[outside] = np.nan
        return out[0], out[1], out[2]

    def enu(self, frame, ts) -> np.ndarray:
        lat, lon, alt = self.at(ts)
        return frame.to_enu(lat, lon, alt)


def parse_time(text: str) -> float:
    """ISO-8601 (UTC if no zone), epoch seconds or epoch milliseconds -> epoch seconds."""
    text = text.strip()
    try:
        x = float(text)
    except ValueError:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    return x / 1000.0 if x > 1e11 else x


def _pick(header: dict, names) -> str | None:
    return next((header[n] for n in names if n in header), None)


def _truth(t, lat, lon, alt, offset_s: float) -> Truth:
    order = np.argsort(t)
    t = np.asarray(t, float)[order] + offset_s
    keep = np.concatenate([[True], np.diff(t) > 0])  # drop repeated timestamps
    cols = [np.asarray(c, float)[order][keep] for c in (lat, lon, alt)]
    if keep.sum() < 2:
        raise ValueError("the flight log needs at least two points with different times")
    return Truth(t[keep], *cols)


def load_truth_csv(path, *, offset_s=0.0, alt_offset_m=0.0, takeoff_alt_m=None) -> Truth:
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        raise ValueError(f"{path}: no rows")
    header = {k.strip().lower(): k for k in rows[0].keys() if k}
    tc, la, lo = _pick(header, TIME_COLS), _pick(header, LAT_COLS), _pick(header, LON_COLS)
    al, he = _pick(header, ALT_COLS), _pick(header, HEIGHT_COLS)
    if not (tc and la and lo and (al or he)):
        raise ValueError(f"{path}: need columns time, lat, lon and alt_m (or height_m); "
                         f"found {list(rows[0].keys())}")
    if al is None and takeoff_alt_m is None:
        raise ValueError("the log has only height above takeoff: give --takeoff-alt-m")
    rows = [r for r in rows if r.get(la, "").strip() and r.get(lo, "").strip()]
    t = [parse_time(r[tc]) for r in rows]
    lat = [float(r[la]) for r in rows]
    lon = [float(r[lo]) for r in rows]
    if al is not None:
        alt = [float(r[al]) + alt_offset_m for r in rows]
    else:
        alt = [takeoff_alt_m + float(r[he]) for r in rows]
    return _truth(t, lat, lon, alt, offset_s)


def load_truth_gpx(path, *, offset_s=0.0, alt_offset_m=0.0, takeoff_alt_m=None) -> Truth:
    t, lat, lon, alt = [], [], [], []
    for el in ET.parse(path).getroot().iter():
        if not el.tag.endswith("trkpt"):
            continue  # tags carry the GPX namespace, so match on the ending
        kids = {c.tag.rsplit("}", 1)[-1]: (c.text or "").strip() for c in el}
        if "time" not in kids:
            continue
        t.append(parse_time(kids["time"]))
        lat.append(float(el.get("lat")))
        lon.append(float(el.get("lon")))
        if kids.get("ele"):
            alt.append(float(kids["ele"]) + alt_offset_m)
        elif takeoff_alt_m is not None:
            alt.append(float(takeoff_alt_m))
        else:
            raise ValueError(f"{path}: a track point has no <ele>; give --takeoff-alt-m")
    return _truth(t, lat, lon, alt, offset_s)


def load_truth(path, **kwargs) -> Truth:
    if str(path).lower().endswith(".gpx"):
        return load_truth_gpx(path, **kwargs)
    return load_truth_csv(path, **kwargs)


# ---- statistics ---------------------------------------------------------------------

def error_stats(errors) -> dict:
    """Median, 95th percentile and max of absolute errors (None when there are none)."""
    e = np.abs(np.asarray([x for x in errors if x is not None and np.isfinite(x)], float))
    if not len(e):
        return {"n": 0, "median": None, "p95": None, "max": None}
    return {"n": int(len(e)), "median": round(float(np.median(e)), 2),
            "p95": round(float(np.percentile(e, 95)), 2), "max": round(float(e.max()), 2)}


def angle_stats(errors_deg) -> dict:
    """error_stats of |error| plus the mean signed error (a steady bias, like a compass
    heading that is a few degrees off)."""
    e = np.asarray(errors_deg, float)
    out = error_stats(e)
    out["bias"] = round(float(np.mean(e)), 2) if len(e) else None
    return out


def runs_of_false(flags) -> int:
    """Gaps: runs of False that have a True on both sides."""
    flags = list(flags)
    if True not in flags:
        return 0
    first, last = flags.index(True), len(flags) - 1 - flags[::-1].index(True)
    inner = flags[first:last + 1]
    return sum(1 for a, b in zip(inner, inner[1:]) if a and not b)


# ---- coverage -----------------------------------------------------------------------

def sensor_ranges(site: Site, overrides: dict | None = None) -> dict:
    """Expected range per sensor id: --range override > site "range_m" > default."""
    out = {}
    for s in site.sensors:
        typ = s.get("type")
        if typ not in DEFAULT_RANGE_M or not s.get("id"):
            continue
        r = s.get("range_m", DEFAULT_RANGE_M[typ])
        out[s["id"]] = float((overrides or {}).get(typ, r))
    return out


def default_cameras(site: Site) -> dict:
    """Every camera in the site file as {id: (model, calibrated?)}, from its compass
    values. The CLI uses saved calibrations instead when there are any."""
    out = {}
    for s in site.sensors:
        if s.get("type") == "camera" and s.get("id"):
            out[s["id"]] = (CameraModel.from_angles(
                s["heading_deg"], s["tilt_deg"], s.get("roll_deg", 0.0), width=s["width"],
                height=s["height"], hfov_deg=s["hfov_deg"], position_enu=site.sensor_enu(s)), False)
    return out


def covered(site, sensor, enu, ranges, cameras) -> np.ndarray:
    """Was the drone (ENU points, NaN = not flying) where this sensor should see it?"""
    enu = np.atleast_2d(enu)
    ok = np.all(np.isfinite(enu), axis=1)
    safe = np.where(ok[:, None], enu, 0.0)
    _, _, rng = az_el_range(safe, site.sensor_enu(sensor))
    ok &= rng <= ranges.get(sensor["id"], np.inf)
    if sensor.get("type") == "camera" and sensor["id"] in cameras:
        ok &= cameras[sensor["id"]][0].in_view(safe, margin_px=0.0)
    return ok


# ---- replay -------------------------------------------------------------------------

def replay(detections: list[dict], truth: Truth, site: Site, cameras: dict, *,
           rssi_model=None) -> tuple[list[dict], Pipeline]:
    """Run the recording through a Pipeline and, every SAMPLE_S of the flight, keep the
    confirmed tracks the map would show (from Pipeline.snapshot)."""
    ids = list(cameras)
    primary = cameras[ids[0]] if ids else (None, False)
    pipe = Pipeline(site, rssi_model=rssi_model, camera=primary[0], camera_calibrated=primary[1],
                    extra_cameras={k: cameras[k] for k in ids[1:]}, mode="replay")
    t0, t1 = float(truth.t[0]), float(truth.t[-1])
    start = min(detections[0]["ts"] / 1000.0, t0) if detections else t0
    start = np.floor(start / SAMPLE_S) * SAMPLE_S
    samples: list[dict] = []
    state = {"next": start + TICK_S, "next_sample": max(start, np.ceil(t0 / SAMPLE_S) * SAMPLE_S)}

    def tick(t: float) -> None:
        pipe.tick(t)
        pipe.new_alerts.clear()
        if state["next_sample"] <= t + 1e-6 and t <= t1:
            state["next_sample"] += SAMPLE_S
            tracks = []
            for tr in pipe.snapshot()["tracks"]:
                tt = pipe.trust.tracks.get(tr["icao"]) if tr["icao"] else None
                tracks.append({"id": tr["id"], "icao": tr["icao"], "lat": tr["lat"],
                               "lon": tr["lon"], "alt_m": tr["alt_m"], "coasting": tr["coasting"],
                               "age_s": tr["age_s"], "status": ui_status(tt)})
            samples.append({"t": t, "tracks": tracks})

    for det in detections:
        ts = det["ts"] / 1000.0
        while state["next"] < ts:
            tick(state["next"])
            state["next"] += TICK_S
        pipe.ingest(det)
    while state["next"] <= t1 + TICK_S:  # the flight may outlast the recording
        tick(state["next"])
        state["next"] += TICK_S
    return samples, pipe


def pick_drone(samples, truth_enu, frame, id_hint: str | None) -> str | None:
    """The drone's broadcast ID: --id-hint, else the ID most often on the track nearest
    the truth (None when the nearest tracks carry no ID: a camera-only track)."""
    if id_hint:
        return id_hint
    votes = Counter()
    for s, p in zip(samples, truth_enu):
        near = _nearest(s["tracks"], p, frame)
        if near is not None and near[1] <= MATCH_M and near[0]["icao"]:
            votes[near[0]["icao"]] += 1
    return votes.most_common(1)[0][0] if votes else None


def _nearest(tracks, p, frame):
    """(track, horizontal distance) of the track closest to ENU point p, or None."""
    if not tracks or not np.all(np.isfinite(p)):
        return None
    enu = frame.to_enu(np.array([t["lat"] for t in tracks]), np.array([t["lon"] for t in tracks]),
                       np.array([t["alt_m"] for t in tracks]))
    d = np.hypot(enu[:, 0] - p[0], enu[:, 1] - p[1])
    j = int(np.argmin(d))
    return tracks[j], float(d[j])


# ---- scoring ------------------------------------------------------------------------

def score_track(samples, truth, truth_enu, in_cov, frame, key: str | None) -> dict:
    """Fused-track accuracy, latency, continuity and trust for the drone.

    A track's position is its filter state at its last update (age_s ago), so it is
    compared with where the log says the drone was at that moment, not at the sample
    time: otherwise a 5 m/s drone would show up to 2.5 m of pure display lag."""
    flying = np.all(np.isfinite(truth_enu), axis=1)
    rows = []  # per sample: (fresh?, track id, horizontal err, vertical err, status)
    for s, p in zip(samples, truth_enu):
        if key is not None:
            mine = [t for t in s["tracks"] if t["icao"] and t["icao"].lower() == key.lower()]
        else:
            mine = s["tracks"]
        near = _nearest(mine, p, frame)
        if near is None or (key is None and near[1] > MATCH_M):
            rows.append((False, None, None, None, None))
            continue
        tr = near[0]
        e = frame.to_enu(tr["lat"], tr["lon"], tr["alt_m"])
        q = truth.enu(frame, s["t"] - tr["age_s"])[0]
        if not np.all(np.isfinite(q)):
            q = p
        rows.append((not tr["coasting"], tr["id"], float(np.hypot(e[0] - q[0], e[1] - q[1])),
                     float(e[2] - q[2]), tr["status"]))

    ts = np.array([s["t"] for s in samples])
    fresh = np.array([r[0] for r in rows], bool)
    on_map = np.array([r[1] is not None for r in rows], bool)
    t_cov = ts[in_cov][0] if in_cov.any() else None
    t_trk = ts[on_map & flying][0] if (on_map & flying).any() else None
    ids = [r[1] for r in rows if r[0]]
    statuses = Counter(r[4] for r in rows if r[1] is not None)
    n_map = max(sum(statuses.values()), 1)
    return {
        "samples": int(flying.sum()),
        "horizontal_m": error_stats([r[2] for r in rows if r[0]]),
        "vertical_m": error_stats([r[3] for r in rows if r[0]]),
        "first_in_coverage_ts": t_cov,
        "first_track_ts": t_trk,
        "latency_s": None if t_cov is None or t_trk is None else round(float(t_trk - t_cov), 1),
        "fraction_tracked": round(float(fresh[flying].mean()), 3) if flying.any() else None,
        "fraction_tracked_in_coverage": round(float(fresh[in_cov].mean()), 3) if in_cov.any() else None,
        "breaks": runs_of_false(fresh[flying]),
        "id_switches": sum(1 for a, b in zip(ids, ids[1:]) if a != b),
        "track_ids": sorted(set(ids)),
        "status_share": {k: round(v / n_map, 3) for k, v in statuses.most_common()},
    }


def score_trust(pipe: Pipeline, key: str | None, t0: float, t1: float) -> dict:
    """The drone is genuine, so every trust alert on it is a false alert."""
    if key is None:
        return {"id": None, "false_alerts": 0, "cleared": 0}
    mine = [e for e in pipe.trust.events
            if e["icao"].lower() == key.lower() and t0 - 60 <= e["ts"] <= t1 + 60]
    tt = next((v for k, v in pipe.trust.tracks.items() if k.lower() == key.lower()), None)
    return {"id": key, "false_alerts": sum(e["type"] == "alert" for e in mine),
            "cleared": sum(e["type"] == "clear" for e in mine),
            "final_status": ui_status(tt) if tt is not None else "forgotten",
            "final_p_genuine": round(tt.p_genuine, 3) if tt is not None else None}


def _in_range_seconds(site, sensor, truth, ranges, cameras) -> float:
    grid = np.arange(truth.t[0], truth.t[-1], SAMPLE_S)
    return float(covered(site, sensor, truth.enu(site.frame, grid), ranges, cameras).sum() * SAMPLE_S)


def score_remoteid(detections, truth, site, key, ranges, cameras) -> list[dict]:
    frame = site.frame
    out = []
    for s in [s for s in site.sensors if s.get("type") == "remoteid" and s.get("id")]:
        msgs = [d for d in detections if d.get("sensor_id") == s["id"] and d.get("kind") == "position"
                and (key is None or str(d.get("id_hint", "")).lower() == key.lower())]
        ts = np.array([d["ts"] / 1000.0 for d in msgs])
        p = truth.enu(frame, ts) if len(ts) else np.zeros((0, 3))
        ok = np.all(np.isfinite(p), axis=1)
        m = frame.to_enu(np.array([d["lat"] for d in msgs]), np.array([d["lon"] for d in msgs]),
                         np.array([d["alt_m"] for d in msgs])) if msgs else np.zeros((0, 3))
        inr = covered(site, s, p, ranges, cameras) if len(ts) else np.zeros(0, bool)
        secs = _in_range_seconds(site, s, truth, ranges, cameras)
        out.append({"sensor_id": s["id"], "range_m": ranges.get(s["id"]), "seconds_in_range": secs,
                    "messages": int(ok.sum()),
                    "rate_hz": round(float(inr.sum()) / secs, 2) if secs else None,
                    "horizontal_m": error_stats(np.hypot(*(m[ok, :2] - p[ok, :2]).T)),
                    "vertical_m": error_stats(m[ok, 2] - p[ok, 2])})
    return out


def score_camera(detections, truth, site, ranges, cameras) -> list[dict]:
    """Per camera frame while the drone should be in view: was there a detection within
    CAMERA_MATCH_DEG of the true direction, and how far off was its bearing? Bearings
    come from the pixels through the camera model, as the pipeline draws them."""
    frame = site.frame
    out = []
    for s in [s for s in site.sensors if s.get("type") == "camera" and s.get("id")]:
        model = cameras.get(s["id"], (None, False))[0]
        frames = [d for d in detections if d.get("sensor_id") == s["id"] and d.get("kind") == "bearings"]
        ts = np.array([d["ts"] / 1000.0 for d in frames])
        p = truth.enu(frame, ts) if len(ts) else np.zeros((0, 3))
        inv = covered(site, s, p, ranges, cameras) if len(ts) else np.zeros(0, bool)
        az, el, _ = az_el_range(np.where(np.isfinite(p), p, 0.0), site.sensor_enu(s))
        b_err, e_err, labels, hits = [], [], Counter(), 0
        for k, f in enumerate(frames):
            dets = f.get("detections") or []
            if not inv[k] or not dets:
                continue
            if model is not None:
                b, e = model.pixel_to_bearing([[d["u_px"], d["v_px"]] for d in dets])
            else:
                b = np.array([d["bearing_deg"] for d in dets], float)
                e = np.array([d["elevation_deg"] for d in dets], float)
            db, de = wrap_deg(b - az[k]), np.asarray(e) - el[k]
            j = int(np.argmin(np.hypot(db * np.cos(np.radians(el[k])), de)))
            if np.hypot(db[j] * np.cos(np.radians(el[k])), de[j]) <= CAMERA_MATCH_DEG:
                hits += 1
                b_err.append(float(db[j]))
                e_err.append(float(de[j]))
                labels[dets[j].get("label")] += 1
        n = int(inv.sum())
        out.append({"sensor_id": s["id"], "range_m": ranges.get(s["id"]), "frames": len(frames),
                    "frames_in_view": n, "detected": hits,
                    "detection_rate": round(hits / n, 3) if n else None,
                    "bearing_deg": angle_stats(b_err), "elevation_deg": angle_stats(e_err),
                    "labels": dict(labels)})
    return out


def score_acoustic(detections, truth, site, ranges, cameras) -> list[dict]:
    """Per one-second sound message: did the microphone say "drone" while the drone was
    in earshot (and while it was not), and how far off was its bearing if it gave one?"""
    frame = site.frame
    out = []
    for s in [s for s in site.sensors if s.get("type") == "acoustic" and s.get("id")]:
        msgs = [d for d in detections if d.get("sensor_id") == s["id"] and d.get("kind") == "sound"]
        ts = np.array([d["ts"] / 1000.0 for d in msgs])
        p = truth.enu(frame, ts) if len(ts) else np.zeros((0, 3))
        flying = np.all(np.isfinite(p), axis=1)
        inr = covered(site, s, p, ranges, cameras) if len(ts) else np.zeros(0, bool)
        az, _, _ = az_el_range(np.where(np.isfinite(p), p, 0.0), site.sensor_enu(s))
        said = np.array([bool(d.get("drone")) for d in msgs], bool)
        errs = [float(wrap_deg(d["bearing_deg"] - az[k])) for k, d in enumerate(msgs)
                if inr[k] and said[k] and d.get("bearing_deg") is not None]
        far = flying & ~inr
        out.append({"sensor_id": s["id"], "range_m": ranges.get(s["id"]), "messages": len(msgs),
                    "messages_in_range": int(inr.sum()),
                    "detection_rate": round(float(said[inr].mean()), 3) if inr.any() else None,
                    "drone_said_out_of_range": round(float(said[far].mean()), 3) if far.any() else None,
                    "bearing_deg": angle_stats(errs)})
    return out


def evaluate(detections: list[dict], truth: Truth, site: Site, *, id_hint: str | None = None,
             cameras: dict | None = None, rssi_model=None, ranges: dict | None = None) -> dict:
    """Everything the report needs, as a plain dict."""
    cameras = default_cameras(site) if cameras is None else cameras
    rng = sensor_ranges(site, ranges)
    frame = site.frame
    samples, pipe = replay(detections, truth, site, cameras, rssi_model=rssi_model)
    ts = np.array([s["t"] for s in samples])
    truth_enu = truth.enu(frame, ts) if len(ts) else np.zeros((0, 3))
    watched = [s for s in site.sensors if s.get("id") in rng]
    in_cov = np.zeros(len(ts), bool)
    for s in watched:
        in_cov |= covered(site, s, truth_enu, rng, cameras)
    key = pick_drone(samples, truth_enu, frame, id_hint)
    flying = np.all(np.isfinite(truth_enu), axis=1)
    _, _, dist = az_el_range(np.where(flying[:, None], truth_enu, 0.0))
    rec = (detections[0]["ts"] / 1000.0, detections[-1]["ts"] / 1000.0) if detections else (None, None)
    return {
        "flight": {"start_ts": float(truth.t[0]), "end_ts": float(truth.t[-1]),
                   "duration_s": round(float(truth.t[-1] - truth.t[0]), 1),
                   "truth_points": int(len(truth.t)),
                   "max_distance_m": round(float(dist[flying].max()), 0) if flying.any() else None,
                   "max_height_m": round(float(truth_enu[flying, 2].max()), 1) if flying.any() else None,
                   "seconds_in_coverage": float(in_cov.sum() * SAMPLE_S)},
        "recording": {"messages": len(detections), "start_ts": rec[0], "end_ts": rec[1],
                      "by_sensor": dict(Counter(d.get("sensor_id") for d in detections))},
        "ranges_m": rng, "drone_id": key, "id_from_hint": bool(id_hint),
        "track": score_track(samples, truth, truth_enu, in_cov, frame, key),
        "trust": score_trust(pipe, key, float(truth.t[0]), float(truth.t[-1])),
        "remoteid": score_remoteid(detections, truth, site, key, rng, cameras),
        "camera": score_camera(detections, truth, site, rng, cameras),
        "acoustic": score_acoustic(detections, truth, site, rng, cameras),
    }


# ---- report -------------------------------------------------------------------------

def _f(x, unit="", nd=1) -> str:
    return "n/a" if x is None else f"{x:.{nd}f}{unit}"


def _pct(x) -> str:
    return "n/a" if x is None else f"{100 * x:.0f}%"


def _utc(ts) -> str:
    return "n/a" if ts is None else datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _err_row(name, st, unit="m") -> str:
    u = unit if unit == "°" else " " + unit
    return f"| {name} | {st['n']} | {_f(st['median'], u)} | {_f(st['p95'], u)} | {_f(st['max'], u)} |"


def summary_text(rep: dict) -> str:
    tr, tu = rep["track"], rep["trust"]
    parts = []
    if tr["first_track_ts"] is None:
        parts.append("The system never showed a track on the drone.")
    else:
        parts.append(f"The system had a live track on the drone for {_pct(tr['fraction_tracked_in_coverage'])} "
                     f"of the time it was within sensor range ({_pct(tr['fraction_tracked'])} of the whole "
                     f"flight), first showing it {_f(tr['latency_s'], ' s')} after it came into range.")
        parts.append(f"The track was typically {_f(tr['horizontal_m']['median'], ' m')} off horizontally "
                     f"(95% of the time within {_f(tr['horizontal_m']['p95'], ' m')}) and "
                     f"{_f(tr['vertical_m']['median'], ' m')} vertically, with {tr['breaks']} break(s) and "
                     f"{tr['id_switches']} ID switch(es).")
    if tu["id"] is None:
        parts.append("No broadcast ID was matched to the drone, so the trust layer had nothing to score.")
    else:
        fa = tu["false_alerts"]
        parts.append("The trust layer never called it suspect." if fa == 0 else
                     f"The trust layer raised {fa} false alert(s) on it (it is a genuine drone).")
    for r in rep["remoteid"]:
        parts.append(f"Remote ID ({r['sensor_id']}) heard it at {_f(r['rate_hz'], ' messages/s')} while in range, "
                     f"with broadcast positions {_f(r['horizontal_m']['median'], ' m')} from the flight log (median).")
    for c in rep["camera"]:
        parts.append(f"Camera {c['sensor_id']} picked it out in {_pct(c['detection_rate'])} of frames where it "
                     f"should have been in view; median bearing error {_f(c['bearing_deg']['median'], '°')}"
                     f" (bias {_f(c['bearing_deg']['bias'], '°')}).")
    for a in rep["acoustic"]:
        b = a["bearing_deg"]
        parts.append(f"Microphone {a['sensor_id']} said \"drone\" in {_pct(a['detection_rate'])} of seconds in earshot"
                     + (f", median bearing error {_f(b['median'], '°')}." if b["n"] else "."))
    return " ".join(parts)


def render_markdown(rep: dict, command: str = "") -> str:
    fl, tr, tu = rep["flight"], rep["track"], rep["trust"]
    L = ["# Field test: drone flight vs what the system saw", ""]
    if command:
        L += [f"Command: `{command}`", ""]
    L += ["## Summary", "", summary_text(rep), "",
          "## Flight", "",
          "| | |", "|---|---|",
          f"| Flight log | {_utc(fl['start_ts'])} to {_utc(fl['end_ts'])} ({_f(fl['duration_s'], ' s', 0)}, "
          f"{fl['truth_points']} points) |",
          f"| Recording | {_utc(rep['recording']['start_ts'])} to {_utc(rep['recording']['end_ts'])}, "
          f"{rep['recording']['messages']} messages |",
          f"| Farthest from site origin / highest | {_f(fl['max_distance_m'], ' m', 0)} / "
          f"{_f(fl['max_height_m'], ' m')} above origin |",
          f"| Time within some sensor's range | {_f(fl['seconds_in_coverage'], ' s', 0)} |",
          f"| Drone ID | {rep['drone_id'] or 'none matched'}"
          f"{' (from --id-hint)' if rep['id_from_hint'] else ''} |", "",
          "## Fused track", "",
          "| Error vs flight log | samples | median | p95 | max |", "|---|---|---|---|---|",
          _err_row("Horizontal", tr["horizontal_m"]), _err_row("Vertical", tr["vertical_m"]), "",
          "| | |", "|---|---|",
          f"| First in range -> first track | {_f(tr['latency_s'], ' s')} |",
          f"| Live track, share of time in range | {_pct(tr['fraction_tracked_in_coverage'])} |",
          f"| Live track, share of whole flight | {_pct(tr['fraction_tracked'])} |",
          f"| Track breaks / ID switches | {tr['breaks']} / {tr['id_switches']} |",
          f"| Track IDs used | {', '.join(tr['track_ids']) or 'none'} |", "",
          "## Trust", "",
          "| | |", "|---|---|",
          f"| Badge while on the map | {', '.join(f'{k} {_pct(v)}' for k, v in tr['status_share'].items()) or 'n/a'} |",
          f"| False alerts (suspect on a genuine drone) | {tu['false_alerts']} ({tu['cleared']} cleared) |",
          f"| Final status | {tu.get('final_status', 'n/a')} "
          f"(P(genuine) {_f(tu.get('final_p_genuine'), '', 3)}) |", ""]
    L += ["## Sensors", ""]
    for r in rep["remoteid"]:
        L += [f"### Remote ID {r['sensor_id']} (range {_f(r['range_m'], ' m', 0)})", "",
              f"{r['messages']} messages from the drone; {_f(r['rate_hz'], ' per second', 2)} over "
              f"{_f(r['seconds_in_range'], ' s', 0)} in range.", "",
              "| Raw position error | messages | median | p95 | max |", "|---|---|---|---|---|",
              _err_row("Horizontal", r["horizontal_m"]), _err_row("Vertical", r["vertical_m"]), ""]
    for c in rep["camera"]:
        L += [f"### Camera {c['sensor_id']} (range {_f(c['range_m'], ' m', 0)})", "",
              f"Detected in {c['detected']} of {c['frames_in_view']} frames with the drone in view "
              f"({_pct(c['detection_rate'])}); labels: "
              f"{', '.join(f'{k} {v}' for k, v in c['labels'].items()) or 'none'}.", "",
              "| Angle error | detections | median | p95 | max | bias |", "|---|---|---|---|---|---|"]
        for name, st in (("Bearing", c["bearing_deg"]), ("Elevation", c["elevation_deg"])):
            L.append(_err_row(name, st, "°") + f" {_f(st['bias'], '°')} |")
        L.append("")
    for a in rep["acoustic"]:
        b = a["bearing_deg"]
        L += [f"### Microphone {a['sensor_id']} (range {_f(a['range_m'], ' m', 0)})", "",
              f"Said \"drone\" in {_pct(a['detection_rate'])} of {a['messages_in_range']} seconds in range; "
              f"in {_pct(a['drone_said_out_of_range'])} of seconds while the drone was out of range.", ""]
        if b["n"]:
            L += ["| Angle error | messages | median | p95 | max | bias |", "|---|---|---|---|---|---|",
                  _err_row("Bearing", b, "°") + f" {_f(b['bias'], '°')} |", ""]
    L += ["## How this was scored", "",
          f"- The recording was replayed through the live Pipeline (ticks every {TICK_S} s of data time); "
          f"the map was compared with the flight log every {SAMPLE_S} s, interpolating the log linearly.",
          "- The drone's track is the one carrying its broadcast ID (--id-hint, else the ID most often "
          f"on the track nearest the log, within {MATCH_M:.0f} m). Errors use only live (not coasting) samples, each against the log at the track's last update.",
          "- \"In range\" means within each sensor's expected slant range (and, for a camera, inside its "
          "picture). Ranges used: " + ", ".join(f"{k} {v:.0f} m" for k, v in rep["ranges_m"].items())
          + " (defaults " + ", ".join(f"{k} {v:.0f} m" for k, v in DEFAULT_RANGE_M.items())
          + "; a site.json sensor's range_m or --range TYPE=M overrides them).",
          "- The drone is genuine, so any trust alert on it counts as a false alert.", ""]
    return "\n".join(L)


# ---- command line -------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--recording", required=True, help="what the system recorded (.jsonl or .jsonl.gz)")
    ap.add_argument("--truth", required=True, help="the drone's flight log (.csv or .gpx)")
    ap.add_argument("--site", help="site config (default config/site.json, else the example)")
    ap.add_argument("--id-hint", help="the drone's Remote ID serial (default: found automatically)")
    ap.add_argument("--truth-offset-s", type=float, default=0.0,
                    help="seconds added to the log's times to match the recording's clock")
    ap.add_argument("--alt-offset-m", type=float, default=0.0,
                    help="meters added to the log's altitude (the geoid height if it is above sea level)")
    ap.add_argument("--takeoff-alt-m", type=float,
                    help="takeoff altitude above the ellipsoid, for logs with only height above takeoff")
    ap.add_argument("--range", action="append", default=[], metavar="TYPE=M",
                    help="expected range of a sensor type, e.g. --range camera=200 (repeatable)")
    ap.add_argument("--out", default=str(OUT_PATH), help="where to write the Markdown report")
    args = ap.parse_args(argv)

    from server.sources import camera_from_site, extra_cameras_from_site, load_rssi_model
    site = load_site(args.site)
    takeoff = args.takeoff_alt_m if args.takeoff_alt_m is not None else site.origin[2]
    truth = load_truth(args.truth, offset_s=args.truth_offset_s, alt_offset_m=args.alt_offset_m,
                       takeoff_alt_m=takeoff)
    cameras = {}
    camera, calibrated = camera_from_site(site)  # the same models run.py loads
    if camera is not None:
        first = site.sensor("camera")
        cameras[first.get("id") or "cam-1"] = (camera, calibrated)
    cameras.update(extra_cameras_from_site(site))
    ranges = {}
    for item in args.range:
        typ, _, metres = item.partition("=")
        ranges[typ.strip()] = float(metres)
    rep = evaluate(load_sorted(args.recording), truth, site, id_hint=args.id_hint, cameras=cameras,
                   rssi_model=load_rssi_model(), ranges=ranges)
    command = (f"python -m server.trust.field_eval --recording {Path(args.recording).name} "
               f"--truth {Path(args.truth).name}"
               + (f" --truth-offset-s {args.truth_offset_s:g}" if args.truth_offset_s else ""))
    md = render_markdown(rep, command)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(md + "\n")
    print(md)
    print(f"\nwrote {args.out}")


if __name__ == "__main__":
    main()
