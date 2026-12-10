import json

from fastapi.testclient import TestClient

from server.api.app import AppState, create_app


def make_client(answer_key=None):
    state = AppState(site_public={"origin": {"lat": 42.1, "lon": -72.56, "alt_m": 60},
                                  "sensors": [], "geofences": []},
                     mode="replay", cesium_token="", answer_key=answer_key)
    state.latest = json.dumps({"type": "snapshot", "ts": 1, "tracks": []})
    return TestClient(create_app(state)), state


def test_page_and_config():
    client, _ = make_client()
    assert "TESSERA" in client.get("/").text
    assert client.get("/static/app.js").status_code == 200
    cfg = client.get("/api/config").json()
    assert cfg["mode"] == "replay" and cfg["has_answer_key"] is False
    assert cfg["site"]["origin"]["lat"] == 42.1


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
