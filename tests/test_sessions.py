"""Simulating at any place: moving the site and its data, the place search, and the
per-visitor simulation sessions behind the API."""

import asyncio
import json

import numpy as np
import pytest
from fastapi.testclient import TestClient

from server import geocode
from server.api.app import AppState, create_app
from server.common.site import Geofence, Site
from server.sessions import Busy, SimBase, SimSessions, relocate

HOME = Site(origin=(42.10, -72.56, 60.0), name="Springfield College", sensors=[
    {"id": "adsb-1", "type": "adsb", "lat": 42.1003, "lon": -72.5604, "alt_m": 75.0},
    {"id": "mic-1", "type": "acoustic", "lat": 42.1001, "lon": -72.5601, "alt_m": 70.0}],
    geofences=[Geofence("Athletic fields", [[42.1015, -72.5635], [42.1015, -72.5595],
                                            [42.0990, -72.5595], [42.0990, -72.5635]])])
DENVER = (39.7392, -104.9903, 1585.0)
T0 = 1_800_000_000_000


def adsb(i, lat, lon, alt):
    return {"sensor_id": "adsb-1", "sensor_type": "adsb", "kind": "position", "ts": T0 + i * 1000,
            "lat": lat, "lon": lon, "alt_m": alt, "id_hint": "abc123", "confidence": 1.0,
            "rssi_dbfs": -20.0, "alt_baro_m": alt - 30.0, "alt_geom_m": alt}


def test_a_moved_site_keeps_every_sensor_and_zone_where_it_was_relative_to_the_origin():
    there = HOME.moved_to(*DENVER, "Denver")
    assert there.name == "Denver" and there.origin == DENVER
    for a, b in zip(HOME.sensors, there.sensors):
        assert a["id"] == b["id"] and a["type"] == b["type"]
        assert np.allclose(HOME.sensor_enu(a), there.sensor_enu(b), atol=0.01)
    assert np.allclose(HOME.geofences[0].polygon_en, there.geofences[0].polygon_en, atol=0.01)
    assert there.geofences[0].name == "Test zone"  # not "Athletic fields" in Denver
    assert HOME.sensors[0]["lat"] == 42.1003  # the home site is untouched


def test_relocated_detections_keep_their_offsets_and_altitude_gap():
    dets = [adsb(0, 42.15, -72.50, 3000.0), adsb(1, 42.16, -72.49, 3050.0),
            {"sensor_id": "mic-1", "sensor_type": "acoustic", "kind": "sound", "ts": T0 + 500,
             "drone": False, "level_db": -50.0}]
    there = HOME.moved_to(*DENVER, "Denver")
    moved = relocate(dets, HOME, there, shift_ms=5000)
    assert [d["ts"] for d in moved] == [d["ts"] + 5000 for d in dets]
    for a, b in zip(dets[:2], moved[:2]):
        ea = HOME.frame.to_enu(a["lat"], a["lon"], a["alt_m"])
        eb = there.frame.to_enu(b["lat"], b["lon"], b["alt_m"])
        assert np.allclose(ea, eb, atol=0.2)
        assert b["alt_geom_m"] - b["alt_baro_m"] == pytest.approx(a["alt_geom_m"] - a["alt_baro_m"], abs=0.11)
        assert b["alt_m"] == pytest.approx(a["alt_m"] - 60.0 + 1585.0, abs=2.0)  # same height above ground
    assert moved[2]["level_db"] == -50.0 and "lat" not in moved[2]
    assert dets[0]["lat"] == 42.15 and dets[0]["ts"] == T0  # the originals are untouched


def test_place_search_reads_coordinates_itself_and_rate_limits_the_rest(monkeypatch):
    calls = []

    def fake(params):
        calls.append(params["q"])
        return [{"display_name": "Denver, Colorado, United States, North America", "lat": "39.74", "lon": "-104.99"}]

    assert geocode.search("39.74, -104.99", fetch=fake) == [{"name": "39.7400, -104.9900", "lat": 39.74, "lon": -104.99}]
    assert geocode.search("39.74 -104.99", fetch=fake)[0]["lat"] == 39.74
    assert calls == []  # coordinates never leave the server
    monkeypatch.setattr(geocode, "_cache", {})
    r = geocode.search("Denver", fetch=fake)
    assert r == [{"name": "Denver, Colorado, United States", "lat": 39.74, "lon": -104.99}]
    geocode.search("  denver ", fetch=fake)  # same place, from the cache
    assert calls == ["Denver"]
    assert geocode.search("x", fetch=fake) == [] and geocode.parse_latlon("95, 10") is None


def small_base() -> SimBase:
    track = [adsb(i, 42.10 + 0.001 * i, -72.50, 3000.0) for i in range(30)]
    return SimBase(site=HOME, detections=track, answer_key={"abc123": {"kind": "ghost", "callsign": None}},
                   rssi=None, camera=None, calibration_info={}, start_ms=T0)


def make_app(max_sessions=2):
    home = AppState(site_public=HOME.public_dict(), mode="live")
    sims = SimSessions(HOME, max_sessions=max_sessions, start_at_s=5.0)
    sims.base = small_base()
    return create_app(home, sims=sims), sims


def test_a_visitor_starts_a_simulation_somewhere_else_and_the_home_site_is_unchanged():
    app, sims = make_app()
    with TestClient(app) as c:
        r = c.post("/api/sim", json={"lat": DENVER[0], "lon": DENVER[1], "ground_alt_m": DENVER[2], "name": "Denver"})
        assert r.status_code == 200
        sid = r.json()["session"]
        cfg = c.get(f"/api/config?session={sid}").json()
        assert cfg["mode"] == "sim" and cfg["site"]["name"] == "Denver"
        assert cfg["site"]["origin"]["lat"] == pytest.approx(DENVER[0])
        assert cfg["home"] == {"name": "Springfield College", "mode": "live"} and cfg["sim_anywhere"]
        home = c.get("/api/config").json()
        assert home["mode"] == "live" and home["site"]["name"] == "Springfield College"
        with c.websocket_connect(f"/ws?session={sid}") as ws:
            assert json.loads(ws.receive_text())["name"] == "Denver"
            snap = json.loads(ws.receive_text())  # the session's own ticker
            assert snap["type"] == "snapshot"
        assert c.post(f"/api/playback?session={sid}", json={"paused": True}).json()["paused"] is True
        assert c.get(f"/api/answer-key?session={sid}").json()["abc123"]["kind"] == "ghost"
        assert c.get("/api/config?session=nope").status_code == 404
        with c.websocket_connect("/ws?session=nope") as ws:
            with pytest.raises(Exception):
                ws.receive_text()  # closed: that simulation has ended


def test_bad_places_are_refused():
    app, _ = make_app()
    with TestClient(app) as c:
        assert c.post("/api/sim", json={"lat": 91, "lon": 0}).status_code == 400
        assert c.post("/api/sim", json={"lon": 0}).status_code == 400
        assert c.post("/api/sim", json={"lat": 10, "lon": 0, "ground_alt_m": 20000}).status_code == 400


def test_sessions_are_capped_and_idle_ones_end():
    async def run():
        sims = SimSessions(HOME, max_sessions=1, start_at_s=5.0, idle_s=60)
        sims.base = small_base()
        a = await sims.open(10.0, 10.0, 0.0, "A")
        a.state.clients.add(object())  # someone is watching A
        with pytest.raises(Busy):
            await sims.open(11.0, 11.0, 0.0, "B")
        a.state.clients.clear()  # they left: B may take A's slot
        b = await sims.open(11.0, 11.0, 0.0, "B")
        assert list(sims.sessions) == [b.id]
        sims.sweep(now=0.0)
        sims.sweep(now=1e12)  # long after anyone watched
        assert sims.sessions == {}
        await asyncio.sleep(0)  # let the cancelled tasks finish
        off = SimSessions(HOME, max_sessions=0)
        with pytest.raises(Busy):
            await off.open(1.0, 1.0, 0.0, "x")
    asyncio.run(run())
