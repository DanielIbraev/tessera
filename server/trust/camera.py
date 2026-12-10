"""A pinhole camera model that maps between pixels and directions in the sky.

Conventions
-----------
World frame: local ENU (east, north, up), meters.
Camera frame: x to the right of the image, y down the image, z out of the lens
(the usual computer-vision convention).

The camera's orientation is described for humans by three angles:
  heading: compass direction the lens points, degrees clockwise from north
  tilt:    how far the lens points above the horizon, degrees
  roll:    rotation of the image around the lens axis, degrees

Internally we store a rotation matrix instead of the angles, because angles break
down when the camera points almost straight up (heading and roll become the same
motion, "gimbal lock"). Calibration nudges the matrix with a small rotation, which
never has that problem.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

import numpy as np


def rotation_from_angles(heading_deg: float, tilt_deg: float, roll_deg: float) -> np.ndarray:
    """World(ENU)-to-camera rotation. Rows are the camera's right, down and forward
    axes written in ENU."""
    h, t, r = np.radians([heading_deg, tilt_deg, roll_deg])
    forward = np.array([np.sin(h) * np.cos(t), np.cos(h) * np.cos(t), np.sin(t)])
    right = np.array([np.cos(h), -np.sin(h), 0.0])
    down = np.cross(forward, right)
    right_rolled = np.cos(r) * right + np.sin(r) * down
    down_rolled = -np.sin(r) * right + np.cos(r) * down
    return np.vstack([right_rolled, down_rolled, forward])


def angles_from_rotation(rotation: np.ndarray) -> tuple[float, float, float]:
    """Inverse of rotation_from_angles: (heading, tilt, roll) in degrees."""
    forward = rotation[2]
    heading = np.degrees(np.arctan2(forward[0], forward[1])) % 360.0
    tilt = np.degrees(np.arcsin(np.clip(forward[2], -1.0, 1.0)))
    h = np.radians(heading)
    right0 = np.array([np.cos(h), -np.sin(h), 0.0])
    down0 = np.cross(forward, right0)
    roll = np.degrees(np.arctan2(rotation[0] @ down0, rotation[0] @ right0))
    return float(heading), float(tilt), float(roll)


@dataclass
class CameraModel:
    rotation: np.ndarray  # 3x3, world ENU -> camera
    focal_px: float
    width: int
    height: int
    position_enu: np.ndarray = field(default_factory=lambda: np.zeros(3))
    k1: float = 0.0  # radial lens distortion; negative = barrel
    cx: float | None = None  # principal point; defaults to the image center
    cy: float | None = None

    def __post_init__(self):
        self.rotation = np.asarray(self.rotation, dtype=float)
        self.position_enu = np.asarray(self.position_enu, dtype=float)
        if self.cx is None:
            self.cx = self.width / 2.0
        if self.cy is None:
            self.cy = self.height / 2.0

    # ---- construction -------------------------------------------------------------
    @classmethod
    def from_angles(cls, heading_deg, tilt_deg, roll_deg, *, width, height,
                    hfov_deg=None, focal_px=None, position_enu=(0, 0, 0), k1=0.0):
        """Build from human-readable angles. Give either the horizontal field of view
        (from the camera's spec sheet) or the focal length in pixels."""
        if focal_px is None:
            if hfov_deg is None:
                raise ValueError("give hfov_deg or focal_px")
            focal_px = (width / 2.0) / np.tan(np.radians(hfov_deg) / 2.0)
        return cls(rotation_from_angles(heading_deg, tilt_deg, roll_deg), float(focal_px),
                   int(width), int(height), np.asarray(position_enu, float), float(k1))

    def with_changes(self, **kwargs) -> "CameraModel":
        return replace(self, **kwargs)

    # ---- readable parameters ------------------------------------------------------
    @property
    def angles(self) -> tuple[float, float, float]:
        return angles_from_rotation(self.rotation)

    @property
    def hfov_deg(self) -> float:
        return float(np.degrees(2 * np.arctan((self.width / 2.0) / self.focal_px)))

    def describe(self) -> dict:
        heading, tilt, roll = self.angles
        return {"heading_deg": round(heading, 3), "tilt_deg": round(tilt, 3),
                "roll_deg": round(roll, 3), "focal_px": round(self.focal_px, 2),
                "hfov_deg": round(self.hfov_deg, 3), "k1": round(self.k1, 5)}

    # ---- geometry -----------------------------------------------------------------
    def world_to_camera(self, enu) -> np.ndarray:
        return (np.atleast_2d(np.asarray(enu, float)) - self.position_enu) @ self.rotation.T

    def project(self, enu) -> tuple[np.ndarray, np.ndarray]:
        """ENU points -> pixel coordinates (N, 2), plus a mask of points the lens can
        actually image: in front of it, and (with barrel distortion) not so far
        off-axis that the distortion formula folds them back into the picture."""
        pc = self.world_to_camera(enu)
        z = pc[:, 2]
        in_front = z > 1e-6
        zs = np.where(in_front, z, 1.0)
        xn, yn = pc[:, 0] / zs, pc[:, 1] / zs
        r2 = xn**2 + yn**2
        if self.k1 < 0:  # r * (1 + k1 r^2) stops increasing at r^2 = 1 / (3 |k1|)
            in_front &= r2 < 1.0 / (3.0 * -self.k1)
        in_front &= r2 < np.tan(np.radians(85.0)) ** 2
        scale = 1.0 + self.k1 * r2
        u = self.focal_px * xn * scale + self.cx
        v = self.focal_px * yn * scale + self.cy
        return np.column_stack([u, v]), in_front

    def in_view(self, enu, margin_px: float = 0.0) -> np.ndarray:
        uv, in_front = self.project(enu)
        return (in_front
                & (uv[:, 0] >= -margin_px) & (uv[:, 0] <= self.width + margin_px)
                & (uv[:, 1] >= -margin_px) & (uv[:, 1] <= self.height + margin_px))

    def pixel_to_ray_enu(self, uv) -> np.ndarray:
        """Pixels -> unit direction vectors in ENU (N, 3)."""
        uv = np.atleast_2d(np.asarray(uv, float))
        xd = (uv[:, 0] - self.cx) / self.focal_px
        yd = (uv[:, 1] - self.cy) / self.focal_px
        xn, yn = xd.copy(), yd.copy()
        for _ in range(20):  # undo the lens distortion by fixed-point iteration
            scale = 1.0 + self.k1 * (xn**2 + yn**2)
            xn, yn = xd / scale, yd / scale
        rays_cam = np.column_stack([xn, yn, np.ones_like(xn)])
        rays = rays_cam @ self.rotation  # camera -> world is the transpose
        return rays / np.linalg.norm(rays, axis=1, keepdims=True)

    def pixel_to_bearing(self, uv) -> tuple[np.ndarray, np.ndarray]:
        """Pixels -> (bearing_deg clockwise from north, elevation_deg)."""
        rays = self.pixel_to_ray_enu(uv)
        bearing = np.degrees(np.arctan2(rays[:, 0], rays[:, 1])) % 360.0
        elevation = np.degrees(np.arcsin(np.clip(rays[:, 2], -1, 1)))
        return bearing, elevation

    def directions_to(self, enu) -> np.ndarray:
        """Unit vectors from the camera to ENU points (N, 3)."""
        d = np.atleast_2d(np.asarray(enu, float)) - self.position_enu
        return d / np.linalg.norm(d, axis=1, keepdims=True)


def angle_between_deg(a, b) -> np.ndarray:
    """Angle between matching rows of two arrays of unit vectors, in degrees.
    Uses atan2 instead of acos so tiny angles stay accurate."""
    a, b = np.atleast_2d(a), np.atleast_2d(b)
    cross = np.linalg.norm(np.cross(a, b), axis=1)
    dot = np.sum(a * b, axis=1)
    return np.degrees(np.arctan2(cross, dot))
