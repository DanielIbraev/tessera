import numpy as np

from server.common.site import Geofence, Site
from server.pipeline import Pipeline


def site():
    fence = Geofence("Field", [[42.1010, -72.5600], [42.1010, -72.5560],
                               [42.1030, -72.5560], [42.1030, -72.5600]])
    return Site(origin=(42.10, -72.56, 60.0),
                sensors=[{"id": "adsb-1", "type": "adsb", "lat": 42.10, "lon": -72.56, "alt_m": 70}],
                geofences=[fence])


def det(t, lat, lon, alt, icao, **extra):
    return {"sensor_id": "net-test", "sensor_type": "adsb", "kind": "position",
            "ts": int(1_800_000_000_000 + t * 1000), "lat": lat, "lon": lon, "alt_m": alt,
            "id_hint": icao, "callsign": "TEST1", "gs_mps": 40.0, "track_deg": 0.0, **extra}


def test_pipeline_builds_tracks_and_geofence_alert():
    p = Pipeline(site())
    for t in range(20):  # flies north through the field, about 40 m/s
        p.ingest(det(t, 42.0990 + 0.00036 * t, -72.5580, 200.0, "abc123"))
        p.tick()
    snap = p.snapshot()
    assert snap["stats"]["tracks"] == 1
    tr = snap["tracks"][0]
    assert tr["callsign"] == "TEST1" and tr["icao"] == "abc123"
    assert abs(tr["heading_deg"]) < 5 or abs(tr["heading_deg"] - 360) < 5
    assert 30 < tr["speed_mps"] < 50
    assert len(tr["trail"]) >= 5
    assert tr["trust"] is not None and tr["trust"]["p_genuine"] > 0.5
    assert tr["threat"]["score"] > 0
    kinds = [a["kind"] for a in snap["alerts"]]
    assert kinds.count("geofence") == 1
    assert "TEST1 entered Field" in [a["message"] for a in snap["alerts"]]


def test_pipeline_without_signal_model_still_scores_trust():
    p = Pipeline(site(), rssi_model=None)
    for t in range(10):
        p.ingest(det(t, 42.0 + 0.0003 * t, -72.6, 3000.0, "def456", rssi_dbfs=-20.0))
    p.tick()
    snap = p.snapshot()
    assert snap["stats"]["signal_check"] is False
    assert "signal_strength" not in snap["tracks"][0]["trust"]["why"]


def test_empty_camera_frame_is_accepted():
    p = Pipeline(site())
    p.ingest({"sensor_id": "cam-1", "sensor_type": "camera", "kind": "bearings",
              "ts": 1_800_000_000_000, "width": 1280, "height": 960, "detections": []})
    p.tick()
    assert p.snapshot()["stats"]["messages"]["camera"] == 1
    assert np.isfinite(p.now)
