"""Two cameras, one object: where the two lines of sight cross.

One camera only gives a direction to an object, never its distance, so a drone with no
Remote ID stays a line on the map. Two cameras a few hundred meters apart each give a
line; where they cross is the object. Real lines never cross exactly (each camera is
off by a fraction of a degree), so we take the two closest points, one on each line,
and use the midpoint between them. How far apart those points are (the "miss") says
whether the two cameras are really looking at the same thing.

A pair is used only if:
  - both cameras saw it within a second of each other,
  - the point is in front of both cameras, between 20 m and 5 km away,
  - the lines meet at an angle of at least 2 degrees (nearly parallel lines give a
    point that slides a long way for a tiny error in either one),
  - the miss is under 10 m, or 1.5% of the distance if that's more (about what two
    cameras each off by half a degree would give).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

MAX_DT_S = 1.0
MIN_RANGE_M = 20.0
MAX_RANGE_M = 5000.0
MIN_ANGLE_DEG = 2.0
MISS_M = 10.0
MISS_SHARE = 0.015


@dataclass
class Fix:
    point: np.ndarray   # east, north, up (m) in the site frame
    miss_m: float       # how far apart the two lines pass
    range_m: tuple      # distance from each camera
    angle_deg: float    # angle between the two lines


def closest_points(p1, d1, p2, d2):
    """For lines p1 + t*d1 and p2 + s*d2 (d1, d2 unit vectors): (t, s) of the two
    closest points, or None if the lines are parallel."""
    w = np.asarray(p1, float) - np.asarray(p2, float)
    b = float(d1 @ d2)
    denom = 1.0 - b * b
    if denom < 1e-9:
        return None
    d, e = float(d1 @ w), float(d2 @ w)
    t = (b * e - d) / denom
    s = (e - b * d) / denom
    return t, s


def triangulate(p1, d1, p2, d2) -> Fix | None:
    """The point two lines of sight agree on, or None if they don't (see the rules above)."""
    d1 = np.asarray(d1, float) / np.linalg.norm(d1)
    d2 = np.asarray(d2, float) / np.linalg.norm(d2)
    angle = float(np.degrees(np.arccos(np.clip(d1 @ d2, -1.0, 1.0))))
    if angle < MIN_ANGLE_DEG:
        return None
    ts = closest_points(p1, d1, p2, d2)
    if ts is None:
        return None
    t, s = ts
    if not (MIN_RANGE_M <= t <= MAX_RANGE_M and MIN_RANGE_M <= s <= MAX_RANGE_M):
        return None
    a = np.asarray(p1, float) + t * d1
    b = np.asarray(p2, float) + s * d2
    miss = float(np.linalg.norm(a - b))
    if miss > max(MISS_M, MISS_SHARE * (t + s) / 2):
        return None
    return Fix(point=(a + b) / 2, miss_m=miss, range_m=(t, s), angle_deg=angle)
