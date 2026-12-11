"""Acoustic drone detection: hear a drone's rotor tone in one second of microphone audio.

Small drones whine. Every time a propeller blade passes, it pushes the air, so a spinning
rotor makes a tone (the blade-pass frequency, usually 100 to 400 Hz) and a ladder of
overtones at exactly 2x, 3x, 4x that frequency: a "harmonic comb". Wind, traffic and
voices are broadband or wander around; a beep or a fan is one tone without the ladder.
So the test is: is there a ladder of at least three evenly spaced peaks?

Per block of audio (one second):
  1. Spectrum. Average the power of three overlapping half-second slices (Welch), which
     gives 2 Hz detail and a steady noise floor.
  2. Whiten. Divide each frequency by the median of its neighbours (+/- 25 Hz). A tone
     then stands out as a ratio, however loud the background is.
  3. Comb search. For each possible fundamental f0 from 70 to 400 Hz, look at f0, 2f0,
     3f0 ... (up to 8 harmonics, below 2.5 kHz). Count the ones that stand at least
     8 dB above their neighbours. The best f0 is the one with the most, and its own
     fundamental present breaks ties (so f0/2 never wins over f0).
  4. Mains hum. Fridges and transformers hum at 60 Hz and its multiples, which is a
     ladder too, so frequencies within 4 Hz of a multiple of mains_hz are skipped.
  5. Persistence. A drone is only reported when the comb is there now and in at least
     2 of the last 3 blocks. A door slam or a one-second whistle doesn't pass.

Direction, only with a microphone array (three or more mics, not all in a line): the
same sound reaches each mic a fraction of a millisecond apart. GCC-PHAT finds that
delay for each pair of mics, and the delays together give the direction the sound came
from (a least-squares fit, assuming the drone is far away compared with the array).
One cheap mic gives "a drone is near", no direction.

Nothing is recorded. Each block is reduced to a few numbers and dropped, so speech is
never kept or sent. Only numpy, because the Pi doesn't have scipy.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

SPEED_OF_SOUND = 343.0  # m/s at about 20 C


@dataclass
class RotorConfig:
    f0_min_hz: float = 70.0      # lowest blade-pass frequency we look for
    f0_max_hz: float = 400.0     # highest
    max_harmonics: int = 8       # f0, 2f0 ... 8f0
    top_hz: float = 2500.0       # no harmonics above this
    min_harmonics: int = 3       # how many must stand out to count as a comb
    peak_db: float = 8.0         # how far a harmonic must stand above its neighbours
    whiten_hz: float = 25.0      # neighbours: +/- this many Hz
    mains_hz: float = 60.0       # 50 in Europe, 0 to switch the hum filter off
    min_level_db: float = -85.0  # blocks quieter than this (dBFS) count as silence
    need: int = 2                # blocks with a comb ...
    of_last: int = 3             # ... out of the last this many


def level_db(x: np.ndarray) -> float:
    """Loudness of a block: RMS in dB relative to full scale (0 dBFS is the loudest)."""
    x = np.asarray(x, dtype=float)
    rms = float(np.sqrt(np.mean((x - x.mean()) ** 2))) if x.size else 0.0
    return 20.0 * np.log10(max(rms, 1e-12))


def power_spectrum(x: np.ndarray, fs: float) -> tuple[np.ndarray, np.ndarray]:
    """Welch power spectrum: half-second Hann slices, half overlapping, averaged."""
    x = np.asarray(x, dtype=float)
    seg = min(len(x), int(round(fs * 0.5)))
    step = max(1, seg // 2)
    window = np.hanning(seg)
    slices = [x[i:i + seg] for i in range(0, len(x) - seg + 1, step)]
    power = np.mean([np.abs(np.fft.rfft((s - s.mean()) * window)) ** 2 for s in slices], axis=0)
    return np.fft.rfftfreq(seg, 1.0 / fs), power


def whitened_db(freqs: np.ndarray, power: np.ndarray, whiten_hz: float) -> np.ndarray:
    """Each frequency's power over the median of its neighbours, in dB."""
    df = freqs[1] - freqs[0]
    half = max(1, int(round(whiten_hz / df)))
    floor = np.median(sliding_window_view(np.pad(power, half, mode="edge"), 2 * half + 1), axis=1)
    return 10.0 * np.log10((power + 1e-30) / (floor + 1e-30))


def rotor_tone(x: np.ndarray, fs: float, cfg: RotorConfig = RotorConfig()) -> dict | None:
    """The strongest harmonic comb in one block, or None if there isn't one.

    Returns fundamental_hz, harmonics (how many stood out), strength_db (their average
    height above the neighbours) and confidence (0-1).
    """
    if level_db(x) < cfg.min_level_db:
        return None
    freqs, power = power_spectrum(x, fs)
    df = freqs[1] - freqs[0]
    keep = freqs <= cfg.top_hz + cfg.whiten_hz + 2 * df  # nothing above that is used
    freqs, power = freqs[keep], power[keep]
    peaks = whitened_db(freqs, power, cfg.whiten_hz)
    # a harmonic may sit a bin or two off where we expect it (the rotor speeds up and
    # slows down a little within the second), so take the best within +/- 2 bins
    padded = np.pad(peaks, 2, mode="constant", constant_values=-99.0)
    near_best = sliding_window_view(padded, 5).max(axis=1)

    f0 = np.arange(cfg.f0_min_hz, cfg.f0_max_hz + 1e-9, 0.5)  # candidates, every 0.5 Hz
    k = np.arange(1, cfg.max_harmonics + 1)
    target = f0[:, None] * k[None, :]                         # (candidates, harmonics) Hz
    valid = target <= cfg.top_hz
    if cfg.mains_hz > 0:
        off = np.abs(target - np.round(target / cfg.mains_hz) * cfg.mains_hz)
        valid &= off > 2 * df                                  # skip the hum's own lines
    idx = np.clip(np.round(target / df).astype(int), 0, len(near_best) - 1)
    height = np.where(valid, near_best[idx], -99.0)
    present = height >= cfg.peak_db
    count = present.sum(axis=1)
    score = count + 0.5 * present[:, 0]                        # its own fundamental breaks ties
    best = int(np.argmax(score))
    if count[best] < cfg.min_harmonics:
        return None
    strength = float(height[best][present[best]].mean())
    confidence = 0.4 + 0.1 * (count[best] - cfg.min_harmonics) + 0.02 * (strength - cfg.peak_db)
    return {"fundamental_hz": round(float(f0[best]), 1), "harmonics": int(count[best]),
            "strength_db": round(strength, 1), "confidence": round(float(np.clip(confidence, 0.3, 0.99)), 2)}


class RotorListener:
    """Feeds one block at a time through rotor_tone and applies the persistence rule."""

    def __init__(self, fs: float, config: RotorConfig = RotorConfig()):
        self.fs = fs
        self.config = config
        self.recent: deque = deque(maxlen=config.of_last)

    def update(self, x: np.ndarray) -> dict:
        """One block in, one result out: always drone (True/False) and level_db; when a
        drone is heard also fundamental_hz, harmonics and confidence."""
        tone = rotor_tone(x, self.fs, self.config)
        self.recent.append(tone)
        heard = tone is not None and sum(t is not None for t in self.recent) >= self.config.need
        out = {"drone": heard, "level_db": round(level_db(x), 1)}
        if heard:
            out.update(fundamental_hz=tone["fundamental_hz"], harmonics=tone["harmonics"],
                       confidence=tone["confidence"])
        return out


# ---- direction, with a microphone array -----------------------------------------------

def gcc_phat_delay(a: np.ndarray, b: np.ndarray, fs: float, max_delay_s: float,
                   band=(100.0, 1800.0), upsample: int = 16) -> float:
    """How much later the sound arrived at mic a than at mic b, in seconds (negative if
    earlier). GCC-PHAT: cross-correlate with every frequency weighted equally, so the
    sharp peak comes from the timing, not from whichever tone is loudest. Only the band
    is used: below it is wind, above it the mics are far enough apart (in wavelengths)
    to confuse one wave crest with the next."""
    n = len(a) + len(b)
    cross = np.fft.rfft(a, n) * np.conj(np.fft.rfft(b, n))
    f = np.fft.rfftfreq(n, 1.0 / fs)
    cross[(f < band[0]) | (f > band[1])] = 0.0
    cross /= np.abs(cross) + 1e-12
    cc = np.fft.irfft(cross, n * upsample)  # upsampled, for delays finer than one sample
    shift = int(np.ceil(max_delay_s * fs * upsample)) + 1
    cc = np.concatenate((cc[-shift:], cc[:shift + 1]))
    return (int(np.argmax(cc)) - shift) / (fs * upsample)


def direction_of_arrival(channels: np.ndarray, mics_m, fs: float, heading_deg: float = 0.0,
                         band=(100.0, 1800.0)) -> float | None:
    """Compass bearing (degrees) the sound came from, or None if the mics can't tell.

    channels: (n_mics, n_samples). mics_m: each mic's [x, y] in meters in the array's own
    frame, x to the right and y forward. heading_deg: the compass direction the array's
    forward (+y) points. Needs three or more mics that aren't in a line.
    """
    mics = np.asarray(mics_m, dtype=float)[:, :2]
    if len(mics) < 3 or len(channels) != len(mics):
        return None
    centred = mics - mics.mean(axis=0)
    if np.linalg.svd(centred, compute_uv=False)[1] < 1e-3:  # all in a line: left/right only
        return None
    rows, delays = [], []
    for i in range(len(mics)):
        for j in range(i + 1, len(mics)):
            spacing = float(np.linalg.norm(mics[i] - mics[j]))
            tau = gcc_phat_delay(channels[i], channels[j], fs, spacing / SPEED_OF_SOUND, band)
            rows.append(mics[i] - mics[j])
            delays.append(tau)
    # The sound reaches the mic nearer the drone first: for a unit vector u pointing at
    # the drone, (p_i - p_j) . u = -c * (t_i - t_j). Solve for u in the least-squares sense.
    u, *_ = np.linalg.lstsq(np.array(rows), -SPEED_OF_SOUND * np.array(delays), rcond=None)
    size = float(np.linalg.norm(u))
    if not 0.2 < size < 1.5:  # delays that don't fit any one direction: echoes, two sources
        return None
    return float((heading_deg + np.degrees(np.arctan2(u[0], u[1]))) % 360.0)
