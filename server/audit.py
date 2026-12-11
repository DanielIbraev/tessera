"""Operators' decisions on alerts, kept for good.

Every review (acknowledge, confirm, dismiss with a reason) is one line appended to
data/audit/<date>.jsonl: who, when, which alert, which aircraft, what they decided and
why. Lines are only ever added, never changed, so the file is a record of what was
decided and when. It is also the training set the trust layer never had: a dismissed
"spoof suspected" alert is a labelled false alarm, a confirmed one a labelled spoof.

  python -m server.audit labels --out labels.csv     # one row per reviewed spoof alert
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from collections import deque
from pathlib import Path

AUDIT_DIR = Path(__file__).resolve().parents[1] / "data" / "audit"

ACTIONS = {
    "ack": "acknowledged",      # seen, being looked at
    "confirm": "confirmed",     # the alert was right
    "dismiss": "dismissed",     # the alert was wrong or not worth acting on
}
# Why an alert was dismissed. "false alarm" is the one that matters for the trust
# layer: it says the aircraft was genuine.
DISMISS_REASONS = ("false alarm", "duplicate", "test or exercise", "known and expected", "other")


class AuditLog:
    def __init__(self, directory: Path | None = AUDIT_DIR, keep: int = 500):
        self.dir = Path(directory) if directory else None  # None: keep in memory only (tests)
        self.recent: deque = deque(maxlen=keep)

    def append(self, entry: dict) -> dict:
        entry = {"logged_ms": int(time.time() * 1000), **entry}
        self.recent.appendleft(entry)
        if self.dir is not None:
            self.dir.mkdir(parents=True, exist_ok=True)
            day = time.strftime("%Y-%m-%d", time.gmtime(entry["logged_ms"] / 1000))
            with open(self.dir / f"{day}.jsonl", "a") as f:
                f.write(json.dumps(entry, separators=(",", ":")) + "\n")
        return entry


def read_all(directory: Path = AUDIT_DIR) -> list[dict]:
    out = []
    for path in sorted(Path(directory).glob("*.jsonl")):
        out.extend(json.loads(line) for line in path.read_text().splitlines() if line.strip())
    return out


def labels(entries: list[dict], include_sim: bool = False) -> list[dict]:
    """The latest decision on each spoof alert, as a label for its aircraft:
    "spoof" when confirmed, "genuine" when dismissed as a false alarm. Other
    dismissals (a duplicate, an exercise) say nothing about the aircraft and are left out."""
    latest = {}
    for e in entries:
        if e.get("alert_kind") != "spoof_suspected" or (e.get("mode") != "live" and not include_sim):
            continue
        latest[e["alert_id"]] = e  # entries are in time order: the last one wins
    out = []
    for e in latest.values():
        if e["action"] == "confirm":
            label = "spoof"
        elif e["action"] == "dismiss" and e.get("reason") == "false alarm":
            label = "genuine"
        else:
            continue
        out.append({"alert_ts": e["alert_ts"], "icao": e.get("icao"), "label": label,
                    "by": e.get("by"), "note": e.get("note") or ""})
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="Alert reviews: export labels")
    sub = ap.add_subparsers(dest="cmd", required=True)
    lab = sub.add_parser("labels", help="one row per reviewed spoof alert, labelled spoof or genuine")
    lab.add_argument("--out", help="CSV file (default: print)")
    lab.add_argument("--include-sim", action="store_true", help="also reviews made on simulated data")
    lab.add_argument("--dir", default=str(AUDIT_DIR))
    args = ap.parse_args(argv)
    rows = labels(read_all(Path(args.dir)), args.include_sim)
    f = open(args.out, "w", newline="") if args.out else sys.stdout
    w = csv.DictWriter(f, fieldnames=["alert_ts", "icao", "label", "by", "note"])
    w.writeheader()
    w.writerows(rows)
    if args.out:
        f.close()
        print(f"{len(rows)} labels written to {args.out}")


if __name__ == "__main__":
    main()
