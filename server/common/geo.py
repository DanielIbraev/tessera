"""Coordinate conversions between GPS coordinates and a local flat frame.

Sensors report latitude, longitude and altitude, but tracking math is much easier in
meters. We use a local East-North-Up (ENU) frame centered on campus: x points east,
y points north, z points up, all in meters. Over the ~100 km an ADS-B receiver hears,
going through Earth-Centered Earth-Fixed (ECEF) coordinates keeps this exact, with no
flat-Earth approximation.
"""

from __future__ import annotations

import numpy as np

# WGS84 ellipsoid, the same model GPS uses.
WGS84_A = 6378137.0  # semi-major axis, meters
WGS84_F = 1 / 298.257223563  # flattening
WGS84_E2 = WGS84_F * (2 - WGS84_F)  # eccentricity squared


def geodetic_to_ecef(lat_deg, lon_deg, alt_m) -> np.ndarray:
    """Latitude/longitude/altitude (degrees, meters) to ECEF meters, shape (..., 3)."""
    lat = np.radians(np.asarray(lat_deg, dtype=float))
    lon = np.radians(np.asarray(lon_deg, dtype=float))
    alt = np.asarray(alt_m, dtype=float)
    n = WGS84_A / np.sqrt(1 - WGS84_E2 * np.sin(lat) ** 2)
    x = (n + alt) * np.cos(lat) * np.cos(lon)
    y = (n + alt) * np.cos(lat) * np.sin(lon)
    z = (n * (1 - WGS84_E2) + alt) * np.sin(lat)
    return np.stack([x, y, z], axis=-1)


def ecef_to_geodetic(xyz) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """ECEF meters to (lat_deg, lon_deg, alt_m). Iterative, accurate to well under 1 mm."""
    xyz = np.asarray(xyz, dtype=float)
    x, y, z = xyz[..., 0], xyz[..., 1], xyz[..., 2]
    lon = np.arctan2(y, x)
    p = np.hypot(x, y)
    lat = np.arctan2(z, p * (1 - WGS84_E2))
    for _ in range(6):
        n = WGS84_A / np.sqrt(1 - WGS84_E2 * np.sin(lat) ** 2)
        alt = p / np.cos(lat) - n
        lat = np.arctan2(z, p * (1 - WGS84_E2 * n / (n + alt)))
    n = WGS84_A / np.sqrt(1 - WGS84_E2 * np.sin(lat) ** 2)
    alt = p / np.cos(lat) - n
    return np.degrees(lat), np.degrees(lon), alt


class LocalFrame:
    """A local East-North-Up frame with its origin at a fixed point (the campus)."""

    def __init__(self, lat_deg: float, lon_deg: float, alt_m: float = 0.0):
        self.origin = (lat_deg, lon_deg, alt_m)
        self.origin_ecef = geodetic_to_ecef(lat_deg, lon_deg, alt_m)
        la, lo = np.radians(lat_deg), np.radians(lon_deg)
        # Rows are the East, North and Up unit vectors expressed in ECEF.
        self.rotation = np.array(
            [
                [-np.sin(lo), np.cos(lo), 0.0],
                [-np.sin(la) * np.cos(lo), -np.sin(la) * np.sin(lo), np.cos(la)],
                [np.cos(la) * np.cos(lo), np.cos(la) * np.sin(lo), np.sin(la)],
            ]
        )

    def to_enu(self, lat_deg, lon_deg, alt_m) -> np.ndarray:
        """GPS coordinates to local ENU meters, shape (..., 3)."""
        d = geodetic_to_ecef(lat_deg, lon_deg, alt_m) - self.origin_ecef
        return d @ self.rotation.T

    def to_geodetic(self, enu) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Local ENU meters back to (lat_deg, lon_deg, alt_m)."""
        ecef = np.asarray(enu, dtype=float) @ self.rotation + self.origin_ecef
        return ecef_to_geodetic(ecef)


def az_el_range(enu, from_enu=(0.0, 0.0, 0.0)) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Bearing (degrees clockwise from north), elevation (degrees) and slant range (m)
    from one ENU point to others."""
    d = np.asarray(enu, dtype=float) - np.asarray(from_enu, dtype=float)
    east, north, up = d[..., 0], d[..., 1], d[..., 2]
    horizontal = np.hypot(east, north)
    bearing = np.degrees(np.arctan2(east, north)) % 360.0
    elevation = np.degrees(np.arctan2(up, horizontal))
    return bearing, elevation, np.sqrt(horizontal**2 + up**2)


def wrap_deg(angle_deg):
    """Wrap an angle difference into [-180, 180)."""
    return (np.asarray(angle_deg) + 180.0) % 360.0 - 180.0
