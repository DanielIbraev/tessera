"""Drones for the demo simulator, added on top of the trust simulator's aircraft.

The trust study (evaluate.py) doesn't use this, so its published numbers don't change.
Each drone shows one thing the system has to handle:

- survey: a multirotor mapping the athletic fields in a lawnmower pattern, 60 m up,
  broadcasting Remote ID. It's close to the camera, so the camera confirms it.
- transit: a fixed-wing drone crossing 1 km east of campus at 100 m. Remote ID only: the
  camera can't see something that small that far away, so nothing confirms or denies it.
- dark: a multirotor loitering in the camera's view with no Remote ID. Only the camera
  sees it, so it shows up as an unidentified object. It's a toy flown from a phone, so
  the scanner also hears its own Wi-Fi network while it's within 400 m ("drone Wi-Fi").
- fake: a Remote ID broadcast for a drone that isn't there, claiming to hover over the
  fields. It is software-injected test data, like the spoofed aircraft; nothing transmits.
  The camera should see it and doesn't, so its trust falls.

The Remote ID ones are encoded to the real message bytes and decoded by the same bridge
the ESP32 scanner uses (nodes/remoteid), so the simulator tests the decoder too.
"""
from __future__ import annotations

import json

import numpy as np

from nodes.remoteid import odid
from nodes.remoteid.bridge import RemoteIdBridge
from server.trust.evidence import DetectionModel

# what the simulated camera really does with a drone (the engine assumes a similar model)
TRUE_DRONE_DETECTION = DetectionModel(pd_max=0.85, range_50_m=170.0, width_m=40.0)


def _path(waypoints, speed, t0, hold_end=0.0):
    """Positions once a second along straight legs between waypoints."""
    pts = [np.asarray(waypoints[0], float)]
    for a, b in zip(waypoints[:-1], waypoints[1:]):
        a, b = np.asarray(a, float), np.asarray(b, float)
        n = max(1, int(np.linalg.norm(b - a) / speed))
        pts += [a + (b - a) * (k / n) for k in range(1, n + 1)]
    pts += [pts[-1]] * int(hold_end)
    P = np.array(pts)
    return t0 + np.arange(len(P), dtype=float), P


def _survey():
    takeoff = (-20.0, -30.0, 0.0)
    rows = [-105, -90, -75, -60, -45]
    lawnmower = []
    for i, n in enumerate(rows):
        east = (-50.0, 5.0) if i % 2 == 0 else (5.0, -50.0)
        lawnmower += [(east[0], n, 60.0), (east[1], n, 60.0)]
    passes = lawnmower + lawnmower[::-1]
    wp = [takeoff, (-20.0, -30.0, 60.0)] + passes * 6 + [(-20.0, -30.0, 60.0), takeoff]
    return _path(wp, 6.0, 60.0)


def _transit():
    return _path([(900.0, -2600.0, 100.0), (1100.0, 2600.0, 100.0)], 18.0, 300.0)


def _dark():
    a = np.radians(np.arange(0, 300) * 6.0)  # a slow 10 m circle, once a minute
    P = np.column_stack([-45 + 10 * np.cos(a), -60 + 10 * np.sin(a), np.full(len(a), 45.0)])
    return 1000.0 + np.arange(len(P), dtype=float), P


def _fake(rng):
    n = 300
    drift = np.cumsum(rng.normal(0, 0.3, (n, 2)), axis=0)  # a hover's small wander
    P = np.column_stack([-30 + drift[:, 0], -80 + drift[:, 1], np.full(n, 50.0)])
    return 1400.0 + np.arange(n, dtype=float), P


DRONES = [
    # name, serial, aircraft type, broadcasts Remote ID, really there, transport
    ("survey", "TSRDB7Q4K2M9", "multirotor", True, True, "ble"),
    ("transit", "TSRDF2W8N5C3", "fixed wing", True, True, "wifi"),
    ("dark", None, "multirotor", False, True, None),
    ("fake", "TSRDX0P1L6H4", "multirotor", True, False, "ble"),
]


def add_drones(sim, site, start_ms: int, seed: int = 0) -> tuple[list[dict], dict]:
    """Add the drones to a simulated day.

    Puts camera detections of the real drones into sim.frames (so call this before
    sim_detections) and returns the Remote ID detections plus an answer-key entry for
    the fake broadcast.
    """
    rng = np.random.default_rng(seed + 31)
    paths = {"survey": _survey(), "transit": _transit(), "dark": _dark(), "fake": _fake(rng)}
    frame, cam = site.frame, sim.true_camera
    duration = sim.config.duration_s
    detections, key = [], {}

    for name, serial, ua_type, broadcasts, real, transport in DRONES:
        t, P = paths[name]
        keep = t < duration - 1
        t, P = t[keep], P[keep]
        if not len(t):
            continue
        V = np.gradient(P, axis=0) if len(P) > 1 else np.zeros_like(P)

        if real:  # the camera sees real drones, sometimes
            for k, ts in enumerate(t):
                f = sim.frames[int(ts)]
                p = P[k] + 0.5 * V[k]  # frames are taken half a second in
                if not cam.in_view(p[None])[0]:
                    continue
                if rng.random() < TRUE_DRONE_DETECTION.pd(float(np.linalg.norm(p - cam.position_enu))):
                    px, _ = cam.project(p[None])
                    f.detections_uv = np.vstack([f.detections_uv, px[0] + rng.normal(0, 2.0, 2)])

        if name == "dark":
            # A toy drone flown from a phone: no Remote ID, but its own Wi-Fi network
            # beacons, which the scanner (at the site) hears within a few hundred meters.
            wifi = RemoteIdBridge("rid-1")
            wrng = np.random.default_rng(seed + 77)  # its own, so the other drones don't change
            wifi_mac = "02:" + ":".join(f"{b:02x}" for b in wrng.integers(0, 256, 5))
            for k, ts in enumerate(t):
                dist = float(np.linalg.norm(P[k] - np.array([0.0, 0.0, 15.0])))
                if dist > 400:
                    continue
                rssi = int(round(-45 - 20 * np.log10(max(dist, 1.0)) + wrng.normal(0, 3)))
                line = json.dumps({"src": "wifi_drone", "mac": wifi_mac, "rssi": rssi, "ch": 1,
                                   "match": "Toy FPV drone"})
                detections += wifi.handle_line(line, start_ms + int(ts * 1000))
        if not broadcasts:
            continue
        if not real:
            key[serial] = {"kind": "fake_remote_id", "callsign": None}
        mac = ":".join(f"{b:02x}" for b in rng.integers(0, 256, 6))
        bridge = RemoteIdBridge("rid-1")  # as if this were the only drone on the air
        takeoff_z = P[0, 2]
        for k, ts in enumerate(t):
            if rng.random() < 0.1:
                continue  # a missed broadcast
            lat, lon, alt = frame.to_geodetic(P[k])
            gs = float(np.hypot(V[k, 0], V[k, 1]))
            loc = odid.encode_location(
                float(lat), float(lon), alt_geom_m=float(alt), alt_baro_m=float(alt) - 31.0,
                height_m=float(P[k, 2] - takeoff_z), gs_mps=gs,
                track_deg=float(np.degrees(np.arctan2(V[k, 0], V[k, 1])) % 360),
                vs_mps=float(V[k, 2]), status="airborne" if P[k, 2] > 1 else "ground",
                tenths_since_hour=int((start_ms + ts * 1000) % 3_600_000) // 100)
            dist = max(float(np.linalg.norm(P[k] - np.array([0.0, 0.0, 15.0]))), 1.0)
            rssi = int(round(-40 - 20 * np.log10(dist) + rng.normal(0, 3)))
            if rssi < -100:
                continue  # too weak to hear
            if transport == "wifi":  # a beacon carries a pack: ID and location together
                payloads = [odid.encode_pack([odid.encode_basic_id(serial, "serial", ua_type), loc])]
            else:  # Bluetooth 4: one message per advert; the ID repeats every 3 s
                payloads = ([odid.encode_basic_id(serial, "serial", ua_type)] if k % 3 == 0 else []) + [loc]
            now_ms = start_ms + int((ts + rng.uniform(0, 0.9)) * 1000)
            for i, body in enumerate(payloads):
                line = json.dumps({"src": transport, "mac": mac, "rssi": rssi,
                                   "ch": 6 if transport == "wifi" else 0,
                                   "hex": odid.encode_payload(body, k + i).hex()})
                detections += bridge.handle_line(line, now_ms + i)
    return detections, key
