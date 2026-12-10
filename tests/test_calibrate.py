import numpy as np
import pytest

from server.trust.calibrate import (
    Frame, angular_errors, auto_calibrate, calibrate, coarse_align, interpolate_positions)
from server.trust.camera import CameraModel

W, H = 1280, 960


def make_points(cam, n, rng, max_range=8000):
    pts = []
    while len(pts) < n:
        uv = [rng.uniform(0, W), rng.uniform(0, H)]
        ray = cam.pixel_to_ray_enu(uv)[0]
        p = cam.position_enu + rng.uniform(1500, max_range) * ray
        if p[2] > 100:
            pts.append(p)
    return np.array(pts)


@pytest.fixture
def cameras():
    true = CameraModel.from_angles(200, 35, 1.5, width=W, height=H, hfov_deg=66, k1=-0.05)
    guess = CameraModel.from_angles(207, 32.5, 0, width=W, height=H, hfov_deg=68.6)
    return true, guess


def test_calibrate_recovers_pose_despite_outliers(cameras):
    true, guess = cameras
    rng = np.random.default_rng(1)
    pts = make_points(true, 200, rng)
    uv, _ = true.project(pts)
    uv += rng.normal(0, 2, uv.shape)
    uv[:20] += rng.uniform(-250, 250, (20, 2))  # 10% wrong pairings
    res = calibrate(uv, pts, guess, fit_k1=True)
    h, t, r = res.camera.angles
    assert abs(h - 200) < 0.1 and abs(t - 35) < 0.1 and abs(r - 1.5) < 0.2
    assert abs(res.camera.focal_px - true.focal_px) / true.focal_px < 0.01
    assert res.n_inliers >= 175
    err = angular_errors(res.camera, uv[20:], pts[20:])["total_deg"]
    assert np.median(err) < 0.2


def test_calibrate_works_pointing_straight_up():
    true = CameraModel.from_angles(40, 88, 5, width=W, height=H, hfov_deg=66)
    guess = CameraModel.from_angles(30, 84, 0, width=W, height=H, hfov_deg=66)
    rng = np.random.default_rng(2)
    pts = make_points(true, 80, rng)
    uv, _ = true.project(pts)
    res = calibrate(uv + rng.normal(0, 1, uv.shape), pts, guess, fit_focal=False)
    assert np.median(angular_errors(res.camera, uv, pts)["total_deg"]) < 0.05


def make_frames(true, rng, n_frames=300):
    """Each frame: 1-2 visible aircraft (detected), plus far aircraft and clutter."""
    frames = []
    for k in range(n_frames):
        near = make_points(true, int(rng.integers(1, 3)), rng)
        uv, _ = true.project(near)
        uv += rng.normal(0, 2, uv.shape)
        far = rng.uniform(-60000, 60000, (3, 3))
        far[:, 2] = rng.uniform(3000, 11000, 3)
        if rng.random() < 0.2:
            uv = np.vstack([uv, [rng.uniform(0, W), rng.uniform(0, H)]])
        frames.append(Frame(ts=float(k), detections_uv=uv, aircraft_enu=np.vstack([near, far])))
    return frames


def test_coarse_align_fixes_a_big_heading_error(cameras):
    true, _ = cameras
    bad = CameraModel.from_angles(215, 30, 0, width=W, height=H, hfov_deg=66)  # 15 deg off
    frames = make_frames(true, np.random.default_rng(3), 150)
    aligned, n = coarse_align(frames, bad)
    assert n > 50
    assert abs(aligned.angles[0] - 200) < 1.0 and abs(aligned.angles[1] - 35) < 1.0


def test_auto_calibrate_end_to_end(cameras):
    true, guess = cameras
    rng = np.random.default_rng(4)
    frames = make_frames(true, rng)
    res = auto_calibrate(frames, guess)
    test_pts = make_points(true, 100, rng)
    uv, _ = true.project(test_pts)
    before = np.median(angular_errors(guess, uv, test_pts)["total_deg"])
    after = np.median(angular_errors(res.camera, uv, test_pts)["total_deg"])
    assert before > 5 and after < 0.15
    assert res.rounds[0]["stage"] == "coarse_align"


def test_interpolate_positions():
    ts = [0.0, 1.0, 2.0]
    enu = [[0, 0, 0], [100, 0, 10], [200, 0, 20]]
    np.testing.assert_allclose(interpolate_positions(ts, enu, 1.5), [150, 0, 15])
    assert interpolate_positions(ts, enu, 2.5) is None
