"""The simulated drones and how the trust layer treats a Remote ID track."""
import numpy as np

from server.common.site import load_site
from server.trust.engine import AdsbObservation, TrustEngine
from server.trust.sim import SimConfig, simulate
from server.trust.sim_drones import add_drones


def test_drones_reach_the_pipeline_as_remote_id_detections():
    sim = simulate(0, SimConfig(n_genuine=2, n_fov_crossers=0, spoofs=False))
    before = sum(len(f.detections_uv) for f in sim.frames)
    dets, key = add_drones(sim, load_site(), start_ms=0)
    ids = {d["id_hint"] for d in dets if d["kind"] == "position"}
    assert ids == {"TSRDB7Q4K2M9", "TSRDF2W8N5C3", "TSRDX0P1L6H4"}  # the dark drone sends no Remote ID
    wifi = [d for d in dets if d["kind"] == "presence"]               # only its own Wi-Fi network
    assert wifi and {d["make"] for d in wifi} == {"Toy FPV drone"} and all("lat" not in d for d in wifi)
    assert set(key) == {"TSRDX0P1L6H4"}
    radio = [d for d in dets if d["sensor_type"] != "acoustic"]
    assert all(d["sensor_type"] == "remoteid" and d["kind"] in ("position", "presence") for d in radio)
    assert all(0 <= d["ts"] <= 1800 * 1000 for d in dets)
    # the microphone: one message a second; it hears the survey drone and the dark one
    # (their rotors), never the fake broadcast, which has no drone behind it
    sound = [d for d in dets if d["sensor_type"] == "acoustic"]
    assert len(sound) == 1799 and all(d["kind"] == "sound" for d in sound)
    heard_at = {d["ts"] // 1000: d for d in sound if d["drone"]}
    assert 61 in heard_at and 1010 in heard_at and 1350 not in heard_at  # 1350: the dark drone has left
    assert all(not d["drone"] for d in sound if 1400 <= d["ts"] // 1000 < 1700)  # the fake one's time
    assert abs(heard_at[1010]["fundamental_hz"] - 210) < 6 and "bearing_deg" in heard_at[1010]
    # the survey and dark drones fly in the camera's view, so it sees them
    assert sum(len(f.detections_uv) for f in sim.frames) > before + 200


def _engine_with_camera():
    sim = simulate(0, SimConfig(n_genuine=1, n_fov_crossers=0, spoofs=False))
    return TrustEngine(None, camera=sim.true_camera)


def test_camera_doesnt_blame_a_drone_for_being_too_small_to_see():
    eng = _engine_with_camera()
    cam = eng.camera
    # a point 1.2 km away along the camera's line of sight: an aircraft there should be
    # seen, a drone shouldn't
    ray = cam.pixel_to_ray_enu(np.array([[cam.width / 2, cam.height / 2]]))[0]
    p = cam.position_enu + 1200 * ray
    for src, icao in (("adsb", "plane"), ("remoteid", "drone")):
        for k in range(30):
            eng.observe_adsb(AdsbObservation(icao=icao, ts=float(k), enu=p, gs_mps=0.0,
                                             track_deg=0.0, source=src))
            eng.observe_camera(k + 0.5, np.empty((0, 2)))  # nothing seen
    assert eng.tracks["plane"].contributions["camera"] < 0
    assert eng.tracks["drone"].contributions["camera"] == 0


def test_drones_stay_out_of_the_aircraft_altitude_check():
    eng = TrustEngine(None)
    for k in range(5):
        for i in range(4):
            eng.observe_adsb(AdsbObservation(icao=f"a{i}", ts=float(k * 30), enu=np.zeros(3),
                                             alt_baro_m=3000.0 + i * 500, alt_geom_m=3100.0 + i * 500))
        eng.observe_adsb(AdsbObservation(icao="drone", ts=float(k * 30), enu=np.zeros(3),
                                         alt_baro_m=100.0, alt_geom_m=400.0, source="remoteid"))
    assert eng.tracks["drone"].contributions["altitude"] == 0
