"""Bench test: listen to the sensors for a while and check every message they send.

    python -m server.bench_test                          # 60 s, broker on localhost
    python -m server.bench_test --seconds 120 --broker 100.101.102.103

Run it with the Pis on your desk, before anything goes up in a window or on a roof. It
subscribes to tessera/detections/#, checks each message against the message rules in
CLAUDE.md (check_detection below), and prints one line per sensor: how many messages,
how many per second, how many had problems, and PASS or FAIL. Sensors listed in
config/site.json (or site.example.json) that sent nothing are listed too, as FAIL.

A sensor passes when it sent at least one message and none of them had a problem. The
exit code is 0 when every sensor passes and 1 otherwise.

This script only listens to the broker. It never publishes anything.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
from collections import Counter
from dataclasses import dataclass, field

# Which kind of message each sensor type sends.
SENSOR_KINDS = {"adsb": "position", "camera": "bearings", "remoteid": "position", "acoustic": "sound"}

# A live message should be stamped within this many seconds of this computer's clock.
# ADS-B positions can be up to 10 s old when the bridge sends them; more than 30 s off
# means a clock is wrong (a Pi has no battery clock and needs the network to set it).
MAX_CLOCK_OFFSET_S = 30

# Meters above the ellipsoid. Airliners cruise below about 13 km, so anything above
# 25 km is almost surely feet sent as meters.
ALT_MIN_M, ALT_MAX_M = -500, 25_000

# Optional fields and their allowed range: name -> (lowest, highest, whole number?).
# None means no limit on that side.
ADSB_FIELDS = {
    "rssi_dbfs": (None, 0, False),      # dBFS: 0 is the loudest the stick can measure
    "alt_baro_m": (ALT_MIN_M, ALT_MAX_M, False),
    "alt_geom_m": (ALT_MIN_M, ALT_MAX_M, False),
    "gs_mps": (0, 400, False),          # 400 m/s is about 780 knots
    "track_deg": (0, 360, False),
    "vrate_mps": (None, None, False),
    "nic": (0, 11, True),
    "nac_p": (0, 11, True),
    "sil": (0, 3, True),
}
# Remote ID uses special values for "unknown" (speed 255, track 361, vertical speed 63,
# altitude -1000). The ranges below flag any that leaked through instead of being dropped.
REMOTEID_FIELDS = {
    "alt_baro_m": (ALT_MIN_M, ALT_MAX_M, False),
    "alt_geom_m": (ALT_MIN_M, ALT_MAX_M, False),
    "height_m": (ALT_MIN_M, ALT_MAX_M, False),
    "gs_mps": (0, 254.25, False),
    "track_deg": (0, 360, False),
    "vrate_mps": (-62, 62, False),
    "nac_p": (0, 12, True),
    "rssi_dbm": (None, None, False),    # must be negative; checked separately
}
REMOTEID_CHOICES = {"height_ref": ("takeoff", "ground"), "transport": ("ble", "wifi")}
REMOTEID_STRINGS = ("ua_type", "id_type")

ICAO_HEX = re.compile(r"~?[0-9a-f]{6}")  # readsb puts "~" before non-ICAO addresses

# What to check when a sensor sent nothing at all.
SILENT_HINTS = {
    "adsb": "Is readsb hearing planes? On the Pi: ls -l /run/readsb/aircraft.json, "
            "then journalctl -u tessera-adsb",
    "camera": "The camera sends every frame, even empty ones, so it isn't running. "
              "On the Pi: journalctl -u tessera-camera",
    "remoteid": "Normal if no drone is broadcasting Remote ID nearby. "
                "Otherwise, on the Pi: journalctl -u tessera-remoteid",
    "acoustic": "The microphone sends a message every second, even in silence, so it isn't "
                "running. On the Pi: arecord -l (is the mic there?), then journalctl -u tessera-acoustic",
}


# ---- checking one message --------------------------------------------------------------

def _is_number(x) -> bool:
    """A real number: not a bool (JSON true is not 1 here), not NaN or infinity."""
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _number(msg: dict, key: str, problems: list, lo=None, hi=None, *,
            required: bool = False, whole: bool = False) -> None:
    """Check that msg[key] is a number between lo and hi. A missing key is a problem
    only when required."""
    if key not in msg:
        if required:
            problems.append(f"missing {key}")
        return
    x = msg[key]
    if not _is_number(x) or (whole and not isinstance(x, int)):
        problems.append(f"{key} should be {'a whole number' if whole else 'a number'}, got {x!r}")
    elif lo is not None and x < lo:
        problems.append(f"{key} = {x} is below {lo}")
    elif hi is not None and x > hi:
        problems.append(f"{key} = {x} is above {hi}")


def _text(msg: dict, key: str, problems: list, *, required: bool = False) -> None:
    """Check that msg[key] is a non-empty string."""
    if key not in msg:
        if required:
            problems.append(f"missing {key}")
    elif not isinstance(msg[key], str) or not msg[key]:
        problems.append(f"{key} should be a non-empty string, got {msg[key]!r}")


def check_detection(msg: dict, now_ms: int | None = None) -> list[str]:
    """Check one detection against the message rules. Returns a list of problems in
    plain English; an empty list means the message is fine.

    now_ms is "now" in UTC epoch milliseconds, for the clock check (default: this
    computer's clock).
    """
    if not isinstance(msg, dict):
        return ["not a JSON object"]
    problems: list[str] = []
    _check_common(msg, problems, now_ms)

    if msg.get("kind") == "position":
        _check_position(msg, problems)
    elif msg.get("kind") == "bearings":
        _check_bearings(msg, problems)

    if msg.get("sensor_type") == "adsb":
        _check_adsb(msg, problems)
    elif msg.get("sensor_type") == "remoteid":
        _check_remoteid(msg, problems)
    elif msg.get("sensor_type") == "acoustic":
        _check_acoustic(msg, problems)
    return problems


def _check_common(msg: dict, problems: list, now_ms: int | None) -> None:
    """The fields every detection carries."""
    _text(msg, "sensor_id", problems, required=True)

    sensor_type = msg.get("sensor_type")
    if "sensor_type" not in msg:
        problems.append("missing sensor_type")
    elif sensor_type not in SENSOR_KINDS:
        problems.append(f"unknown sensor_type {sensor_type!r} (expected one of "
                        f"{', '.join(SENSOR_KINDS)})")

    kind = msg.get("kind")
    if "kind" not in msg:
        problems.append("missing kind")
    elif kind not in ("position", "bearings", "presence", "sound"):
        problems.append(f"kind should be 'position', 'bearings', 'presence' or 'sound', got {kind!r}")
    elif kind == "presence":
        if sensor_type != "remoteid":
            problems.append(f"only the Remote ID scanner sends kind 'presence', not {sensor_type!r}")
    elif sensor_type in SENSOR_KINDS and kind != SENSOR_KINDS[sensor_type]:
        problems.append(f"a {sensor_type} sensor should send kind "
                        f"{SENSOR_KINDS[sensor_type]!r}, got {kind!r}")

    _check_ts(msg, problems, now_ms)
    _text(msg, "id_hint", problems)
    _number(msg, "confidence", problems, 0, 1)

    # Privacy: operator and pilot data (Remote ID can carry where the pilot stands) must
    # never be published. Only Remote ID has it, but no sensor should ever send it.
    for key in msg:
        if "operator" in key.lower() or "pilot" in key.lower():
            problems.append(f"privacy: {key} must never be published (operator/pilot data)")


def _check_ts(msg: dict, problems: list, now_ms: int | None) -> None:
    """ts must be UTC epoch milliseconds, close to now."""
    if "ts" not in msg:
        problems.append("missing ts")
        return
    ts = msg["ts"]
    if not isinstance(ts, int) or isinstance(ts, bool):
        problems.append(f"ts should be a whole number of UTC epoch milliseconds, got {ts!r}")
    elif ts < 10**12:
        problems.append(f"ts = {ts} looks like seconds, not milliseconds")
    elif ts > 10**13:
        problems.append(f"ts = {ts} is too big for milliseconds (micro- or nanoseconds?)")
    else:
        if now_ms is None:
            now_ms = int(time.time() * 1000)
        offset_s = (ts - now_ms) / 1000.0
        if abs(offset_s) > MAX_CLOCK_OFFSET_S:
            direction = "ahead of" if offset_s > 0 else "behind"
            problems.append(f"ts is {abs(offset_s):.0f} s {direction} this computer's clock "
                            "(is the Pi's clock synchronized? check: timedatectl)")


def _check_position(msg: dict, problems: list) -> None:
    """kind "position": lat, lon, alt_m (meters above the WGS84 ellipsoid)."""
    _number(msg, "lat", problems, -90, 90, required=True)
    _number(msg, "lon", problems, -180, 180, required=True)
    _number(msg, "alt_m", problems, ALT_MIN_M, ALT_MAX_M, required=True)
    if "on_ground" in msg and not isinstance(msg["on_ground"], bool):
        problems.append(f"on_ground should be true or false, got {msg['on_ground']!r}")


def _check_bearings(msg: dict, problems: list) -> None:
    """kind "bearings": one camera frame, sent even when nothing was seen."""
    _number(msg, "width", problems, 1, None, required=True, whole=True)
    _number(msg, "height", problems, 1, None, required=True, whole=True)
    if "detections" not in msg:
        problems.append("missing detections (send [] for an empty frame)")
        return
    if not isinstance(msg["detections"], list):
        problems.append(f"detections should be a list, got {msg['detections']!r}")
        return

    # Pixels are only checked against the frame size when the size itself is valid.
    width, height = msg.get("width"), msg.get("height")
    width = width if _is_number(width) and width > 0 else None
    height = height if _is_number(height) and height > 0 else None
    for i, det in enumerate(msg["detections"]):
        where = f"detections[{i}]"
        if not isinstance(det, dict):
            problems.append(f"{where} should be an object, got {det!r}")
            continue
        found: list[str] = []
        _number(det, "u_px", found, 0, width, required=True)
        _number(det, "v_px", found, 0, height, required=True)
        _number(det, "bearing_deg", found, 0, 360, required=True)
        _number(det, "elevation_deg", found, -90, 90, required=True)
        _number(det, "confidence", found, 0, 1, required=True)
        _text(det, "label", found, required=True)
        if det.get("label") == "person":
            found.append("label 'person' must never be published (privacy)")
        problems.extend(f"{where}: {p}" for p in found)


def _check_adsb(msg: dict, problems: list) -> None:
    """ADS-B extras: an ICAO hex id, readsb's accuracy fields, and signal strength only
    from our own receiver."""
    hex_id = msg.get("id_hint")
    if isinstance(hex_id, str) and not ICAO_HEX.fullmatch(hex_id):
        problems.append(f"id_hint {hex_id!r} is not a 6-digit lowercase ICAO hex")
    for key, (lo, hi, whole) in ADSB_FIELDS.items():
        _number(msg, key, problems, lo, hi, whole=whole)

    sensor_id = msg.get("sensor_id")
    if isinstance(sensor_id, str) and sensor_id.startswith("net-"):
        if "rssi_dbfs" in msg:
            problems.append("rssi_dbfs on a net-* sensor: a public feed is someone else's "
                            "receiver, so its signal strength means nothing to us")
    elif "rssi_dbfs" not in msg:
        problems.append("missing rssi_dbfs: our own receiver must send it "
                        "(the trust layer's signal check needs it)")


def _check_remoteid(msg: dict, problems: list) -> None:
    """Remote ID: a drone's own broadcast of where it is. Or kind "presence": a drone's
    own Wi-Fi network was heard, which says it's near but not where."""
    if msg.get("kind") == "presence":
        if not str(msg.get("id_hint", "")).startswith("wifi-"):
            problems.append("a presence message needs id_hint 'wifi-<address>'")
        _text(msg, "make", problems, required=True)
        for key in ("lat", "lon", "alt_m"):
            if key in msg:
                problems.append(f"a presence message has no position, but it has {key}")
        _number(msg, "rssi_dbm", problems, -120, 0)
        return
    if "id_hint" not in msg:  # its type was already checked with the common fields
        problems.append("missing id_hint (the drone's serial number or session ID)")
    for key, (lo, hi, whole) in REMOTEID_FIELDS.items():
        _number(msg, key, problems, lo, hi, whole=whole)
    if _is_number(msg.get("rssi_dbm")) and msg["rssi_dbm"] >= 0:
        problems.append(f"rssi_dbm = {msg['rssi_dbm']} should be negative (dBm)")
    for key, allowed in REMOTEID_CHOICES.items():
        if key in msg and msg[key] not in allowed:
            problems.append(f"{key} should be one of {', '.join(allowed)}, got {msg[key]!r}")
    for key in REMOTEID_STRINGS:
        _text(msg, key, problems)
    if "vs_mps" in msg:
        problems.append("vs_mps should be called vrate_mps (the name the tracker reads)")


def _check_acoustic(msg: dict, problems: list) -> None:
    """The microphone: one message a second, kind "sound". Whether a drone was heard,
    how loud the second was, and for a drone its rotor pitch and (with a mic array) the
    direction. Never any audio, and no position."""
    if not isinstance(msg.get("drone"), bool):
        problems.append("a sound message needs drone: true or false")
    _number(msg, "level_db", problems, -300, 0, required=True)
    for key in ("lat", "lon", "alt_m"):
        if key in msg:
            problems.append(f"a sound message has no position, but it has {key}")
    for key in ("audio", "samples", "spectrum"):
        if key in msg:
            problems.append(f"privacy: {key} must never be sent, only the numbers")
    if msg.get("drone") is True:
        _number(msg, "confidence", problems, 0, 1, required=True)
        _number(msg, "fundamental_hz", problems, 20, 2000, required=True)
        _number(msg, "harmonics", problems, 1, 50, whole=True)
    _number(msg, "bearing_deg", problems, 0, 360)


# ---- counting what each sensor sent ------------------------------------------------------

@dataclass
class SensorTally:
    sensor_type: str
    messages: int = 0
    bad: int = 0                                   # messages with at least one problem
    problems: Counter = field(default_factory=Counter)


class Tally:
    """Everything heard during the test, per sensor_id."""

    def __init__(self):
        self.sensors: dict[str, SensorTally] = {}
        self.total = 0

    def add(self, topic: str, payload: bytes, now_ms: int | None = None) -> None:
        """Check one MQTT message and count it against the sensor that sent it."""
        try:
            msg = json.loads(payload)
        except ValueError:  # not JSON, or not UTF-8
            msg = None
        problems = check_detection(msg, now_ms)

        sensor_id, sensor_type = f"(unnamed, on {topic})", "?"
        if isinstance(msg, dict):
            if isinstance(msg.get("sensor_id"), str) and msg["sensor_id"]:
                sensor_id = msg["sensor_id"]
            if isinstance(msg.get("sensor_type"), str):
                sensor_type = msg["sensor_type"]
                expected_topic = f"tessera/detections/{sensor_type}"
                if topic != expected_topic:
                    problems.append(f"sent on {topic}, should be {expected_topic}")

        s = self.sensors.setdefault(sensor_id, SensorTally(sensor_type))
        s.messages += 1
        self.total += 1
        if problems:
            s.bad += 1
            s.problems.update(problems)


def report(tally: Tally, site_sensors: list[dict], seconds: float) -> tuple[list[str], bool]:
    """The results table as lines of text, and whether every sensor passed.

    site_sensors is the "sensors" list from the site config: every one of them is
    expected to send something.
    """
    site_types = {s["id"]: s.get("type", "?") for s in site_sensors}
    order = list(site_types) + sorted(set(tally.sensors) - set(site_types))
    lines = [f"{'sensor':<14}{'type':<10}{'messages':>9}{'per s':>8}{'bad':>6}  result"]
    passed = 0
    indent = " " * 16

    for sensor_id in order:
        s = tally.sensors.get(sensor_id)
        if s is None:
            sensor_type = site_types[sensor_id]
            lines.append(f"{sensor_id:<14}{sensor_type:<10}{0:>9}{0:>8.1f}{0:>6}  FAIL  sent nothing")
            lines.append(indent + SILENT_HINTS.get(sensor_type, "Check that node's log."))
            continue

        ok = s.bad == 0
        if ok:
            passed += 1
        rate = s.messages / seconds if seconds > 0 else 0.0
        lines.append(f"{sensor_id:<14}{s.sensor_type:<10}{s.messages:>9}{rate:>8.1f}{s.bad:>6}"
                     f"  {'PASS' if ok else 'FAIL'}")
        for problem, n in s.problems.most_common(3):
            lines.append(f"{indent}{n}x {problem}")
        if len(s.problems) > 3:
            lines.append(f"{indent}... and {len(s.problems) - 3} other kinds of problem")

        if sensor_id in site_types and site_types[sensor_id] != s.sensor_type:
            lines.append(f"{indent}note: the site config says {sensor_id} is "
                         f"a {site_types[sensor_id]} sensor")
        elif sensor_id not in site_types and site_types and not sensor_id.startswith("net-"):
            lines.append(f"{indent}note: not in the site config, so the server doesn't "
                         "know where it is")

    lines.append("")
    if not order:
        lines.append("FAIL: nothing received and no sensors in the site config")
        return lines, False
    all_ok = passed == len(order)
    lines.append(f"{'PASS' if all_ok else 'FAIL'}: {passed} of {len(order)} sensors passed")
    if tally.total == 0:
        lines.append("Nothing arrived at all. Check MQTT_HOST in each Pi's .env, that the "
                     "Pis are on Tailscale, and that the broker accepts their connections.")
    return lines, all_ok


# ---- running it ---------------------------------------------------------------------------

def main(argv=None) -> int:
    from server.common import bus
    from server.common.site import ROOT, load_site

    # Same as server.run: MQTT_HOST, MQTT_USER and MQTT_PASSWORD can come from .env.
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
    except ImportError:
        pass

    ap = argparse.ArgumentParser(description="Check every sensor message for a while; "
                                             "PASS or FAIL per sensor")
    ap.add_argument("--seconds", type=float, default=60.0, help="how long to listen")
    ap.add_argument("--broker", default=os.getenv("MQTT_HOST", "localhost"), help="MQTT host")
    ap.add_argument("--port", type=int, default=int(os.getenv("MQTT_PORT", 1883)))
    ap.add_argument("--site", help="site config (default config/site.json, "
                                   "else config/site.example.json)")
    args = ap.parse_args(argv)

    try:
        site = load_site(args.site)
        site_sensors = site.sensors
        print(f"expecting the sensors in {site.source_path}")
    except FileNotFoundError:
        site_sensors = []
        print("no site config found; judging only the sensors that send something")

    tally = Tally()
    try:
        client = bus.connect(f"tessera-bench-test-{os.getpid()}", host=args.broker,
                             port=args.port, subscribe=[bus.DETECTIONS])
    except OSError as exc:
        print(f"can't reach the MQTT broker at {args.broker}:{args.port} ({exc}). "
              "On the laptop, is `docker compose up -d` running?")
        return 1
    # bus.connect's own handler parses JSON and would crash on a malformed message. We
    # want to count those as problems instead, so we take the raw bytes.
    client.on_message = lambda c, userdata, m: tally.add(m.topic, m.payload)

    print(f"listening to {bus.DETECTIONS} on {args.broker}:{args.port} "
          f"for {args.seconds:g} s (Ctrl+C to stop early)", flush=True)
    start = time.monotonic()
    try:
        time.sleep(min(2.0, args.seconds))
        if not client.is_connected():
            print("the broker did not accept the connection. "
                  "Check MQTT_USER and MQTT_PASSWORD in .env.")
        while (left := args.seconds - (time.monotonic() - start)) > 0:
            time.sleep(min(10.0, left))
            print(f"  {time.monotonic() - start:4.0f} s: {tally.total} messages from "
                  f"{len(tally.sensors)} sensors", flush=True)
    except KeyboardInterrupt:
        print("stopped early")
    finally:
        client.loop_stop()  # no more messages after this, so the tally is safe to read
        client.disconnect()

    lines, all_ok = report(tally, site_sensors, time.monotonic() - start)
    print()
    print("\n".join(lines))
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
