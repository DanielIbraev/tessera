"""The detection message contract, version 1, as typed models.

CLAUDE.md's "Message rules" in code: one model per kind of message. The ranges come
from the same tables server/bench_test.py checks against, so the two can't drift
apart, and tests/test_messages.py runs both over the same good and bad messages.

  python -m server.common.messages     # writes docs/schemas/detection.v1.schema.json

That JSON Schema is for anyone writing a sensor node in another language (the ESP32
firmware, say): it says exactly what the server accepts.

Versioning: every message may carry "v". A message without it is version 1 (older
recordings). A change that would break an older node gets a new version number; the
server says which versions it accepts (ACCEPTED_VERSIONS) and refuses the rest.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator

from server.bench_test import ADSB_FIELDS, ALT_MAX_M, ALT_MIN_M, REMOTEID_FIELDS

VERSION = 1
ACCEPTED_VERSIONS = (1,)
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "docs" / "schemas" / "detection.v1.schema.json"

Unit = Annotated[float, Field(ge=0, le=1)]
Degrees = Annotated[float, Field(ge=0, le=360)]


def _range(table: dict, key: str):
    """A field typed and bounded from bench_test's (lowest, highest, whole?) table."""
    lo, hi, whole = table[key]
    return Annotated[int if whole else float, Field(ge=lo, le=hi)] | None


class Detection(BaseModel):
    """What every detection carries. Fields not named here are allowed (readsb and
    Remote ID send extras), except operator or pilot data, which is never allowed."""
    model_config = ConfigDict(extra="allow")

    v: Literal[1] = 1
    sensor_id: str = Field(min_length=1)
    ts: int = Field(ge=10**12, le=10**13, description="UTC epoch milliseconds")
    id_hint: str | None = None
    confidence: Unit | None = None
    sig: str | None = Field(None, description="HMAC-SHA256 of the message (server/common/signing.py)")

    @model_validator(mode="after")
    def no_operator_fields(self):
        for key in self.model_dump():
            if "operator" in key.lower() or "pilot" in key.lower():
                raise ValueError(f"privacy: {key} must never be published (operator/pilot data)")
        return self


class AdsbPosition(Detection):
    sensor_type: Literal["adsb"]
    kind: Literal["position"]
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    alt_m: float = Field(ge=ALT_MIN_M, le=ALT_MAX_M, description="meters above the WGS84 ellipsoid")
    id_hint: str | None = Field(None, pattern=r"^~?[0-9a-f]{6}$")
    rssi_dbfs: _range(ADSB_FIELDS, "rssi_dbfs") = None
    alt_baro_m: _range(ADSB_FIELDS, "alt_baro_m") = None
    alt_geom_m: _range(ADSB_FIELDS, "alt_geom_m") = None
    gs_mps: _range(ADSB_FIELDS, "gs_mps") = None
    track_deg: _range(ADSB_FIELDS, "track_deg") = None
    vrate_mps: _range(ADSB_FIELDS, "vrate_mps") = None
    nic: _range(ADSB_FIELDS, "nic") = None
    nac_p: _range(ADSB_FIELDS, "nac_p") = None
    sil: _range(ADSB_FIELDS, "sil") = None
    on_ground: bool | None = None

    @model_validator(mode="after")
    def signal_strength_only_from_our_receiver(self):
        public = self.sensor_id.startswith("net-")
        if public and self.rssi_dbfs is not None:
            raise ValueError("rssi_dbfs on a net-* sensor: a public feed is someone else's receiver")
        if not public and self.rssi_dbfs is None:
            raise ValueError("missing rssi_dbfs: our own receiver must send it")
        return self


class RemoteIdPosition(Detection):
    sensor_type: Literal["remoteid"]
    kind: Literal["position"]
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    alt_m: float = Field(ge=ALT_MIN_M, le=ALT_MAX_M)
    id_hint: str = Field(min_length=1, description="the drone's serial number or session ID")
    alt_baro_m: _range(REMOTEID_FIELDS, "alt_baro_m") = None
    alt_geom_m: _range(REMOTEID_FIELDS, "alt_geom_m") = None
    height_m: _range(REMOTEID_FIELDS, "height_m") = None
    height_ref: Literal["takeoff", "ground"] | None = None
    gs_mps: _range(REMOTEID_FIELDS, "gs_mps") = None
    track_deg: _range(REMOTEID_FIELDS, "track_deg") = None
    vrate_mps: _range(REMOTEID_FIELDS, "vrate_mps") = None
    nac_p: _range(REMOTEID_FIELDS, "nac_p") = None
    rssi_dbm: float | None = Field(None, lt=0)
    transport: Literal["ble", "wifi"] | None = None
    ua_type: str | None = None
    id_type: str | None = None
    on_ground: bool | None = None


class RemoteIdPresence(Detection):
    """A drone's own Wi-Fi network was heard: near, but not where. No position."""
    sensor_type: Literal["remoteid"]
    kind: Literal["presence"]
    id_hint: str = Field(pattern=r"^wifi-")
    make: str = Field(min_length=1)
    rssi_dbm: float | None = Field(None, ge=-120, le=0)

    @model_validator(mode="after")
    def no_position(self):
        for key in ("lat", "lon", "alt_m"):
            if key in self.model_dump():
                raise ValueError(f"a presence message has no position, but it has {key}")
        return self


class CameraDetection(BaseModel):
    model_config = ConfigDict(extra="allow")
    u_px: float = Field(ge=0)
    v_px: float = Field(ge=0)
    bearing_deg: Degrees
    elevation_deg: float = Field(ge=-90, le=90)
    confidence: Unit
    label: str = Field(min_length=1)

    @field_validator("label")
    @classmethod
    def never_people(cls, label):
        if label == "person":
            raise ValueError("label 'person' must never be published (privacy)")
        return label


class CameraFrame(Detection):
    """One camera frame, sent even when nothing was seen (an empty frame is evidence)."""
    sensor_type: Literal["camera"]
    kind: Literal["bearings"]
    width: int = Field(ge=1)
    height: int = Field(ge=1)
    detections: list[CameraDetection]

    @model_validator(mode="after")
    def inside_the_frame(self):
        for i, d in enumerate(self.detections):
            if d.u_px > self.width or d.v_px > self.height:
                raise ValueError(f"detections[{i}] is outside the {self.width}x{self.height} frame")
        return self


class Sound(Detection):
    """One second of listening. Numbers only: never audio or a spectrum."""
    sensor_type: Literal["acoustic"]
    kind: Literal["sound"]
    drone: bool
    level_db: float = Field(ge=-300, le=0, description="dBFS")
    fundamental_hz: float | None = Field(None, ge=20, le=2000)
    harmonics: int | None = Field(None, ge=1, le=50)
    bearing_deg: Degrees | None = None

    @model_validator(mode="after")
    def numbers_only(self):
        dumped = self.model_dump()
        for key in ("lat", "lon", "alt_m"):
            if key in dumped:
                raise ValueError(f"a sound message has no position, but it has {key}")
        for key in ("audio", "samples", "spectrum"):
            if key in dumped:
                raise ValueError(f"privacy: {key} must never be sent, only the numbers")
        if self.drone and (self.confidence is None or self.fundamental_hz is None):
            raise ValueError("a drone sound needs confidence and fundamental_hz")
        return self


Any = Union[AdsbPosition, RemoteIdPosition, RemoteIdPresence, CameraFrame, Sound]
_ADAPTER = TypeAdapter(Any)
_BY_TYPE_KIND = {("adsb", "position"): AdsbPosition, ("remoteid", "position"): RemoteIdPosition,
                 ("remoteid", "presence"): RemoteIdPresence, ("camera", "bearings"): CameraFrame,
                 ("acoustic", "sound"): Sound}


def problems(msg) -> list[str]:
    """Why msg breaks the contract, as short strings; [] when it's fine."""
    if not isinstance(msg, dict):
        return ["not a JSON object"]
    if msg.get("v", VERSION) not in ACCEPTED_VERSIONS:
        return [f"message version {msg.get('v')!r} is not one this server accepts {ACCEPTED_VERSIONS}"]
    model = _BY_TYPE_KIND.get((msg.get("sensor_type"), msg.get("kind")))
    if model is None:
        return [f"no message type for sensor_type {msg.get('sensor_type')!r} with kind {msg.get('kind')!r}"]
    try:
        model.model_validate(msg)
    except Exception as e:  # pydantic.ValidationError
        errors = getattr(e, "errors", None)
        if not callable(errors):
            return [str(e)]
        return [f"{'.'.join(str(p) for p in err['loc']) or 'message'}: {err['msg']}" for err in errors()]
    return []


def json_schema() -> dict:
    schema = _ADAPTER.json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["title"] = f"Tessera detection message, version {VERSION}"
    return schema


def main():
    SCHEMA_PATH.parent.mkdir(parents=True, exist_ok=True)
    SCHEMA_PATH.write_text(json.dumps(json_schema(), indent=2) + "\n")
    print(f"wrote {SCHEMA_PATH}")


if __name__ == "__main__":
    main()
