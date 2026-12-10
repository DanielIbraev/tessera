import numpy as np

from server.common.geo import LocalFrame, az_el_range, ecef_to_geodetic, geodetic_to_ecef, wrap_deg

CAMPUS = (42.10, -72.56, 60.0)


def test_ecef_round_trip():
    lat, lon, alt = np.array([42.1, -33.9, 0.0]), np.array([-72.56, 151.2, 0.0]), np.array([60, 11000, -20])
    back = ecef_to_geodetic(geodetic_to_ecef(lat, lon, alt))
    np.testing.assert_allclose(back[0], lat, atol=1e-9)
    np.testing.assert_allclose(back[1], lon, atol=1e-9)
    np.testing.assert_allclose(back[2], alt, atol=1e-4)


def test_enu_axes():
    f = LocalFrame(*CAMPUS)
    np.testing.assert_allclose(f.to_enu(*CAMPUS), [0, 0, 0], atol=1e-6)
    north = f.to_enu(CAMPUS[0] + 0.01, CAMPUS[1], CAMPUS[2])  # ~1.11 km north
    assert abs(north[0]) < 0.01 and 1100 < north[1] < 1120
    up = f.to_enu(CAMPUS[0], CAMPUS[1], CAMPUS[2] + 1000)
    np.testing.assert_allclose(up, [0, 0, 1000], atol=1e-6)


def test_enu_round_trip_far_away():
    f = LocalFrame(*CAMPUS)
    enu = np.array([[60000.0, -45000.0, 9000.0], [-1000.0, 2000.0, 300.0]])
    lat, lon, alt = f.to_geodetic(enu)
    np.testing.assert_allclose(f.to_enu(lat, lon, alt), enu, atol=1e-5)


def test_az_el_range_and_wrap():
    b, e, r = az_el_range([[1000.0, 0.0, 1000.0]])
    assert np.isclose(b[0], 90) and np.isclose(e[0], 45) and np.isclose(r[0], np.sqrt(2) * 1000)
    assert np.isclose(wrap_deg(350 - 10), -20) and np.isclose(wrap_deg(-190), 170)
