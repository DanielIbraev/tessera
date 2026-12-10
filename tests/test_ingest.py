from nodes.adsb.readsb import aircraft_to_detection, feed_now_seconds
from server.common.recording import JsonlWriter, load_sorted
from server.ingest.adsb_feed import to_detections

AC = {"hex": "A144B7", "flight": "N181DJ  ", "r": "N181DJ", "t": "P28A", "alt_baro": 3000,
      "alt_geom": 2775, "gs": 108.9, "track": 135.0, "baro_rate": -192, "lat": 41.84, "lon": -73.05,
      "nic": 10, "nac_p": 10, "sil": 3, "seen_pos": 0.4, "seen": 0.1, "rssi": -14.4,
      "category": "A1", "squawk": "1200", "type": "adsb_icao"}


def test_converts_units_and_keeps_trust_fields():
    d = aircraft_to_detection(AC, 1000.0, "adsb-1")
    assert d["ts"] == 999600 and d["id_hint"] == "a144b7" and d["callsign"] == "N181DJ"
    assert abs(d["alt_baro_m"] - 914.4) < 0.1 and abs(d["alt_geom_m"] - 845.8) < 0.1
    assert d["alt_m"] == d["alt_geom_m"]
    assert abs(d["gs_mps"] - 56.02) < 0.01 and abs(d["vrate_mps"] + 0.98) < 0.01
    for k in ("rssi_dbfs", "nic", "nac_p", "sil", "track_deg"):
        assert k in d


def test_skips_stale_and_positionless_and_ground():
    assert aircraft_to_detection({**AC, "seen_pos": 30}, 1000.0, "x") is None
    assert aircraft_to_detection({k: v for k, v in AC.items() if k != "lat"}, 1000.0, "x") is None
    ground = aircraft_to_detection({**AC, "alt_baro": "ground"}, 1000.0, "x")
    assert ground["on_ground"] and "alt_baro_m" not in ground


def test_public_feed_drops_rssi_and_dedupes():
    payload = {"now": 1_796_920_214_001, "ac": [AC]}  # adsb.lol gives 'now' in ms
    assert abs(feed_now_seconds(payload, 0) - 1_796_920_214.001) < 1e-6
    assert feed_now_seconds({"now": 1_796_920_214.0}, 0) == 1_796_920_214.0  # readsb, adsb.fi: s
    last = {}
    first = to_detections(payload, "adsb.lol", last)
    assert len(first) == 1 and "rssi_dbfs" not in first[0]
    assert first[0]["sensor_id"] == "net-adsb.lol"
    assert to_detections(payload, "adsb.lol", last) == []  # same position time


def test_jsonl_roundtrip(tmp_path):
    path = tmp_path / "rec.jsonl.gz"
    w = JsonlWriter(path)
    w.write({"ts": 2, "a": 1})
    w.write({"ts": 1, "a": 2})
    w.close()
    assert [r["ts"] for r in load_sorted(path)] == [1, 2]
