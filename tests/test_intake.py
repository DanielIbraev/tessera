"""Signed messages, the message contract and the intake gate."""

import json

import pytest

from server.bench_test import check_detection
from server.common import bus, messages, signing
from server.ingest.gate import CLOCK_WARN_S, MAX_OFFSET_S, UNKNOWN, Gate

NOW = 1_765_400_000_000  # ms
KEY = "11" * 32
OTHER = "22" * 32


def adsb(ts=NOW, **kw):
    return {"sensor_id": "adsb-1", "sensor_type": "adsb", "kind": "position", "ts": ts,
            "lat": 42.1, "lon": -72.5, "alt_m": 3000.0, "id_hint": "a1b2c3", "rssi_dbfs": -20.5,
            "gs_mps": 120.25, **kw}


def sound(**kw):
    return {"sensor_id": "mic-1", "sensor_type": "acoustic", "kind": "sound", "ts": NOW,
            "drone": True, "level_db": -40.0, "confidence": 0.8, "fundamental_hz": 165.0, "harmonics": 5, **kw}


# ---- signing ----------------------------------------------------------------------

def test_sign_and_verify_round_trip_through_json():
    msg = signing.sign(adsb(), KEY)
    wire = json.loads(json.dumps(msg, separators=(",", ":")))  # what the server receives
    assert signing.verify(wire, KEY)
    assert not signing.verify(wire, OTHER)


def test_any_change_breaks_the_signature():
    msg = signing.sign(adsb(), KEY)
    assert not signing.verify({**msg, "lat": 42.1000001}, KEY)
    assert not signing.verify({**msg, "extra": 1}, KEY)
    assert not signing.verify({k: v for k, v in msg.items() if k != "sig"}, KEY)


def test_key_order_does_not_matter():
    msg = adsb()
    reordered = dict(reversed(list(msg.items())))
    assert signing.signature(msg, KEY) == signing.signature(reordered, KEY)


def test_new_key_shared_by_one_pis_sensors(tmp_path):
    path = tmp_path / "keys.json"
    k = signing.new_key(["rid-1", "mic-1"], path)
    keys = signing.load_keys(path)
    assert keys == {"rid-1": k, "mic-1": k} and len(k) == 64
    assert (path.stat().st_mode & 0o777) == 0o600


def test_publish_adds_version_and_signs_detections(monkeypatch):
    sent = []

    class Client:
        def publish(self, topic, payload, qos):
            sent.append((topic, json.loads(payload)))

    monkeypatch.setenv(signing.ENV_KEY, KEY)
    bus.publish(Client(), "tessera/detections/adsb", adsb())
    bus.publish(Client(), bus.TRACKS, {"type": "snapshot"})
    (_, det), (_, snap) = sent
    assert det["v"] == 1 and signing.verify(det, KEY)
    assert "sig" not in snap and "v" not in snap  # only detections are signed

    monkeypatch.delenv(signing.ENV_KEY)
    sent.clear()
    bus.publish(Client(), "tessera/detections/adsb", adsb())
    assert "sig" not in sent[0][1]


# ---- the contract -----------------------------------------------------------------

GOOD = [adsb(), adsb(sensor_id="net-adsblol", rssi_dbfs=None), sound(), sound(drone=False, confidence=None,
        fundamental_hz=None, harmonics=None),
        {"sensor_id": "cam-1", "sensor_type": "camera", "kind": "bearings", "ts": NOW, "width": 640, "height": 480,
         "detections": [{"u_px": 10, "v_px": 20, "bearing_deg": 90, "elevation_deg": 10, "confidence": 0.5, "label": "airplane"}]},
        {"sensor_id": "rid-1", "sensor_type": "remoteid", "kind": "position", "ts": NOW, "lat": 42.0, "lon": -72.0,
         "alt_m": 120.0, "id_hint": "1581F5FKD", "transport": "ble", "rssi_dbm": -70},
        {"sensor_id": "rid-1", "sensor_type": "remoteid", "kind": "presence", "ts": NOW, "id_hint": "wifi-aa:bb",
         "make": "dji", "rssi_dbm": -60}]
GOOD[1] = {k: v for k, v in GOOD[1].items() if v is not None}
GOOD[3] = {k: v for k, v in GOOD[3].items() if v is not None}

BAD = [
    adsb(lat=91.0),                      # off the globe
    adsb(id_hint="A1B2C3"),              # not lowercase hex
    {k: v for k, v in adsb().items() if k != "rssi_dbfs"},  # our receiver must send signal strength
    adsb(operator_lat=42.0),             # privacy: never operator data
    adsb(ts=NOW // 1000),                # seconds, not milliseconds
    sound(audio=[0.1, 0.2]),             # privacy: never audio
    sound(lat=42.0),                     # sound has no position
    {**GOOD[4], "detections": [{**GOOD[4]["detections"][0], "label": "person"}]},  # privacy
    {**GOOD[4], "detections": [{**GOOD[4]["detections"][0], "u_px": 700}]},  # outside the frame
    {**GOOD[6], "lat": 42.0},            # presence has no position
    {**GOOD[5], "rssi_dbm": 5},          # dBm is negative
    {"sensor_id": "x", "sensor_type": "radar", "kind": "position", "ts": NOW},
]


@pytest.mark.parametrize("msg", GOOD)
def test_good_messages_pass_both_checks(msg):
    assert messages.problems(msg) == []
    assert check_detection(msg, now_ms=NOW) == []


@pytest.mark.parametrize("msg", BAD)
def test_bad_messages_fail_both_checks(msg):
    # the typed contract and bench_test's plain-English rules must agree
    assert messages.problems(msg)
    assert check_detection(msg, now_ms=NOW)


def test_versions():
    assert messages.problems({**adsb(), "v": 1}) == []
    assert "version" in messages.problems({**adsb(), "v": 2})[0]


def test_json_schema_is_written_and_current():
    schema = messages.json_schema()
    assert schema["title"].endswith("version 1")
    assert messages.SCHEMA_PATH.exists(), "run python -m server.common.messages"
    assert json.loads(messages.SCHEMA_PATH.read_text()) == schema, "schema file is stale: run python -m server.common.messages"


# ---- the gate ---------------------------------------------------------------------

def test_signed_gate_lets_signed_messages_through():
    gate = Gate({"adsb-1": KEY})
    assert gate.require_signed
    assert gate.check(signing.sign(adsb(), KEY), NOW + 50) is None
    assert gate.sensors["adsb-1"].accepted == 1


def test_signed_gate_refuses_forgeries_and_replays():
    gate = Gate({"adsb-1": KEY})
    good = signing.sign(adsb(), KEY)
    assert gate.check(adsb(), NOW) == "unsigned"
    assert gate.check(signing.sign(adsb(), OTHER), NOW) == "bad signature"
    assert gate.check({**good, "lat": 40.0}, NOW) == "bad signature"  # tampered
    assert gate.check(good, NOW) is None
    assert gate.check(good, NOW + 1000) == "replayed"  # the same message sent again
    assert gate.check(signing.sign(adsb(sensor_id="adsb-9"), KEY), NOW) == "unknown sensor"
    assert gate.sensors["adsb-1"].rejected == {"unsigned": 1, "bad signature": 2, "replayed": 1}
    assert gate.sensors[UNKNOWN].rejected == {"unknown sensor": 1}  # never a new entry per made-up id


def test_old_recording_replayed_live_is_refused_by_the_clock():
    gate = Gate({"adsb-1": KEY})
    old = signing.sign(adsb(ts=NOW - int((MAX_OFFSET_S + 5) * 1000)), KEY)
    assert gate.check(old, NOW) == "clock"


def test_unsigned_gate_checks_the_contract_only():
    gate = Gate()
    assert not gate.require_signed
    assert gate.check(adsb(), NOW) is None
    assert gate.check(adsb(lat=91.0), NOW) == "contract"
    assert "lat" in gate.sensors["adsb-1"].last_problem


def test_gate_measures_each_sensors_clock():
    gate = Gate()
    for i in range(20):
        gate.check(adsb(ts=NOW + i * 1000 + 800), NOW + i * 1000)  # 0.8 s fast
        gate.check(sound(ts=NOW + i * 1000 - 30), NOW + i * 1000)  # 30 ms of network delay
    s = gate.summary()["sensors"]
    assert s["adsb-1"]["clock_offset_s"] == pytest.approx(0.8) and s["adsb-1"]["clock_ok"] is False
    assert s["mic-1"]["clock_offset_s"] == pytest.approx(-0.03) and s["mic-1"]["clock_ok"] is True
    assert 0.8 > CLOCK_WARN_S > 0.03


def test_no_clock_verdict_for_recordings_and_the_simulator():
    # Their message times are data time, which the playback clock may be catching up to:
    # a sensor must not look 20 s slow just because the sim started fast-forwarding.
    gate = Gate(check_clock=False)
    for i in range(20):
        assert gate.check(adsb(ts=NOW - 25_000 + i * 1000), NOW + i * 1000) is None
    s = gate.summary()["sensors"]["adsb-1"]
    assert s["accepted"] == 20
    assert s["clock_offset_s"] is None and s["clock_ok"] is None


def test_refusals_become_one_alert_per_sensor_and_reason():
    gate = Gate({"adsb-1": KEY})
    for i in range(5):
        gate.check(signing.sign(adsb(ts=NOW + i), OTHER), NOW + i)
    gate.check(adsb(), NOW)
    assert [("adsb-1" in e["message"], "signature" in e["message"] or "not signed" in e["message"])
            for e in gate.events] == [(True, True), (True, True)]
