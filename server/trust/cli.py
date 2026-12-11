"""Calibrate the sensors from a recording.

    python -m server.trust.cli calibrate-camera data/raw/day1.jsonl.gz
    python -m server.trust.cli calibrate-camera data/raw/day1.jsonl.gz --camera cam-2
    python -m server.trust.cli fit-rssi data/raw/clean_day.jsonl.gz

calibrate-camera: the camera only knows where it points from a phone compass, which
is off by several degrees. Every airliner that crosses its view is a free calibration
target: ADS-B says exactly where the plane was, the camera says which pixel it showed
up in. This matches the two up (RANSAC + robust least squares, see calibrate.py) and
writes config/camera_calibration.json, which the server and the camera Pi then use.

fit-rssi: learns how strong our own receiver hears a plane at a given distance, so the
trust layer can spot broadcasts that are too loud or too quiet for where they claim to
be. Fit it on a day with nothing suspicious going on. Writes config/rssi_model.json.

Record the input with the ADS-B bridge and camera node running, or export it from the
database: python -m server.ingest.to_db --export day1.jsonl.gz --since 2026-12-20
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from server.common.recording import load_sorted
from server.common.site import load_site
from server.sources import CALIBRATION_PATH, RSSI_MODEL_PATH, camera_from_site, extra_cameras_from_site
from server.trust.calibrate import Frame, angular_errors, auto_calibrate, collect_pairs, \
    error_stats, interpolate_positions
from server.trust.evidence import RssiModel


def adsb_tracks(detections, frame) -> dict:
    """ICAO hex -> (times [s], ENU positions), from position reports."""
    raw = defaultdict(list)
    for d in detections:
        if d.get("sensor_type") == "adsb" and d.get("kind") == "position" and d.get("id_hint"):
            alt = d.get("alt_geom_m", d.get("alt_m", 0.0))
            raw[d["id_hint"]].append((d["ts"] / 1000.0, frame.to_enu(d["lat"], d["lon"], alt)))
    tracks = {}
    for icao, rows in raw.items():
        rows.sort(key=lambda r: r[0])
        tracks[icao] = (np.array([r[0] for r in rows]), np.array([r[1] for r in rows]))
    return tracks


def build_frames(detections, frame, max_gap_s: float = 5.0, camera_id: str | None = None) -> list[Frame]:
    """One calibration Frame per camera message: the detections' pixels, plus where
    every ADS-B aircraft was at that instant (interpolated between its reports, never
    across a gap longer than max_gap_s). With camera_id, only that camera's messages."""
    tracks = adsb_tracks(detections, frame)
    frames = []
    for d in detections:
        if d.get("sensor_type") != "camera" or d.get("kind") != "bearings":
            continue
        if camera_id is not None and d.get("sensor_id") != camera_id:
            continue
        ts = d["ts"] / 1000.0
        ids, enu = [], []
        for icao, (t, p) in tracks.items():
            k = np.searchsorted(t, ts)
            if 0 < k < len(t) and t[k] - t[k - 1] <= max_gap_s:
                pos = interpolate_positions(t[k - 1:k + 1], p[k - 1:k + 1], ts)
                if pos is not None:
                    ids.append(icao)
                    enu.append(pos)
        uv = np.array([[x["u_px"], x["v_px"]] for x in d.get("detections", [])], float).reshape(-1, 2)
        frames.append(Frame(ts=ts, detections_uv=uv, aircraft_enu=np.array(enu).reshape(-1, 3),
                            aircraft_ids=ids))
    return frames


def calibrate_camera(recording, site_path=None, out=None, camera_id=None) -> dict:
    """Calibrate the first camera in the site config, or the one named by camera_id.
    The first camera's result goes to config/camera_calibration.json, any other's to
    config/camera_calibration_<id>.json (where run.py looks for it)."""
    site = load_site(site_path)
    cams = [s for s in site.sensors if s.get("type") == "camera"]
    if not cams:
        raise SystemExit("no camera in the site config")
    first_id = cams[0].get("id")
    camera_id = camera_id or first_id
    if camera_id == first_id:
        initial, _ = camera_from_site(site, calibration_path=Path("/nonexistent"))  # compass values
        out = out or CALIBRATION_PATH
    else:
        extra = extra_cameras_from_site(site, config_dir=Path("/nonexistent"))
        if camera_id not in extra:
            raise SystemExit(f"no camera {camera_id!r} in the site config")
        initial = extra[camera_id][0]
        out = out or CALIBRATION_PATH.with_name(f"camera_calibration_{camera_id}.json")
    detections = load_sorted(recording)
    # with one camera, older recordings may not carry its id: take every camera message
    frames = build_frames(detections, site.frame, camera_id=camera_id if len(cams) > 1 else None)
    n_det = sum(len(f.detections_uv) for f in frames)
    print(f"{len(frames)} camera frames, {n_det} detections, "
          f"{len(adsb_tracks(detections, site.frame))} ADS-B aircraft")
    result = auto_calibrate(frames, initial)
    if result.n_inliers < 12:
        raise SystemExit(f"only {result.n_inliers} matched sightings; record longer "
                         f"(an hour of daytime traffic is plenty)")

    # Same matched pairs, judged by both cameras, so the before/after is fair.
    uv, enu = collect_pairs(frames, result.camera, gate_deg=1.0)
    before = error_stats(angular_errors(initial, uv, enu)["total_deg"])
    after = error_stats(angular_errors(result.camera, uv, enu)["total_deg"])
    h, t, r = result.camera.angles
    saved = {
        "heading_deg": round(h, 3), "tilt_deg": round(t, 3), "roll_deg": round(r, 3),
        "focal_px": round(result.camera.focal_px, 2), "k1": round(result.camera.k1, 5),
        "width": result.camera.width, "height": result.camera.height,
        "hfov_deg": round(result.camera.hfov_deg, 2),
        "n_pairs": int(result.n_pairs), "n_inliers": int(result.n_inliers),
        "rms_px": round(float(result.rms_px), 2),
        "median_error_deg": round(after.get("median", float("nan")), 4),
        "source": Path(recording).name,
        "calibrated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(json.dumps(saved, indent=2) + "\n")
    h0, t0, r0 = initial.angles
    print(f"phone compass: heading {h0:.1f}, tilt {t0:.1f}, roll {r0:.1f}, fov {initial.hfov_deg:.1f}")
    print(f"calibrated:    heading {h:.2f}, tilt {t:.2f}, roll {r:.2f}, fov {result.camera.hfov_deg:.2f}")
    print(f"angle error on {after['n']} matched sightings: median {before['median']:.2f} deg "
          f"-> {after['median']:.3f} deg (95% under {after['p95']:.3f} deg)")
    print(f"wrote {out}")
    return saved


def fit_rssi(recording, site_path=None, out=RSSI_MODEL_PATH) -> dict:
    site = load_site(site_path)
    adsb = site.sensor("adsb")
    if adsb is None:
        raise SystemExit("no adsb sensor in the site config")
    receiver = site.sensor_enu(adsb)
    rng, rssi, ids = [], [], []
    for d in load_sorted(recording):
        # only our own receiver: public-feed signal strengths come from someone else's
        if d.get("sensor_type") == "adsb" and d.get("rssi_dbfs") is not None \
                and not str(d.get("sensor_id", "")).startswith("net-"):
            enu = site.frame.to_enu(d["lat"], d["lon"], d.get("alt_geom_m", d.get("alt_m", 0.0)))
            rng.append(float(np.linalg.norm(enu - receiver)))
            rssi.append(d["rssi_dbfs"])
            ids.append(d.get("id_hint"))
    if not rssi:
        raise SystemExit("no signal strengths from our own receiver in this recording")
    model = RssiModel.fit(rng, rssi, ids)
    saved = {"a_dbfs_at_1km": round(model.a_dbfs_at_1km, 3), "sigma_db": round(model.sigma_db, 3),
             "tau_db": round(model.tau_db, 3), "slope_db_per_decade": model.slope_db_per_decade}
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(json.dumps(saved, indent=2) + "\n")
    print(f"{len(rssi)} messages from {len(set(ids))} aircraft")
    print(f"signal at 1 km: {saved['a_dbfs_at_1km']} dBFS, message noise {saved['sigma_db']} dB, "
          f"aircraft-to-aircraft spread {saved['tau_db']} dB")
    print(f"wrote {out}")
    return saved


def main(argv=None):
    ap = argparse.ArgumentParser(description="Calibrate Tessera's sensors from a recording")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, helptext in (("calibrate-camera", "solve the camera's true aim and lens"),
                           ("fit-rssi", "learn our receiver's signal strength vs distance")):
        p = sub.add_parser(name, help=helptext)
        p.add_argument("recording", help=".jsonl or .jsonl.gz with ADS-B (and camera) messages")
        p.add_argument("--site", help="site config (default config/site.json)")
        p.add_argument("--out", help="where to write the result")
        if name == "calibrate-camera":
            p.add_argument("--camera", help="which camera (sensor id) when there is more than one")
    args = ap.parse_args(argv)
    if args.cmd == "calibrate-camera":
        calibrate_camera(args.recording, args.site, args.out, args.camera)
    else:
        fit_rssi(args.recording, args.site, args.out or RSSI_MODEL_PATH)


if __name__ == "__main__":
    main()
