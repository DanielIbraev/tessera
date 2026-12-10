"""ADS-B bridge: read readsb's aircraft.json once a second and publish to MQTT.

    python -m nodes.adsb.bridge                                     # normal run on the Pi
    python -m nodes.adsb.bridge --path sample.json --no-mqtt        # try it on a laptop
    python -m nodes.adsb.bridge --record data/raw/adsb-pi.jsonl.gz  # also keep a copy

readsb is the decoder that talks to the radio. About once a second it rewrites
/run/readsb/aircraft.json with every aircraft it currently hears. This script turns each
aircraft into a Tessera detection (nodes/adsb/readsb.py does the unit conversion) and
publishes it on tessera/detections/adsb.

Receive only: the radio only listens on 1090 MHz. The one thing this script sends is
JSON to our own MQTT broker over the normal network.
"""

from __future__ import annotations

import argparse
import json
import time

from nodes.adsb.readsb import aircraft_list, aircraft_to_detection, feed_now_seconds

DEFAULT_PATH = "/run/readsb/aircraft.json"

# readsb writes "now" and "seen_pos" rounded to a tenth of a second, so the same position
# report can come out up to about 0.1 s apart on two polls. Real new positions arrive
# about 0.5 s apart (ADS-B sends a position twice a second), so anything closer than
# 0.25 s is treated as the report we already sent.
SAME_POSITION_MS = 250


def read_aircraft_json(path: str) -> dict | None:
    """Return the parsed file, or None if it is missing or half-written.

    readsb replaces the file every second. If we catch it at a bad moment (or readsb is
    restarting), we just skip this poll instead of crashing.
    """
    try:
        with open(path, encoding="utf-8") as f:
            payload = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def poll_once(payload: dict, last_ts: dict, sensor_id: str,
              fallback_now_s: float | None = None) -> list[dict]:
    """Convert one aircraft.json snapshot into detections that are new since last time.

    last_ts maps ICAO hex -> the position time (epoch ms) we last published for it. It is
    updated in place, so pass the same dict on every call. Aircraft without a recent
    position are skipped (aircraft_to_detection returns None for them).
    """
    if fallback_now_s is None:
        fallback_now_s = time.time()
    now_s = feed_now_seconds(payload, fallback_now_s)

    new_detections = []
    heard_now = set()
    for ac in aircraft_list(payload):
        # include_rssi=True: this is our own receiver, so signal strength is meaningful
        # and the trust layer's signal check needs it.
        det = aircraft_to_detection(ac, now_s, sensor_id, include_rssi=True)
        if det is None or det.get("id_hint") is None:
            continue
        hex_id = det["id_hint"]
        heard_now.add(hex_id)
        previous = last_ts.get(hex_id)
        if previous is not None and abs(det["ts"] - previous) < SAME_POSITION_MS:
            continue  # same position report as last poll: nothing new to say
        last_ts[hex_id] = det["ts"]
        new_detections.append(det)

    # Forget aircraft that have left, so the dict doesn't grow forever on a long run.
    for hex_id in list(last_ts):
        if hex_id not in heard_now:
            del last_ts[hex_id]
    return new_detections


def connect_with_retry(client_id: str, wait_s: float = 5.0):
    """Connect to the MQTT broker, trying again every few seconds until it answers.

    Only the first connection needs this. Once connected, paho's network thread
    reconnects by itself if the laptop sleeps or Wi-Fi drops.
    """
    from server.common.bus import connect

    while True:
        try:
            return connect(client_id)
        except OSError as exc:  # refused, unreachable, DNS not ready yet, ...
            print(f"MQTT broker not reachable ({exc}); retrying in {wait_s:.0f} s", flush=True)
            time.sleep(wait_s)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Publish readsb aircraft.json to MQTT")
    ap.add_argument("--path", default=DEFAULT_PATH, help="readsb's aircraft.json")
    ap.add_argument("--sensor-id", default="adsb-1")
    ap.add_argument("--interval", type=float, default=1.0, help="seconds between reads")
    ap.add_argument("--record", help="also append detections to this .jsonl(.gz) file")
    ap.add_argument("--no-mqtt", action="store_true", help="don't publish (for testing)")
    args = ap.parse_args(argv)

    from server.common.bus import detection_topic, publish

    client = writer = None
    last_ts: dict = {}
    polls = sent = missing = 0
    print(f"reading {args.path} every {args.interval:g} s as {args.sensor_id}", flush=True)
    try:
        if not args.no_mqtt:
            client = connect_with_retry(f"tessera-{args.sensor_id}")
        if args.record:
            from server.common.recording import JsonlWriter
            writer = JsonlWriter(args.record)

        while True:
            t0 = time.time()
            payload = read_aircraft_json(args.path)
            if payload is None:
                missing += 1
                if missing % 30 == 1:  # don't flood the log if readsb is down
                    print(f"no readable {args.path} yet (is readsb running?)", flush=True)
                detections = []
            else:
                missing = 0
                detections = poll_once(payload, last_ts, args.sensor_id)

            for det in detections:
                if client is not None:
                    publish(client, detection_topic(det), det)
                if writer is not None:
                    writer.write(det)
            if writer is not None:
                writer.flush()

            polls += 1
            sent += len(detections)
            if polls % 60 == 1:
                print(f"poll {polls}: {len(detections)} new positions, "
                      f"{len(last_ts)} aircraft heard, {sent} sent in total", flush=True)
            time.sleep(max(0.0, args.interval - (time.time() - t0)))
    except KeyboardInterrupt:
        pass
    finally:
        if writer is not None:
            writer.close()
        if client is not None:
            client.loop_stop()
            client.disconnect()
        print(f"stopped after {polls} polls, {sent} detections sent")


if __name__ == "__main__":
    main()
