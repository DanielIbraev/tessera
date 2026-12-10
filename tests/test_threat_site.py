import numpy as np

from server.common.site import Geofence, Site
from server.fusion.threat import threat_score


def square_site():
    # roughly 220 m x 330 m box north-east of the origin
    fence = Geofence("Field", [[42.1010, -72.5600], [42.1010, -72.5560],
                               [42.1030, -72.5560], [42.1030, -72.5600]])
    return Site(origin=(42.10, -72.56, 60.0), sensors=[], geofences=[fence])


def test_point_in_polygon_and_distance():
    g = square_site().geofences[0]
    assert g.contains_en(150, 200)
    assert not g.contains_en(-50, 200)
    assert not g.contains_en(150, 50)
    assert abs(g.distance_en(-50, 200) - 50) < 1
    assert g.distance_en(150, 200) == 0.0


def test_threat_score_reasons():
    site = square_site()
    low_slow_inside, why = threat_score(np.array([150, 200, 80]), 10.0, site.geofences,
                                        has_id=False, p_genuine=None)
    assert low_slow_inside >= 80
    texts = [r["text"] for r in why]
    assert "inside Field" in texts and "no ID broadcast" in texts
    assert sum(r["points"] for r in why) == low_slow_inside  # the reasons add up to the score
    airliner, why2 = threat_score(np.array([20000, 0, 10000]), 230.0, site.geofences,
                                  has_id=True, p_genuine=0.99)
    assert airliner == 0 and why2 == []
    spoof, why3 = threat_score(np.array([20000, 0, 10000]), 230.0, site.geofences,
                               has_id=True, p_genuine=0.02)
    assert spoof > 25 and [r["text"] for r in why3] == ["trust 2%"]


def test_loiter_detected():
    site = square_site()
    trail = [(t, np.array([5000 + 50 * np.cos(t / 10), 50 * np.sin(t / 10), 300.0])) for t in range(0, 60, 2)]
    score, why = threat_score(trail[-1][1], 15.0, site.geofences, has_id=True, p_genuine=None,
                              trail=trail)
    assert any(r["text"].startswith("loitering") for r in why)


def test_example_site_loads():
    from server.common.site import load_site
    site = load_site()
    assert site.sensor("adsb") and site.sensor("camera")
    assert site.public_dict()["geofences"]
