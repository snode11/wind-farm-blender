import numpy as np
import pytest

from scripts.analysis.blade_world_model.field_reference import (
    align_by_azimuth,
    bounded_gauss_newton,
    principal_directions,
    project_out,
)


def test_same_azimuth_uses_opposite_passages_and_drops_edges():
    angle = np.arange(0.0, 601.0, 3.0)
    target = np.cos(np.deg2rad(angle))
    aligned = []
    for offset in (120.0, -120.0):
        peer = np.cos(np.deg2rad(angle + offset))
        actual = align_by_azimuth(angle, peer, offset)
        valid = (angle >= 120) if offset > 0 else (angle <= 480)
        np.testing.assert_array_equal(np.isfinite(actual), valid)
        np.testing.assert_allclose(actual[valid], target[valid], atol=1e-14)
        aligned.append(actual)
    common = np.isfinite(np.mean(aligned, axis=0))
    np.testing.assert_array_equal(angle[common], np.arange(120, 481, 3))


def test_accelerating_rotor_interpolates_in_angle_for_multiple_channels():
    t = np.arange(16.0)
    angle = 31 + 25 * t + 0.9 * t**2
    peer_angle = angle + 120
    signals = np.column_stack((peer_angle / 7, 3 - 2 * peer_angle))
    actual = align_by_azimuth(angle, signals, 120)
    valid = angle >= angle[0] + 120
    expected = np.column_stack((angle / 7, 3 - 2 * angle))
    np.testing.assert_allclose(actual[valid], expected[valid])
    assert np.isnan(actual[~valid]).all()
    with pytest.raises(ValueError, match="increasing"):
        align_by_azimuth(angle % 360, signals, 120)


def test_centered_pca_removes_nuisance_and_preserves_orthogonal_sensitivity():
    nuisance = np.array([1.0, 1.0, 0.0]) / np.sqrt(2)
    signal = np.array([0.0, 0.0, 1.0])
    training = np.arange(-3, 4)[:, None] * nuisance + 11 * signal
    axes, explained = principal_directions(training)
    np.testing.assert_allclose(explained, [1])
    mixed = 3 * nuisance + 4 * signal
    np.testing.assert_allclose(project_out(mixed, axes[:0]), mixed)
    remainder = project_out(mixed, axes)
    np.testing.assert_allclose(remainder, 4 * signal, atol=1e-14)
    assert np.linalg.norm(remainder) / np.linalg.norm(mixed) == pytest.approx(0.8)
    matrix = np.array([mixed, -mixed])
    np.testing.assert_allclose(project_out(matrix, axes), [remainder, -remainder], atol=1e-14)
    np.testing.assert_array_equal(project_out(matrix, np.eye(3)), np.zeros_like(matrix))


@pytest.mark.parametrize(("truth", "expected"), [(-0.011, -0.011), (0.05, 0.02)])
def test_projected_scalar_fit_and_bounds(truth, expected):
    axes = np.array([[1.0, 0.0]])
    observed = [14.0, truth]
    slope = project_out([0.2, 1.0], axes)

    def objective(h):
        residual = project_out(h * np.array([0.2, 1.0]) - observed, axes)
        return np.mean(residual**2), np.mean(residual * slope), np.mean(slope**2)

    assert bounded_gauss_newton(objective, [-0.02, 0.02]) == pytest.approx(expected)
    assert bounded_gauss_newton(lambda h: (0.0, 0.0, 0.0), [-0.02, 0.02]) is None
