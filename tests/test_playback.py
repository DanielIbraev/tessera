import pytest

from server.playback import PlayClock


class FakeWall:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def test_clock_runs_at_speed_and_pauses_without_jumping():
    wall = FakeWall()
    c = PlayClock(1000.0, speed=2.0, wall=wall)
    wall.t += 10
    assert c.now() == pytest.approx(1020.0)  # 10 wall seconds at 2x
    c.set(paused=True)
    wall.t += 30
    assert c.now() == pytest.approx(1020.0)  # frozen while paused
    c.set(paused=False, speed=10.0)
    assert c.now() == pytest.approx(1020.0)  # no jump when resuming
    wall.t += 1
    assert c.now() == pytest.approx(1030.0)
    assert c.state()["speed"] == 10.0 and c.state()["paused"] is False


def test_clock_rejects_silly_speeds():
    c = PlayClock(0.0, wall=FakeWall())
    for bad in (0, -1, 1000):
        with pytest.raises(ValueError):
            c.set(speed=bad)
