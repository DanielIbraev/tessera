"""Operators' reviews of alerts: the pipeline, the audit log, labels and the API."""

import json

import pytest
from fastapi.testclient import TestClient

from server.api.app import AppState, create_app
from server.audit import AuditLog, labels, read_all
from server.pipeline import Pipeline
from tests.test_pipeline import site


def pipeline_with_alerts(tmp_path, mode="live"):
    p = Pipeline(site(), mode=mode, audit=AuditLog(tmp_path))
    p._alert(100.0, "T1", "spoof_suspected", "TSR1 may be spoofed", icao="abc123")
    p._alert(101.0, "T2", "spoof_suspected", "TSR2 may be spoofed", icao="def456")
    p._alert(102.0, None, "intake", "Messages claiming to be adsb-1 failed the signature check", "adsb-1")
    return p


def test_alerts_have_unique_ids(tmp_path):
    p = pipeline_with_alerts(tmp_path)
    ids = [a["id"] for a in p.alerts]
    assert len(set(ids)) == 3 and all(ids)


def test_review_marks_the_alert_and_appends_to_the_log(tmp_path):
    p = pipeline_with_alerts(tmp_path)
    a = p.alerts[-1]  # the first spoof alert
    p.review(a["id"], "ack", by="dan", at_ms=1)
    p.review(a["id"], "dismiss", by="dan", reason="false alarm", note="  airliner on approach ", at_ms=2)
    assert a["review"] == {"action": "dismiss", "by": "dan", "reason": "false alarm",
                           "note": "airliner on approach", "at": 2}
    lines = read_all(tmp_path)  # the file keeps both decisions, in order
    assert [e["action"] for e in lines] == ["ack", "dismiss"]
    assert lines[1]["icao"] == "abc123" and lines[1]["alert_kind"] == "spoof_suspected"


@pytest.mark.parametrize("action, kw, error", [
    ("delete", {"by": "dan"}, ValueError),                      # not an action
    ("ack", {"by": "  "}, ValueError),                          # who decided is required
    ("dismiss", {"by": "dan"}, ValueError),                     # a dismissal needs a reason
    ("dismiss", {"by": "dan", "reason": "meh"}, ValueError),    # from the list
])
def test_bad_reviews_are_refused(tmp_path, action, kw, error):
    p = pipeline_with_alerts(tmp_path)
    with pytest.raises(error):
        p.review(p.alerts[0]["id"], action, **kw)
    assert read_all(tmp_path) == []


def test_unknown_alert(tmp_path):
    with pytest.raises(KeyError):
        pipeline_with_alerts(tmp_path).review("nope", "ack", by="dan")


def test_labels_take_the_latest_decision_on_live_spoof_alerts(tmp_path):
    p = pipeline_with_alerts(tmp_path)
    spoof1, spoof2, intake = p.alerts[2], p.alerts[1], p.alerts[0]
    p.review(spoof1["id"], "confirm", by="dan")
    p.review(spoof1["id"], "dismiss", by="ana", reason="false alarm")  # changed their mind
    p.review(spoof2["id"], "confirm", by="dan")
    p.review(intake["id"], "confirm", by="dan")  # not a spoof alert: no label
    got = {r["icao"]: r["label"] for r in labels(read_all(tmp_path))}
    assert got == {"abc123": "genuine", "def456": "spoof"}


def test_duplicates_and_simulated_reviews_are_not_labels(tmp_path):
    p = pipeline_with_alerts(tmp_path, mode="sim")
    p.review(p.alerts[2]["id"], "confirm", by="dan")
    assert labels(read_all(tmp_path)) == []
    assert len(labels(read_all(tmp_path), include_sim=True)) == 1
    live = pipeline_with_alerts(tmp_path / "live")
    live.review(live.alerts[2]["id"], "dismiss", by="dan", reason="duplicate")
    assert labels(read_all(tmp_path / "live")) == []


def test_review_api(tmp_path):
    p = pipeline_with_alerts(tmp_path)
    state = AppState(site_public={"origin": {"lat": 42.1, "lon": -72.56, "alt_m": 60}, "sensors": [], "geofences": []},
                     mode="live", review=p.review, audit=p.audit)
    state.latest = json.dumps({"type": "snapshot", "ts": 1, "tracks": []})
    client = TestClient(create_app(state))
    aid = p.alerts[0]["id"]
    r = client.post(f"/api/alerts/{aid}/review", json={"action": "dismiss", "by": "dan", "reason": "test or exercise"})
    assert r.status_code == 200 and r.json()["review"]["reason"] == "test or exercise"
    assert client.post(f"/api/alerts/{aid}/review", json={"action": "dismiss", "by": "dan"}).status_code == 400
    assert client.post("/api/alerts/nope/review", json={"action": "ack", "by": "dan"}).status_code == 404
    audit = client.get("/api/audit").json()
    assert len(audit) == 1 and audit[0]["alert_id"] == aid
