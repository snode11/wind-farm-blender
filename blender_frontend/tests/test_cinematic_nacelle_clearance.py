import numpy as np
import pytest

from wfrl_blender.cinematic import avoid_nacelle


@pytest.mark.parametrize("offset", [0., 1.5])
def test_long_filament_chord_clears_the_nacelle_between_its_endpoints(offset):
    center = np.array([3., -1., 4.])
    radius = 5.
    points = center + [[-20., offset, 0.], [20., offset, 0.]]
    coords = np.column_stack((points, np.ones(2))).ravel()
    original = coords.copy()
    corrected = avoid_nacelle(coords, center, radius).reshape(2, 4)
    start, end = corrected[:, :3] - center
    segment = end - start
    fraction = np.clip(np.dot(-start, segment) / np.dot(segment, segment), 0., 1.)
    assert np.linalg.norm(start + fraction * segment) >= radius
    np.testing.assert_array_equal(corrected[:, 3], [1., 1.])
    np.testing.assert_array_equal(coords, original)
