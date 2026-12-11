"""Acoustic node: listen for drones with a microphone and publish what was heard.

    python -m nodes.acoustic.listen --config nodes/acoustic/acoustic.json            # on the Pi
    python -m nodes.acoustic.listen --config nodes/acoustic/acoustic.json --no-mqtt  # just print
    python -m nodes.acoustic.listen --wav drone.wav --no-mqtt   # try it on a recording, any computer

Audio comes from `arecord` (ALSA's own recorder, already on the Pi) as raw samples on a
pipe, one block per second. Each block goes through nodes/acoustic/rotor.py and becomes
one message (kind "sound"), sent even when nothing is heard: like an empty camera frame,
a quiet second is evidence too, and it shows the node is alive.

Privacy: the audio is never written to disk or sent anywhere. Each second is reduced to a
loudness and, when there's a rotor, its pitch and direction; then it's dropped. Speech
can't be rebuilt from those numbers.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import time
import wave
from pathlib import Path

import numpy as np

from nodes.acoustic.rotor import RotorConfig, RotorListener, direction_of_arrival

DEFAULT_CONFIG = Path(__file__).with_name("acoustic.json")
SAMPLE_TYPES = {"S16_LE": ("<i2", 2 ** 15), "S32_LE": ("<i4", 2 ** 31)}


def load_config(path) -> dict:
    cfg = {"sensor_id": "mic-1", "device": "default", "rate": 16000, "format": "S16_LE",
           "channels": 1, "mic_channels": None, "block_s": 1.0, "rotor": {}, "array": None}
    if path and Path(path).exists():
        cfg.update({k: v for k, v in json.loads(Path(path).read_text()).items() if not k.startswith("_")})
    if cfg["format"] not in SAMPLE_TYPES:
        raise SystemExit(f"format should be one of {', '.join(SAMPLE_TYPES)}, got {cfg['format']!r}")
    return cfg


def to_channels(raw: bytes, fmt: str, channels: int) -> np.ndarray:
    """Interleaved PCM bytes -> (channels, samples) floats between -1 and 1."""
    dtype, scale = SAMPLE_TYPES[fmt]
    samples = np.frombuffer(raw, dtype=dtype).astype(float) / scale
    return samples[: len(samples) // channels * channels].reshape(-1, channels).T


def arecord_blocks(cfg: dict):
    """Yield (ts_ms, channels) from the microphone, one block at a time, forever."""
    cmd = ["arecord", "-q", "-D", str(cfg["device"]), "-f", cfg["format"], "-r", str(cfg["rate"]),
           "-c", str(cfg["channels"]), "-t", "raw"]
    width = SAMPLE_TYPES[cfg["format"]][0][-1]
    size = int(cfg["rate"] * cfg["block_s"]) * cfg["channels"] * int(width)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    try:
        while True:
            raw = proc.stdout.read(size)
            if len(raw) < size:
                raise SystemExit(f"arecord stopped (exit code {proc.poll()}). Check the device with: arecord -l")
            yield int(time.time() * 1000), to_channels(raw, cfg["format"], cfg["channels"])
    finally:
        proc.terminate()


def wav_blocks(path: str, block_s: float, pace: bool):
    """Yield (ts_ms, channels) from a 16- or 32-bit PCM WAV file. Returns its sample rate
    and channel count first, as a tuple."""
    with wave.open(path, "rb") as w:
        fmt = {2: "S16_LE", 4: "S32_LE"}.get(w.getsampwidth())
        if fmt is None:
            raise SystemExit("the WAV file should be 16- or 32-bit PCM")
        rate, channels = w.getframerate(), w.getnchannels()
        yield rate, channels
        n = int(rate * block_s)
        while True:
            raw = w.readframes(n)
            if len(raw) < n * channels * w.getsampwidth():
                return
            if pace:
                time.sleep(block_s)  # as fast as a live microphone, so the console looks live
            yield int(time.time() * 1000), to_channels(raw, fmt, channels)


def sound_message(result: dict, sensor_id: str, ts_ms: int, bearing_deg: float | None = None) -> dict:
    """One block's result as a detection (kind "sound")."""
    msg = {"sensor_id": sensor_id, "sensor_type": "acoustic", "ts": ts_ms, "kind": "sound", **result}
    if result.get("drone") and bearing_deg is not None:
        msg["bearing_deg"] = round(bearing_deg, 1)
    return msg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Microphone -> drone sound detections on MQTT")
    ap.add_argument("--config", default=str(DEFAULT_CONFIG), help="acoustic config JSON")
    ap.add_argument("--wav", help="read this WAV file instead of the microphone")
    ap.add_argument("--no-mqtt", action="store_true", help="print messages instead")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    sensor_id = cfg["sensor_id"]
    if args.wav:
        blocks = wav_blocks(args.wav, cfg["block_s"], pace=not args.no_mqtt)
        cfg["rate"], cfg["channels"] = next(blocks)
    else:
        blocks = arecord_blocks(cfg)
    mic_channels = cfg["mic_channels"] or list(range(cfg["channels"]))
    tuning = {k: v for k, v in cfg["rotor"].items() if k in RotorConfig.__dataclass_fields__}
    listener = RotorListener(cfg["rate"], RotorConfig(**tuning))
    array = cfg.get("array") or {}
    mics_m = array.get("mics_m")
    can_point = bool(mics_m) and len(mics_m) == len(mic_channels) >= 3
    print(f"{sensor_id}: {cfg['rate']} Hz, channels {mic_channels} of {cfg['channels']}, "
          f"{'direction from a ' + str(len(mics_m)) + '-mic array' if can_point else 'no direction (one mic)'}",
          flush=True)

    client = None
    if not args.no_mqtt:
        from nodes.adsb.bridge import connect_with_retry
        from server.common.bus import detection_topic, publish
        client = connect_with_retry(f"tessera-{sensor_id}")
    heard = blocks_done = 0
    try:
        for ts_ms, channels in blocks:
            mics = channels[mic_channels]
            result = listener.update(mics.mean(axis=0))
            bearing = None
            if result["drone"] and can_point:
                bearing = direction_of_arrival(mics, mics_m, cfg["rate"], array.get("heading_deg", 0.0))
            del channels, mics  # nothing keeps the audio
            msg = sound_message(result, sensor_id, ts_ms, bearing)
            if client is not None:
                publish(client, detection_topic(msg), msg)
            else:
                print(json.dumps(msg), flush=True)
            blocks_done += 1
            heard += result["drone"]
            if client is not None and blocks_done % 60 == 0:
                print(f"{blocks_done} s listened, drone heard in {heard} of them", flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        if client is not None:
            client.loop_stop()
            client.disconnect()
        print(f"stopped after {blocks_done} s, drone heard in {heard} of them", flush=True)


if __name__ == "__main__":
    main()
