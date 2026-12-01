import numpy as np
import pytest

from wfrl_blender.down_synth import textures


def test_value_noise_preserves_lattice_samples_and_interpolates_inside_each_cell():
    class Lattice:
        def random(self, shape):
            row, col = np.indices(shape)
            return (row + 2 * col) / 16

    noise = textures.value_noise(8, 12, 2, 3, Lattice())
    assert noise.shape == (8, 12)
    assert np.all((0. <= noise) & (noise <= 1.))
    np.testing.assert_array_equal(noise[::4, ::4], np.array([[0, 2, 4], [1, 3, 5]]) / 16)
    interior = noise[1:4, 1:4]
    assert np.all((0. < interior) & (interior < 3 / 16))


def test_fbm_zero_gain_preserves_the_first_octave_on_a_rectangular_image():
    def noise(octaves, gain):
        return textures.fbm(12, 24, cells=2, octaves=octaves,
                            rng=np.random.default_rng(19), gain=gain)

    first = noise(1, .5)
    np.testing.assert_array_equal(noise(4, 0.), first)
    layered = noise(4, .5)
    assert layered.shape == (12, 24)
    assert np.all((0. <= layered) & (layered <= 1.))
    assert not np.array_equal(layered, first)
    np.testing.assert_array_equal(noise(4, .5), layered)


def test_horizontal_streaks_vary_less_along_their_direction_and_have_unit_variance():
    image = textures.streaks(48, 64, 0., 5., .5, np.random.default_rng(23))
    assert image.var() == pytest.approx(1.)
    horizontal = np.diff(image, axis=1)
    vertical = np.diff(image, axis=0)
    assert np.mean(horizontal**2) < np.mean(vertical**2)


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="streaks scales the field by its deviation but retains its DC offset")
def test_streak_noise_has_zero_spatial_mean():
    image = textures.streaks(48, 64, 0., 5., .5, np.random.default_rng(23))
    assert image.mean() == pytest.approx(0., abs=1e-12)
