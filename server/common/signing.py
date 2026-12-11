"""Signed sensor messages: every node signs what it publishes, the server checks it.

Why: the broker's password keeps strangers off it, but a trust layer that believes any
message on the bus could itself be spoofed. Each node holds a secret key; it adds
"sig", an HMAC-SHA256 of the message, and the server drops anything whose signature
doesn't match the key on file for that sensor_id. A copy of a real message sent again
later is caught too: the server remembers the signatures it has seen in the last few
minutes and refuses messages whose timestamp is far from its own clock.

  python -m server.common.signing new-key rid-1 mic-1   # one key for one Pi's sensors

writes the key into config/node_keys.json (gitignored) and prints the line for that
Pi's .env (TESSERA_NODE_KEY=...). Standard library only: the Pis import this too.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path

KEYS_PATH = Path(__file__).resolve().parents[2] / "config" / "node_keys.json"
ENV_KEY = "TESSERA_NODE_KEY"


def canonical(msg: dict) -> bytes:
    """The bytes that get signed: the message without "sig", keys sorted, no spaces.
    Both ends are Python, so a float survives the JSON round trip unchanged."""
    body = {k: v for k, v in msg.items() if k != "sig"}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def signature(msg: dict, key_hex: str) -> str:
    return hmac.new(bytes.fromhex(key_hex), canonical(msg), hashlib.sha256).hexdigest()


def sign(msg: dict, key_hex: str) -> dict:
    return {**msg, "sig": signature(msg, key_hex)}


def verify(msg: dict, key_hex: str) -> bool:
    sig = msg.get("sig")
    return isinstance(sig, str) and hmac.compare_digest(sig, signature(msg, key_hex))


def node_key() -> str | None:
    """This node's key, from the environment (the systemd unit reads it from .env)."""
    key = os.getenv(ENV_KEY, "").strip()
    return key or None


def load_keys(path: Path = KEYS_PATH) -> dict[str, str]:
    """{sensor_id: key hex}. Empty when the file doesn't exist yet."""
    path = Path(path)
    return json.loads(path.read_text()) if path.exists() else {}


def new_key(sensor_ids: list[str], path: Path = KEYS_PATH) -> str:
    """Make one key for the given sensors (one Pi can run several) and save it."""
    if not sensor_ids:
        raise ValueError("name at least one sensor id")
    keys = load_keys(path)
    key = secrets.token_hex(32)
    for sid in sensor_ids:
        keys[sid] = key
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(keys, indent=2, sort_keys=True) + "\n")
    os.chmod(path, 0o600)  # only this user can read the keys
    return key


def main(argv=None):
    ap = argparse.ArgumentParser(description="Make signing keys for sensor nodes")
    sub = ap.add_subparsers(dest="cmd", required=True)
    nk = sub.add_parser("new-key", help="make a key for one Pi's sensors")
    nk.add_argument("sensor_ids", nargs="+")
    nk.add_argument("--keys", default=str(KEYS_PATH))
    sub.add_parser("list", help="which sensors have a key (never prints the keys)")
    args = ap.parse_args(argv)
    if args.cmd == "new-key":
        key = new_key(args.sensor_ids, Path(args.keys))
        print(f"saved a key for {', '.join(args.sensor_ids)} in {args.keys}")
        print("Put this line in that Pi's ~/tessera/.env (and nowhere else):")
        print(f"{ENV_KEY}={key}")
    else:
        keys = load_keys()
        print("\n".join(sorted(keys)) or "no keys yet")


if __name__ == "__main__":
    main()
