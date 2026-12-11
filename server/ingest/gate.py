"""The intake gate: what every detection passes before the pipeline sees it.

Four checks, in order:
  1. contract   the message fits the version-1 contract (server/common/messages.py)
  2. signature  with keys on file, it is signed by the key for its sensor_id
  3. replay     the same signed message hasn't arrived before (a recorded copy sent again)
  4. clock      its timestamp is within MAX_OFFSET_S of this computer's clock

It also measures each sensor's clock: the median of (message ts - time received) over
its last messages. Fusion lines up a camera frame with an ADS-B position by their
timestamps, so a Pi whose clock is a second off puts a jet 250 m from where it was.
Network delay makes every offset a little negative (tens of ms); a steady offset of
more than CLOCK_WARN_S means that Pi's clock needs fixing (timedatectl).
"""

from __future__ import annotations

from collections import Counter, deque
from statistics import median

from server.common import messages, signing

MAX_OFFSET_S = 120.0   # refuse messages further than this from our clock
CLOCK_WARN_S = 0.5     # flag a sensor whose clock is off by more than this
REPLAY_KEEP_S = 2 * MAX_OFFSET_S  # signatures remembered this long; older are refused by the clock check
ALERT_EVERY_S = 300.0  # at most one alert per sensor and reason in this time
UNKNOWN = "(unknown)"  # rejected messages from ids we have no key for are pooled here


class SensorIntake:
    def __init__(self):
        self.accepted = 0
        self.rejected: Counter = Counter()
        self.offsets: deque = deque(maxlen=60)  # seconds, newest last
        self.last_problem: str | None = None

    def clock(self) -> tuple[float, float] | None:
        """(median offset, spread) in seconds, or None before enough messages."""
        if len(self.offsets) < 5:
            return None
        xs = sorted(self.offsets)
        spread = (xs[int(0.9 * (len(xs) - 1))] - xs[int(0.1 * (len(xs) - 1))]) / 2
        return median(xs), spread


class Gate:
    def __init__(self, keys: dict[str, str] | None = None, *, require_signed: bool | None = None,
                 check_clock: bool = True):
        self.keys = keys or {}
        # With keys on file, unsigned messages are refused unless told otherwise.
        self.require_signed = bool(self.keys) if require_signed is None else require_signed
        self.check_clock = check_clock  # off for recordings, whose times are in the past
        self.sensors: dict[str, SensorIntake] = {}
        self._seen: dict[str, float] = {}  # signature -> when received (s)
        self._alerted: dict[tuple, float] = {}
        self.events: list[dict] = []  # new problems worth an alert, taken by the caller

    def check(self, msg, received_ms: int) -> str | None:
        """None when the message may go through, else the reason it was refused."""
        now = received_ms / 1000.0
        sid = msg.get("sensor_id") if isinstance(msg, dict) else None
        known = isinstance(sid, str) and (sid in self.keys or (not self.require_signed and bool(sid)))
        st = self.sensors.setdefault(sid if known else UNKNOWN, SensorIntake())

        reason, detail = None, None
        found = messages.problems(msg)
        if found:
            reason, detail = "contract", found[0]
        elif self.require_signed:
            if "sig" not in msg:
                reason = "unsigned"
            elif sid not in self.keys:
                reason = "unknown sensor"
            elif not signing.verify(msg, self.keys[sid]):
                reason = "bad signature"
            elif msg["sig"] in self._seen:
                reason = "replayed"
        # Clocks are only judged live. In a recording or the simulator, message times
        # are data time, which the playback clock can be catching up to.
        if reason is None and self.check_clock and isinstance(msg.get("ts"), int):
            offset = msg["ts"] / 1000.0 - now
            if abs(offset) > MAX_OFFSET_S:
                reason, detail = "clock", f"{offset:+.0f} s from the server's clock"
            else:
                st.offsets.append(offset)

        if reason is None:
            st.accepted += 1
            if "sig" in msg:
                self._seen[msg["sig"]] = now
                if len(self._seen) > 50_000 or st.accepted % 500 == 0:
                    self._seen = {k: t for k, t in self._seen.items() if now - t < REPLAY_KEEP_S}
            return None
        st.rejected[reason] += 1
        st.last_problem = detail or reason
        self._event(now, sid if known else None, reason, detail)
        return reason

    def _event(self, now, sid, reason, detail) -> None:
        key = (sid, reason)
        if now - self._alerted.get(key, -1e18) < ALERT_EVERY_S:
            return
        self._alerted[key] = now
        who = f"claiming to be {sid}" if sid else "from a sensor with no key on file"
        what = {"contract": "broke the message contract", "unsigned": "were not signed",
                "unknown sensor": "were signed for a sensor with no key", "bad signature": "failed the signature check",
                "replayed": "were copies of earlier messages (a replay)", "clock": "had timestamps far from the server's clock"}[reason]
        self.events.append({"ts": int(now * 1000), "sensor_id": sid,
                            "message": f"Messages {who} {what}{f': {detail}' if detail else ''}. Refused."})

    def summary(self) -> dict:
        """For the snapshot: per sensor, what got through, what didn't and its clock."""
        out = {}
        for sid, st in self.sensors.items():
            c = st.clock()
            out[sid] = {"accepted": st.accepted, "rejected": dict(st.rejected), "last_problem": st.last_problem,
                        "clock_offset_s": None if c is None else round(c[0], 3),
                        "clock_spread_s": None if c is None else round(c[1], 3),
                        "clock_ok": None if c is None else abs(c[0]) <= CLOCK_WARN_S}
        return {"signed": self.require_signed, "sensors": out}
