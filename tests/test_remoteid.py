"""Remote ID decoding and the scanner bridge."""
import json
import struct

import pytest

from nodes.remoteid import odid
from nodes.remoteid.bridge import RemoteIdBridge


def test_location_bytes_written_by_hand():
    # Built field by field from the F3411 layout, not with our encoder, so a shared
    # mistake in encode and decode can't hide.
    m = (bytes([0x12,            # Location/Vector, protocol version 2
                0x22,            # airborne, east-west bit set (direction + 180)
                90,              # direction byte -> 270 degrees
                40,              # 40 x 0.25 = 10 m/s
                4])              # +2.0 m/s climb
         + struct.pack("<ii", 421000000, -725600000)   # 42.1, -72.56
         + struct.pack("<HHH", 2240, 2250, 2120)       # baro 120 m, GNSS 125 m, height 60 m
         + bytes([0x4A, 0x43]) + struct.pack("<H", 1234) + bytes([0, 0]))
    assert len(m) == 25
    [loc] = odid.decode_message(m)
    assert loc["type"] == "location" and loc["status"] == "airborne"
    assert loc["lat"] == pytest.approx(42.1) and loc["lon"] == pytest.approx(-72.56)
    assert loc["track_deg"] == 270 and loc["gs_mps"] == 10.0 and loc["vs_mps"] == 2.0
    assert (loc["alt_baro_m"], loc["alt_geom_m"], loc["height_m"]) == (120.0, 125.0, 60.0)
    assert loc["h_acc"] == 10 and loc["v_acc"] == 4


@pytest.mark.parametrize("track,speed", [(0, 0.0), (45, 7.25), (190, 12.5), (359, 80.0)])
def test_location_round_trip(track, speed):
    raw = odid.encode_location(42.1012345, -72.5598765, alt_geom_m=150.5, alt_baro_m=140.0,
                               height_m=55.0, gs_mps=speed, track_deg=track, vs_mps=-1.5)
    [loc] = odid.decode_payload(odid.encode_payload(raw, counter=7))
    assert loc["lat"] == pytest.approx(42.1012345, abs=1e-7)
    assert loc["lon"] == pytest.approx(-72.5598765, abs=1e-7)
    assert loc["alt_geom_m"] == 150.5 and loc["alt_baro_m"] == 140.0 and loc["height_m"] == 55.0
    assert loc["track_deg"] == track
    assert loc["gs_mps"] == pytest.approx(speed, abs=0.75 if speed > 63.75 else 0.25)
    assert loc["vs_mps"] == -1.5


def test_unknown_values_come_back_as_none():
    [loc] = odid.decode_message(odid.encode_location(0.0, 0.0, alt_geom_m=None))
    assert loc["lat"] is None and loc["lon"] is None and loc["alt_geom_m"] is None


def test_pack_keeps_ids_and_locations_and_skips_pilot_messages():
    system = bytes([0x42]) + bytes(24)    # System message: carries the pilot's position
    operator = bytes([0x52]) + bytes(24)  # Operator ID: the pilot's registration
    pack = odid.encode_pack([odid.encode_basic_id("1581F5FKD229400BV"),
                             odid.encode_location(42.1, -72.56, alt_geom_m=120.0),
                             system, operator])
    out = odid.decode_payload(odid.encode_payload(pack))
    assert [m["type"] for m in out] == ["basic_id", "location"]
    assert out[0]["uas_id"] == "1581F5FKD229400BV"
    assert out[0]["id_type"] == "serial" and out[0]["ua_type"] == "multirotor"


def test_garbage_is_ignored():
    assert odid.decode_payload(b"") == []
    assert odid.decode_payload(bytes([0x0C, 0]) + bytes(25)) == []  # wrong app code
    assert odid.decode_message(bytes([0xF2, 25, 3]) + bytes(25)) == []  # pack too short


def line(payload: bytes, mac="60:60:1f:aa:bb:cc", rssi=-71, src="ble"):
    return json.dumps({"src": src, "mac": mac, "rssi": rssi, "ch": 0, "hex": payload.hex()})


def loc_line(**kw):
    return line(odid.encode_payload(odid.encode_location(42.1, -72.56, alt_geom_m=130.0,
                                                         alt_baro_m=120.0, gs_mps=5.0)), **kw)


def id_line(uas_id="SERIAL123", id_type="serial", **kw):
    return line(odid.encode_payload(odid.encode_basic_id(uas_id, id_type)), **kw)


def test_bridge_waits_for_the_id_then_publishes():
    b = RemoteIdBridge("rid-1")
    assert b.handle_line(loc_line(), 1000) == []  # location before any ID: dropped
    assert b.handle_line(id_line(), 1500) == []
    [det] = b.handle_line(loc_line(), 2000)
    assert det["sensor_type"] == "remoteid" and det["kind"] == "position"
    assert det["id_hint"] == "SERIAL123" and det["alt_m"] == 130.0
    assert det["alt_baro_m"] == 120.0 and det["rssi_dbm"] == -71 and det["transport"] == "ble"
    assert not any("operator" in k or "pilot" in k for k in det)


def test_bridge_prefers_the_serial_number_and_forgets_old_ids():
    b = RemoteIdBridge()
    b.handle_line(id_line("SERIAL123", "serial"), 0)
    b.handle_line(id_line("FA-REG-42", "registration"), 100)
    assert b.handle_line(loc_line(), 200)[0]["id_hint"] == "SERIAL123"
    assert b.handle_line(loc_line(), 200 + 61_000) == []  # ID older than a minute


def test_bridge_keeps_transmitters_apart_and_skips_noise():
    b = RemoteIdBridge()
    b.handle_line(id_line("A", mac="aa:aa:aa:aa:aa:aa"), 0)
    assert b.handle_line(loc_line(mac="bb:bb:bb:bb:bb:bb"), 10) == []
    assert b.handle_line('{"hello":"tessera-rid","fw":"0.1"}', 20) == []
    assert b.handle_line("not json at all", 30) == []
    assert len(b.handle_line(loc_line(mac="aa:aa:aa:aa:aa:aa"), 40)) == 1


def test_position_time_uses_the_drones_own_clock():
    from nodes.remoteid.bridge import position_time_ms
    hour = 3_600_000 * 498_889  # an hour boundary in December 2026, epoch ms
    heard = hour + 12_345  # heard 12.3 s past the hour
    assert position_time_ms(120, heard) == hour + 12_000  # measured at 12.0 s
    # measured just before the hour, heard just after: it belongs to the previous hour
    assert position_time_ms(35_998, hour + 300) == hour - 200
    assert position_time_ms(None, heard) == heard
    assert position_time_ms(18_000, heard) == heard  # 30 min off: drone clock not set


def test_reserved_accuracy_and_vertical_speed_limits():
    msg = bytearray(odid.encode_location(42.1, -72.5, alt_geom_m=120.0, vs_mps=62.0))
    assert odid.decode_message(bytes(msg))[0]["vs_mps"] == 62.0
    msg[19] = (msg[19] & 0xF0) | 14            # horizontal accuracy 14 is reserved
    struct.pack_into("<b", msg, 4, 125)        # 62.5 m/s is past the 62 m/s maximum
    loc = odid.decode_message(bytes(msg))[0]
    assert loc["h_acc"] is None and loc["vs_mps"] is None


# ---- drone Wi-Fi (kind "presence") ------------------------------------------------------

def test_drone_wifi_lines_become_presence_detections_at_most_every_5_s():
    from server.bench_test import check_detection

    b = RemoteIdBridge("rid-1")
    line = json.dumps({"src": "wifi_drone", "mac": "60:60:1F:AA:BB:CC", "rssi": -71, "ch": 1,
                       "match": "DJI Tello"})
    first = b.handle_line(line, 1_800_000_000_000)
    assert len(first) == 1
    det = first[0]
    assert det["kind"] == "presence" and det["id_hint"] == "wifi-60:60:1f:aa:bb:cc"
    assert det["make"] == "DJI Tello" and det["rssi_dbm"] == -71
    assert "lat" not in det and "ssid" not in det
    assert check_detection(det, now_ms=det["ts"]) == []
    assert b.handle_line(line, 1_800_000_002_000) == []          # too soon
    assert len(b.handle_line(line, 1_800_000_006_000)) == 1
    assert b.handle_line('{"src":"wifi_drone","mac":"bad"}', 1_800_000_007_000) == []


def test_presence_rules():
    from server.bench_test import check_detection

    ok = {"sensor_id": "rid-1", "sensor_type": "remoteid", "kind": "presence",
          "ts": 1_800_000_000_000, "id_hint": "wifi-60:60:1f:aa:bb:cc", "make": "DJI"}
    assert check_detection(ok, now_ms=ok["ts"]) == []
    assert check_detection({**ok, "lat": 42.1}, now_ms=ok["ts"])
    assert check_detection({**ok, "sensor_type": "camera"}, now_ms=ok["ts"])


def test_pipeline_alerts_once_for_a_drone_wifi_and_lists_it():
    from server.common.site import Site
    from server.pipeline import Pipeline

    p = Pipeline(Site(origin=(42.10, -72.56, 60.0), sensors=[], geofences=[]))
    det = {"sensor_id": "rid-1", "sensor_type": "remoteid", "kind": "presence",
           "ts": 1_800_000_000_000, "id_hint": "wifi-60:60:1f:aa:bb:cc", "make": "DJI Tello",
           "rssi_dbm": -70}
    for k in range(4):
        p.ingest({**det, "ts": det["ts"] + k * 5000})
        p.tick()
    snap = p.snapshot()
    alerts = [a for a in snap["alerts"] if "Drone Wi-Fi" in a["message"]]
    assert len(alerts) == 1 and alerts[0]["sensor_id"] == "rid-1" and alerts[0]["track_id"] is None
    assert "DJI Tello" in alerts[0]["message"]
    assert [d["make"] for d in snap["drone_wifi"]] == ["DJI Tello"]
    assert snap["tracks"] == []
    p.tick(det["ts"] / 1000 + 700)                              # quiet for over 10 minutes
    assert p.snapshot()["drone_wifi"] == []
