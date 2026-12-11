"""Two cameras' lines of sight -> a position (server/fusion/triangulate.py and pipeline)."""

import numpy as np
import pytest

from server.common.site import Site
from server.fusion.triangulate import closest_points, triangulate
from server.pipeline import Pipeline
from server.trust.camera import CameraModel

CAM1 = np.array([0.0, 0.0, 10.0])
CAM2 = np.array([400.0, 0.0, 10.0])


def unit(v):
    v = np.asarray(v, float)
    return v / np.linalg.norm(v)


def turn(v, deg, axis=(0, 0, 1)):
    """Rotate v by deg about axis (Rodrigues), to make a line slightly wrong."""
    k = unit(axis)
    a = np.radians(deg)
    return v * np.cos(a) + np.cross(k, v) * np.sin(a) + k * (k @ v) * (1 - np.cos(a))


def test_exact_lines_meet_at_the_object():
    obj = np.array([200.0, 300.0, 80.0])
    fix = triangulate(CAM1, obj - CAM1, CAM2, obj - CAM2)
    assert fix is not None
    np.testing.assert_allclose(fix.point, obj, atol=1e-6)
    assert fix.miss_m == pytest.approx(0, abs=1e-6)
    assert fix.range_m[0] == pytest.approx(np.linalg.norm(obj - CAM1))


def test_closest_points_of_two_skew_lines():
    t, s = closest_points(np.zeros(3), np.array([1.0, 0, 0]), np.array([0, 1.0, 5.0]), np.array([0, 0, 1.0]))
    assert (t, s) == pytest.approx((0.0, -5.0))
    assert closest_points(np.zeros(3), np.array([1.0, 0, 0]), np.ones(3), np.array([1.0, 0, 0])) is None


def test_slightly_wrong_lines_still_give_a_close_point():
    obj = np.array([150.0, 600.0, 120.0])
    d1 = turn(unit(obj - CAM1), 0.3)
    d2 = turn(unit(obj - CAM2), -0.2, axis=(1, 0, 0))
    fix = triangulate(CAM1, d1, CAM2, d2)
    assert fix is not None and fix.miss_m < 10
    assert np.linalg.norm(fix.point - obj) < 6  # a few metres at 600 m


def test_lines_that_dont_agree_are_rejected():
    obj = np.array([200.0, 300.0, 80.0])
    other = np.array([-300.0, 900.0, 300.0])
    assert triangulate(CAM1, obj - CAM1, CAM2, other - CAM2) is None        # two different things
    assert triangulate(CAM1, obj - CAM1, CAM2, -(obj - CAM2)) is None       # behind camera 2
    far = np.array([200.0, 20000.0, 500.0])                                  # nearly parallel
    assert triangulate(CAM1, far - CAM1, CAM2, far - CAM2) is None


def two_camera_site():
    return Site(origin=(42.10, -72.56, 60.0),
                sensors=[{"id": "cam-1", "type": "camera", "lat": 42.10, "lon": -72.56, "alt_m": 70},
                         {"id": "cam-2", "type": "camera", "lat": 42.10, "lon": -72.5552, "alt_m": 70}],
                geofences=[])


def frame(cam, sid, t, points):
    uv, ok = cam.project(np.atleast_2d(points))
    dets = [{"u_px": float(u), "v_px": float(v), "bearing_deg": 0.0, "elevation_deg": 0.0,
             "confidence": 0.5, "label": "motion"} for (u, v), good in zip(uv, ok) if good]
    return {"sensor_id": sid, "sensor_type": "camera", "kind": "bearings",
            "ts": int(1_800_000_000_000 + t * 1000), "width": cam.width, "height": cam.height,
            "detections": dets}


def test_a_drone_with_no_id_seen_by_two_cameras_becomes_a_track():
    s = two_camera_site()
    p1, p2 = s.sensor_enu(s.sensors[0]), s.sensor_enu(s.sensors[1])
    cam1 = CameraModel.from_angles(15.0, 20.0, 0.0, width=1280, height=960, hfov_deg=66.0, position_enu=p1)
    cam2 = CameraModel.from_angles(-25.0, 20.0, 0.0, width=1280, height=960, hfov_deg=66.0, position_enu=p2)
    p = Pipeline(s, camera=cam1, camera_calibrated=True, extra_cameras={"cam-2": (cam2, True)})
    heard = []
    real = p.trust.observe_camera
    p.trust.observe_camera = lambda ts, uv: (heard.append(ts), real(ts, uv))
    truth = []
    for k in range(20):  # a drone 500 m out, 120 m up, drifting east at 6 m/s
        t = k * 0.5
        drone = np.array([100.0 + 6 * t, 500.0, 120.0])
        truth.append(drone)
        p.ingest(frame(cam1, "cam-1", t, drone))
        p.ingest(frame(cam2, "cam-2", t + 0.1, drone))
        p.tick()
    snap = p.snapshot()
    assert len(snap["tracks"]) == 1
    tr = snap["tracks"][0]
    assert tr["icao"] is None and tr["sources"] == ["camera"]
    got = s.frame.to_enu(tr["lat"], tr["lon"], tr["alt_m"])
    assert np.linalg.norm(np.asarray(got) - truth[-1]) < 15
    # both cameras' lines are on the map, not just the last one to report
    assert {b["sensor_id"] for b in snap["bearings"]} == {"cam-1", "cam-2"}
    # and the trust layer only ever heard from its own camera
    assert len(heard) == 20


def test_an_uncalibrated_second_camera_does_not_triangulate():
    s = two_camera_site()
    p1, p2 = s.sensor_enu(s.sensors[0]), s.sensor_enu(s.sensors[1])
    cam1 = CameraModel.from_angles(15.0, 20.0, 0.0, width=1280, height=960, hfov_deg=66.0, position_enu=p1)
    cam2 = CameraModel.from_angles(-25.0, 20.0, 0.0, width=1280, height=960, hfov_deg=66.0, position_enu=p2)
    p = Pipeline(s, camera=cam1, camera_calibrated=True, extra_cameras={"cam-2": (cam2, False)})
    for k in range(20):
        drone = np.array([100.0 + 3 * k, 500.0, 120.0])
        p.ingest(frame(cam1, "cam-1", k * 0.5, drone))
        p.ingest(frame(cam2, "cam-2", k * 0.5 + 0.1, drone))
        p.tick()
    assert p.snapshot()["tracks"] == []
