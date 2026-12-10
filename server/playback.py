"""A pausable clock for replays and the simulator.

Data time runs at `speed` times wall time. Changing the speed or pausing re-anchors the
clock at the current data time, so the picture never jumps.
"""

from __future__ import annotations

import time

SPEEDS = (1.0, 2.0, 5.0, 10.0, 30.0)


class PlayClock:
    def __init__(self, data_start_s: float, speed: float = 1.0, *, loop: bool = True,
                 wall=time.monotonic):
        self._wall = wall
        self.speed = float(speed)
        self.paused = False
        self.loop = loop  # start the recording again when it ends
        self._anchor_data = float(data_start_s)
        self._anchor_wall = wall()

    def now(self) -> float:
        """The data time (seconds) that should be playing right now."""
        if self.paused:
            return self._anchor_data
        return self._anchor_data + (self._wall() - self._anchor_wall) * self.speed

    def set(self, *, speed: float | None = None, paused: bool | None = None) -> None:
        if speed is not None and not 0 < speed <= max(SPEEDS):
            raise ValueError(f"speed must be between 0 and {max(SPEEDS)}")
        self._anchor_data, self._anchor_wall = self.now(), self._wall()
        if speed is not None:
            self.speed = float(speed)
        if paused is not None:
            self.paused = bool(paused)

    def state(self) -> dict:
        return {"speed": self.speed, "paused": self.paused, "speeds": list(SPEEDS)}
