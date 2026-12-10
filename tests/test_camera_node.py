import json

import pytest

from nodes.camera.detect import (DEFAULT_CONFIG, camera_model_from_config,
                                 epoch_ms_from_sensor_timestamp, frame_message, load_config)
from server.common.bus import detection_topic
from server.trust.camera import CameraModel

W, H = 1280, 960
TS = 1_765_000_000_123


@pytest.fixture
def cam():
    # Pointing east (heading 90), 30 degrees above the horizon, level.
    return CameraModel.from_angles(90, 30, 0, width=W, height=H, hfov_deg=66)


def box_centered_at(u, v, size=40):
    return (u - size / 2, v - size / 2, size, size)


def test_box_in_the_middle_points_where_the_camera_points(cam):
    dets = [{"label": "airplane", "confidence": 0.8, "box": box_centered_at(W / 2, H / 2)}]
    msg = frame_message(dets, cam, "cam-1", TS, W, H)

    assert msg["sensor_id"] == "cam-1"
    assert msg["sensor_type"] == "camera"
    assert msg["ts"] == TS
    assert msg["kind"] == "bearings"
    assert (msg["width"], msg["height"]) == (W, H)
    assert detection_topic(msg) == "tessera/detections/camera"

    [d] = msg["detections"]
    assert (d["u_px"], d["v_px"]) == (640.0, 480.0)
    assert d["bearing_deg"] == pytest.approx(90.0, abs=1e-6)
    assert d["elevation_deg"] == pytest.approx(30.0, abs=1e-6)
    assert d["confidence"] == 0.8
    assert d["label"] == "airplane"
    assert set(d) == {"u_px", "v_px", "bearing_deg", "elevation_deg", "confidence", "label"}


def test_right_of_center_is_further_clockwise_and_up_is_higher(cam):
    dets = [{"label": "bird", "confidence": 0.9, "box": box_centered_at(900, 480)},
            {"label": "kite", "confidence": 0.9, "box": box_centered_at(640, 200)}]
    right, up = frame_message(dets, cam, "cam-1", TS, W, H)["detections"]
    assert right["bearing_deg"] > 90.0
    assert up["elevation_deg"] > 30.0
    assert up["bearing_deg"] == pytest.approx(90.0, abs=1e-6)


def test_empty_frame_is_still_a_message(cam):
    msg = frame_message([], cam, "cam-1", TS, W, H)
    assert msg == {"sensor_id": "cam-1", "sensor_type": "camera", "ts": TS, "kind": "bearings",
                   "width": W, "height": H, "detections": []}
    json.dumps(msg)  # plain JSON, ready to publish


def test_person_is_never_published(cam):
    dets = [{"label": "person", "confidence": 0.99, "box": box_centered_at(640, 480)}]
    assert frame_message(dets, cam, "cam-1", TS, W, H)["detections"] == []
    # Even if someone puts "person" on the allowlist by mistake.
    msg = frame_message(dets, cam, "cam-1", TS, W, H, labels=["airplane", "person"])
    assert msg["detections"] == []


def test_labels_off_the_allowlist_and_low_confidence_are_dropped(cam):
    dets = [{"label": "car", "confidence": 0.9, "box": box_centered_at(100, 100)},
            {"label": "airplane", "confidence": 0.39, "box": box_centered_at(200, 200)},
            {"label": "bird", "confidence": 0.4, "box": box_centered_at(300, 300)}]
    msg = frame_message(dets, cam, "cam-1", TS, W, H)
    assert [d["label"] for d in msg["detections"]] == ["bird"]  # 0.4 is exactly the bar
    stricter = frame_message(dets, cam, "cam-1", TS, W, H, min_confidence=0.5)
    assert stricter["detections"] == []


def test_frame_size_must_match_the_camera_model(cam):
    with pytest.raises(ValueError):
        frame_message([], cam, "cam-1", TS, 640, 480)


def test_example_config_loads_and_calibration_replaces_the_rough_angles(tmp_path):
    cfg = load_config(DEFAULT_CONFIG)
    assert "_note" not in cfg
    assert cfg["labels"] == ["airplane", "bird", "kite"]
    rough = camera_model_from_config(cfg)
    assert rough.hfov_deg == pytest.approx(cfg["hfov_deg"])

    cal = {"heading_deg": 93.5, "tilt_deg": 28.0, "roll_deg": 1.2, "focal_px": 1000.0,
           "k1": -0.02, "width": 1280, "height": 960}
    cal_path = tmp_path / "camera_calibration.json"
    cal_path.write_text(json.dumps(cal))
    calibrated = camera_model_from_config(load_config(DEFAULT_CONFIG, cal_path))
    heading, tilt, roll = calibrated.angles
    assert (heading, tilt, roll) == pytest.approx((93.5, 28.0, 1.2), abs=1e-9)
    assert calibrated.focal_px == 1000.0
    assert calibrated.k1 == -0.02


def test_calibration_file_missing_a_key_is_an_error(tmp_path):
    cal_path = tmp_path / "camera_calibration.json"
    cal_path.write_text(json.dumps({"heading_deg": 90.0}))
    with pytest.raises(ValueError):
        load_config(DEFAULT_CONFIG, cal_path)


def test_sensor_timestamp_to_epoch_ms():
    now_epoch_s = 1_765_000_000.5
    now_boot_ns = 3_600_000_000_000          # the Pi has been up an hour
    exposed_ns = now_boot_ns - 40_000_000     # frame exposed 40 ms ago
    assert epoch_ms_from_sensor_timestamp(exposed_ns, now_epoch_s, now_boot_ns) == 1_765_000_000_460
    # Nonsense (from the future, or very old) falls back to "now".
    assert epoch_ms_from_sensor_timestamp(now_boot_ns + 10**9, now_epoch_s, now_boot_ns) == 1_765_000_000_500
    assert epoch_ms_from_sensor_timestamp(0, now_epoch_s, now_boot_ns) == 1_765_000_000_500
