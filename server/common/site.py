"""Site configuration: where campus is, where each sensor sits, and the geofences.

Read from config/site.json, which is gitignored because it holds exact sensor
locations. config/site.example.json (committed) is the template and the fallback.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from server.common.geo import LocalFrame

ROOT = Path(__file__).resolve().parents[2]
SITE_PATHS = (ROOT / "config" / "site.json", ROOT / "config" / "site.example.json")


@dataclass
class Geofence:
    name: str
    polygon_latlon: list  # [[lat, lon], ...]
    polygon_en: np.ndarray = None  # filled in by Site

    def contains_en(self, east: float, north: float) -> bool:
        """Ray casting: count how many polygon edges a ray to the east crosses."""
        pts = self.polygon_en
        inside = False
        j = len(pts) - 1
        for i in range(len(pts)):
            xi, yi = pts[i]
            xj, yj = pts[j]
            if (yi > north) != (yj > north):
                x_cross = xi + (north - yi) * (xj - xi) / (yj - yi)
                if east < x_cross:
                    inside = not inside
            j = i
        return inside

    def distance_en(self, east: float, north: float) -> float:
        """Meters to the polygon's edge (0 inside)."""
        if self.contains_en(east, north):
            return 0.0
        p = np.array([east, north])
        best = np.inf
        pts = self.polygon_en
        for i in range(len(pts)):
            a, b = pts[i], pts[(i + 1) % len(pts)]
            ab = b - a
            t = np.clip((p - a) @ ab / max(ab @ ab, 1e-9), 0, 1)
            best = min(best, float(np.linalg.norm(p - (a + t * ab))))
        return best


@dataclass
class Site:
    origin: tuple
    sensors: list
    geofences: list = field(default_factory=list)
    source_path: str = ""
    name: str = ""  # shown in the console, e.g. "Springfield College"

    def __post_init__(self):
        self.frame = LocalFrame(*self.origin)
        for g in self.geofences:
            lat = [p[0] for p in g.polygon_latlon]
            lon = [p[1] for p in g.polygon_latlon]
            enu = self.frame.to_enu(np.array(lat), np.array(lon), np.full(len(lat), self.origin[2]))
            g.polygon_en = enu[:, :2]

    def sensor(self, sensor_type: str) -> dict | None:
        return next((s for s in self.sensors if s.get("type") == sensor_type), None)

    def sensor_enu(self, s: dict) -> np.ndarray:
        return self.frame.to_enu(s["lat"], s["lon"], s.get("alt_m", self.origin[2]))

    def moved_to(self, lat: float, lon: float, ground_alt_m: float, name: str) -> "Site":
        """The same layout of sensors and zones, picked up and put down somewhere else:
        each keeps its offset east, north and up from the origin. For simulating at a
        place with no hardware. ground_alt_m is the new ground height above the WGS84
        ellipsoid (the browser samples it from the map's terrain)."""
        new = LocalFrame(lat, lon, ground_alt_m)

        def move(lat_, lon_, alt_):
            la, lo, al = new.to_geodetic(self.frame.to_enu(lat_, lon_, alt_))
            return float(la), float(lo), float(al)

        sensors = []
        for s in self.sensors:
            la, lo, al = move(s["lat"], s["lon"], s.get("alt_m", self.origin[2]))
            sensors.append({**s, "lat": round(la, 7), "lon": round(lo, 7), "alt_m": round(al, 2)})
        zones = []
        for i, g in enumerate(self.geofences):
            pts = [move(la, lo, self.origin[2])[:2] for la, lo in g.polygon_latlon]
            zones.append(Geofence("Test zone" + (f" {i + 1}" if len(self.geofences) > 1 else ""),
                                  [[round(la, 7), round(lo, 7)] for la, lo in pts]))
        return Site(origin=(float(lat), float(lon), float(ground_alt_m)), sensors=sensors,
                    geofences=zones, source_path=f"{self.source_path} moved to {lat:.5f}, {lon:.5f}", name=name)

    def public_dict(self) -> dict:
        return {"name": self.name,
                "origin": {"lat": self.origin[0], "lon": self.origin[1], "alt_m": self.origin[2]},
                "sensors": self.sensors,
                "geofences": [{"name": g.name, "polygon": g.polygon_latlon} for g in self.geofences]}


def load_site(path: str | Path | None = None) -> Site:
    candidates = [Path(path)] if path else list(SITE_PATHS)
    for p in candidates:
        if p.exists():
            raw = json.loads(p.read_text())
            o = raw["origin"]
            return Site(origin=(o["lat"], o["lon"], o.get("alt_m", 0.0)),
                        sensors=raw.get("sensors", []),
                        geofences=[Geofence(g["name"], g["polygon"]) for g in raw.get("geofences", [])],
                        source_path=str(p), name=raw.get("name", ""))
    raise FileNotFoundError("no config/site.json or config/site.example.json")
