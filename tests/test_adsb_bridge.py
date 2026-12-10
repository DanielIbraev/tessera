import copy
import json

from nodes.adsb.bridge import poll_once, read_aircraft_json
from server.common.bus import detection_topic

NOW = 1_765_000_000.0  # readsb's "now", seconds


def fake_payload():
    """A small aircraft.json like readsb writes: one airborne plane with everything, one
    with no position yet, one on the ground, and one whose position is too old."""
    return {
        "now": NOW,
        "messages": 123456,
        "aircraft": [
            {"hex": "A1B2C3", "type": "adsb_icao", "flight": "UAL123  ", "alt_baro": 3000,
             "alt_geom": 3100, "gs": 200.0, "track": 90.0, "baro_rate": 640, "lat": 42.1,
             "lon": -72.5, "nic": 8, "nac_p": 9, "sil": 3, "seen_pos": 0.5, "seen": 0.1,
             "rssi": -12.3},
            {"hex": "abc001", "flight": "NOPOS1  ", "alt_baro": 12000, "seen": 0.4,
             "rssi": -25.0},
            {"hex": "abc002", "type": "adsb_icao", "alt_baro": "ground", "gs": 3.0,
             "lat": 42.2, "lon": -72.6, "seen_pos": 1.0, "rssi": -30.1},
            {"hex": "abc003", "alt_baro": 9000, "lat": 42.3, "lon": -72.7, "seen_pos": 45.0},
        ],
    }


def test_first_poll_converts_aircraft_with_a_recent_position():
    last_ts = {}
    dets = poll_once(fake_payload(), last_ts, "adsb-1")
    by_hex = {d["id_hint"]: d for d in dets}
    assert set(by_hex) == {"a1b2c3", "abc002"}  # no position and stale position skipped

    plane = by_hex["a1b2c3"]
    assert plane["sensor_id"] == "adsb-1"
    assert plane["sensor_type"] == "adsb"
    assert plane["kind"] == "position"
    assert plane["ts"] == int((NOW - 0.5) * 1000)
    assert plane["rssi_dbfs"] == -12.3  # our own receiver: signal strength is kept
    assert plane["alt_baro_m"] == round(3000 * 0.3048, 1)
    assert plane["alt_geom_m"] == round(3100 * 0.3048, 1)
    assert plane["callsign"] == "UAL123"
    assert (plane["nic"], plane["nac_p"], plane["sil"]) == (8, 9, 3)
    assert detection_topic(plane) == "tessera/detections/adsb"

    ground = by_hex["abc002"]
    assert ground["on_ground"] is True
    assert "alt_baro_m" not in ground
    assert ground["rssi_dbfs"] == -30.1

    assert last_ts == {"a1b2c3": plane["ts"], "abc002": ground["ts"]}


def test_second_identical_poll_sends_nothing():
    last_ts = {}
    poll_once(fake_payload(), last_ts, "adsb-1")
    assert poll_once(fake_payload(), last_ts, "adsb-1") == []


def test_one_second_later_only_the_new_position_is_sent():
    last_ts = {}
    poll_once(fake_payload(), last_ts, "adsb-1")

    later = copy.deepcopy(fake_payload())
    later["now"] = NOW + 1.0
    plane, _, ground, _ = later["aircraft"]
    plane["seen_pos"] = 0.2           # a new position report arrived
    plane["lat"] = 42.1005
    ground["seen_pos"] = 2.0          # still the same report as before, just older
    dets = poll_once(later, last_ts, "adsb-1")

    assert [d["id_hint"] for d in dets] == ["a1b2c3"]
    assert dets[0]["ts"] == int((NOW + 0.8) * 1000)
    assert dets[0]["rssi_dbfs"] == -12.3
    assert last_ts["a1b2c3"] == dets[0]["ts"]


def test_rounding_jitter_is_not_a_new_position():
    # readsb rounds now and seen_pos to 0.1 s, so the same report can move by 0.1 s.
    last_ts = {}
    poll_once(fake_payload(), last_ts, "adsb-1")
    later = copy.deepcopy(fake_payload())
    later["now"] = NOW + 1.0
    later["aircraft"][0]["seen_pos"] = 1.4   # ts moves by 0.1 s: same report
    later["aircraft"][2]["seen_pos"] = 2.0
    assert poll_once(later, last_ts, "adsb-1") == []


def test_aircraft_that_left_are_forgotten():
    last_ts = {}
    poll_once(fake_payload(), last_ts, "adsb-1")
    only_ground = fake_payload()
    only_ground["aircraft"] = [only_ground["aircraft"][2]]
    poll_once(only_ground, last_ts, "adsb-1")
    assert set(last_ts) == {"abc002"}


def test_missing_or_half_written_file_is_skipped(tmp_path):
    assert read_aircraft_json(str(tmp_path / "nope.json")) is None
    partial = tmp_path / "aircraft.json"
    partial.write_text('{"now": 1765000000.0, "aircraft": [{"hex": "a1b2')
    assert read_aircraft_json(str(partial)) is None
    good = tmp_path / "good.json"
    good.write_text(json.dumps(fake_payload()))
    assert read_aircraft_json(str(good))["now"] == NOW
