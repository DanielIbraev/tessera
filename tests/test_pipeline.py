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


def test_sensor_health_and_track_history():
    p = Pipeline(site())
    for t in range(40):  # one message a second from a public feed
        p.ingest(det(t, 42.0990 + 0.00036 * t, -72.5580, 200.0, "abc123"))
        p.tick()
    snap = p.snapshot()
    sensors = {s["id"]: s for s in snap["sensors"]}
    assert sensors["adsb-1"]["status"] == "not_seen"  # the site's own receiver is silent
    feed = sensors["net-test"]
    assert feed["status"] == "live" and feed["count"] == 40
    assert 0.8 <= feed["rate"] <= 1.2 and len(feed["rate_history"]) == 60
    p.tick(p.now + 30)  # half a minute of silence
    assert {s["id"]: s for s in p.snapshot()["sensors"]}["net-test"]["status"] == "stale"

    tid = snap["tracks"][0]["id"]
    h = p.track_history(tid)
    assert 10 <= len(h["altitude"]) <= 25 and h["trust"]  # one sample every 2 s
    assert p.track_history("nope") is None


def test_range_bearing_and_zones():
    p = Pipeline(site())
    for t in range(8):  # parked over the field, north-east of the origin
        p.ingest(det(t, 42.1020, -72.5580, 200.0, "abc123", gs_mps=0.0))
    p.tick()
    tr = p.snapshot()["tracks"][0]
    assert tr["zones"] == ["Field"]
    assert 150 < tr["range_m"] < 350 and 20 < tr["bearing_deg"] < 60
    assert all("points" in r for r in tr["threat"]["reasons"])


def test_observed_coverage_by_direction():
    from server.pipeline import SensorStats
    st = SensorStats("adsb", en=(100.0, 0.0))
    st.note_position(100.0, 5000.0)    # 5 km due north of the sensor
    st.note_position(100.0, 3000.0)    # nearer, same direction: keeps the farthest
    st.note_position(-1900.0, 0.0)     # 2 km due west
    assert st.reach_m[0] == 5000.0
    assert st.reach_m[27] == 2000.0    # the 270-280 degree slice
    assert sum(1 for r in st.reach_m if r) == 2
