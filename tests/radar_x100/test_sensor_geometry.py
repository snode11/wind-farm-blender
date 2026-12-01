import numpy as np
import pytest

from wfrl.radar_x100.simulation import SceneSample, rigid_matrix, visible_triangles


def test_rigid_transform_keeps_world_translation_and_owns_its_rotation():
    transform = np.array([[0., -1., 0., 3.], [1., 0., 0., 4.],
                          [0., 0., 1., 5.], [0., 0., 0., 1.]])
    validated = rigid_matrix(transform)
    transform[0, 3] = 100.
    np.testing.assert_array_equal(validated @ [1., 0., 0., 1.], [3., 5., 5., 1.])


@pytest.mark.parametrize(("row", "column", "value"), [
    (0, 0, -1.), (1, 1, 2.), (3, 0, .1), (0, 3, np.nan),
])
def test_sensor_pose_requires_a_finite_right_handed_rigid_transform(row, column, value):
    transform = np.eye(4)
    transform[row, column] = value
    with pytest.raises(ValueError, match="rigid transform"):
        rigid_matrix(transform)


@pytest.mark.parametrize("face", [[0, 1, 2], [2, 1, 0]])
def test_double_sided_occlusion_only_blocks_intersections_before_the_target(face):
    transform = np.eye(4)
    origin = np.array([7., -3., 1.5])
    transform[:3, 3] = origin
    surface = origin + [[2., -1., -1.], [2., 1., -1.], [2., 0., 1.]]
    sample = SceneSample(0., "source", "triangle", surface, [face], transform, "test scene")
    targets = origin + [
        [1., 0., 0.], [2., 0., 0.], [2.001, 0., 0.], [2.01, 0., 0.],
        [5., 4., 0.], [-3., 0., 0.],
    ]
    visible = visible_triangles(sample, targets, tolerance_m=.002)
    np.testing.assert_array_equal(visible, [True, True, True, False, True, True])
