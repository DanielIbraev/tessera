"""Acoustic drone detection (nodes/acoustic/rotor.py), on synthetic sound."""

import numpy as np
import pytest

from nodes.acoustic.rotor import (SPEED_OF_SOUND, RotorConfig, RotorListener, direction_of_arrival,
                                  gcc_phat_delay, level_db, rotor_tone)

FS = 16000
T = np.arange(FS) / FS


def drone(rng, f0=183.0, amp=0.02, noise=0.01, wobble_hz=2.0):
    """One second of a rotor: f0 and 7 overtones, the speed wandering a little, in noise."""
    f = f0 + wobble_hz * np.sin(2 * np.pi * 0.7 * T)
    phase = 2 * np.pi * np.cumsum(f) / FS
    tone = sum(amp / k * np.sin(k * phase + k) for k in range(1, 9))
    return tone + noise * rng.standard_normal(FS)


def test_hears_a_rotor_and_its_pitch():
    rng = np.random.default_rng(0)
    for f0 in (90.0, 183.0, 330.0):
        tone = rotor_tone(drone(rng, f0=f0), FS)
        assert tone is not None
        assert abs(tone["fundamental_hz"] - f0) < 4  # not half or double the pitch
        assert tone["harmonics"] >= 5 and 0.3 <= tone["confidence"] <= 0.99


def test_hears_a_rotor_quieter_than_the_background_noise():
    rng = np.random.default_rng(1)
    # the fundamental is about 11 dB below the noise across the whole band
    hits = sum(rotor_tone(drone(rng, amp=0.004), FS) is not None for _ in range(10))
    assert hits >= 9


def test_ignores_noise_a_single_tone_mains_hum_and_silence():
    rng = np.random.default_rng(2)
    assert sum(rotor_tone(0.01 * rng.standard_normal(FS), FS) is not None for _ in range(100)) == 0
    beep = 0.05 * np.sin(2 * np.pi * 440 * T) + 0.01 * rng.standard_normal(FS)
    assert rotor_tone(beep, FS) is None
    hum = sum(0.02 / k * np.sin(2 * np.pi * 60 * k * T) for k in range(1, 10))
    assert rotor_tone(hum + 0.01 * rng.standard_normal(FS), FS) is None
    assert rotor_tone(np.zeros(FS), FS) is None


def test_hum_filter_follows_the_local_mains_frequency():
    rng = np.random.default_rng(3)
    hum50 = sum(0.02 / k * np.sin(2 * np.pi * 50 * k * T) for k in range(2, 10))
    noisy = hum50 + 0.01 * rng.standard_normal(FS)
    assert rotor_tone(noisy, FS, RotorConfig(mains_hz=50)) is None
    assert rotor_tone(noisy, FS, RotorConfig(mains_hz=60)) is not None  # a 50 Hz ladder looks like a comb


def test_listener_needs_two_of_the_last_three_blocks():
    rng = np.random.default_rng(4)
    listener = RotorListener(FS)
    quiet = lambda: 0.01 * rng.standard_normal(FS)
    assert listener.update(drone(rng))["drone"] is False   # one block isn't enough
    first = listener.update(drone(rng))
    assert first["drone"] is True and abs(first["fundamental_hz"] - 183) < 4
    assert listener.update(quiet())["drone"] is False       # gone now: say so straight away
    out = listener.update(quiet())
    assert out == {"drone": False, "level_db": out["level_db"]} and -45 < out["level_db"] < -35


def test_level_db():
    assert level_db(np.zeros(100)) < -200
    assert level_db(np.sin(2 * np.pi * 100 * T)) == pytest.approx(-3.0, abs=0.1)  # a full-scale sine


# ---- direction ------------------------------------------------------------------------

SQUARE = np.array([[-0.0325, 0.0325], [0.0325, 0.0325], [0.0325, -0.0325], [-0.0325, -0.0325]])


def delayed(signal, seconds):
    """Delay a signal by a fraction of a sample (shift its phase in the frequency domain)."""
    f = np.fft.rfftfreq(len(signal), 1 / FS)
    return np.fft.irfft(np.fft.rfft(signal) * np.exp(-2j * np.pi * f * seconds), len(signal))


def array_recording(rng, bearing_deg, elevation_deg=0.0, mics=SQUARE):
    """What each mic hears from a drone in that direction (the array faces north)."""
    source = drone(rng)
    u = np.array([np.sin(np.radians(bearing_deg)), np.cos(np.radians(bearing_deg))])
    u *= np.cos(np.radians(elevation_deg))
    return np.array([delayed(source, -(p @ u) / SPEED_OF_SOUND) + 0.005 * rng.standard_normal(FS)
                     for p in mics])


def test_gcc_phat_finds_a_delay_shorter_than_one_sample():
    rng = np.random.default_rng(5)
    a = drone(rng)
    tau = gcc_phat_delay(delayed(a, 40e-6), a, FS, max_delay_s=2e-4)  # 0.64 samples
    assert tau == pytest.approx(40e-6, abs=5e-6)


@pytest.mark.parametrize("bearing", [0, 45, 100, 180, 260, 315])
def test_direction_of_arrival(bearing):
    rng = np.random.default_rng(bearing)
    for elevation in (0, 30):  # a drone up in the sky gives the same compass bearing
        got = direction_of_arrival(array_recording(rng, bearing, elevation), SQUARE, FS)
        assert abs((got - bearing + 180) % 360 - 180) < 5


def test_direction_turns_with_the_array_heading():
    rng = np.random.default_rng(6)
    got = direction_of_arrival(array_recording(rng, 0), SQUARE, FS, heading_deg=90)
    assert got == pytest.approx(90, abs=5)  # straight ahead of an array that faces east


def test_no_direction_from_one_two_or_a_line_of_mics():
    rng = np.random.default_rng(7)
    rec = array_recording(rng, 60)
    assert direction_of_arrival(rec[:2], SQUARE[:2], FS) is None
    line = np.array([[-0.05, 0], [0, 0], [0.05, 0]])
    assert direction_of_arrival(array_recording(rng, 60, mics=line), line, FS) is None


# ---- the node ---------------------------------------------------------------------------

def test_node_reads_a_wav_file_and_sends_one_message_a_second(tmp_path, capsys):
    import json
    import wave

    from nodes.acoustic.listen import main

    rng = np.random.default_rng(8)
    quiet = 0.01 * rng.standard_normal(FS)
    audio = np.concatenate([quiet, drone(rng), drone(rng), drone(rng), quiet])
    path = tmp_path / "drone.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(FS)
        w.writeframes((audio * 32767).astype("<i2").tobytes())
    main(["--config", str(tmp_path / "none.json"), "--wav", str(path), "--no-mqtt"])
    msgs = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    assert [m["drone"] for m in msgs] == [False, False, True, True, False]
    assert all(m["sensor_type"] == "acoustic" and m["kind"] == "sound" for m in msgs)
    assert "bearing_deg" not in msgs[2]  # one mic: no direction
    from server.bench_test import check_detection
    assert all(check_detection(m) == [] for m in msgs)


# ---- the server ---------------------------------------------------------------------------

def _pipeline():
    from server.common.site import Site
    from server.pipeline import Pipeline

    mic = {"id": "mic-1", "type": "acoustic", "lat": 42.10, "lon": -72.56, "alt_m": 60.0}
    return Pipeline(Site(origin=(42.10, -72.56, 60.0), sensors=[mic], geofences=[]))


def _sound(ts_ms, drone=True, **extra):
    msg = {"sensor_id": "mic-1", "sensor_type": "acoustic", "kind": "sound", "ts": ts_ms,
           "drone": drone, "level_db": -30.0}
    if drone:
        msg.update(confidence=0.9, fundamental_hz=183.0, harmonics=6)
    return {**msg, **extra}


def _fly_drone_at(p, east, north, t0_ms, seconds=5):
    """A Remote ID drone hovering at (east, north) from the mic, long enough to be a track."""
    for k in range(seconds):
        lat, lon, alt = p.frame.to_geodetic(np.array([east, north, 40.0]))
        p.ingest({"sensor_id": "rid-1", "sensor_type": "remoteid", "kind": "position",
                  "ts": t0_ms + k * 1000, "id_hint": "TSRDTEST0001", "lat": float(lat),
                  "lon": float(lon), "alt_m": float(alt)})
        p.tick()


def test_pipeline_alerts_once_when_a_drone_is_heard_and_lists_it():
    p = _pipeline()
    t0 = 1_800_000_000_000
    p.ingest(_sound(t0, drone=False))
    for k in range(1, 6):
        p.ingest(_sound(t0 + k * 1000))
        p.tick()
    assert p.snapshot()["alerts"] == []  # not yet: a sound has to last 5 s
    p.ingest(_sound(t0 + 6000))
    p.tick()
    snap = p.snapshot()
    alerts = [a for a in snap["alerts"] if a["message"].startswith("Drone sound")]
    assert len(alerts) == 1 and alerts[0]["sensor_id"] == "mic-1" and alerts[0]["track_id"] is None
    assert "183 Hz" in alerts[0]["message"] and "no direction" in alerts[0]["message"]
    assert snap["heard"][0]["fundamental_hz"] == 183.0 and snap["heard"][0]["since_s"] == 5.0
    assert snap["stats"]["messages"]["acoustic"] == 7
    # quiet: gone from the list after 5 s, forgotten after 2 minutes, then alerted again
    p.ingest(_sound(t0 + 20_000, drone=False))
    p.tick()
    assert p.snapshot()["heard"] == []
    p.ingest(_sound(t0 + 200_000))
    p.ingest(_sound(t0 + 205_000))
    assert len([a for a in p.snapshot()["alerts"] if a["message"].startswith("Drone sound")]) == 2


def test_a_heard_direction_is_matched_with_the_tracks():
    p = _pipeline()
    t0 = 1_800_000_000_000
    _fly_drone_at(p, east=150.0, north=150.0, t0_ms=t0)  # northeast of the mic, about 210 m
    p.ingest(_sound(t0 + 1000, bearing_deg=47.0))
    p.ingest(_sound(t0 + 6000, bearing_deg=47.0))
    msg = p.snapshot()["alerts"][0]["message"]
    assert "from the northeast (47°)" in msg and "Lines up with TSRDTEST0001" in msg

    p = _pipeline()
    _fly_drone_at(p, east=150.0, north=150.0, t0_ms=t0)
    p.ingest(_sound(t0 + 1000, bearing_deg=230.0))  # the other way: something we can't see
    p.ingest(_sound(t0 + 6000, bearing_deg=230.0))
    msg = p.snapshot()["alerts"][0]["message"]
    assert "southwest" in msg and "may be a drone without Remote ID" in msg


def test_the_alert_waits_for_a_remote_id_track_to_confirm():
    """The mic often hears a drone take off before its Remote ID track has confirmed."""
    p = _pipeline()
    t0 = 1_800_000_000_000
    p.ingest(_sound(t0, bearing_deg=47.0))          # heard straight away...
    _fly_drone_at(p, east=150.0, north=150.0, t0_ms=t0 + 1000)  # ...the track confirms later
    p.ingest(_sound(t0 + 6000, bearing_deg=47.0))
    alerts = p.snapshot()["alerts"]
    assert len(alerts) == 1 and "Lines up with TSRDTEST0001" in alerts[0]["message"]


def test_compass_word():
    from server.pipeline import compass_word

    assert [compass_word(b) for b in (0, 22, 23, 135, 180, 270, 338, 359.9)] == [
        "north", "north", "northeast", "southeast", "south", "west", "north", "north"]
