"""Store everything on the MQTT bus in TimescaleDB.

    python -m server.ingest.to_db                     # run forever
    python -m server.ingest.to_db --export out.jsonl.gz --since 2026-12-10

Subscribes to detections, tracks and alerts and inserts them in batches once a second
(one insert per message would be slow). --export writes stored detections back out as
JSON Lines, the format replay and calibration read.
"""

from __future__ import annotations

import argparse
import json
import os
import threading
import time
from datetime import datetime, timezone

from server.common import bus


def _ts(ms) -> datetime:
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)


def detection_row(d: dict) -> tuple:
    return (_ts(d["ts"]), d["sensor_id"], d["sensor_type"], d["kind"], d.get("id_hint"),
            d.get("lat"), d.get("lon"), d.get("alt_m"), json.dumps(d))


def track_rows(msg: dict) -> list[tuple]:
    rows = []
    for t in msg.get("tracks", []):
        rows.append((_ts(msg["ts"]), t["id"], t.get("icao"), t.get("lat"), t.get("lon"),
                     t.get("alt_m"), t.get("speed_mps"), t.get("heading_deg"),
                     (t.get("trust") or {}).get("p_genuine"), (t.get("threat") or {}).get("score"),
                     json.dumps({k: v for k, v in t.items() if k != "trail"})))
    return rows


def alert_row(a: dict) -> tuple:
    return (_ts(a["ts"]), a.get("track_id"), a.get("kind"), a.get("message"), json.dumps(a))


SQL = {
    "detections": "INSERT INTO detections (ts, sensor_id, sensor_type, kind, id_hint, lat, lon, alt_m, payload) "
                  "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)",
    "tracks": "INSERT INTO tracks (ts, track_id, id_hint, lat, lon, alt_m, speed_mps, heading_deg, p_genuine, threat, payload) "
              "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)",
    "alerts": "INSERT INTO alerts (ts, track_id, kind, message, payload) VALUES (%s, %s, %s, %s, %s::jsonb)",
}


def db_connect():
    import psycopg
    return psycopg.connect(host=os.getenv("POSTGRES_HOST", "localhost"),
                           port=int(os.getenv("POSTGRES_PORT", 5432)),
                           user=os.getenv("POSTGRES_USER", "tessera"),
                           password=os.getenv("POSTGRES_PASSWORD", ""),
                           dbname=os.getenv("POSTGRES_DB", "tessera"))


class BatchWriter:
    def __init__(self, conn, gate=None):
        self.conn = conn
        self.gate = gate  # server.ingest.gate.Gate: refused detections are never stored
        self.lock = threading.Lock()
        self.buf = {"detections": [], "tracks": [], "alerts": []}
        self.total = 0

    def on_message(self, topic: str, msg: dict):
        with self.lock:
            if topic.startswith("tessera/detections/"):
                if self.gate is not None and self.gate.check(msg, int(time.time() * 1000)):
                    return
                self.buf["detections"].append(detection_row(msg))
            elif topic == bus.TRACKS:
                self.buf["tracks"].extend(track_rows(msg))
            elif topic == bus.ALERTS:
                self.buf["alerts"].append(alert_row(msg))

    def flush(self):
        with self.lock:
            buf, self.buf = self.buf, {k: [] for k in self.buf}
        with self.conn.cursor() as cur:
            for table, rows in buf.items():
                if rows:
                    cur.executemany(SQL[table], rows)
                    self.total += len(rows)
        self.conn.commit()


def export(path: str, since: str | None, sensor_type: str | None = None):
    from server.common.recording import JsonlWriter
    w = JsonlWriter(path)
    q = "SELECT payload FROM detections WHERE ts >= %s"
    args = [since or "1970-01-01"]
    if sensor_type:
        q += " AND sensor_type = %s"
        args.append(sensor_type)
    with db_connect() as conn, conn.cursor() as cur:
        cur.execute(q + " ORDER BY ts", args)
        for (payload,) in cur:
            w.write(payload)
    w.close()
    print(f"exported {w.count} detections to {path}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--export", help="write stored detections to this .jsonl(.gz) and exit")
    ap.add_argument("--since", help="with --export: start time, e.g. 2026-12-10")
    ap.add_argument("--sensor-type", help="with --export: only this sensor type")
    args = ap.parse_args(argv)
    if args.export:
        return export(args.export, args.since, args.sensor_type)
    from server.common.signing import load_keys
    from server.ingest.gate import Gate
    writer = BatchWriter(db_connect(), gate=Gate(load_keys()))
    bus.connect("tessera-to-db", on_message=writer.on_message,
                subscribe=[bus.DETECTIONS, bus.TRACKS, bus.ALERTS])
    print("storing tessera/# in TimescaleDB")
    while True:
        time.sleep(1.0)
        writer.flush()
        if int(time.time()) % 60 == 0:
            print(f"{writer.total} rows stored", flush=True)


if __name__ == "__main__":
    main()
