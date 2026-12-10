import numpy as np

from server.common.geo import LocalFrame
from server.fusion.tracker import (Measurement, Tracker, TrackerConfig,
                                   measurement_from_detection, replay_metrics)


def meas(t, e, n, u=1000.0, id_hint=None, vel=None, sigma=10.0):
    return Measurement(ts=t, enu=np.array([e, n, u], float), sigma_h=sigma, sigma_v=sigma,
                       id_hint=id_hint, velocity=None if vel is None else np.array(vel, float))


def fly(tracker, paths, seconds, noise=10.0, seed=0, with_ids=True):
    """paths: {name: (start_enu, velocity)}. Returns {name: set of track ids used}."""
    rng = np.random.default_rng(seed)
    used = {k: [] for k in paths}
    for t in range(seconds):
        batch = []
        for name, (p0, v) in paths.items():
            p = np.array(p0, float) + np.array(v, float) * t
            m = meas(float(t), *(p + rng.normal(0, noise, 3)), id_hint=name if with_ids else None,
                     sigma=noise)  # each report states its own accuracy, like NACp
            m.meta["truth"] = name
            batch.append(m)
        for m, tr in tracker.process(batch):
            used[m.meta["truth"]].append(tr.id)
        tracker.prune(float(t))
    return used


def test_kalman_learns_velocity_from_positions_alone():
    tr = Tracker()
    used = fly(tr, {"a": ((0, 0, 1000), (100, 50, 0))}, 30, with_ids=False)
    (track,) = tr.tracks.values()
    assert len(set(used["a"])) == 1
    assert np.allclose(track.x[3:5], [100, 50], atol=5)
    assert track.position_sigma_m < 15
    assert abs(track.heading_deg - np.degrees(np.arctan2(100, 50))) < 3


def test_confirmation_and_drop():
    cfg = TrackerConfig(confirm_hits=3, drop_after_s=10)
    tr = Tracker(cfg)
    tr.process([meas(0, 0, 0)])
    assert tr.confirmed() == []  # one report is not enough to show on the map
    tr.process([meas(1, 100, 0)])
    tr.process([meas(2, 200, 0)])
    assert len(tr.confirmed()) == 1
    assert tr.prune(5.0) == []
    assert len(tr.prune(12.5)) == 1
    assert tr.tracks == {}


def test_crossing_aircraft_without_ids_keep_their_tracks():
    """Two planes' paths cross at right angles, 10 s apart (closest approach about
    700 m); prediction plus Hungarian keeps them on their own tracks."""
    tr = Tracker()
    used = fly(tr, {"a": ((-3000, 0, 1000), (100, 0, 0)), "b": ((0, -4000, 1000), (0, 100, 0))},
               60, noise=15.0, with_ids=False)
    assert len(set(used["a"][3:])) == 1
    assert len(set(used["b"][3:])) == 1
    assert set(used["a"]) != set(used["b"])


def test_ids_prevent_swaps_even_when_paths_overlap():
    tr = Tracker()
    used = fly(tr, {"a": ((-3000, 0, 1000), (100, 0, 0)), "b": ((3000, 0, 1000), (-100, 0, 0))},
               60, noise=30.0)
    assert len(set(used["a"])) == 1 and len(set(used["b"])) == 1
    assert used["a"][0] != used["b"][0]


def test_same_aircraft_twice_in_one_batch_makes_one_track():
    tr = Tracker()
    tr.process([meas(0.1, 0, 0, id_hint="abc"), meas(0.9, 80, 0, id_hint="abc")])
    assert len(tr.tracks) == 1
    assert next(iter(tr.tracks.values())).hits == 2


def test_jump_with_same_id_resets_but_keeps_track():
    tr = Tracker()
    for t in range(5):
        tr.process([meas(float(t), 100.0 * t, 0, id_hint="abc")])
    tid = next(iter(tr.tracks))
    tr.process([meas(5.0, 50_000, 50_000, id_hint="abc")])  # impossible jump
    assert list(tr.tracks) == [tid]
    assert tr.resets == 1
    assert np.allclose(tr.tracks[tid].x[:2], [50_000, 50_000])


def test_different_ids_never_merge():
    tr = Tracker()
    tr.process([meas(0, 0, 0, id_hint="aaa")])
    tr.process([meas(1, 5, 0, id_hint="bbb")])  # right where "aaa" is predicted
    assert len(tr.tracks) == 2


def test_reported_velocity_starts_track_moving():
    tr = Tracker()
    tr.process([meas(0, 0, 0, vel=[0, 200, 0])])
    x, _ = next(iter(tr.tracks.values())).predicted(10.0)
    assert np.allclose(x[:2], [0, 2000], atol=1)


def test_measurement_from_detection_units():
    frame = LocalFrame(42.10, -72.56, 60.0)
    det = {"sensor_id": "adsb-1", "sensor_type": "adsb", "kind": "position", "ts": 1_000_500,
           "lat": 42.11, "lon": -72.56, "alt_m": 1060.0, "id_hint": "a1b2c3",
           "gs_mps": 100.0, "track_deg": 90.0, "vrate_mps": 2.0, "nac_p": 9, "callsign": "TEST1"}
    m = measurement_from_detection(det, frame)
    assert m.ts == 1000.5
    assert abs(m.enu[1] - 1112) < 5 and abs(m.enu[2] - 1000) < 1
    assert np.allclose(m.velocity, [100, 0, 2], atol=1e-6)
    assert m.sigma_h < 30 and m.meta["callsign"] == "TEST1"


def test_replay_metrics_counts_no_switches_on_clean_data():
    frame = LocalFrame(42.10, -72.56, 60.0)
    dets = []
    for t in range(40):
        for k, (lat0, lon0) in enumerate([(42.05, -72.6), (42.15, -72.5)]):
            dets.append({"sensor_id": "x", "sensor_type": "adsb", "kind": "position",
                         "ts": 1_000_000 + t * 1000 + k * 300, "lat": lat0 + 0.001 * t,
                         "lon": lon0, "alt_m": 2000.0, "id_hint": f"ac{k}"})
    m = replay_metrics(dets, frame)
    assert m["aircraft"] == 2 and m["id_switches"] == 0
    assert m["fragments_per_aircraft"] == 1.0


def test_tracks_with_ids_coast_through_coverage_gaps():
    tr = Tracker()
    for t in (0, 1, 2):
        tr.process([meas(float(t), 100.0 * t, 0, id_hint="abc")])
    tid = next(iter(tr.tracks))
    assert tr.prune(30.0) == []  # 28 s of silence: still there
    tr.process([meas(30.0, 3000, 0, id_hint="abc")])
    assert list(tr.tracks) == [tid]
    assert len(tr.prune(95.0)) == 1  # a full minute of silence: gone
