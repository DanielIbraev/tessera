"""Adaptive spoofs: attackers who know the trust layer's checks (server/trust/sim.py).

These tests check that each attacker really does what it claims to (so a low detection
rate means the detector missed, not that the attacker was sloppy), that turning them on
leaves the rest of the simulated day untouched, and that the evaluation scores them.
"""

import numpy as np
import pytest

from server.trust.engine import TrustEngine
from server.trust.evaluate import run_engine, score_tracks, summarize
from server.trust.evidence import kinematic_llr, position_sigma_m
from server.trust.sim import ADAPTIVE_KINDS, SimConfig, adaptive_config, shadow_offset, simulate

SHORT = dict(duration_s=900, n_genuine=12, n_fov_crossers=4)


@pytest.fixture(scope="module")
def sim():
    return simulate(3, adaptive_config(4, **SHORT))


def _of(sim, kind):
    return [t for t in sim.tracks.values() if t.kind == kind]


def test_default_day_has_no_adaptive_spoofs():
    kinds = {t.kind for t in simulate(0, SimConfig(**SHORT)).tracks.values()}
    assert not kinds & set(ADAPTIVE_KINDS)


def test_adaptive_spoofs_leave_the_rest_of_the_day_unchanged(sim):
    base = simulate(3, SimConfig(**SHORT))
    added = {i for i, t in sim.tracks.items() if t.kind in ADAPTIVE_KINDS}
    assert set(sim.tracks) - added == set(base.tracks)
    old = [(o.icao, o.ts, o.rssi_dbfs) for o in base.adsb]
    new = [(o.icao, o.ts, o.rssi_dbfs) for o in sim.adsb if o.icao not in added]
    assert old == new
    for f0, f1 in zip(base.frames, sim.frames):  # spoofs add nothing the camera sees
        np.testing.assert_array_equal(f0.detections_uv, f1.detections_uv)


def test_shadow_offset_is_the_integral_of_its_speed():
    tau = np.arange(0, 300, 0.01)
    dist, speed = shadow_offset(tau, 0.05, 4.0)
    assert speed.max() == pytest.approx(4.0) and speed[0] == 0 and dist[0] == 0
    assert np.all(np.diff(speed) >= 0) and np.abs(np.diff(speed)).max() < 1e-3  # no step
    integral = np.concatenate([[0], np.cumsum(0.5 * (speed[1:] + speed[:-1]) * 0.01)])
    np.testing.assert_allclose(dist, integral, atol=1e-3)
    # before it starts to move it sits exactly on the real aircraft
    assert shadow_offset(-5.0, 0.05, 4.0)[0] == 0


def test_shadow_drift_every_step_passes_the_jump_check(sim):
    shadows = _of(sim, "shadow_drift")
    assert shadows
    for tr in shadows:
        host = sim.tracks[tr.host]
        k0 = int(np.searchsorted(host.t, tr.t[0]))
        # starts as an exact copy of the real aircraft
        np.testing.assert_allclose(tr.claimed_enu[0], host.claimed_enu[k0])
        # and ends up well away from it
        assert np.linalg.norm(tr.claimed_enu[-1, :2] - host.claimed_enu[k0 + len(tr.t) - 1, :2]) > 100
        sigma = position_sigma_m(9)
        for k in range(len(tr.t) - 1):
            llr = kinematic_llr(tr.claimed_enu[k], tr.claimed_vel[k], tr.claimed_enu[k + 1],
                                tr.claimed_vel[k + 1], 1.0, sigma_pos_m=sigma, sigma_time_s=0.1)
            assert llr == 0.0
        # the drift itself adds well under a meter of unexplained movement per second
        extra = np.diff(tr.claimed_enu[:, :2] - host.claimed_enu[k0:k0 + len(tr.t), :2], axis=0)
        drift_vel = tr.claimed_vel - host.claimed_vel[k0:k0 + len(tr.t)]
        resid = extra - 0.5 * (drift_vel[1:] + drift_vel[:-1])
        assert np.abs(resid).max() < 0.1


def test_shadow_drift_messages_get_no_kinematics_penalty(sim):
    eng = TrustEngine(None)
    for o in sim.adsb:
        eng.observe_adsb(o)
    for tr in _of(sim, "shadow_drift") + _of(sim, "replay") + _of(sim, "consistent"):
        assert eng.tracks[tr.icao].contributions.get("kinematics", 0.0) == 0.0


def test_replay_is_a_time_shifted_copy(sim):
    replays = _of(sim, "replay")
    assert replays
    for tr in replays:
        host = sim.tracks[tr.host]
        assert tr.icao != host.icao and not tr.real
        assert 120 <= tr.shift_s <= 600
        n = len(tr.t)
        assert 60 <= n <= len(host.t)
        np.testing.assert_allclose(tr.t, host.t[:n] + tr.shift_s)
        np.testing.assert_allclose(tr.claimed_enu, host.claimed_enu[:n])
        np.testing.assert_allclose(tr.claimed_vel, host.claimed_vel[:n])


def test_consistent_ghost_looks_like_a_real_aircraft_on_the_radio(sim):
    cfg = sim.config
    for tr in _of(sim, "consistent"):
        assert np.isnan(tr.true_enu).all()  # nothing really there for the camera
        obs = [o for o in sim.adsb if o.icao == tr.icao]
        rng_km = np.array([np.linalg.norm(o.enu) for o in obs]) / 1000
        rssi = np.array([o.rssi_dbfs for o in obs])
        # Signal strength follows the claimed range, not the fixed emitter: once the
        # 20 dB/decade path loss to the claimed spot is added back, only a steady offset
        # and fading are left (a real aircraft here: about 3 dB spread).
        resid = rssi + 20 * np.log10(rng_km)
        assert resid.std() < 4.0
        if np.ptp(np.log10(rng_km)) > 0.3:  # range changed enough to show it
            assert rssi.std() > resid.std() + 0.5
        # GPS-minus-baro altitude gap copies today's weather, like real traffic
        gap = np.array([o.alt_geom_m - o.alt_baro_m for o in obs])
        expected = cfg.alt_offset_a + cfg.alt_offset_b * np.array([o.alt_geom_m for o in obs])
        assert np.median(np.abs(gap - expected)) < 15
        assert {o.nac_p for o in obs} <= {8, 9}


def test_evaluation_scores_every_adaptive_kind(sim):
    eng = run_engine(sim, None, None, record_history=True)
    s = summarize(score_tracks(sim, eng))
    for kind in ADAPTIVE_KINDS:
        b = s["by_type"][kind]
        assert b["n"] > 0 and 0 <= b["detection_rate"] <= 1
        assert 0 <= b["auc"] <= 1
