from types import SimpleNamespace

import numpy as np
import pytest
from scipy.stats import poisson

from server.common.site import Site
from server.trust.real_eval import evaluate, poisson_interval, rate_per_100h, ui_status

T0_MS = 1_800_000_000_000


def site():
    return Site(origin=(42.10, -72.56, 60.0),
                sensors=[{"id": "adsb-1", "type": "adsb", "lat": 42.10, "lon": -72.56, "alt_m": 70}])


def fly(s, icao, n, start_en, vel_en, *, t0=0.0, alt=1000.0, jump_m=0.0):
    """One public-feed message per second along a straight line. jump_m moves every
    other report sideways, so the positions disagree with the reported velocity."""
    out = []
    for k in range(n):
        east = start_en[0] + vel_en[0] * k + jump_m * (k % 2)
        north = start_en[1] + vel_en[1] * k
        lat, lon, h = s.frame.to_geodetic(np.array([east, north, alt]))
        out.append({"sensor_id": "net-test", "sensor_type": "adsb", "kind": "position",
                    "ts": int(T0_MS + (t0 + k) * 1000), "lat": float(lat), "lon": float(lon),
                    "alt_m": float(h), "id_hint": icao, "nac_p": 10,
                    "gs_mps": float(np.hypot(*vel_en)),
                    "track_deg": float(np.degrees(np.arctan2(*vel_en)) % 360)})
    return out


# ---- statistics ---------------------------------------------------------------------

def test_poisson_interval_matches_published_values():
    assert poisson_interval(0) == (0.0, pytest.approx(3.689, abs=1e-3))
    lo, hi = poisson_interval(1)
    assert lo == pytest.approx(0.0253, abs=1e-4) and hi == pytest.approx(5.572, abs=1e-3)
    lo, hi = poisson_interval(10)
    assert lo == pytest.approx(4.795, abs=1e-3) and hi == pytest.approx(18.390, abs=1e-3)


@pytest.mark.parametrize("k", [1, 3, 26])
def test_poisson_interval_puts_2_5_percent_in_each_tail(k):
    lo, hi = poisson_interval(k)
    assert poisson.sf(k - 1, lo) == pytest.approx(0.025, abs=1e-9)  # P(X >= k | mean lo)
    assert poisson.cdf(k, hi) == pytest.approx(0.025, abs=1e-9)  # P(X <= k | mean hi)


def test_rate_per_100_track_hours():
    r = rate_per_100h(2, 4.0)
    lo, hi = poisson_interval(2)
    assert r["per_100_track_hours"] == 50.0
    assert r["ci95"] == [round(lo * 25, 2), round(hi * 25, 2)]
    assert rate_per_100h(0, 0.0)["per_100_track_hours"] is None


def test_ui_status_uses_console_thresholds():
    t = lambda p, alert=False: SimpleNamespace(p_genuine=p, alert=alert)  # noqa: E731
    assert ui_status(None) == "noid"
    assert ui_status(t(0.95)) == "trusted"
    assert ui_status(t(0.9)) == "trusted"
    assert ui_status(t(0.89)) == "checking"
    assert ui_status(t(0.4, alert=True)) == "suspect"
    assert ui_status(t(0.09)) == "suspect"


# ---- end to end ---------------------------------------------------------------------

def test_replay_counts_alerts_hours_and_status():
    s = site()
    dets = (fly(s, "aaa001", 120, (-20000, 0), (0, 200))
            + fly(s, "aaa002", 120, (20000, 0), (150, 0))
            + fly(s, "bad003", 120, (0, -20000), (0, 100), jump_m=3000))
    dets.sort(key=lambda d: d["ts"])
    rep = evaluate([dets], s)

    assert rep["inputs"]["messages"] == 360
    assert rep["inputs"]["with_signal_strength"] == 0 and rep["inputs"]["camera_frames"] == 0
    assert rep["aircraft"] == 3 and rep["tracks"] == 3
    assert rep["track_hours"] == pytest.approx(3 * 119 / 3600, abs=1e-3)

    ta = rep["trust_alerts"]
    assert ta["alerts"] == 1 and ta["pipeline_spoof_alerts"] == 1 and ta["tracks_alerted"] == 1
    assert ta["by_check"] == {"kinematics": 1}
    assert ta["per_100_track_hours"] == pytest.approx(100 / (3 * 119 / 3600), rel=1e-3)
    assert set(rep["checks_with_evidence"]) == {"kinematics"}
    assert rep["checks_with_evidence"]["kinematics"]["tracks"] == 1

    assert rep["final_status"] == {"trusted": 2, "suspect": 1}
    # trusted as soon as the tracker confirms the track (3rd report, 2 s in)
    assert rep["time_to_trusted_s"] == {"median": 2.0, "tracks": 2}
    assert rep["tracker"]["fragments_per_aircraft"] == 1.0
    assert rep["tracker"]["id_switches"] == 0


def test_long_silence_starts_a_new_track_and_recordings_pool():
    s = site()
    dets = fly(s, "aaa001", 30, (0, 0), (0, 200)) + fly(s, "aaa001", 30, (0, 50000), (0, 200), t0=230)
    rep = evaluate([dets], s)
    assert rep["aircraft"] == 1 and rep["tracks"] == 2  # trust forgets it after 2 min
    assert rep["track_hours"] == pytest.approx(2 * 29 / 3600, abs=1e-3)  # the gap isn't counted

    pooled = evaluate([dets, dets], s)
    assert pooled["inputs"]["recordings"] == 2 and pooled["aircraft"] == 1
    assert pooled["tracks"] == 4
    assert pooled["duration_hours"] == pytest.approx(2 * rep["duration_hours"], abs=1e-3)
