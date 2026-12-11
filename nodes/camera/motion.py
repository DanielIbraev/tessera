"""Sky motion detection: find small moving dots against the sky.

The AI Camera's detector shrinks every frame to 320 x 320 before it looks, so a small
drone 100 m away is about one pixel to it, and it needs eight or more to recognise
anything. But against plain sky you don't need to recognise a thing to notice it: a
dot that moves steadily is a find on its own, even at two or three pixels. So next to
the detector we watch a small grey copy of each frame (320 x 240) for that:

  1. Background. Keep a slowly updated average of what the sky looks like. Each frame,
     the pixels that differ from it by more than the noise are "changed".
  2. Sky only. Pixels below a few degrees of elevation (trees, buildings, people) are
     never looked at. The mask comes from the camera model, once, at start-up.
  3. Blobs. Changed pixels that touch form a blob. Blobs bigger than a few dozen pixels
     are dropped (a cloud edge, a bird right in front of the lens). If a big share of
     the sky changes at once (the sun going behind a cloud, auto exposure), the frame
     is skipped and the background starts over.
  4. Persistence. A blob only counts once it has been seen in 3 frames in a row, moving
     a little each time but not jumping, and has travelled at least 2 pixels overall.
     Twinkling pixels, sensor noise and leaves waving back and forth don't pass.

What comes out is the centre of each moving dot, in the small frame's pixels. Like the
detector's boxes, it becomes a bearing and an elevation; the picture itself is never
saved or sent. Only numpy, because the camera Pi doesn't have scipy.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np


@dataclass
class MotionConfig:
    threshold: float = 14.0        # grey levels (0-255) a pixel must change by, at least
    noise_factor: float = 5.0      # ... or this many times the frame's typical change
    learn_rate: float = 0.08       # how fast the background follows the sky (0-1 per frame)
    min_area: int = 1              # blob size limits, in small-frame pixels
    max_area: int = 40
    max_changed_share: float = 0.02  # more of the sky than this changing at once: skip
    persist_frames: int = 3        # frames in a row before a dot counts
    max_step_px: float = 20.0      # a dot can't move further than this between frames
    min_travel_px: float = 2.0     # and must have moved at least this far in total
    max_misses: int = 1            # frames a dot may go unseen before it's forgotten


@dataclass
class _Candidate:
    points: list = field(default_factory=list)  # (u, v) per frame it was seen
    area: int = 0
    misses: int = 0


def connected_blobs(mask: np.ndarray, max_pixels: int = 5000) -> list[tuple[float, float, int]]:
    """(u, v, area) for each group of touching True pixels (8-neighbours), where u is the
    column and v the row of the group's centre. A small union-find over the True pixels
    only, which is quick because a sky mask is almost all False."""
    ys, xs = np.nonzero(mask)
    n = len(ys)
    if n == 0 or n > max_pixels:
        return []
    index = {(int(y), int(x)): i for i, (y, x) in enumerate(zip(ys, xs))}
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, (y, x) in enumerate(zip(ys, xs)):
        y, x = int(y), int(x)
        for dy, dx in ((-1, -1), (-1, 0), (-1, 1), (0, -1)):  # neighbours already visited
            j = index.get((y + dy, x + dx))
            if j is not None:
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[ri] = rj
    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    return [(float(xs[g].mean()), float(ys[g].mean()), len(g)) for g in groups.values()]


class SkyMotion:
    """Feed it grey frames one at a time; it returns the dots that are moving now."""

    def __init__(self, sky_mask: np.ndarray, config: MotionConfig | None = None):
        self.sky = np.asarray(sky_mask, bool)
        self.cfg = config or MotionConfig()
        self.background: np.ndarray | None = None
        self.candidates: list[_Candidate] = []
        self.skipped = 0  # frames skipped because too much of the sky changed

    def reset(self, gray: np.ndarray | None = None) -> None:
        self.background = None if gray is None else gray.astype(np.float32)
        self.candidates = []

    def update(self, gray: np.ndarray) -> list[dict]:
        """One grey frame (rows x columns, 0-255) -> [{"u", "v", "area", "frames"}]."""
        c = self.cfg
        g = np.asarray(gray, np.float32)
        if g.shape != self.sky.shape:
            raise ValueError(f"frame is {g.shape} but the sky mask is {self.sky.shape}")
        if self.background is None:
            self.reset(g)
            return []
        diff = np.abs(g - self.background)
        sky_diff = diff[self.sky]
        if sky_diff.size == 0:
            return []
        # the noise floor: half the sky changes by less than this every frame
        typical = float(np.median(sky_diff))
        threshold = max(c.threshold, c.noise_factor * typical)
        changed = (diff > threshold) & self.sky
        if typical > c.threshold or changed.sum() > c.max_changed_share * self.sky.sum():
            self.skipped += 1
            self.reset(g)  # the whole picture changed (light, exposure): start over
            return []
        # learn the sky, but four times slower where something changed, so a slow dot
        # isn't painted into the background while something that stops does fade in
        learn = np.where(changed, c.learn_rate / 4, c.learn_rate).astype(np.float32)
        self.background += learn * (g - self.background)

        blobs = [b for b in connected_blobs(changed) if c.min_area <= b[2] <= c.max_area]
        return self._follow(blobs)

    def _follow(self, blobs) -> list[dict]:
        """Join this frame's blobs onto the dots seen before, nearest first."""
        c = self.cfg
        free = list(range(len(blobs)))
        pairs = []
        for ci, cand in enumerate(self.candidates):
            u0, v0 = cand.points[-1]
            for bi in free:
                d = float(np.hypot(blobs[bi][0] - u0, blobs[bi][1] - v0))
                if d <= c.max_step_px:
                    pairs.append((d, ci, bi))
        pairs.sort()
        used_c, used_b = set(), set()
        for _, ci, bi in pairs:
            if ci in used_c or bi in used_b:
                continue
            used_c.add(ci)
            used_b.add(bi)
            cand = self.candidates[ci]
            cand.points.append(blobs[bi][:2])
            cand.points = cand.points[-20:]
            cand.area = blobs[bi][2]
            cand.misses = 0
        for ci, cand in enumerate(self.candidates):
            if ci not in used_c:
                cand.misses += 1
        self.candidates = [k for k in self.candidates if k.misses <= c.max_misses]
        for bi in free:
            if bi not in used_b:
                self.candidates.append(_Candidate(points=[blobs[bi][:2]], area=blobs[bi][2]))

        out = []
        for cand in self.candidates:
            if cand.misses or len(cand.points) < c.persist_frames:
                continue
            (u0, v0), (u1, v1) = cand.points[0], cand.points[-1]
            if np.hypot(u1 - u0, v1 - v0) < c.min_travel_px:
                continue  # flickering in place: noise, a star, a swaying leaf
            out.append({"u": round(u1, 2), "v": round(v1, 2), "area": cand.area,
                        "frames": len(cand.points)})
        return out


def sky_mask_for(camera_model, small_w: int, small_h: int, min_elevation_deg: float = 4.0) -> np.ndarray:
    """True for the small-frame pixels that look at least min_elevation_deg above the
    horizon, from the camera model (which works in main-frame pixels)."""
    sx, sy = camera_model.width / small_w, camera_model.height / small_h
    vv, uu = np.mgrid[0:small_h, 0:small_w]
    uv = np.column_stack([(uu.ravel() + 0.5) * sx - 0.5, (vv.ravel() + 0.5) * sy - 0.5])
    _, elevation = camera_model.pixel_to_bearing(uv)
    return (np.asarray(elevation) >= min_elevation_deg).reshape(small_h, small_w)


def to_main_pixels(u: float, v: float, small_w: int, small_h: int, width: int, height: int):
    """A small-frame pixel position -> the same spot in main-frame pixels (both frames
    see the whole sensor, so it's a plain scale)."""
    return (u + 0.5) * width / small_w - 0.5, (v + 0.5) * height / small_h - 0.5
