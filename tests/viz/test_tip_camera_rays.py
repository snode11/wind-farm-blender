import math

import numpy as np
import pytest

from wfrl.viz.tip_geometry import CameraModel, TurbineGeometry


def test_calibrated_pixel_defines_a_unit_direction_in_world_axes():
    # Camera right, down and forward point along world +Y, +Z and +X.
    rotation = [[0, 0, 1], [1, 0, 0], [0, 1, 0]]
    camera = CameraModel.from_calibration(160, 90, [[120, 0, 40], [0, 60, 30], [0, 0, 1]],
                                          [0] * 5, (7., 13., -2.), rotation)
    np.testing.assert_allclose(camera.pixel_to_ray(40, 30), [1, 0, 0])
    direction = camera.pixel_to_ray(100, 0)
    np.testing.assert_allclose(direction, np.array([2, 1, -1]) / math.sqrt(6))
    assert np.linalg.norm(direction) == pytest.approx(1)
    camera.set_pose((-20, 0, 10), rotation)
    np.testing.assert_allclose(camera.pixel_to_ray(100, 0), direction)


def test_tower_section_uses_world_height_and_ends_at_the_physical_tower_top():
    turbine = TurbineGeometry(100, 5, 30, 40, tower_radius_m=6, tower_top_radius_m=2,
                              tower_height_m=80, origin_w=(7, 11, -10), yaw_deg=90)
    assert turbine.tower_radius(-10) == 6
    assert turbine.tower_radius(10) == pytest.approx(5)
    assert turbine.tower_radius(70) == 2
    assert turbine.tower_radius(-11) is None
    assert turbine.tower_radius(71) is None


def test_tilted_up_axis_follows_yaw_in_world_coordinates():
    turbine = TurbineGeometry(100, 5, 30, 40)
    np.testing.assert_allclose(turbine.e_up, [-.5, 0., math.sqrt(3) / 2], atol=1e-12)
    turbine.set_yaw(90)
    np.testing.assert_allclose(turbine.e_up, [0, -.5, math.sqrt(3) / 2], atol=1e-12)
