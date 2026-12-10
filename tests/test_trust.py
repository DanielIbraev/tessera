import numpy as np
import pytest

from server.common.geo import LocalFrame
from server.trust.engine import AdsbObservation, TrustConfig, TrustEngine
from server.trust.evaluate import auc, fit_rssi_on_clean_day, run_engine, score_tracks, summarize
from server.trust.evidence import (
    DetectionModel, RssiEvidence, RssiModel, altitude_consensus_llr, camera_llr, kinematic_llr)
from server.trust.sim import SimConfig, simulate

MODEL = RssiModel(a_dbfs_at_1km=0.0, sigma_db=2.5, tau_db=3.0)


def straight_track(icao, n, start, vel, rssi_fn, t0=0.0, alt_geom_offset=60.0):
    obs = []
    for k in range(n):
        p = np.array(start, float) + np.array([vel[0], vel[1], 0]) * k
        rng_m = np.linalg.norm(p)
        obs.append(AdsbObservation(
            icao=icao, ts=t0 + k, enu=p, alt_baro_m=p[2], alt_geom_m=p[2] + alt_geom_offset,
            gs_mps=float(np.hypot(*vel)), track_deg=float(np.degrees(np.arctan2(*vel)) % 360),
            rssi_dbfs=rssi_fn(rng_m, k), nic=8, nac_p=9))
    return obs


def test_rssi_model_fit_recovers_parameters():
    rng = np.random.default_rng(0)
    ranges, rssi, ids = [], [], []
    for ac in range(40):
        offset = rng.normal(0, 4)
        r = rng.uniform(3000, 60000, 100)
        ranges += list(r)
        rssi += list(-2.0 - 20 * np.log10(r / 1000) + offset + rng.normal(0, 2, 100))
        ids += [ac] * 100
    m = RssiModel.fit(ranges, rssi, ids)
    assert abs(m.a_dbfs_at_1km + 2.0) < 1.5
    assert 1.5 < m.sigma_db < 2.5 and 3.0 <= m.tau_db < 6


def test_rssi_evidence_genuine_vs_loud_ghost():
    spoof_level = float(MODEL.expected(3000))
    genuine, ghost = RssiEvidence(MODEL, spoof_level), RssiEvidence(MODEL, spoof_level)
    approach = np.linspace(40000, 8000, 30)  # signal should rise ~14 dB
    g = sum(genuine.update(float(MODEL.expected(r)) + 1.0, r) for r in approach)
    s = sum(ghost.update(-8.0, r) for r in approach)  # constant and far too loud
    assert g > 3 and s < -20
    # A small range change is only weak evidence either way, by design.
    weak = RssiEvidence(MODEL, spoof_level)
    w = sum(weak.update(float(MODEL.expected(r)), r) for r in np.linspace(30000, 28000, 10))
    assert abs(w) < 3


def test_kinematics_penalizes_teleport_only():
    v = np.array([100.0, 0.0])
    ok = kinematic_llr(np.array([0, 0, 1000.0]), v, np.array([100, 3, 1000.0]), v, 1.0, sigma_pos_m=12)
    jump = kinematic_llr(np.array([0, 0, 1000.0]), v, np.array([2100, 0, 1000.0]), v, 1.0, sigma_pos_m=12)
    assert ok == 0.0 and jump < -5


def test_kinematics_timing_term_adds_speed_times_sigma_t_squared():
    # 250 m/s east for 2 s, but the new position is 600 m off the prediction
    v = np.array([250.0, 0.0])
    a, b = np.array([0, 0, 9000.0]), np.array([1100, 0, 9000.0])
    with_t = kinematic_llr(a, v, b, v, 2.0, sigma_pos_m=4.0, sigma_time_s=0.3)
    # same variance written as extra position error: 2 * s^2 + (250 * 0.3)^2
    as_pos = kinematic_llr(a, v, b, v, 2.0, sigma_pos_m=float(np.sqrt(16 + (250 * 0.3) ** 2 / 2)))
    assert with_t < 0 and with_t == pytest.approx(as_pos)


def test_kinematics_timing_allowance_forgives_small_offsets_not_teleports():
    v = np.array([250.0, 0.0])
    a = np.array([0, 0, 9000.0])
    off = np.array([500 + 200, 0, 9000.0])  # 200 m: under a second of clock error at 250 m/s
    assert kinematic_llr(a, v, off, v, 2.0, sigma_pos_m=4.0) < -5
    assert kinematic_llr(a, v, off, v, 2.0, sigma_pos_m=4.0, sigma_time_s=0.3) == 0.0
    jump = np.array([500 + 3000, 0, 9000.0])
    assert kinematic_llr(a, v, jump, v, 2.0, sigma_pos_m=4.0, sigma_time_s=0.3) < -5


def _pair(sensor_id, offset_m, nac_p=10):
    """Two messages 2 s apart at 250 m/s east; the second is offset_m further east."""
    def det(t, east):
        return {"sensor_id": sensor_id, "sensor_type": "adsb", "ts": int(t * 1000),
                "lat": 42.1, "lon": -72.56 + east / 82_600, "alt_m": 9000.0, "id_hint": "abc",
                "gs_mps": 250.0, "track_deg": 90.0, "nac_p": nac_p}
    frame = LocalFrame(42.1, -72.56, 0.0)
    return [AdsbObservation.from_detection(det(0, 0), frame),
            AdsbObservation.from_detection(det(2, 500 + offset_m), frame)]


def test_public_feed_gets_a_bigger_timing_allowance():
    feed, own = _pair("net-adsb.lol", 150), _pair("adsb-1", 150)
    assert feed[0].public_feed and feed[0].sensor_id == "net-adsb.lol" and not own[0].public_feed
    kin = {}
    for name, obs in (("feed", feed), ("own", own)):
        eng = TrustEngine(None)
        for o in obs:
            eng.observe_adsb(o)
        kin[name] = eng.tracks["abc"].contributions.get("kinematics", 0.0)
    assert kin["own"] < 0 and kin["feed"] == 0


@pytest.mark.parametrize("nac_p", [0, None])
def test_unknown_accuracy_gives_no_movement_evidence(nac_p):
    eng = TrustEngine(None)
    for o in _pair("adsb-1", 3000, nac_p=nac_p):  # a 3 km jump
        eng.observe_adsb(o)
    assert eng.tracks["abc"].contributions.get("kinematics", 0.0) == 0
    eng = TrustEngine(None)
    for o in _pair("adsb-1", 3000, nac_p=9):  # stated accuracy: the jump counts
        eng.observe_adsb(o)
    assert eng.tracks["abc"].contributions["kinematics"] < 0


def test_altitude_consensus_does_not_extrapolate():
    # neighbors all low (0.4 to 1.8 km), as on the real recording; the gap grows ~2 cm/m
    baro = np.array([400, 600, 750, 1000, 1400, 1800.0])
    offsets = -50 - 0.02 * baro
    far_above, resid = altitude_consensus_llr(4854, 4854 - 114, baro, offsets)
    assert far_above == 0.0 and resid is None
    # within the 500 m margin it is still checked
    near, resid = altitude_consensus_llr(2100, 2100 - 50 - 42, baro, offsets)
    assert resid == pytest.approx(0, abs=5) and near > 0
    odd, _ = altitude_consensus_llr(2100, 2100 + 300, baro, offsets)
    assert odd < -3


def test_altitude_consensus_flags_odd_offset():
    baro = np.array([1000, 3000, 5000, 7000, 9000, 11000.0])
    offsets = 40 + 0.02 * baro
    ok, _ = altitude_consensus_llr(6000, 6000 + 40 + 120, baro, offsets)
    bad, resid = altitude_consensus_llr(6000, 6000 + 0, baro, offsets)  # naive spoof: geom == baro
    assert ok > 0 and bad < -3 and resid == pytest.approx(-160, abs=5)


def test_camera_llr_signs():
    dm = DetectionModel()
    assert camera_llr(0.1, 0.8, dm) > 2  # seen right where it claims
    assert camera_llr(None, 0.8, dm) < 0  # should have been seen, wasn't
    assert camera_llr(None, 0.1, dm) < 0  # a miss never supports "genuine"
    assert camera_llr(6.0, 0.8, dm) < camera_llr(None, 0.8, dm)  # seen, but elsewhere


def test_engine_keeps_genuine_and_flags_ghost():
    eng = TrustEngine(MODEL, config=TrustConfig())
    def honest(r, k):
        return float(MODEL.expected(r)) + np.sin(k / 7.0)
    def ghost(r, k):
        return float(MODEL.expected(2000)) + np.sin(k / 7.0)  # transmitter 2 km away
    for o in sorted(straight_track("aaa", 200, (30000, 5000, 9000), (-150, 0), honest)
                    + straight_track("bad", 200, (-20000, 25000, 8000), (0, -140), ghost),
                    key=lambda o: o.ts):
        eng.observe_adsb(o)
    assert eng.tracks["aaa"].p_genuine > 0.9 and not eng.tracks["aaa"].alert
    bad = eng.tracks["bad"]
    assert bad.alert and bad.first_alert_ts < 30
    assert list(bad.explain())[0] == "signal_strength"
    assert eng.snapshot()["bad"]["alert"] is True


def test_jamming_monitor():
    eng = TrustEngine(MODEL)
    for i in range(6):
        eng.observe_adsb(AdsbObservation(icao=f"a{i}", ts=0.0, enu=np.array([1e4, i * 1e3, 5e3]),
                                         nic=3 if i < 3 else 8, nac_p=9))
    assert eng.jamming_suspected(now=1.0)


def test_auc():
    assert auc([0.9, 0.8], [0.1, 0.2]) == 1.0
    assert auc([0.5], [0.5]) == 0.5


@pytest.mark.slow
def test_end_to_end_simulation_smoke():
    """Short simulated day: calibrated camera, ghosts caught, few false alerts."""
    from server.trust.evaluate import calibration_experiment
    sim = simulate(0)
    cal = calibration_experiment(sim)
    assert cal["after"]["total_deg"]["median"] < 0.3 < 5 < cal["before"]["total_deg"]["median"]
    eng = run_engine(sim, fit_rssi_on_clean_day(0), cal["result"].camera, record_history=True)
    s = summarize(score_tracks(sim, eng))
    assert s["by_type"]["ghost"]["detection_rate"] >= 0.75
    assert s["false_alerts_per_track_hour"] < 0.5
