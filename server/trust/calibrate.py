"""Self-calibrating camera: let aircraft with known positions fix the camera's aim.

A phone compass is good to a few degrees at best, and the camera checks in the trust
layer need well under a degree. Every ADS-B aircraft that the camera also detects is a
free calibration point: we know where it is (ADS-B) and where it showed up in the
image (the detection). That's the same idea as a navigator fixing position from stars
with a sextant.

The pipeline:
0. coarse_align(): when the starting aim is several degrees off, the nearest aircraft
   to a detection is often the wrong one. So first find the single rotation that lines
   up the most detection/aircraft candidates at once (RANSAC: guess a rotation from 2
   random pairs, count how many pairs agree, keep the best guess).
1. associate(): pair detections with aircraft, only when the pairing is unambiguous.
2. calibrate(): solve for the camera rotation, focal length and (optionally) lens
   distortion that best explain the pairs. Robust least squares, so the odd wrong
   pairing can't drag the answer.
3. auto_calibrate(): repeat 1 and 2 with a gate that tightens each round. Early rounds
   use a loose gate because the starting aim is poor; later rounds use the improved
   aim to reject more wrong pairs.

Important for real data: the ADS-B position must be interpolated to the detection's
timestamp (interpolate_positions below). A jet moves 250 m per second, so a 1-second
timing error is a big error in angle at short range.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import least_squares
from scipy.spatial.transform import Rotation

from server.common.geo import wrap_deg
from server.trust.camera import CameraModel, angle_between_deg, rotation_from_angles


@dataclass
class Frame:
    """One camera frame plus the ADS-B aircraft positions at that instant."""
    ts: float
    detections_uv: np.ndarray  # (k, 2) pixel centers of detections
    aircraft_enu: np.ndarray  # (m, 3) ADS-B positions interpolated to ts
    aircraft_ids: list = field(default_factory=list)


@dataclass
class CalibrationResult:
    camera: CameraModel
    n_pairs: int
    n_inliers: int
    inlier_mask: np.ndarray
    rms_px: float  # reprojection error over inliers
    median_error_deg: float  # angular error over inliers
    rounds: list = field(default_factory=list)  # per-round summary for auto_calibrate

    def summary(self) -> dict:
        return {**self.camera.describe(), "n_pairs": self.n_pairs,
                "n_inliers": self.n_inliers, "rms_px": round(self.rms_px, 3),
                "median_error_deg": round(self.median_error_deg, 4)}


# ---- error measures ---------------------------------------------------------------

def angular_errors(camera: CameraModel, uv, target_enu) -> dict:
    """How far off the camera is, per pair: total angle, plus bearing and elevation
    errors (signed, degrees). Bearing error is the number the build plan reports."""
    rays = camera.pixel_to_ray_enu(uv)
    truth = camera.directions_to(target_enu)
    ray_bearing = np.degrees(np.arctan2(rays[:, 0], rays[:, 1]))
    true_bearing = np.degrees(np.arctan2(truth[:, 0], truth[:, 1]))
    ray_el = np.degrees(np.arcsin(np.clip(rays[:, 2], -1, 1)))
    true_el = np.degrees(np.arcsin(np.clip(truth[:, 2], -1, 1)))
    return {"total_deg": angle_between_deg(rays, truth),
            "bearing_deg": wrap_deg(ray_bearing - true_bearing),
            "elevation_deg": ray_el - true_el}


def error_stats(errors_deg) -> dict:
    e = np.abs(np.asarray(errors_deg))
    if e.size == 0:
        return {"n": 0}
    return {"n": int(e.size), "mean": float(e.mean()), "median": float(np.median(e)),
            "p95": float(np.percentile(e, 95))}


# ---- association ------------------------------------------------------------------

def _angle_matrix(frame: Frame, camera: CameraModel, max_range_m: float):
    """Angles (degrees) between every detection ray and every aircraft direction.
    Aircraft beyond max_range_m get infinity: the camera can't see that far, so they
    can only cause wrong pairings."""
    det = np.atleast_2d(frame.detections_uv)
    ac = np.atleast_2d(frame.aircraft_enu)
    rays = camera.pixel_to_ray_enu(det)
    dirs = camera.directions_to(ac)
    cross = np.linalg.norm(np.cross(rays[:, None, :], dirs[None, :, :]), axis=2)
    dot = np.einsum("ik,jk->ij", rays, dirs)
    angles = np.degrees(np.arctan2(cross, dot))
    far = np.linalg.norm(ac - camera.position_enu, axis=1) > max_range_m
    angles[:, far] = np.inf
    return angles, rays, dirs


def associate(frame: Frame, camera: CameraModel, gate_deg: float,
              ambiguity_ratio: float = 2.0, max_range_m: float = 10000.0) -> list[tuple[int, int]]:
    """Pair detections with aircraft in one frame. A pair is kept only if:
    - the aircraft is the detection's nearest, within gate_deg,
    - the detection is the aircraft's nearest (mutual nearest neighbors), and
    - the runner-up aircraft is at least ambiguity_ratio times farther away.
    Calibration data has to be clean more than it has to be plentiful."""
    if np.size(frame.detections_uv) == 0 or np.size(frame.aircraft_enu) == 0:
        return []
    angles, _, _ = _angle_matrix(frame, camera, max_range_m)  # (k detections, m aircraft)
    pairs = []
    for i in range(angles.shape[0]):
        order = np.argsort(angles[i])
        j = order[0]
        best = angles[i, j]
        if best > gate_deg:
            continue
        if len(order) > 1 and angles[i, order[1]] < ambiguity_ratio * max(best, 0.05):
            continue
        if np.argmin(angles[:, j]) != i:
            continue
        pairs.append((i, j))
    return pairs


def collect_pairs(frames, camera, gate_deg, ambiguity_ratio=2.0, max_range_m=10000.0):
    uv, enu = [], []
    for frame in frames:
        for i, j in associate(frame, camera, gate_deg, ambiguity_ratio, max_range_m):
            uv.append(frame.detections_uv[i])
            enu.append(frame.aircraft_enu[j])
    if not uv:
        return np.empty((0, 2)), np.empty((0, 3))
    return np.asarray(uv, float), np.asarray(enu, float)


# ---- coarse alignment -------------------------------------------------------------

def _kabsch(src, dst) -> np.ndarray:
    """Rotation C that best maps unit vectors src onto dst (Wahba's problem, via SVD)."""
    h = src.T @ dst
    u, _, vt = np.linalg.svd(h)
    d = np.sign(np.linalg.det(vt.T @ u.T))
    return vt.T @ np.diag([1.0, 1.0, d]) @ u.T


def coarse_align(frames, camera: CameraModel, *, gate_deg=25.0, max_range_m=10000.0,
                 inlier_deg=2.0, iterations=800, seed=0):
    """RANSAC for the camera's rotation error. Returns (corrected camera, n_inliers).

    Every detection/aircraft combination within gate_deg is a candidate. Two random
    candidates pin down a rotation; the rotation that makes the most candidates agree
    to within inlier_deg wins, and is then refined on all of its agreeing pairs.
    """
    src, dst, det_key = [], [], []
    for fi, frame in enumerate(frames):
        if np.size(frame.detections_uv) == 0 or np.size(frame.aircraft_enu) == 0:
            continue
        angles, rays, dirs = _angle_matrix(frame, camera, max_range_m)
        for i, j in zip(*np.nonzero(angles <= gate_deg)):
            src.append(rays[i])
            dst.append(dirs[j])
            det_key.append((fi, i))
    if len(src) < 4:
        return camera, 0
    src, dst = np.asarray(src), np.asarray(dst)
    rng = np.random.default_rng(seed)
    cos_thr = np.cos(np.radians(inlier_deg))
    best_count, best_mask = -1, None
    for _ in range(iterations):
        a, b = rng.choice(len(src), 2, replace=False)
        if det_key[a][0] == det_key[b][0] and det_key[a][1] == det_key[b][1]:
            continue
        rot = _kabsch(src[[a, b]], dst[[a, b]])
        mask = np.einsum("ij,ij->i", src @ rot.T, dst) >= cos_thr
        count = len({det_key[k] for k in np.nonzero(mask)[0]})  # count detections once
        if count > best_count:
            best_count, best_mask = count, mask
    rot = _kabsch(src[best_mask], dst[best_mask])
    # camera rays in world are R.T @ ray_cam; corrected rays are rot @ R.T @ ray_cam
    return camera.with_changes(rotation=camera.rotation @ rot.T), int(best_count)


# ---- the solver -------------------------------------------------------------------

def _build(initial: CameraModel, rotation0: np.ndarray, params: np.ndarray,
           fit_focal: bool, fit_k1: bool) -> CameraModel:
    correction = Rotation.from_rotvec(params[:3]).as_matrix()
    focal = initial.focal_px * np.exp(params[3]) if fit_focal else initial.focal_px
    k1 = params[4] if fit_k1 else initial.k1
    return initial.with_changes(rotation=correction @ rotation0, focal_px=float(focal),
                                k1=float(k1))


def calibrate(uv, target_enu, initial: CameraModel, *, fit_focal: bool = True,
              fit_k1: bool = False, f_scale_px: float = 3.0,
              heading_starts_deg=(0.0,), outlier_px: float | None = None) -> CalibrationResult:
    """Solve for the camera aim (and optionally focal length and distortion) from
    matched pixel/position pairs.

    Unknowns are a small rotation applied to the starting aim (3 numbers), the log of
    a focal-length scale factor, and k1. Residuals are pixel differences between where
    each aircraft should appear and where it was detected. The Huber loss treats
    residuals beyond f_scale_px as linear instead of squared, so outliers count less.
    heading_starts_deg tries several starting headings and keeps the best fit, for
    when the compass reading might be far off.
    """
    uv = np.atleast_2d(np.asarray(uv, float))
    target_enu = np.atleast_2d(np.asarray(target_enu, float))
    n = len(uv)
    n_params = 3 + 1 + 1
    if n < 4:
        raise ValueError(f"need at least 4 pairs to calibrate, got {n}")

    def residuals(params, rotation0):
        cam = _build(initial, rotation0, params, fit_focal, fit_k1)
        pred, in_front = cam.project(target_enu)
        r = pred - uv
        r[~in_front] = 1e3  # a point behind the lens is a very bad fit
        return r.ravel()

    heading0, tilt0, roll0 = initial.angles
    best = None
    for offset in heading_starts_deg:
        if offset == 0.0:
            rotation0 = initial.rotation
        else:
            rotation0 = rotation_from_angles(heading0 + offset, tilt0, roll0)
        x0 = np.zeros(n_params)
        if fit_k1:
            x0[4] = initial.k1
        mask = np.array([True, True, True, fit_focal, fit_k1])

        def wrapped(p, rotation0=rotation0):
            full = x0.copy()
            full[mask] = p
            return residuals(full, rotation0)

        sol = least_squares(wrapped, x0[mask], loss="huber", f_scale=f_scale_px,
                            x_scale="jac", max_nfev=200)
        full = x0.copy()
        full[mask] = sol.x
        if best is None or sol.cost < best[0]:
            best = (sol.cost, full, rotation0)

    _, params, rotation0 = best
    camera = _build(initial, rotation0, params, fit_focal, fit_k1)
    pred, _ = camera.project(target_enu)
    err_px = np.linalg.norm(pred - uv, axis=1)
    if outlier_px is None:
        # Robust spread estimate: 1.4826 * median absolute deviation ~ standard deviation
        mad = 1.4826 * np.median(np.abs(err_px - np.median(err_px)))
        outlier_px = max(4.0 * f_scale_px, np.median(err_px) + 4.0 * mad)
    inliers = err_px <= outlier_px
    ang = angular_errors(camera, uv[inliers], target_enu[inliers])["total_deg"]
    return CalibrationResult(
        camera=camera, n_pairs=n, n_inliers=int(inliers.sum()), inlier_mask=inliers,
        rms_px=float(np.sqrt(np.mean(err_px[inliers] ** 2))) if inliers.any() else float("nan"),
        median_error_deg=float(np.median(ang)) if ang.size else float("nan"))


def auto_calibrate(frames: list[Frame], initial: CameraModel, *,
                   coarse_gate_deg: float = 25.0, gates_deg=(4.0, 2.0, 1.0),
                   min_pairs: int = 12, max_range_m: float = 10000.0,
                   fit_focal: bool = True, fit_k1: bool = True) -> CalibrationResult:
    """Coarse RANSAC alignment, then associate, calibrate, tighten the gate, repeat.
    Starts from the phone-compass camera and returns the final calibration."""
    camera, n_coarse = coarse_align(frames, initial, gate_deg=coarse_gate_deg,
                                    max_range_m=max_range_m)
    rounds = [{"stage": "coarse_align", "inliers": n_coarse, **camera.describe()}]
    result = None
    for k, gate in enumerate(gates_deg):
        uv, enu = collect_pairs(frames, camera, gate, max_range_m=max_range_m)
        if len(uv) < min_pairs:
            rounds.append({"gate_deg": gate, "pairs": len(uv), "skipped": True})
            continue
        # Distortion is only fitted once the aim is roughly right; early on it would
        # soak up the aim error instead.
        result = calibrate(uv, enu, camera, fit_focal=fit_focal, fit_k1=fit_k1 and k > 0)
        camera = result.camera
        rounds.append({"gate_deg": gate, "pairs": len(uv), **result.summary()})
    if result is None:
        raise ValueError("not enough unambiguous detection/aircraft pairs to calibrate")
    result.rounds = rounds
    return result


def interpolate_positions(track_ts, track_enu, ts) -> np.ndarray | None:
    """Linear interpolation of a track's ENU positions to time ts. Returns None if ts
    is outside the track's time span (never extrapolate calibration data)."""
    track_ts = np.asarray(track_ts, float)
    if len(track_ts) < 2 or ts < track_ts[0] or ts > track_ts[-1]:
        return None
    track_enu = np.asarray(track_enu, float)
    return np.array([np.interp(ts, track_ts, track_enu[:, k]) for k in range(3)])
