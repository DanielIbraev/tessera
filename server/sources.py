"""Where detections come from: the simulator, a recording, or the live MQTT bus.

Every source yields detection messages in the format the sensors publish (see
CLAUDE.md), so the pipeline can't tell a simulated day from a real one.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from server.common.site import ROOT, Site
from server.trust.camera import CameraModel

CALIBRATION_PATH = ROOT / "config" / "camera_calibration.json"
RSSI_MODEL_PATH = ROOT / "config" / "rssi_model.json"


# ---- simulator ---------------------------------------------------------------------

def sim_detections(sim, site: Site, start_ms: int, camera_sensor_id: str = "cam-1") -> list[dict]:
    """Turn a simulated day into time-ordered detection messages."""
    frame = site.frame
    rng = np.random.default_rng(7)
    numbers = rng.permutation(np.arange(100, 1000))  # unique fake callsigns
    callsigns = {icao: f"TSR{numbers[i]}" for i, icao in enumerate(sim.tracks)}
    out = []
    for o in sim.adsb:
        lat, lon, alt = frame.to_geodetic(o.enu)
        # The simulator's altitudes are relative to campus; real feeds report them
        # above the ellipsoid. Shift both by the same amount so their difference
        # (which the altitude check uses) is unchanged.
        shift = float(alt) - float(o.enu[2])
        out.append({
            "sensor_id": "adsb-1", "sensor_type": "adsb", "kind": "position",
            "ts": start_ms + int(o.ts * 1000), "lat": float(lat), "lon": float(lon),
            "alt_m": round(float(alt), 1), "id_hint": o.icao, "confidence": 1.0,
            "callsign": callsigns[o.icao], "category": "A3", "source": "adsb_icao",
            "alt_baro_m": round(o.alt_baro_m + shift, 1), "alt_geom_m": round(o.alt_geom_m + shift, 1), "gs_mps": round(o.gs_mps, 2),
            "track_deg": round(o.track_deg, 2), "rssi_dbfs": round(o.rssi_dbfs, 1),
            "nic": o.nic, "nac_p": o.nac_p, "sil": o.sil})
    cam = sim.believed_camera  # the node only knows its phone-compass aim
    for f in sim.frames:
        dets = []
        if len(f.detections_uv):
            b, e = cam.pixel_to_bearing(f.detections_uv)
            for (u, v), bb, ee in zip(f.detections_uv, b, e):
                dets.append({"u_px": round(float(u), 1), "v_px": round(float(v), 1),
                             "bearing_deg": round(float(bb), 3), "elevation_deg": round(float(ee), 3),
                             "confidence": 0.7, "label": "airplane"})
        out.append({"sensor_id": camera_sensor_id, "sensor_type": "camera", "kind": "bearings",
                    "ts": start_ms + int(f.ts * 1000), "width": cam.width, "height": cam.height,
                    "detections": dets})
    out.sort(key=lambda d: d["ts"])
    return out


def sim_truth(sim) -> dict:
    """Which simulated aircraft were spoofs (for the console, never for the pipeline)."""
    return {icao: t.kind for icao, t in sim.tracks.items() if t.kind != "genuine"}


# ---- saved models ------------------------------------------------------------------

def camera_from_site(site: Site, calibration_path: Path = CALIBRATION_PATH):
    """(CameraModel, calibrated?) from the site's camera entry, replaced by the saved
    calibration when there is one."""
    s = site.sensor("camera")
    if s is None:
        return None, False
    pos = site.sensor_enu(s)
    if Path(calibration_path).exists():
        c = json.loads(Path(calibration_path).read_text())
        return CameraModel.from_angles(c["heading_deg"], c["tilt_deg"], c["roll_deg"],
                                       width=c["width"], height=c["height"], focal_px=c["focal_px"],
                                       k1=c.get("k1", 0.0), position_enu=pos), True
    return CameraModel.from_angles(s["heading_deg"], s["tilt_deg"], s.get("roll_deg", 0.0),
                                   width=s["width"], height=s["height"], hfov_deg=s["hfov_deg"],
                                   position_enu=pos), False


def extra_cameras_from_site(site: Site, config_dir: Path = ROOT / "config") -> dict:
    """Every camera after the first in the site config, as {sensor id: (model, calibrated?)}.
    These only find and triangulate objects. A camera's own calibration file,
    config/camera_calibration_<id>.json, replaces its compass values when it exists."""
    out = {}
    for s in [s for s in site.sensors if s.get("type") == "camera"][1:]:
        sid = s.get("id")
        if not sid:
            continue
        pos = site.sensor_enu(s)
        path = Path(config_dir) / f"camera_calibration_{sid}.json"
        if path.exists():
            c = json.loads(path.read_text())
            out[sid] = (CameraModel.from_angles(c["heading_deg"], c["tilt_deg"], c["roll_deg"],
                                                width=c["width"], height=c["height"], focal_px=c["focal_px"],
                                                k1=c.get("k1", 0.0), position_enu=pos), True)
        else:
            # Uncalibrated: still drawn on the map, but too rough to triangulate with.
            out[sid] = (CameraModel.from_angles(s["heading_deg"], s["tilt_deg"], s.get("roll_deg", 0.0),
                                                width=s["width"], height=s["height"], hfov_deg=s["hfov_deg"],
                                                position_enu=pos), False)
    return out


def load_rssi_model(path: Path = RSSI_MODEL_PATH):
    from server.trust.evidence import RssiModel
    if Path(path).exists():
        return RssiModel(**json.loads(Path(path).read_text()))
    return None
