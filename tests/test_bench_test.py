"""check_detection: good messages pass, and each kind of mistake is caught."""

import json

import pytest

from server.bench_test import Tally, check_detection, report

NOW_MS = 1_765_000_000_000  # "now" for every check, so the clock test is repeatable


def adsb(**changes):
    """A good message from our own ADS-B receiver, like nodes/adsb/bridge.py sends."""
    msg = {"sensor_id": "adsb-1", "sensor_type": "adsb", "ts": NOW_MS - 500,
           "kind": "position", "lat": 42.1, "lon": -72.5, "alt_m": 944.9,
           "id_hint": "a1b2c3", "confidence": 1.0, "callsign": "UAL123",
           "on_ground": False, "alt_baro_m": 914.4, "alt_geom_m": 944.9, "gs_mps": 102.89,
           "track_deg": 90.0, "vrate_mps": 3.25, "nic": 8, "nac_p": 9, "sil": 3,
           "rssi_dbfs": -12.3}
    msg.update(changes)
    return msg


def camera(detections=None, **changes):
    """A good camera frame, like nodes/camera/detect.py sends."""
    if detections is None:
        detections = [{"u_px": 652.0, "v_px": 431.5, "bearing_deg": 91.2,
                       "elevation_deg": 32.4, "confidence": 0.71, "label": "airplane"}]
    msg = {"sensor_id": "cam-1", "sensor_type": "camera", "ts": NOW_MS, "kind": "bearings",
           "width": 1280, "height": 960, "detections": detections}
    msg.update(changes)
    return msg


def remoteid(**changes):
    """A good Remote ID position with every optional field."""
    msg = {"sensor_id": "rid-1", "sensor_type": "remoteid", "ts": NOW_MS - 200,
           "kind": "position", "lat": 42.1001, "lon": -72.5602, "alt_m": 95.0,
           "id_hint": "1581F5FKD229400BJ6M1", "confidence": 1.0,
           "alt_baro_m": 98.0, "alt_geom_m": 95.0, "height_m": 30.5, "height_ref": "takeoff",
           "gs_mps": 4.25, "track_deg": 270.0, "vrate_mps": -0.5, "on_ground": False,
           "nac_p": 10, "ua_type": "helicopter_or_multirotor", "id_type": "serial_number",
           "rssi_dbm": -71, "transport": "ble"}
    msg.update(changes)
    return msg


def check(msg):
    return check_detection(msg, now_ms=NOW_MS)


def mentions(problems, *words):
    """True if one problem mentions all the words."""
    return any(all(w in p for w in words) for p in problems)


def without(msg, key):
    return {k: v for k, v in msg.items() if k != key}


# ---- good messages ---------------------------------------------------------------------

def test_good_messages_have_no_problems():
    assert check(adsb()) == []
    assert check(camera()) == []
    assert check(camera(detections=[])) == []  # an empty frame is evidence too
    assert check(remoteid()) == []
    assert check(without(remoteid(), "transport")) == []  # optional fields can be left out


def test_public_feed_without_rssi_is_fine():
    msg = without(adsb(sensor_id="net-adsb.lol"), "rssi_dbfs")
    assert check(msg) == []


def test_readsb_non_icao_address_is_fine():
    assert check(adsb(id_hint="~a1b2c3")) == []


def test_default_clock_is_this_computer():
    import time
    msg = adsb(ts=int(time.time() * 1000))
    assert check_detection(msg) == []


# ---- common fields -----------------------------------------------------------------------

@pytest.mark.parametrize("key", ["sensor_id", "sensor_type", "ts", "kind"])
def test_missing_required_field(key):
    assert mentions(check(without(adsb(), key)), "missing", key)


def test_not_an_object():
    assert check(["not", "a", "dict"]) == ["not a JSON object"]
    assert check(None) == ["not a JSON object"]


def test_wrong_types():
    assert mentions(check(adsb(sensor_id="")), "sensor_id", "non-empty string")
    assert mentions(check(adsb(ts="1765000000000")), "ts", "whole number")
    assert mentions(check(adsb(ts=float(NOW_MS))), "ts", "whole number")
    assert mentions(check(adsb(lat="42.1")), "lat", "a number")
    assert mentions(check(adsb(lat=True)), "lat", "a number")
    assert mentions(check(adsb(alt_m=None)), "alt_m", "a number")
    assert mentions(check(adsb(nic=8.5)), "nic", "whole number")
    assert mentions(check(adsb(id_hint=123)), "id_hint", "string")


def test_unknown_sensor_type_and_kind():
    assert mentions(check(adsb(sensor_type="lidar")), "unknown sensor_type")
    assert mentions(check(adsb(kind="track")), "kind", "'track'")


def test_kind_must_match_sensor_type():
    assert mentions(check(camera(kind="position", lat=1, lon=2, alt_m=3)), "camera", "bearings")


def test_lat_lon_out_of_range():
    assert mentions(check(adsb(lat=95.0)), "lat", "above 90")
    assert mentions(check(adsb(lon=-181.0)), "lon", "below -180")


def test_altitude_in_feet_is_caught():
    assert mentions(check(adsb(alt_m=11_582 / 0.3048)), "alt_m", "above")


def test_ts_in_seconds_or_microseconds():
    assert mentions(check(adsb(ts=NOW_MS // 1000)), "seconds")
    assert mentions(check(adsb(ts=NOW_MS * 1000)), "too big")


def test_ts_far_from_now():
    assert mentions(check(adsb(ts=NOW_MS - 3_600_000)), "3600 s behind")
    assert mentions(check(adsb(ts=NOW_MS + 120_000)), "120 s ahead")
    assert check(adsb(ts=NOW_MS - 10_000)) == []  # 10 s old is normal for ADS-B


def test_confidence_outside_0_to_1():
    assert mentions(check(adsb(confidence=1.5)), "confidence", "above 1")
    assert mentions(check(adsb(confidence=-0.1)), "confidence", "below 0")
    bad = [{**camera()["detections"][0], "confidence": 71}]
    assert mentions(check(camera(detections=bad)), "detections[0]", "confidence")


# ---- camera frames ----------------------------------------------------------------------

@pytest.mark.parametrize("key", ["width", "height", "detections"])
def test_bearings_frame_missing_field(key):
    assert mentions(check(without(camera(), key)), "missing", key)


def test_bearings_frame_bad_shapes():
    assert mentions(check(camera(width=0)), "width", "below 1")
    assert mentions(check(camera(detections="none")), "detections", "list")
    assert mentions(check(camera(detections=[42])), "detections[0]", "object")


def test_detection_missing_a_field():
    det = without(camera()["detections"][0], "elevation_deg")
    assert mentions(check(camera(detections=[det])), "detections[0]", "missing elevation_deg")


def test_detection_outside_the_frame_or_sky():
    det = camera()["detections"][0]
    assert mentions(check(camera(detections=[{**det, "u_px": 1300.0}])), "u_px", "above 1280")
    assert mentions(check(camera(detections=[{**det, "bearing_deg": -5.0}])), "bearing_deg")
    assert mentions(check(camera(detections=[{**det, "elevation_deg": 91.0}])), "elevation_deg")


def test_person_label_is_a_privacy_problem():
    det = {**camera()["detections"][0], "label": "person"}
    assert mentions(check(camera(detections=[det])), "person", "privacy")


# ---- ADS-B -----------------------------------------------------------------------------

def test_rssi_on_public_feed_sensor():
    assert mentions(check(adsb(sensor_id="net-adsb.lol")), "rssi_dbfs", "net-")


def test_own_receiver_must_send_rssi():
    assert mentions(check(without(adsb(), "rssi_dbfs")), "missing rssi_dbfs")


def test_adsb_field_ranges():
    assert mentions(check(adsb(rssi_dbfs=3.0)), "rssi_dbfs", "above 0")
    assert mentions(check(adsb(gs_mps=-1.0)), "gs_mps", "below 0")
    assert mentions(check(adsb(track_deg=400.0)), "track_deg")
    assert mentions(check(adsb(nac_p=12)), "nac_p", "above 11")
    assert mentions(check(adsb(id_hint="A1B2C3")), "ICAO hex")


# ---- Remote ID --------------------------------------------------------------------------

@pytest.mark.parametrize("key", ["lat", "lon", "alt_m", "id_hint"])
def test_remoteid_missing_required_field(key):
    assert mentions(check(without(remoteid(), key)), "missing", key)


@pytest.mark.parametrize("key", ["operator_lat", "operator_lon", "pilot_alt_m",
                                 "OperatorID", "operator_id"])
def test_remoteid_operator_or_pilot_fields_are_a_privacy_problem(key):
    assert mentions(check(remoteid(**{key: 42.0})), "privacy", key)


def test_remoteid_choices_and_ranges():
    assert mentions(check(remoteid(height_ref="sea")), "height_ref")
    assert mentions(check(remoteid(transport="lora")), "transport")
    assert mentions(check(remoteid(nac_p=13)), "nac_p", "above 12")
    assert mentions(check(remoteid(nac_p=12)), "nac_p") is False
    assert mentions(check(remoteid(rssi_dbm=5)), "rssi_dbm", "negative")
    assert mentions(check(remoteid(rssi_dbm=0)), "rssi_dbm", "negative")
    assert mentions(check(remoteid(ua_type=3)), "ua_type", "string")
    assert mentions(check(remoteid(on_ground="no")), "on_ground", "true or false")


def test_remoteid_unknown_values_that_leaked_through():
    # Remote ID's own "unknown" codes should be dropped by the bridge, not published.
    assert mentions(check(remoteid(gs_mps=255.0)), "gs_mps")
    assert mentions(check(remoteid(track_deg=361.0)), "track_deg")
    assert mentions(check(remoteid(vrate_mps=63.0)), "vrate_mps")
    assert mentions(check(remoteid(alt_m=-1000.0)), "alt_m")


def test_remoteid_vertical_speed_uses_the_adsb_name():
    msg = without(remoteid(), "vrate_mps")
    assert mentions(check({**msg, "vs_mps": 1.0}), "vs_mps", "vrate_mps")


# ---- the table ----------------------------------------------------------------------------

def test_report_passes_clean_sensors_and_fails_silent_ones():
    tally = Tally()
    for _ in range(4):
        tally.add("tessera/detections/adsb", json.dumps(adsb()).encode(), now_ms=NOW_MS)
    tally.add("tessera/detections/camera", json.dumps(camera(width=0)).encode(), now_ms=NOW_MS)
    tally.add("tessera/detections/adsb", b"{not json", now_ms=NOW_MS)

    site = [{"id": "adsb-1", "type": "adsb"}, {"id": "cam-1", "type": "camera"},
            {"id": "rid-1", "type": "remoteid"}]
    lines, all_ok = report(tally, site, seconds=2.0)
    text = "\n".join(lines)

    assert all_ok is False
    assert any(line.startswith("adsb-1") and line.endswith("PASS") and " 2.0 " in line
               for line in lines)
    assert any(line.startswith("cam-1") and line.endswith("FAIL") for line in lines)
    assert any(line.startswith("rid-1") and "sent nothing" in line for line in lines)
    assert "not a JSON object" in text
    assert "1 of 4 sensors passed" in text


def test_report_flags_wrong_topic():
    tally = Tally()
    tally.add("tessera/detections/camera", json.dumps(adsb()).encode(), now_ms=NOW_MS)
    lines, all_ok = report(tally, [], seconds=1.0)
    assert all_ok is False
    assert "should be tessera/detections/adsb" in "\n".join(lines)


def test_sound_rules():
    from server.bench_test import check_detection

    now = 1_800_000_000_000
    quiet = {"sensor_id": "mic-1", "sensor_type": "acoustic", "kind": "sound", "ts": now,
             "drone": False, "level_db": -52.0}
    heard = {**quiet, "drone": True, "level_db": -30.0, "confidence": 0.8,
             "fundamental_hz": 183.0, "harmonics": 6, "bearing_deg": 47.0}
    assert check_detection(quiet, now_ms=now) == []
    assert check_detection(heard, now_ms=now) == []
    assert check_detection({**quiet, "drone": "no"}, now_ms=now)               # must be true/false
    assert check_detection({**heard, "fundamental_hz": None}, now_ms=now)      # a drone needs its pitch
    assert check_detection({**quiet, "lat": 42.1}, now_ms=now)                 # no position
    assert check_detection({**quiet, "audio": [0.1, 0.2]}, now_ms=now)         # never audio
    assert check_detection({**quiet, "level_db": 3.0}, now_ms=now)             # dBFS is never above 0
    assert check_detection({**quiet, "kind": "position"}, now_ms=now)          # wrong kind for a mic
    assert check_detection({**quiet, "sensor_type": "camera"}, now_ms=now)     # only a mic sends sound
