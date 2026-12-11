"""Camera node: run object detection on the Raspberry Pi AI Camera and publish bearings.

    python -m nodes.camera.detect --config nodes/camera/camera.json
    python -m nodes.camera.detect --config nodes/camera/camera.json \\
        --calibration config/camera_calibration.json          # after calibrating
    python -m nodes.camera.detect --config nodes/camera/camera.json --no-mqtt   # just print

The AI Camera (Sony IMX500 sensor) runs the neural network on the sensor chip itself and
hands the Pi a short list of boxes with a label and a score. The Pi never has to look at
the picture. For each box we take its center pixel, turn it into a compass bearing and
an elevation angle with the pinhole camera model (server/trust/camera.py), and publish
one message per processed frame on tessera/detections/camera:

  {"sensor_id": "cam-1", "sensor_type": "camera", "ts": <epoch ms>, "kind": "bearings",
   "width": 1280, "height": 960,
   "detections": [{"u_px": 652.0, "v_px": 431.5, "bearing_deg": 91.2,
                   "elevation_deg": 32.4, "confidence": 0.71, "label": "airplane"}]}

A frame with no detections is still published, with "detections": []. That is evidence
too: the camera looked in that direction and saw nothing.

Sky motion detection (motion.py, on unless the config turns it off) adds dots that move
steadily against the sky, labelled "motion": small drones and distant aircraft that are
too few pixels for the detector. Each frame it reads a small grey 320 x 240 copy of the
picture into memory, compares it with the last ones and keeps only the centres of the
moving dots. A dot inside one of the detector's boxes is left out, so nothing is
counted twice.

Privacy rules (from the project):
  - Images are never saved or transmitted. Without motion detection we only ask
    Picamera2 for metadata (the detection results). With it, the small grey frame is
    read into memory, compared and overwritten by the next one; only dot centres leave
    the function. Everything below a few degrees of elevation (where people, buildings
    and windows are) is masked out before any comparison, and big blobs are ignored.
  - Only labels on the allowlist are published (default airplane, bird, kite: small
    drones are often classified as one of these, plus motion). "person" is always
    dropped, even if someone adds it to the allowlist.
  - No microphone is used.

The hardware part (class ImxDetector) imports picamera2 only when it is created, so this
module imports fine on a laptop, and the pure parts are tested in
tests/test_camera_node.py.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np

from server.trust.camera import CameraModel

DEFAULT_CONFIG = Path(__file__).with_name("camera.example.json")

# The SSD MobileNet v2 FPN-Lite 320x320 model that "sudo apt install imx500-all" puts on
# the Pi. "_pp" means post-processing (decoding boxes, non-max suppression) happens on
# the sensor, so the Pi gets finished boxes. Path from the Raspberry Pi AI Camera docs:
# https://www.raspberrypi.com/documentation/accessories/ai-camera.html
DEFAULT_MODEL = "/usr/share/imx500-models/imx500_network_ssd_mobilenetv2_fpnlite_320x320_pp.rpk"

DEFAULT_LABELS = ("airplane", "bird", "kite")
MOTION_LABEL = "motion"         # a dot found by sky motion detection (motion.py)
MOTION_CONFIDENCE = 0.5
SMALL_SIZE = (320, 240)         # the grey frame motion detection looks at (4:3, like main)
NEVER_PUBLISH = {"person"}  # privacy: dropped even if it is put on the allowlist
DEFAULT_MIN_CONFIDENCE = 0.4
DEFAULT_MAX_FPS = 2.0

# What a calibration file (written by the server's calibration tool) replaces.
CALIBRATION_KEYS = ("heading_deg", "tilt_deg", "roll_deg", "focal_px", "k1", "width", "height")

# COCO class names in the order the SSD MobileNet model numbers them. "-" marks ids
# COCO left unused. The model file usually doesn't carry its labels, so the official
# demo reads this same list from assets/coco_labels.txt in
# https://github.com/raspberrypi/picamera2-examples (examples/imx500/assets).
COCO_LABELS = [
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat",
    "traffic light", "fire hydrant", "-", "stop sign", "parking meter", "bench", "bird",
    "cat", "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe", "-",
    "backpack", "umbrella", "-", "-", "handbag", "tie", "suitcase", "frisbee", "skis",
    "snowboard", "sports ball", "kite", "baseball bat", "baseball glove", "skateboard",
    "surfboard", "tennis racket", "bottle", "-", "wine glass", "cup", "fork", "knife",
    "spoon", "bowl", "banana", "apple", "sandwich", "orange", "broccoli", "carrot",
    "hot dog", "pizza", "donut", "cake", "chair", "couch", "potted plant", "bed", "-",
    "dining table", "-", "-", "toilet", "-", "tv", "laptop", "mouse", "remote", "keyboard",
    "cell phone", "microwave", "oven", "toaster", "sink", "refrigerator", "-", "book",
    "clock", "vase", "scissors", "teddy bear", "hair drier", "toothbrush",
]


# ---- configuration ------------------------------------------------------------------

def load_config(config_path, calibration_path=None) -> dict:
    """Read the camera config. If a calibration file is given, its angles, focal length,
    lens distortion and image size replace the rough values in the config."""
    with open(config_path, encoding="utf-8") as f:
        cfg = json.load(f)
    cfg = {key: value for key, value in cfg.items() if not key.startswith("_")}  # drop notes
    if calibration_path:
        with open(calibration_path, encoding="utf-8") as f:
            cal = json.load(f)
        missing = [key for key in CALIBRATION_KEYS if key not in cal]
        if missing:
            raise ValueError(f"{calibration_path} is missing {', '.join(missing)}")
        for key in CALIBRATION_KEYS:
            cfg[key] = cal[key]
    return cfg


def camera_model_from_config(cfg: dict) -> CameraModel:
    """Build the pinhole model. A calibrated focal_px wins over the spec-sheet hfov_deg."""
    return CameraModel.from_angles(
        cfg["heading_deg"], cfg["tilt_deg"], cfg.get("roll_deg", 0.0),
        width=cfg["width"], height=cfg["height"],
        hfov_deg=cfg.get("hfov_deg"), focal_px=cfg.get("focal_px"),
        k1=cfg.get("k1", 0.0),
    )


# ---- the pure part: detections -> one message ----------------------------------------

def frame_message(detections: list[dict], camera_model: CameraModel, sensor_id: str,
                  ts_ms: int, width: int, height: int, *,
                  labels=DEFAULT_LABELS, min_confidence: float = DEFAULT_MIN_CONFIDENCE) -> dict:
    """Turn one frame's detections into the message we publish.

    Each detection is {"label": str, "confidence": float, "box": (x, y, w, h)}, with the
    box in pixels of the same width x height frame the camera model describes. Boxes with
    a label outside the allowlist, or below min_confidence, are dropped. The message is
    returned even when nothing is left.
    """
    if (width, height) != (camera_model.width, camera_model.height):
        raise ValueError(f"frame is {width}x{height} but the camera model is "
                         f"{camera_model.width}x{camera_model.height}")
    allowed = set(labels) - NEVER_PUBLISH
    kept = [d for d in detections
            if d["label"] in allowed and d["confidence"] >= min_confidence]

    out = []
    if kept:
        # The center of each box: x + half the width, y + half the height.
        centers = np.array([[d["box"][0] + d["box"][2] / 2.0, d["box"][1] + d["box"][3] / 2.0]
                            for d in kept], dtype=float)
        bearings, elevations = camera_model.pixel_to_bearing(centers)
        for d, (u, v), bearing, elevation in zip(kept, centers, bearings, elevations):
            out.append({
                "u_px": round(float(u), 1),
                "v_px": round(float(v), 1),
                "bearing_deg": round(float(bearing), 3),
                "elevation_deg": round(float(elevation), 3),
                "confidence": round(float(d["confidence"]), 3),
                "label": d["label"],
            })
    return {
        "sensor_id": sensor_id,
        "sensor_type": "camera",
        "ts": int(ts_ms),
        "kind": "bearings",
        "width": int(width),
        "height": int(height),
        "detections": out,
    }


def epoch_ms_from_sensor_timestamp(sensor_ns: int, now_epoch_s: float, now_boot_ns: int) -> int:
    """When was the frame taken, in UTC epoch milliseconds?

    libcamera stamps every frame with SensorTimestamp: nanoseconds since the Pi booted
    (CLOCK_BOOTTIME) when the exposure started. We measure how long ago that was on the
    same clock and subtract it from the wall clock. If the answer looks wrong (negative,
    or more than 2 s old), we fall back to "now", which is off by at most a frame or two.
    """
    age_s = (now_boot_ns - sensor_ns) / 1e9
    if not 0.0 <= age_s < 2.0:
        age_s = 0.0
    return int(round((now_epoch_s - age_s) * 1000))


def motion_detections(dots: list[dict], model_detections: list[dict], small_size, width: int,
                      height: int, margin_px: float = 6.0) -> list[dict]:
    """Moving dots (small-frame pixels, from SkyMotion.update) -> detections in the
    detector's format. A dot inside one of the detector's boxes (plus a few pixels) is
    the same object, so it's dropped rather than counted twice."""
    from nodes.camera.motion import to_main_pixels

    sw, sh = small_size
    out = []
    for dot in dots:
        u, v = to_main_pixels(dot["u"], dot["v"], sw, sh, width, height)
        inside = any(b["box"][0] - margin_px <= u <= b["box"][0] + b["box"][2] + margin_px and
                     b["box"][1] - margin_px <= v <= b["box"][1] + b["box"][3] + margin_px
                     for b in model_detections)
        if inside:
            continue
        side = max(width / sw, np.sqrt(dot["area"]) * width / sw)  # a box around the dot
        out.append({"label": MOTION_LABEL, "confidence": MOTION_CONFIDENCE,
                    "box": (u - side / 2, v - side / 2, side, side)})
    return out


# ---- the hardware part ---------------------------------------------------------------

class ImxDetector:
    """Everything that touches the AI Camera.

    Follows the official example examples/imx500/imx500_object_detection_demo.py in
    https://github.com/raspberrypi/picamera2-examples (it lived in
    raspberrypi/picamera2/examples/imx500 until September 2026), plus the Raspberry Pi
    AI Camera docs. Steps, in the order the example does them:
      1. IMX500(model) loads the network. It must be created before Picamera2.
      2. Picamera2(imx500.camera_num) opens that camera.
      3. Each frame, picam2.capture_metadata() gives the network output, and
         imx500.get_outputs(metadata, add_batch=True) splits it into boxes, scores and
         classes. SSD boxes are (y0, x0, y1, x1), each from 0 to 1.
      4. imx500.convert_inference_coords(box, metadata, picam2) maps a box into pixels of
         the "main" stream, as (x, y, w, h). It accounts for the sensor crop and scaling.
    """

    def __init__(self, model_path: str, width: int, height: int,
                 min_score: float = 0.0, buffer_count: int = 12, small_size=None):
        # Imported here, not at the top, so a laptop without picamera2 can still import
        # this file and run the tests.
        from picamera2 import Picamera2
        from picamera2.devices import IMX500
        from picamera2.devices.imx500 import NetworkIntrinsics

        self.min_score = min_score

        # 1. Load the network onto the sensor (must come before Picamera2()).
        self.imx500 = IMX500(model_path)
        intrinsics = self.imx500.network_intrinsics
        if not intrinsics:
            intrinsics = NetworkIntrinsics()
            intrinsics.task = "object detection"
        elif intrinsics.task != "object detection":
            raise RuntimeError(f"{model_path} is not an object detection network")
        if intrinsics.postprocess:
            # e.g. nanodet: the Pi would have to decode raw outputs. Tessera only uses
            # models whose boxes come out finished ("_pp" in the file name).
            raise RuntimeError(f"{model_path} needs '{intrinsics.postprocess}' "
                               "post-processing on the Pi; use an on-sensor (_pp) model")
        if intrinsics.labels is None:
            intrinsics.labels = COCO_LABELS
        intrinsics.update_with_defaults()
        self.intrinsics = intrinsics

        labels = intrinsics.labels
        if intrinsics.ignore_dash_labels:
            labels = [label for label in labels if label and label != "-"]
        self.labels = labels

        # 2. Open the camera. We ask for a main stream of width x height so box pixels
        # land in the same frame as our camera model. We never read its pixels.
        # With motion detection on, a second, small "lores" stream: grey levels (the Y
        # plane of YUV420) of the whole picture at 320 x 240, for SkyMotion.
        self.picam2 = Picamera2(self.imx500.camera_num)
        self.small_size = tuple(small_size) if small_size else None
        extra = {"lores": {"size": self.small_size, "format": "YUV420"}} if self.small_size else {}
        config = self.picam2.create_preview_configuration(
            main={"size": (int(width), int(height))}, **extra,
            controls={"FrameRate": intrinsics.inference_rate},
            buffer_count=buffer_count,
        )
        self.imx500.show_network_fw_progress_bar()  # first load can take minutes
        self.picam2.start(config, show_preview=False)
        if intrinsics.preserve_aspect_ratio:
            self.imx500.set_auto_aspect_ratio()

        # Picamera2 may adjust the size slightly; report what we really got.
        self.width, self.height = self.picam2.camera_configuration()["main"]["size"]

    def read(self) -> tuple[int, list[dict] | None, np.ndarray | None]:
        """Wait for the next frame. Returns (ts_ms, detections, grey), where detections
        is None if that frame carried no network output (for example while the network
        is loading), and grey is the small grey frame, or None without motion detection."""
        grey = None
        if self.small_size:
            # One request gives the metadata and the small frame of the same moment.
            request = self.picam2.capture_request()
            try:
                metadata = request.get_metadata()
                sw, sh = self.small_size
                grey = request.make_array("lores")[:sh, :sw].copy()  # Y plane only
            finally:
                request.release()  # hand the buffer back; the next frame overwrites it
        else:
            # 3. Metadata only: the detection results, never the picture.
            metadata = self.picam2.capture_metadata()
        sensor_ns = metadata.get("SensorTimestamp")
        if sensor_ns is not None:
            ts_ms = epoch_ms_from_sensor_timestamp(
                sensor_ns, time.time(), time.clock_gettime_ns(time.CLOCK_BOOTTIME))
        else:
            ts_ms = int(round(time.time() * 1000))

        outputs = self.imx500.get_outputs(metadata, add_batch=True)
        if outputs is None:
            return ts_ms, None, grey
        boxes, scores, classes = outputs[0][0], outputs[1][0], outputs[2][0]
        if self.intrinsics.bbox_normalization:
            _, input_h = self.imx500.get_input_size()
            boxes = boxes / input_h
        if self.intrinsics.bbox_order == "xy":
            boxes = boxes[:, [1, 0, 3, 2]]  # reorder to (y0, x0, y1, x1)

        detections = []
        for box, score, category in zip(boxes, scores, classes):
            if score < self.min_score:
                continue  # skip hopeless boxes before the (slower) coordinate conversion
            index = int(category)
            label = self.labels[index] if 0 <= index < len(self.labels) else "unknown"
            # 4. Normalized sensor box -> (x, y, w, h) in main-stream pixels.
            x, y, w, h = self.imx500.convert_inference_coords(box, metadata, self.picam2)
            detections.append({"label": label, "confidence": float(score),
                               "box": (float(x), float(y), float(w), float(h))})
        return ts_ms, detections, grey

    def close(self):
        self.picam2.stop()
        self.picam2.close()


# ---- the loop ------------------------------------------------------------------------

def connect_with_retry(client_id: str, wait_s: float = 5.0):
    """Connect to the MQTT broker, trying again every few seconds until it answers.
    Once connected, paho reconnects by itself if the connection drops."""
    from server.common.bus import connect

    while True:
        try:
            return connect(client_id)
        except OSError as exc:
            print(f"MQTT broker not reachable ({exc}); retrying in {wait_s:.0f} s", flush=True)
            time.sleep(wait_s)


def main(argv=None):
    ap = argparse.ArgumentParser(description="AI Camera detections -> bearings on MQTT")
    ap.add_argument("--config", default=str(DEFAULT_CONFIG), help="camera config JSON")
    ap.add_argument("--calibration", help="calibration JSON from the server's calibration tool")
    ap.add_argument("--model", help="network .rpk file (overrides the config)")
    ap.add_argument("--no-mqtt", action="store_true", help="print messages instead")
    args = ap.parse_args(argv)

    cfg = load_config(args.config, args.calibration)
    camera = camera_model_from_config(cfg)
    sensor_id = cfg.get("sensor_id", "cam-1")
    labels = cfg.get("labels", list(DEFAULT_LABELS))
    min_confidence = float(cfg.get("min_confidence", DEFAULT_MIN_CONFIDENCE))
    max_fps = float(cfg.get("max_fps", DEFAULT_MAX_FPS))
    model_path = args.model or cfg.get("model", DEFAULT_MODEL)
    motion_cfg = cfg.get("motion", {})
    sky_motion = None
    if motion_cfg.get("enabled", True):
        from nodes.camera.motion import MotionConfig, SkyMotion, sky_mask_for
        mask = sky_mask_for(camera, *SMALL_SIZE, motion_cfg.get("min_elevation_deg", 4.0))
        tuning = {k: v for k, v in motion_cfg.items() if k in MotionConfig.__dataclass_fields__}
        sky_motion = SkyMotion(mask, MotionConfig(**tuning))
        labels = [*labels, MOTION_LABEL]
        print(f"{sensor_id}: sky motion detection on, {mask.mean():.0%} of the picture is sky "
              f"above {motion_cfg.get('min_elevation_deg', 4.0)}°", flush=True)
    print(f"{sensor_id}: {camera.describe()}, labels {labels}, "
          f"min confidence {min_confidence}, at most {max_fps:g} frames/s", flush=True)

    from server.common.bus import detection_topic, publish

    client = detector = None
    min_gap_s = 1.0 / max_fps
    last_sent = 0.0
    frames = 0
    try:
        if not args.no_mqtt:
            client = connect_with_retry(f"tessera-{sensor_id}")
        detector = ImxDetector(model_path, camera.width, camera.height, min_score=min_confidence,
                               small_size=SMALL_SIZE if sky_motion else None)
        if (detector.width, detector.height) != (camera.width, camera.height):
            raise SystemExit(f"camera gave {detector.width}x{detector.height}, config says "
                             f"{camera.width}x{camera.height}; use a size the camera supports")

        while True:
            # Rate limit: wait until we're allowed to send again, then use the next frame.
            wait = last_sent + min_gap_s - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            ts_ms, detections, grey = detector.read()
            if detections is None:
                continue  # no network output on this frame: we can't say what was seen
            last_sent = time.monotonic()
            if sky_motion is not None and grey is not None:
                dots = sky_motion.update(grey)
                del grey  # nothing keeps the picture
                kept = [d for d in detections if d["confidence"] >= min_confidence]
                detections = detections + motion_detections(dots, kept, SMALL_SIZE,
                                                            camera.width, camera.height)
            msg = frame_message(detections, camera, sensor_id, ts_ms, camera.width,
                                camera.height, labels=labels, min_confidence=min_confidence)
            if client is not None:
                publish(client, detection_topic(msg), msg)
            else:
                print(json.dumps(msg), flush=True)
            frames += 1
            if frames % 120 == 1 and client is not None:
                print(f"frame {frames}: {len(msg['detections'])} detections", flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        if detector is not None:
            detector.close()
        if client is not None:
            client.loop_stop()
            client.disconnect()
        print(f"stopped after {frames} frames")


if __name__ == "__main__":
    main()
