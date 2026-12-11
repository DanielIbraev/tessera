"""Turn a typed place ("Boston Logan", "10 Downing St, London") into coordinates.

"lat, lon" is read directly and never leaves the server. Anything else goes to
OpenStreetMap's free Nominatim service, under its usage policy: an identifying
User-Agent, at most one request a second for the whole server, results cached, and only
when someone presses Search (no search-as-you-type). Data (c) OpenStreetMap
contributors, ODbL; the console credits it under the search box.
"""

from __future__ import annotations

import re
import threading
import time

URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "Tessera airspace console (open source; simulated-site search)"
LATLON = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)\s*$")

_lock = threading.Lock()
_last = 0.0
_cache: dict[str, list] = {}


def parse_latlon(q: str) -> tuple[float, float] | None:
    m = LATLON.match(q)
    if not m:
        return None
    lat, lon = float(m.group(1)), float(m.group(2))
    return (lat, lon) if -85 <= lat <= 85 and -180 <= lon <= 180 else None


def short_name(display_name: str) -> str:
    """'Springfield College, James Naismith Circle, Upper Hill, ...' -> first three parts."""
    parts = [p.strip() for p in display_name.split(",") if p.strip()]
    return ", ".join(parts[:3])[:80]


def search(q: str, limit: int = 5, fetch=None) -> list[dict]:
    """[{name, lat, lon}], best match first. `fetch(params) -> json list` is for tests."""
    q = " ".join(q.split())[:200]
    ll = parse_latlon(q)
    if ll:
        return [{"name": f"{ll[0]:.4f}, {ll[1]:.4f}", "lat": ll[0], "lon": ll[1]}]
    if len(q) < 2:
        return []
    key = q.lower()
    if key in _cache:
        return _cache[key]
    params = {"q": q, "format": "jsonv2", "limit": limit}
    global _last
    with _lock:  # one request a second, for every visitor together
        wait = 1.0 - (time.monotonic() - _last)
        if wait > 0:
            time.sleep(wait)
        _last = time.monotonic()
        rows = (fetch or _nominatim)(params)
    out = [{"name": short_name(r.get("display_name", "")), "lat": float(r["lat"]), "lon": float(r["lon"])}
           for r in rows if "lat" in r and "lon" in r]
    out = [r for r in out if -85 <= r["lat"] <= 85]
    if len(_cache) > 500:
        _cache.clear()
    _cache[key] = out
    return out


def _nominatim(params: dict) -> list:
    import httpx
    r = httpx.get(URL, params=params, headers={"User-Agent": USER_AGENT}, timeout=8.0)
    r.raise_for_status()
    return r.json()
