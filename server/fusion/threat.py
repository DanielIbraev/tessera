"""A simple, explainable threat score from 0 to 100 for each track.

Not a judgment about anyone: it ranks which tracks deserve a look first. Each rule adds
points and a plain-English reason, so the map can say why a track ranks where it does.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass
class ThreatConfig:
    inside_fence: float = 40.0
    near_fence: float = 20.0  # scaled down linearly to 0 at near_fence_m
    near_fence_m: float = 1000.0
    low: float = 15.0  # below low_alt_m above campus, within low_range_m
    low_alt_m: float = 400.0
    low_range_m: float = 5000.0
    slow: float = 10.0  # airborne slower than slow_mps (helicopters, drones)
    slow_mps: float = 30.0
    loiter: float = 15.0  # stayed within loiter_radius_m for loiter_s
    loiter_radius_m: float = 300.0
    loiter_s: float = 45.0
    no_id: float = 20.0  # seen, but broadcasting no ID (camera-only contact)
    low_trust: float = 30.0  # times (1 - P(genuine))


def threat_score(enu, speed_mps, geofences, *, has_id: bool, p_genuine: float | None,
                 trail=None, on_ground: bool = False, cfg: ThreatConfig | None = None):
    """Returns (score 0-100, reasons). Each reason is {"text": ..., "points": ...} so the
    map can show exactly where the score came from."""
    cfg = cfg or ThreatConfig()
    score, reasons = 0.0, []

    def add(points: float, text: str) -> None:
        nonlocal score
        score += points
        reasons.append({"text": text, "points": round(points, 1)})

    east, north, up = float(enu[0]), float(enu[1]), float(enu[2])
    for g in geofences:
        d = g.distance_en(east, north)
        if d == 0.0:
            add(cfg.inside_fence, f"inside {g.name}")
        elif d < cfg.near_fence_m:
            add(cfg.near_fence * (1 - d / cfg.near_fence_m), f"{d:.0f} m from {g.name}")
    if not on_ground and up < cfg.low_alt_m and np.hypot(east, north) < cfg.low_range_m:
        add(cfg.low, f"low: {max(up, 0):.0f} m above campus")
    if not on_ground and speed_mps < cfg.slow_mps:
        add(cfg.slow, f"slow: {speed_mps:.0f} m/s")
    if trail is not None and len(trail) >= 2:
        span = trail[-1][0] - trail[0][0]
        pts = np.array([p for _, p in trail])[:, :2]
        if span >= cfg.loiter_s and np.max(np.linalg.norm(pts - pts.mean(0), axis=1)) < cfg.loiter_radius_m:
            add(cfg.loiter, f"loitering for {span:.0f} s")
    if not has_id:
        add(cfg.no_id, "no ID broadcast")
    if p_genuine is not None and p_genuine < 0.9:
        add(cfg.low_trust * (1 - p_genuine), f"trust {p_genuine:.0%}" if p_genuine >= 0.01 else "trust <1%")
    return round(min(score, 100.0), 1), reasons
