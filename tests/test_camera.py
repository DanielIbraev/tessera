import numpy as np
import pytest

from server.trust.camera import CameraModel, angle_between_deg, angles_from_rotation, rotation_from_angles


@pytest.mark.parametrize("angles", [(200, 35, 1.5), (10, 85, -3), (123, 5, 0), (359, -10, 20)])
def test_angles_round_trip(angles):
    np.testing.assert_allclose(angles_from_rotation(rotation_from_angles(*angles)), angles, atol=1e-9)


def test_rotation_is_proper():
    r = rotation_from_angles(200, 35, 1.5)
    np.testing.assert_allclose(r @ r.T, np.eye(3), atol=1e-12)
    assert np.isclose(np.linalg.det(r), 1.0)


def test_straight_ahead_hits_image_center():
    cam = CameraModel.from_angles(90, 30, 0, width=1280, height=960, hfov_deg=66)
    ahead = 5000 * np.array([np.cos(np.radians(30)), 0, np.sin(np.radians(30))])
    uv, ok = cam.project(ahead[None])
    assert ok[0]
    np.testing.assert_allclose(uv[0], [640, 480], atol=1e-6)


def test_pixel_ray_round_trip_with_distortion():
    cam = CameraModel.from_angles(200, 35, 1.5, width=1280, height=960, hfov_deg=66, k1=-0.05,
                                  position_enu=(10, -5, 15))
    uv = np.array([[100.0, 80.0], [640, 480], [1200, 900], [300, 700]])
    rays = cam.pixel_to_ray_enu(uv)
    back, ok = cam.project(cam.position_enu + 3000 * rays)
    assert ok.all()
    np.testing.assert_allclose(back, uv, atol=1e-6)


def test_behind_and_far_off_axis_are_not_visible():
    cam = CameraModel.from_angles(0, 0, 0, width=1280, height=960, hfov_deg=66, k1=-0.05)
    assert not cam.in_view(np.array([[0, -1000, 0]]))[0]  # behind
    # 76 degrees off-axis: barrel distortion would fold this into the image
    assert not cam.in_view(np.array([[4000, 1000, 0]]))[0]
    assert cam.in_view(np.array([[0, 1000, 0]]))[0]


def test_angle_between_small_angles_are_accurate():
    a = np.array([[1.0, 0, 0]])
    b = np.array([[np.cos(1e-6), np.sin(1e-6), 0]])
    assert np.isclose(angle_between_deg(a, b)[0], np.degrees(1e-6), rtol=1e-6)
