"""Read drone Remote ID messages (ASTM F3411, the format behind the FAA Remote ID rule).

Drones broadcast Remote ID over Bluetooth and Wi-Fi so that anyone nearby, including a
phone, can receive it. Every message is 25 bytes, and the high 4 bits of the first byte
say what kind it is. Tessera decodes two kinds:

- Basic ID (0x0): the drone's serial number or registration, and what type of aircraft
  it is (multirotor, fixed wing, ...).
- Location/Vector (0x1): where it is, how high, how fast and which way it's going.
- Message Pack (0xF) is just several of those bundled into one broadcast.

Skipped on purpose: System (0x4) and Operator ID (0x5). They carry the pilot's position
and registration. Tessera tracks aircraft, not people, so those bytes are never decoded.

The encode_* functions build the same bytes. They exist for the tests and for the
simulator, which sends the same bytes the real scanner would. Nothing here transmits.
"""
import struct

MSG_LEN = 25
APP_CODE = 0x0D  # first byte of every Remote ID payload, on Bluetooth and Wi-Fi alike
PROTOCOL_VERSION = 2  # F3411-22a

BASIC_ID, LOCATION, PACK = 0x0, 0x1, 0xF

ID_TYPES = ["none", "serial", "registration", "utm", "session"]
UA_TYPES = ["undeclared", "fixed wing", "multirotor", "gyroplane", "vtol", "ornithopter",
            "glider", "kite", "free balloon", "captive balloon", "airship", "parachute",
            "rocket", "tethered", "ground obstacle", "other"]
STATUS = ["undeclared", "ground", "airborne", "emergency", "remote id failure"]
# Horizontal accuracy codes use the same scale as ADS-B NACp (12 = under 1 m, 10 = under
# 10 m, ... 0 = unknown), so the trust layer can read them the same way.


# ---- decoding ----------------------------------------------------------------------
def decode_payload(data: bytes) -> list[dict]:
    """One received payload: [0x0D][counter][a message or a message pack]."""
    if len(data) < 2 + MSG_LEN or data[0] != APP_CODE:
        return []
    return decode_message(data[2:])


def decode_message(m: bytes) -> list[dict]:
    """A 25-byte message, or a pack of them. Returns the ones Tessera reads."""
    if len(m) < 3:
        return []
    kind = m[0] >> 4
    if kind == PACK:
        size, count = m[1], m[2]
        if size != MSG_LEN or len(m) < 3 + size * count:
            return []
        out = []
        for i in range(count):
            out += decode_message(m[3 + i * size: 3 + (i + 1) * size])
        return out
    if len(m) < MSG_LEN:
        return []
    if kind == BASIC_ID:
        return [_basic_id(m)]
    if kind == LOCATION:
        return [_location(m)]
    return []  # authentication, self-ID, system, operator ID: not read


def _basic_id(m: bytes) -> dict:
    id_type, ua_type = m[1] >> 4, m[1] & 0x0F
    uas_id = m[2:22].split(b"\0", 1)[0].decode("ascii", "replace").strip()
    return {"type": "basic_id", "uas_id": uas_id or None,
            "id_type": ID_TYPES[id_type] if id_type < len(ID_TYPES) else "other",
            "ua_type": UA_TYPES[ua_type]}


def _alt(raw: int) -> float | None:
    """Altitudes are 0.5 m steps from -1000 m; the bottom value means "unknown"."""
    return None if raw == 0 else raw * 0.5 - 1000.0


def _location(m: bytes) -> dict:
    flags = m[1]
    status = flags >> 4
    direction = m[2] + (180 if flags & 0x02 else 0)
    # speed: 0.25 m/s steps, or 0.75 m/s steps above 63.75 m/s when the multiplier bit is set
    speed = m[3] * 0.75 + 63.75 if flags & 0x01 else m[3] * 0.25
    vs = struct.unpack_from("<b", m, 4)[0] * 0.5
    lat, lon = struct.unpack_from("<ii", m, 5)
    baro, geo, height = struct.unpack_from("<HHH", m, 13)
    tenths = struct.unpack_from("<H", m, 21)[0]
    lat, lon = lat * 1e-7, lon * 1e-7
    valid_pos = (lat != 0 or lon != 0) and abs(lat) <= 90 and abs(lon) <= 180
    return {
        "type": "location",
        "status": STATUS[status] if status < len(STATUS) else "other",
        "lat": lat if valid_pos else None,
        "lon": lon if valid_pos else None,
        "alt_baro_m": _alt(baro),
        "alt_geom_m": _alt(geo),  # meters above the WGS84 ellipsoid, like ADS-B's GNSS altitude
        "height_m": _alt(height),
        "height_ref": "ground" if flags & 0x04 else "takeoff",
        "track_deg": float(direction) if direction <= 360 else None,  # 361 means unknown
        "gs_mps": speed if speed < 254.25 else None,  # 255 m/s means unknown
        "vs_mps": vs if abs(vs) <= 62 else None,  # 62 m/s is the most allowed; 63 means unknown
        "h_acc": m[19] & 0x0F if m[19] & 0x0F <= 12 else None,  # 13-15 are reserved
        "v_acc": m[19] >> 4,
        # when the drone measured this position: tenths of a second past the hour (UTC)
        "tenths_since_hour": tenths if tenths < 36000 else None,
    }


# ---- encoding (tests and the simulator only) ----------------------------------------
def _header(kind: int) -> int:
    return (kind << 4) | PROTOCOL_VERSION


def encode_basic_id(uas_id: str, id_type: str = "serial", ua_type: str = "multirotor") -> bytes:
    m = bytearray(MSG_LEN)
    m[0] = _header(BASIC_ID)
    m[1] = (ID_TYPES.index(id_type) << 4) | UA_TYPES.index(ua_type)
    raw = uas_id.encode("ascii")[:20]
    m[2:2 + len(raw)] = raw
    return bytes(m)


def _enc_alt(alt_m: float | None) -> int:
    return 0 if alt_m is None else int(round((alt_m + 1000.0) / 0.5))


def encode_location(lat: float, lon: float, *, alt_geom_m: float | None, alt_baro_m: float | None = None,
                    height_m: float | None = None, height_ref: str = "takeoff",
                    gs_mps: float = 0.0, track_deg: float = 0.0, vs_mps: float = 0.0,
                    status: str = "airborne", h_acc: int = 10, v_acc: int = 4,
                    tenths_since_hour: int = 0) -> bytes:
    m = bytearray(MSG_LEN)
    m[0] = _header(LOCATION)
    track = int(round(track_deg)) % 360
    ew = track >= 180
    mult = gs_mps > 63.75
    m[1] = (STATUS.index(status) << 4) | (0x04 if height_ref == "ground" else 0) \
        | (0x02 if ew else 0) | (0x01 if mult else 0)
    m[2] = track - 180 if ew else track
    m[3] = min(254, int(round((gs_mps - 63.75) / 0.75))) if mult else int(round(gs_mps / 0.25))
    struct.pack_into("<b", m, 4, max(-126, min(126, int(round(vs_mps / 0.5)))))
    struct.pack_into("<ii", m, 5, int(round(lat * 1e7)), int(round(lon * 1e7)))
    struct.pack_into("<HHH", m, 13, _enc_alt(alt_baro_m), _enc_alt(alt_geom_m), _enc_alt(height_m))
    m[19] = (v_acc << 4) | h_acc
    m[20] = 0x43  # barometric altitude accurate to 10 m, speed to 1 m/s
    struct.pack_into("<H", m, 21, tenths_since_hour % 36000)
    return bytes(m)


def encode_pack(messages: list[bytes]) -> bytes:
    return bytes([_header(PACK), MSG_LEN, len(messages)]) + b"".join(messages)


def encode_payload(message_or_pack: bytes, counter: int = 0) -> bytes:
    """What the scanner forwards: [0x0D][counter][message or pack]."""
    return bytes([APP_CODE, counter & 0xFF]) + message_or_pack
