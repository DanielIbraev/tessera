"""End to end: a simulated recording goes in, a calibration file comes out."""
import json

import pytest

from server.common.recording import JsonlWriter
from server.common.site import load_site
from server.sources import sim_detections
from server.trust.cli import build_frames, calibrate_camera, fit_rssi
from server.trust.sim import SimConfig, simulate


def write_recording(path, seed, cfg=None):
    site = load_site()
    sim = simulate(seed, cfg)
    w = JsonlWriter(path)
    for d in sim_detections(sim, site, start_ms=1_800_000_000_000):
        w.write(d)
    w.close()
    return sim


@pytest.mark.slow
def test_calibrate_camera_from_recording(tmp_path):
    rec, out = tmp_path / "day.jsonl.gz", tmp_path / "camera_calibration.json"
    sim = write_recording(rec, seed=5)
    saved = calibrate_camera(rec, out=out)
    on_disk = json.loads(out.read_text())
    assert on_disk == saved
    h, t, r = sim.true_camera.angles
    assert abs(saved["heading_deg"] - h) < 0.3
    assert abs(saved["tilt_deg"] - t) < 0.3
    assert abs(saved["roll_deg"] - r) < 0.5
    assert saved["median_error_deg"] < 0.3
    assert {"focal_px", "k1", "width", "height"} <= set(saved)


def test_frames_pair_camera_with_interpolated_aircraft(tmp_path):
    rec = tmp_path / "short.jsonl.gz"
    write_recording(rec, 3, SimConfig(duration_s=420, n_genuine=5, n_fov_crossers=3))
    from server.common.recording import load_sorted
    frames = build_frames(load_sorted(rec), load_site().frame)
    assert len(frames) > 100
    assert any(len(f.aircraft_ids) > 0 for f in frames)
    assert all(f.aircraft_enu.shape == (len(f.aircraft_ids), 3) for f in frames)


def test_fit_rssi_matches_simulated_receiver(tmp_path):
    rec, out = tmp_path / "clean.jsonl.gz", tmp_path / "rssi.json"
    write_recording(rec, 2, SimConfig(duration_s=600, spoofs=False))
    saved = fit_rssi(rec, out=out)
    assert abs(saved["a_dbfs_at_1km"]) < 3.0  # simulator's true value is 0 dBFS at 1 km
    assert 1.0 <= saved["sigma_db"] < 6.0
    assert json.loads(out.read_text())["tau_db"] >= 3.0
