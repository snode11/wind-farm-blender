"""用小型解析问题核对刚度观测的方差、时间协方差和频率信息。"""

import numpy as np
import pytest

from scripts.analysis.blade_world_model.observation_budget import (
    ar1_covariance,
    camera_nuisance,
    camera_values,
    linearized_sd,
    ringdown_information,
    ringdown_limit_information,
    whiten_ar1,
)


@pytest.mark.parametrize("rho", [0.0, 0.76, -0.4])
def test_ar1_covariance_and_stationary_first_frame(rho):
    sigma = 2.3
    cov = ar1_covariance(9, sigma, rho)
    np.testing.assert_allclose(cov[0, [0, 1, 4]], sigma**2 * np.array([1, rho, rho**4]))
    w = whiten_ar1(np.eye(9), rho)
    np.testing.assert_allclose(w @ cov @ w.T, sigma**2 * np.eye(9), atol=1e-12)


@pytest.mark.parametrize("rho", [0.0, 0.83])
def test_joint_variance_matches_dense_gls(rho):
    t = np.linspace(-1, 1, 17)
    j = np.column_stack((3 + t**2, 0.3 * t**3))
    v = np.column_stack((1 + t, -2 * t))
    b = camera_nuisance(v, "tip_and_middle", "shared")
    design = np.column_stack((j.ravel(), b.reshape(j.size, 2)))
    sigma = 4.0
    cov = np.kron(ar1_covariance(len(t), sigma, rho), np.eye(2))
    fisher = design.T @ np.linalg.solve(cov, design)
    expected = np.linalg.inv(fisher)[0, 0]
    assert linearized_sd(j, b, sigma, rho)**2 == pytest.approx(expected)
    assert np.isinf(linearized_sd(v, b, sigma, rho))


def test_difference_noise_and_independent_offset():
    v = np.column_stack((np.arange(-2, 3), np.zeros(5)))
    j = np.tile([4., 1.], (5, 1))
    d = camera_values(j, "difference")
    shared = camera_nuisance(v, "difference", "shared")
    independent = camera_nuisance(v, "difference", "independent")
    expected = 2 * (1.7**2) / (5 * 3**2)
    assert linearized_sd(d, shared, np.sqrt(2) * 1.7)**2 == pytest.approx(expected)
    assert np.isinf(linearized_sd(d, independent, np.sqrt(2) * 1.7))


def test_ringdown_information_saturates():
    limit = ringdown_limit_information(1.3, 0.4, 30)
    assert ringdown_information(60, 1.3, 0.4, 30) < limit
    assert ringdown_information(2400, 1.3, 0.4, 30) == pytest.approx(limit, rel=1e-11)
