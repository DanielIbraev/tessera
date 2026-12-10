"""Make a recording safe to publish in the repo.

    python -m server.ingest.sample data/raw/day1.jsonl.gz data/samples/day1_sample.jsonl.gz

Drops aircraft flagged as military and every report within --exclude-km of the places
listed in SENSITIVE (Westover Air Reserve Base is next to campus), and rounds times to
the second. The project rule: never publish live positions near Westover.
"""

from __future__ import annotations

import argparse

import numpy as np

from server.common.recording import JsonlWriter, load_sorted

SENSITIVE = {"Westover ARB": (42.194, -72.535)}


def km_between(lat1, lon1, lat2, lon2) -> float:
    """Great-circle distance (haversine), plenty accurate at these ranges."""
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dp, dl = p2 - p1, np.radians(lon2 - lon1)
    a = np.sin(dp / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return float(6371.0 * 2 * np.arcsin(np.sqrt(a)))


def scrub(detections, exclude_km: float = 10.0):
    military = {d.get("id_hint") for d in detections if d.get("mil")}
    for d in detections:
        if d.get("id_hint") in military:
            continue
        if "lat" in d and any(km_between(d["lat"], d["lon"], *p) < exclude_km for p in SENSITIVE.values()):
            continue
        out = {k: v for k, v in d.items() if k != "mil"}
        out["ts"] = int(round(d["ts"] / 1000.0)) * 1000
        yield out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--exclude-km", type=float, default=10.0)
    args = ap.parse_args(argv)
    dets = load_sorted(args.src)
    w = JsonlWriter(args.dst)
    for d in scrub(dets, args.exclude_km):
        w.write(d)
    w.close()
    print(f"kept {w.count} of {len(dets)} detections")


if __name__ == "__main__":
    main()
