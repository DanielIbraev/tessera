"""Turn one aircraft from readsb's aircraft.json into a Tessera detection message.

readsb (on the ADS-B Pi) and the public feeds (adsb.lol, adsb.fi) all use the same JSON
format, so one converter serves both. Units are converted to SI: feet to meters,
knots to m/s, feet per minute to m/s. No dependencies beyond the standard library, so
the Pi can run it as is.
"""

from __future__ import annotations

FT = 0.3048
KT = 0.514444
FPM = 0.00508


def _num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def aircraft_to_detection(ac: dict, now_s: float, sensor_id: str, *,
                          include_rssi: bool = True, max_age_s: float = 10.0) -> dict | None:
    """Returns None when the aircraft has no recent position."""
    lat, lon = _num(ac.get("lat")), _num(ac.get("lon"))
    if lat is None or lon is None:
        return None
    seen_pos = _num(ac.get("seen_pos"))
    if seen_pos is None:
        seen_pos = _num(ac.get("seen")) or 0.0
    if seen_pos > max_age_s:
        return None
    on_ground = ac.get("alt_baro") == "ground"
    alt_baro_m = None if on_ground else (_num(ac.get("alt_baro")) or None)
    alt_baro_m = alt_baro_m * FT if alt_baro_m is not None else None
    alt_geom_m = _num(ac.get("alt_geom"))
    alt_geom_m = alt_geom_m * FT if alt_geom_m is not None else None
    alt_m = alt_geom_m if alt_geom_m is not None else (alt_baro_m if alt_baro_m is not None else 0.0)
    vrate = _num(ac.get("geom_rate"))
    if vrate is None:
        vrate = _num(ac.get("baro_rate"))
    det = {
        "sensor_id": sensor_id,
        "sensor_type": "adsb",
        "ts": int(round((now_s - seen_pos) * 1000)),
        "kind": "position",
        "lat": lat,
        "lon": lon,
        "alt_m": round(alt_m, 1),
        "id_hint": str(ac.get("hex", "")).lower() or None,
        "confidence": 1.0,
        "callsign": (ac.get("flight") or "").strip() or None,
        "registration": ac.get("r"),
        "aircraft_type": ac.get("t"),
        "category": ac.get("category"),
        "squawk": ac.get("squawk"),
        "source": ac.get("type"),  # adsb_icao, mlat, tisb_..., adsr_...
        "on_ground": on_ground,
        "mil": bool(int(ac.get("dbFlags", 0) or 0) & 1),
        "alt_baro_m": round(alt_baro_m, 1) if alt_baro_m is not None else None,
        "alt_geom_m": round(alt_geom_m, 1) if alt_geom_m is not None else None,
        "gs_mps": round(_num(ac.get("gs")) * KT, 2) if _num(ac.get("gs")) is not None else None,
        "track_deg": _num(ac.get("track")),
        "vrate_mps": round(vrate * FPM, 2) if vrate is not None else None,
        "nic": ac.get("nic"),
        "nac_p": ac.get("nac_p"),
        "sil": ac.get("sil"),
        "rssi_dbfs": _num(ac.get("rssi")) if include_rssi else None,
    }
    return {k: v for k, v in det.items() if v is not None}


def feed_now_seconds(payload: dict, fallback: float) -> float:
    """readsb and adsb.fi give 'now' in seconds; adsb.lol in milliseconds."""
    now = _num(payload.get("now"))
    if now is None:
        return fallback
    return now / 1000.0 if now > 1e11 else now


def aircraft_list(payload: dict) -> list:
    return payload.get("aircraft") or payload.get("ac") or []
