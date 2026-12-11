"""Remote ID bridge: the ESP32 scanner's USB serial output to MQTT detections.

    python -m nodes.remoteid.bridge --port /dev/ttyACM0          # on the Pi
    python -m nodes.remoteid.bridge --file capture.txt --no-mqtt  # try it on a laptop

The ESP32 (firmware/) only listens. For every Remote ID broadcast it hears it prints one
JSON line with the raw bytes, the transmitter address and the signal strength. This
script decodes those bytes (odid.py) and publishes tessera/detections/remoteid messages in
the format CLAUDE.md describes. The pilot's position is never decoded or published.

It also passes on "drone Wi-Fi" lines: the scanner heard a beacon from a drone's own
Wi-Fi network (a toy or small drone flown from a phone, which often sends no Remote ID).
A beacon carries no position, so these become kind "presence" detections: which drone
make, its address as the ID, and the signal strength. At most one per drone every 5 s.
"""
import argparse
import json
import os
import sys
import time

from nodes.remoteid.odid import decode_payload

ID_MAX_AGE_S = 60.0  # forget a transmitter's ID after a minute of silence
PRESENCE_EVERY_S = 5.0  # how often to report the same drone Wi-Fi network
HOUR_MS = 3_600_000


def position_time_ms(tenths_since_hour, received_ms: int) -> int:
    """When the drone measured its position. The message only says how far past the hour
    it was, so take the hour that puts it closest to when we heard it. A drone's position
    can be up to a second old by the time it's broadcast, which is several meters for a
    moving drone and several degrees when it's close to the camera."""
    if tenths_since_hour is None:
        return received_ms
    base = received_ms - received_ms % HOUR_MS + tenths_since_hour * 100
    best = min((base - HOUR_MS, base, base + HOUR_MS), key=lambda t: abs(t - received_ms))
    return best if abs(best - received_ms) < 10_000 else received_ms  # drone clock not set


class RemoteIdBridge:
    """Turns scanner lines into detections.

    On Bluetooth 4 the drone sends its ID and its location in separate broadcasts, so we
    remember the last ID heard from each transmitter address and attach it to the
    location messages that follow. Locations heard before the first ID are dropped (the ID
    repeats at least every 3 seconds), so a track never starts under a placeholder name and
    then switches.
    """

    def __init__(self, sensor_id: str = "rid-1"):
        self.sensor_id = sensor_id
        self.ids: dict[str, dict] = {}  # transmitter address -> latest Basic ID + when heard
        self.stats = {"lines": 0, "payloads": 0, "detections": 0, "waiting_for_id": 0,
                      "drone_wifi": 0}
        self.presence_sent: dict[str, int] = {}  # drone Wi-Fi address -> when last reported

    def handle_line(self, line: str, now_ms: int) -> list[dict]:
        self.stats["lines"] += 1
        try:
            msg = json.loads(line)
        except ValueError:
            return []
        if isinstance(msg, dict) and msg.get("src") == "wifi_drone":
            return self._drone_wifi(msg, now_ms)
        try:
            data = bytes.fromhex(msg["hex"])
        except (ValueError, KeyError, TypeError):
            return []  # hello/stats lines, or a line garbled by a reconnect
        self.stats["payloads"] += 1
        mac = str(msg.get("mac", "unknown")).lower()
        messages = decode_payload(data)

        for m in messages:
            if m["type"] == "basic_id" and m["uas_id"]:
                known = self.ids.get(mac)
                # A drone may send two IDs (serial number and registration). Keep the
                # serial number: it belongs to the aircraft and doesn't change.
                if known is None or m["id_type"] == "serial" or known["id_type"] != "serial":
                    self.ids[mac] = {**m, "seen_ms": now_ms}
                else:
                    known["seen_ms"] = now_ms

        out = []
        for m in messages:
            if m["type"] != "location" or m["lat"] is None:
                continue
            ident = self.ids.get(mac)
            if ident is None or now_ms - ident["seen_ms"] > ID_MAX_AGE_S * 1000:
                self.stats["waiting_for_id"] += 1
                continue
            alt = m["alt_geom_m"] if m["alt_geom_m"] is not None else m["alt_baro_m"]
            if alt is None:
                continue
            det = {
                "sensor_id": self.sensor_id, "sensor_type": "remoteid",
                "ts": position_time_ms(m["tenths_since_hour"], now_ms),
                "kind": "position", "lat": round(m["lat"], 7), "lon": round(m["lon"], 7),
                "alt_m": round(alt, 1), "id_hint": ident["uas_id"],
                "id_type": ident["id_type"], "ua_type": ident["ua_type"],
                "transport": msg.get("src"), "on_ground": m["status"] == "ground",
            }
            if m["h_acc"] is not None:
                det["nac_p"] = m["h_acc"]  # same scale as ADS-B NACp
            for key in ("alt_baro_m", "alt_geom_m", "height_m", "gs_mps", "track_deg"):
                if m[key] is not None:
                    det[key] = round(m[key], 2)
            if m["vs_mps"] is not None:
                det["vrate_mps"] = m["vs_mps"]  # same name as ADS-B, which the tracker reads
            if det.get("height_m") is not None:
                det["height_ref"] = m["height_ref"]
            if isinstance(msg.get("rssi"), (int, float)):
                det["rssi_dbm"] = msg["rssi"]
            out.append(det)
        self.stats["detections"] += len(out)
        self._forget_old(now_ms)
        return out

    def _drone_wifi(self, msg: dict, now_ms: int) -> list[dict]:
        """A drone's own Wi-Fi network was heard: no position, just "it's near"."""
        mac = str(msg.get("mac", "")).lower()
        if len(mac) != 17:
            return []
        if now_ms - self.presence_sent.get(mac, -10**12) < PRESENCE_EVERY_S * 1000:
            return []
        self.presence_sent[mac] = now_ms
        for k in [k for k, t in self.presence_sent.items() if now_ms - t > ID_MAX_AGE_S * 1000]:
            del self.presence_sent[k]
        det = {"sensor_id": self.sensor_id, "sensor_type": "remoteid", "ts": now_ms,
               "kind": "presence", "id_hint": f"wifi-{mac}", "transport": "wifi",
               "make": str(msg.get("match") or "drone")[:40]}
        if isinstance(msg.get("rssi"), (int, float)):
            det["rssi_dbm"] = msg["rssi"]
        self.stats["drone_wifi"] += 1
        self.stats["detections"] += 1
        return [det]

    def _forget_old(self, now_ms: int) -> None:
        for mac in [k for k, v in self.ids.items() if now_ms - v["seen_ms"] > ID_MAX_AGE_S * 1000]:
            del self.ids[mac]


def serial_lines(port: str, baud: int = 115200):
    """Lines from the ESP32. Plain file reads plus the standard library's termios, so no
    extra package is needed. Raw mode: no echo, no line editing, bytes as sent."""
    import termios
    import tty

    fd = os.open(port, os.O_RDONLY | os.O_NOCTTY)
    tty.setraw(fd)
    attrs = termios.tcgetattr(fd)
    speed = getattr(termios, f"B{baud}")
    attrs[4] = attrs[5] = speed  # matters for USB-UART boards; native USB ignores it
    termios.tcsetattr(fd, termios.TCSANOW, attrs)
    with os.fdopen(fd, "rb") as f:
        for raw in f:
            yield raw.decode("utf-8", "replace")


def file_lines(path: str):
    with open(path) as f:
        yield from f


def main(argv=None):
    ap = argparse.ArgumentParser(description="Publish ESP32 Remote ID scanner output to MQTT")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--port", help="the ESP32's serial device, e.g. /dev/ttyACM0")
    src.add_argument("--file", help="a saved capture of the scanner's output, for testing")
    ap.add_argument("--sensor-id", default="rid-1")
    ap.add_argument("--record", help="also append detections to this .jsonl(.gz) file")
    ap.add_argument("--no-mqtt", action="store_true", help="print instead of publishing")
    args = ap.parse_args(argv)

    from nodes.adsb.bridge import connect_with_retry
    from server.common.bus import detection_topic, publish

    bridge = RemoteIdBridge(args.sensor_id)
    client = None if args.no_mqtt else connect_with_retry(f"tessera-{args.sensor_id}")
    writer = None
    if args.record:
        from server.common.recording import JsonlWriter
        writer = JsonlWriter(args.record)
    lines = serial_lines(args.port) if args.port else file_lines(args.file)
    print(f"reading {args.port or args.file} as {args.sensor_id}", flush=True)
    last_report = time.time()
    try:
        for line in lines:
            for det in bridge.handle_line(line, int(time.time() * 1000)):
                if client is not None:
                    publish(client, detection_topic(det), det)
                else:
                    print(json.dumps(det), flush=True)
                if writer is not None:
                    writer.write(det)
            if time.time() - last_report > 60:
                last_report = time.time()
                print(f"{bridge.stats}, {len(bridge.ids)} drones heard in the last minute",
                      file=sys.stderr, flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        if writer is not None:
            writer.close()
        if client is not None:
            client.loop_stop()
            client.disconnect()
        print(f"stopped: {bridge.stats}", file=sys.stderr)


if __name__ == "__main__":
    main()
