import json
import re

from fastapi.testclient import TestClient

from server.api.app import AppState, create_app
from server.playback import PlayClock


def make_client(answer_key=None, clock=None, track_history=None):
    state = AppState(site_public={"origin": {"lat": 42.1, "lon": -72.56, "alt_m": 60},
                                  "sensors": [], "geofences": []},
                     mode="replay", cesium_token="", answer_key=answer_key,
                     clock=clock, track_history=track_history)
    state.latest = json.dumps({"type": "snapshot", "ts": 1, "tracks": []})
    return TestClient(create_app(state)), state


def test_page_and_config():
    client, _ = make_client()
    assert "TESSERA" in client.get("/").text
    assert client.get("/static/app.js").status_code == 200
    cfg = client.get("/api/config").json()
    assert cfg["mode"] == "replay" and cfg["has_answer_key"] is False
    assert cfg["site"]["origin"]["lat"] == 42.1


def test_page_stamps_its_files_so_browsers_never_mix_versions():
    client, _ = make_client()
    page = client.get("/")
    assert page.headers["cache-control"] == "no-cache"
    for name in ("style.css", "intro.js", "app.js"):
        assert re.search(rf'/static/{name}\?v=\d+"', page.text), name
    assert client.get("/static/intro.js").headers["cache-control"] == "no-cache"


def test_websocket_sends_site_then_latest_snapshot():
    client, state = make_client()
    with client.websocket_connect("/ws") as ws:
        assert json.loads(ws.receive_text())["type"] == "site"
        assert json.loads(ws.receive_text())["type"] == "snapshot"
        assert len(state.clients) == 1


def test_answer_key_only_in_simulation():
    client, _ = make_client()
    assert client.get("/api/answer-key").json() == {}
    client2, _ = make_client({"abc123": {"kind": "ghost"}})
    assert client2.get("/api/config").json()["has_answer_key"] is True
    assert client2.get("/api/answer-key").json()["abc123"]["kind"] == "ghost"


def test_playback_control():
    client, _ = make_client()
    assert client.post("/api/playback", json={"paused": True}).status_code == 409  # live
    clock = PlayClock(0.0)
    client, _ = make_client(clock=clock)
    r = client.post("/api/playback", json={"paused": True, "speed": 5})
    assert r.status_code == 200 and r.json()["paused"] is True and clock.speed == 5
    assert client.post("/api/playback", json={"speed": 999}).status_code == 400


def test_track_history_endpoint():
    client, _ = make_client(track_history=lambda tid: {"id": tid, "trust": [], "altitude": []} if tid == "t1" else None)
    assert client.get("/api/tracks/t1/history").json()["id"] == "t1"
    assert client.get("/api/tracks/zz/history").status_code == 404
