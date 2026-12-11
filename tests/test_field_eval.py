"""Field-test scorer: a synthetic flight with known sensor noise must score as that noise."""

from datetime import datetime, timezone

import numpy as np
import pytest

from server.common.geo import az_el_range
from server.common.recording import JsonlWriter
from server.common.site import Site
from server.trust import field_eval as fe

T0 = 1_800_000_000.0  # flight start, epoch seconds
SERIAL = "1581F5FJD239C00TEST1"
RANGES = {"remoteid": 300.0, "camera": 250.0, "acoustic": 200.0}
RID_SIGMA_H, RID_SIGMA_V = 3.0, 2.0  # meters, per axis
CAM_SIGMA_DEG, MIC_SIGMA_DEG = 1.0, 5.0
CAM_P, MIC_P = 0.8, 0.9  # chance of a detection while in view / in earshot
GAP = (100.0, 120.0)  # seconds into the flight with no Remote ID (track coasts)
DURATION = 150.0


def make_site():
    pos = {"lat": 42.10, "lon": -72.56, "alt_m": 61.0}
    return Site(origin=(42.10, -72.56, 60.0), sensors=[
        {"id": "rid-1", "type": "remoteid", **pos},
        {"id": "cam-1", "type": "camera", **pos, "heading_deg": 180.0, "tilt_deg": 25.0,
         "roll_deg": 0.0, "hfov_deg": 68.6, "width": 1280, "height": 960},
        {"id": "mic-1", "type": "acoustic", **pos}])


def path_enu(t):
    """Straight north at 5 m/s, 40 m east of the sensors, 60 m above the origin."""
    t = np.asarray(t, float)
    return np.stack([np.full_like(t, 40.0), -500.0 + 5.0 * t, np.full_like(t, 60.0)], axis=-1)


def truth_rows(site, offset_s=0.0):
    t = np.arange(0.0, DURATION + 1e-9, 1.0)
    lat, lon, alt = site.frame.to_geodetic(path_enu(t))
    return [(T0 + k + offset_s, la, lo, al) for k, la, lo, al in zip(t, lat, lon, alt)]


def write_csv(path, rows, time_fmt="iso"):
    lines = ["time,lat,lon,alt_m"]
    for ts, la, lo, al in rows:
        if time_fmt == "iso":
            tt = datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")
        elif time_fmt == "ms":
            tt = str(int(round(ts * 1000)))
        else:
            tt = f"{ts:.3f}"
        lines.append(f"{tt},{la:.8f},{lo:.8f},{al:.3f}")
    path.write_text("\n".join(lines) + "\n")


def make_recording(site, cam):
    """Remote ID at 1 Hz (offset half a second from the log), camera at 2 Hz, sound at 1 Hz,
    each only producing the drone where that sensor could really see or hear it."""
    rng = np.random.default_rng(11)
    frame = site.frame
    out = []
    origin = site.sensor_enu(site.sensors[0])
    for t in np.arange(0.5, DURATION, 1.0):
        p = path_enu(t)
        _, _, r = az_el_range(p, origin)
        if r > RANGES["remoteid"] or GAP[0] <= t < GAP[1]:
            continue
        noisy = p + rng.normal(0, [RID_SIGMA_H, RID_SIGMA_H, RID_SIGMA_V])
        lat, lon, alt = frame.to_geodetic(noisy)
        out.append({"sensor_id": "rid-1", "sensor_type": "remoteid", "kind": "position",
                    "ts": int(round((T0 + t) * 1000)), "lat": float(lat), "lon": float(lon),
                    "alt_m": float(alt), "id_hint": SERIAL, "gs_mps": 5.0, "track_deg": 0.0,
                    "vrate_mps": 0.0, "nac_p": 10, "transport": "ble"})
    for t in np.arange(0.25, DURATION, 0.5):
        p = path_enu(t)
        _, _, r = az_el_range(p, origin)
        dets = []
        if r <= RANGES["camera"] and cam.in_view(p)[0] and rng.random() < CAM_P:
            b, e, _ = az_el_range(p, cam.position_enu)
            b = b + rng.normal(0, CAM_SIGMA_DEG)
            # the pixel where a ray at that bearing (and the true elevation) lands
            d = np.array([np.sin(np.radians(b)) * np.cos(np.radians(e)),
                          np.cos(np.radians(b)) * np.cos(np.radians(e)), np.sin(np.radians(e))])
            uv, _ = cam.project(cam.position_enu + 100 * d)
            u, v = uv[0]
            dets.append({"u_px": float(u), "v_px": float(v), "bearing_deg": float(b),
                         "elevation_deg": float(e), "confidence": 0.6, "label": "motion"})
        out.append({"sensor_id": "cam-1", "sensor_type": "camera", "kind": "bearings",
                    "ts": int(round((T0 + t) * 1000)), "width": 1280, "height": 960,
                    "detections": dets})
    for t in np.arange(0.0, DURATION, 1.0):
        p = path_enu(t)
        az, _, r = az_el_range(p, origin)
        msg = {"sensor_id": "mic-1", "sensor_type": "acoustic", "kind": "sound",
               "ts": int(round((T0 + t) * 1000)), "drone": False, "level_db": -60.0}
        if r <= RANGES["acoustic"] and rng.random() < MIC_P:
            msg.update(drone=True, confidence=0.8, fundamental_hz=180.0, harmonics=4,
                       bearing_deg=float((az + rng.normal(0, MIC_SIGMA_DEG)) % 360))
        out.append(msg)
    out.sort(key=lambda d: d["ts"])
    return out


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    site = make_site()
    cams = fe.default_cameras(site)
    dets = make_recording(site, cams["cam-1"][0])
    d = tmp_path_factory.mktemp("field")
    write_csv(d / "flight.csv", truth_rows(site))
    truth = fe.load_truth(d / "flight.csv")
    rep = fe.evaluate(dets, truth, site, ranges=RANGES)
    return {"site": site, "dets": dets, "truth": truth, "rep": rep, "dir": d}


# ---- flight log parsing -------------------------------------------------------------

def test_parse_time_formats():
    iso = fe.parse_time("2027-01-15T12:00:00Z")
    assert iso == datetime(2027, 1, 15, 12, tzinfo=timezone.utc).timestamp()
    assert fe.parse_time("2027-01-15T12:00:00") == iso  # no zone means UTC
    assert fe.parse_time("2027-01-15T07:00:00-05:00") == iso
    assert fe.parse_time(str(int(iso * 1000))) == iso
    assert fe.parse_time(f"{iso:.0f}") == iso


@pytest.mark.parametrize("fmt", ["iso", "ms", "s"])
def test_csv_time_formats_give_same_truth(tmp_path, fmt):
    site = make_site()
    write_csv(tmp_path / "f.csv", truth_rows(site), time_fmt=fmt)
    tr = fe.load_truth(tmp_path / "f.csv")
    assert tr.t[0] == pytest.approx(T0, abs=1e-3)
    assert len(tr.t) == int(DURATION) + 1


def test_truth_interpolates_linearly_and_is_nan_outside(world):
    tr, site = world["truth"], world["site"]
    p = tr.enu(site.frame, [T0 + 10.5, T0 - 5, T0 + DURATION + 5])
    assert p[0] == pytest.approx(path_enu(10.5), abs=0.01)
    assert np.isnan(p[1]).all() and np.isnan(p[2]).all()


def test_csv_with_aliases_and_height_above_takeoff(tmp_path):
    (tmp_path / "f.csv").write_text(
        "Timestamp,Latitude,Longitude,height_above_takeoff_m\n"
        "2027-01-15T12:00:01Z,42.1001,-72.56,30\n"
        "2027-01-15T12:00:00Z,42.1000,-72.56,10\n")
    tr = fe.load_truth(tmp_path / "f.csv", takeoff_alt_m=50.0)
    assert list(tr.alt) == [60.0, 80.0]  # sorted by time, takeoff + height
    assert tr.lat[0] == 42.1000
    with pytest.raises(ValueError):
        fe.load_truth(tmp_path / "f.csv")  # height only needs the takeoff altitude


def test_alt_offset_for_sea_level_logs(tmp_path):
    (tmp_path / "f.csv").write_text("time,lat,lon,alt\n0,42.1,-72.56,100\n1,42.1,-72.56,101\n")
    tr = fe.load_truth(tmp_path / "f.csv", alt_offset_m=-28.0)
    assert list(tr.alt) == [72.0, 73.0]


def test_gpx(tmp_path):
    (tmp_path / "f.gpx").write_text(
        '<?xml version="1.0"?>\n<gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1">'
        "<trk><trkseg>"
        '<trkpt lat="42.1" lon="-72.56"><ele>90.5</ele><time>2027-01-15T12:00:00Z</time></trkpt>'
        '<trkpt lat="42.1010" lon="-72.5610"><ele>100.5</ele><time>2027-01-15T12:00:10Z</time></trkpt>'
        "</trkseg></trk></gpx>")
    tr = fe.load_truth(tmp_path / "f.gpx", offset_s=2.0)
    t0 = datetime(2027, 1, 15, 12, tzinfo=timezone.utc).timestamp() + 2.0
    assert list(tr.t) == [t0, t0 + 10]
    lat, lon, alt = tr.at([t0 + 5])
    assert lat[0] == pytest.approx(42.1005) and lon[0] == pytest.approx(-72.5605)
    assert alt[0] == pytest.approx(95.5)


# ---- small statistics ----------------------------------------------------------------

def test_error_stats_and_gaps():
    st = fe.error_stats([1, -2, 3, None, np.nan])
    assert st == {"n": 3, "median": 2.0, "p95": pytest.approx(2.9), "max": 3.0}
    assert fe.error_stats([])["median"] is None
    assert fe.angle_stats([1.0, 3.0])["bias"] == 2.0
    assert fe.runs_of_false([False, True, True, False, True, False, False, True, False]) == 2
    assert fe.runs_of_false([False, False]) == 0


# ---- the whole evaluation ------------------------------------------------------------

def test_finds_the_drone_by_itself(world):
    assert world["rep"]["drone_id"] == SERIAL
    assert world["rep"]["track"]["track_ids"]


def test_remote_id_errors_match_injected_noise(world):
    rid = world["rep"]["remoteid"][0]
    # |2-D Gaussian| is Rayleigh: median sigma * sqrt(2 ln 2); |1-D| median 0.674 sigma
    assert rid["horizontal_m"]["median"] == pytest.approx(RID_SIGMA_H * np.sqrt(2 * np.log(2)), rel=0.25)
    assert rid["vertical_m"]["median"] == pytest.approx(0.674 * RID_SIGMA_V, rel=0.3)
    n_expected = sum(1 for d in world["dets"] if d["sensor_type"] == "remoteid")
    assert rid["messages"] == n_expected
    # in range about 108 s, silent for 20 of them: about 0.8 messages a second
    assert rid["rate_hz"] == pytest.approx((n_expected) / rid["seconds_in_range"], abs=0.02)
    assert 0.7 < rid["rate_hz"] < 0.9


def test_fused_track_accuracy_latency_and_continuity(world):
    tr = world["rep"]["track"]
    assert tr["horizontal_m"]["median"] < 4.0  # the filter smooths the 3 m noise
    assert tr["vertical_m"]["median"] < 3.0
    # coverage starts when the drone gets within 300 m of the receiver; the tracker
    # needs three reports to confirm a track
    expected_cov = T0 + np.ceil((-np.sqrt(300**2 - 40**2 - 59**2) + 500) / 5.0)
    assert tr["first_in_coverage_ts"] == pytest.approx(expected_cov, abs=1.0)
    assert 1.0 <= tr["latency_s"] <= 5.0
    # one 20 s Remote ID gap: the track coasts after 10 s, then picks up again with
    # the same ID (an ID'd track may coast for 60 s)
    assert tr["breaks"] == 1
    assert tr["id_switches"] == 0
    assert 0.8 < tr["fraction_tracked_in_coverage"] < 0.95
    assert tr["fraction_tracked"] < tr["fraction_tracked_in_coverage"]


def test_trust_is_reported_for_the_genuine_drone(world):
    tu = world["rep"]["trust"]
    assert tu["id"] == SERIAL
    assert tu["false_alerts"] >= 0 and "final_status" in tu
    assert sum(world["rep"]["track"]["status_share"].values()) == pytest.approx(1.0, abs=0.01)


def test_camera_bearing_error_and_detection_rate(world):
    cam = world["rep"]["camera"][0]
    assert cam["frames_in_view"] > 40
    assert cam["detection_rate"] == pytest.approx(CAM_P, abs=0.12)
    assert cam["bearing_deg"]["median"] == pytest.approx(0.674 * CAM_SIGMA_DEG, rel=0.35)
    assert abs(cam["bearing_deg"]["bias"]) < 0.4
    assert cam["elevation_deg"]["median"] < 0.1  # elevation was not perturbed
    assert cam["labels"] == {"motion": cam["detected"]}


def test_acoustic_detection_rate_and_bearing(world):
    mic = world["rep"]["acoustic"][0]
    assert mic["detection_rate"] == pytest.approx(MIC_P, abs=0.1)
    assert mic["drone_said_out_of_range"] == 0.0
    assert mic["bearing_deg"]["median"] == pytest.approx(0.674 * MIC_SIGMA_DEG, rel=0.35)


def test_id_hint_picks_that_broadcast(world):
    rep = fe.evaluate(world["dets"], world["truth"], world["site"], ranges=RANGES,
                      id_hint="SOMEONE-ELSE")
    assert rep["drone_id"] == "SOMEONE-ELSE" and rep["id_from_hint"]
    assert rep["track"]["first_track_ts"] is None
    assert rep["remoteid"][0]["messages"] == 0


def test_clock_offset_option(world):
    """A flight log whose clock runs 30 s behind scores badly until the offset fixes it."""
    site, d = world["site"], world["dir"]
    write_csv(d / "late.csv", truth_rows(site, offset_s=-30.0))
    bad = fe.evaluate(world["dets"], fe.load_truth(d / "late.csv"), site, ranges=RANGES)
    good = fe.evaluate(world["dets"], fe.load_truth(d / "late.csv", offset_s=30.0), site,
                       ranges=RANGES)
    assert bad["remoteid"][0]["horizontal_m"]["median"] > 100  # 30 s at 5 m/s = 150 m
    assert good["remoteid"][0]["horizontal_m"] == world["rep"]["remoteid"][0]["horizontal_m"]
    assert good["track"]["latency_s"] == world["rep"]["track"]["latency_s"]


def test_markdown_report_and_cli(world, tmp_path, capsys):
    md = fe.render_markdown(world["rep"])
    for heading in ("## Summary", "## Fused track", "## Trust", "### Remote ID rid-1",
                    "### Camera cam-1", "### Microphone mic-1"):
        assert heading in md
    # the command-line path end to end, on a recording file
    site_json = tmp_path / "site.json"
    import json
    site = world["site"]
    site_json.write_text(json.dumps({**site.public_dict(), "sensors": [
        {**s, "range_m": RANGES[s["type"]]} for s in site.sensors]}))
    w = JsonlWriter(tmp_path / "rec.jsonl.gz")
    for det in world["dets"]:
        w.write(det)
    w.close()
    out = tmp_path / "report.md"
    fe.main(["--recording", str(tmp_path / "rec.jsonl.gz"), "--truth", str(world["dir"] / "flight.csv"),
             "--site", str(site_json), "--id-hint", SERIAL, "--out", str(out)])
    assert "## Fused track" in out.read_text()
    assert "wrote" in capsys.readouterr().out
