"""Record detections to JSON Lines files and play them back.

One JSON object per line, gzip-compressed when the name ends in .gz. This is the
universal format here: the feed recorder writes it, the database can export it, and
replay, the tracker metrics and calibration all read it.
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path


def _open(path, mode):
    path = Path(path)
    if path.suffix == ".gz":
        return gzip.open(path, mode + "t", encoding="utf-8")
    return open(path, mode, encoding="utf-8")


class JsonlWriter:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._f = _open(path, "a")
        self.count = 0

    def write(self, obj: dict) -> None:
        self._f.write(json.dumps(obj, separators=(",", ":")) + "\n")
        self.count += 1

    def flush(self):
        self._f.flush()

    def close(self):
        self._f.close()


def read_jsonl(path):
    with _open(path, "r") as f:
        for line in f:
            line = line.strip()
            if line:
                yield json.loads(line)


def load_sorted(path) -> list[dict]:
    """All records from a file, in timestamp order."""
    return sorted(read_jsonl(path), key=lambda d: d.get("ts", 0))
