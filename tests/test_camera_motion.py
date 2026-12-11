"""Sky motion detection (nodes/camera/motion.py) on made-up grey frames."""

import numpy as np
import pytest

from nodes.camera.detect import MOTION_LABEL, motion_detections
from nodes.camera.motion import MotionConfig, SkyMotion, connected_blobs, sky_mask_for, to_main_pixels
from server.trust.camera import CameraModel

H, W = 240, 320


def sky(rng, brightness=150.0):
    """A plain sky: a gentle top-to-bottom gradient plus sensor noise."""
    base = brightness + np.linspace(-10, 10, H)[:, None] * np.ones((1, W))
    return np.clip(base + rng.normal(0, 2.0, (H, W)), 0, 255).astype(np.uint8)


def with_dot(frame, u, v, size=2, delta=-45):
    f = frame.astype(np.int16)
    f[int(v):int(v) + size, int(u):int(u) + size] += delta  # a dark dot against the sky
    return np.clip(f, 0, 255).astype(np.uint8)


def run(motion, frames):
    return [motion.update(f) for f in frames]


def test_blobs_join_touching_pixels_including_diagonals():
    m = np.zeros((10, 10), bool)
    m[1, 1] = m[2, 2] = True          # diagonal neighbours: one blob
    m[7, 7] = m[7, 8] = m[8, 7] = True
    blobs = sorted(connected_blobs(m))
    assert [b[2] for b in blobs] == [2, 3]
    assert blobs[0][:2] == (1.5, 1.5)


def test_a_small_dot_moving_across_the_sky_is_found_after_three_frames():
    rng = np.random.default_rng(1)
    motion = SkyMotion(np.ones((H, W), bool))
    motion.update(sky(rng))  # first frame: background only
    out = run(motion, [with_dot(sky(rng), 100 + 4 * k, 80 + k) for k in range(5)])
    assert out[0] == [] and out[1] == []   # not yet: it has to persist
    assert len(out[2]) == 1 and len(out[4]) == 1
    dot = out[4][0]
    assert dot["u"] == pytest.approx(116.5, abs=0.6) and dot["v"] == pytest.approx(84.5, abs=0.6)


def test_noise_flicker_and_something_that_doesnt_move_are_ignored():
    rng = np.random.default_rng(2)
    motion = SkyMotion(np.ones((H, W), bool))
    motion.update(sky(rng))
    frames = []
    for k in range(8):
        f = with_dot(sky(rng), 200, 50, size=3)          # appears and stays put
        if k % 2:
            f = with_dot(f, 40, 40, size=1, delta=60)    # twinkles in place
        frames.append(f)
    assert all(out == [] for out in run(motion, frames))


def test_only_the_sky_is_looked_at():
    rng = np.random.default_rng(3)
    mask = np.ones((H, W), bool)
    mask[160:] = False                                  # below the horizon
    motion = SkyMotion(mask)
    motion.update(sky(rng))
    out = run(motion, [with_dot(sky(rng), 50 + 5 * k, 200) for k in range(5)])
    assert all(o == [] for o in out)


def test_big_blobs_and_whole_sky_changes_are_skipped():
    rng = np.random.default_rng(4)
    motion = SkyMotion(np.ones((H, W), bool))
    motion.update(sky(rng))
    big = run(motion, [with_dot(sky(rng), 60 + 5 * k, 60, size=12) for k in range(5)])
    assert all(o == [] for o in big)                    # 144 px: a bird at the lens, a cloud edge
    assert motion.update(sky(rng, brightness=90)) == []  # the sun went in
    assert motion.skipped == 1


def test_the_sky_mask_follows_the_camera_model():
    cam = CameraModel.from_angles(180.0, 20.0, 0.0, width=1280, height=960, hfov_deg=66.0)
    mask = sky_mask_for(cam, W, H, min_elevation_deg=4.0)
    assert mask[0].all()          # the top row looks well above the horizon
    assert not mask[-1].any()     # the bottom row is below 4° (tilted up 20°, ~25° half-height)


def test_dots_become_detections_in_main_pixels_without_double_counting():
    assert to_main_pixels(0, 0, W, H, 1280, 960) == (1.5, 1.5)
    dots = [{"u": 100.0, "v": 50.0, "area": 4, "frames": 3},
            {"u": 10.0, "v": 10.0, "area": 1, "frames": 3}]
    boxes = [{"label": "airplane", "confidence": 0.8, "box": (395.0, 190.0, 20.0, 20.0)}]
    out = motion_detections(dots, boxes, (W, H), 1280, 960)
    assert len(out) == 1 and out[0]["label"] == MOTION_LABEL   # the first is inside the box
    x, y, w, h = out[0]["box"]
    assert (x + w / 2, y + h / 2) == pytest.approx(to_main_pixels(10.0, 10.0, W, H, 1280, 960))


def test_tuning_comes_from_config_keys():
    cfg = MotionConfig(persist_frames=5)
    assert cfg.persist_frames == 5 and cfg.max_area == 40
