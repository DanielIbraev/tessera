"""Pull live aircraft around campus from a free public ADS-B feed.

    python -m server.ingest.adsb_feed                       # publish to MQTT
    python -m server.ingest.adsb_feed --no-mqtt --record data/raw/day1.jsonl.gz

Lets the whole pipeline run on real planes before the receiver arrives. Providers:
  adsb.lol  (default) open data under the ODbL license; no key needed today
  adsb.fi   open data for non-commercial use, at most 1 request per second
Both are community networks of volunteer receivers. Credit them in anything you
publish. Signal strength from these feeds comes from someone else's receiver, so it is
dropped: the trust layer's signal check only uses our own receiver.
"""

from __future__ import annotations

import argparse
import json
import os
import time
import urllib.request

from nodes.adsb.readsb import aircraft_list, aircraft_to_detection, feed_now_seconds

PROVIDERS = {
    "adsb.lol": "https://api.adsb.lol/v2/point/{lat}/{lon}/{nm}",
    "adsb.fi": "https://opendata.adsb.fi/api/v2/lat/{lat}/lon/{lon}/dist/{nm}",
}
USER_AGENT = "tessera/0.1"


def fetch(provider: str, lat: float, lon: float, radius_nm: int, timeout: float = 10.0) -> dict:
    url = PROVIDERS[provider].format(lat=lat, lon=lon, nm=radius_nm)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def to_detections(payload: dict, provider: str, last_ts: dict) -> list[dict]:
    """Convert a feed response, skipping aircraft whose position hasn't changed since
    the last poll (last_ts maps ICAO hex to the last position time sent)."""
    now = feed_now_seconds(payload, time.time())
    out = []
    for ac in aircraft_list(payload):
        det = aircraft_to_detection(ac, now, f"net-{provider}", include_rssi=False)
        if det is None or det.get("id_hint") is None:
            continue
        if last_ts.get(det["id_hint"]) == det["ts"]:
            continue
        last_ts[det["id_hint"]] = det["ts"]
        out.append(det)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="Pull live aircraft from a public ADS-B feed")
    ap.add_argument("--provider", choices=sorted(PROVIDERS), default="adsb.lol")
    ap.add_argument("--lat", type=float, default=float(os.getenv("ORIGIN_LAT", 42.10)))
    ap.add_argument("--lon", type=float, default=float(os.getenv("ORIGIN_LON", -72.56)))
    ap.add_argument("--radius-nm", type=int, default=30)
    ap.add_argument("--interval", type=float, default=2.0, help="seconds between polls (>= 1)")
    ap.add_argument("--duration", type=float, default=0, help="stop after this many seconds")
    ap.add_argument("--record", help="also append detections to this .jsonl(.gz) file")
    ap.add_argument("--no-mqtt", action="store_true")
    args = ap.parse_args(argv)
    interval = max(1.0, args.interval)

    client = None
    if not args.no_mqtt:
        from server.common.bus import connect, detection_topic, publish
        client = connect("tessera-adsb-feed")
    writer = None
    if args.record:
        from server.common.recording import JsonlWriter
        writer = JsonlWriter(args.record)

    last_ts: dict = {}
    start = time.time()
    polls = sent = 0
    while not args.duration or time.time() - start < args.duration:
        t0 = time.time()
        try:
            dets = to_detections(fetch(args.provider, args.lat, args.lon, args.radius_nm),
                                 args.provider, last_ts)
        except Exception as exc:  # network hiccups shouldn't kill the feed
            print(f"fetch failed: {exc}")
            dets = []
        for det in dets:
            if client is not None:
                publish(client, detection_topic(det), det)
            if writer is not None:
                writer.write(det)
        polls += 1
        sent += len(dets)
        if writer is not None:
            writer.flush()
        if polls % 15 == 1:
            print(f"poll {polls}: {len(dets)} new positions ({sent} total)", flush=True)
        time.sleep(max(0.0, interval - (time.time() - t0)))
    if writer is not None:
        writer.close()
    print(f"done: {polls} polls, {sent} detections")


if __name__ == "__main__":
    main()
