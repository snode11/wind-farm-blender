import numpy as np
import pytest
from numpy.polynomial import Legendre, Polynomial
from scipy import linalg, sparse

from scripts.analysis.blade_world_model.beam_reference import (
    BeamMesh, Blade, evaluate, natural_modes, quadratic_modes, sectional_metric, skew,
)


def uniform_beam(coupled=False):
    stations = np.linspace(0, 1, 6)
    points = np.column_stack((np.zeros((6, 2)), stations, np.zeros(6)))
    stiffness = np.diag([1e6, 1e6, 1e7, 2.5, 1., 1e3])
    mass = np.diag([1., 1., 1., 1e-6, 1e-6, 2e-6])
    if coupled:
        points[:, 3] = 17 * (1 - stations)
        stiffness[4, 5] = stiffness[5, 4] = .22 * np.sqrt(stiffness[4, 4] * stiffness[5, 5])
        stiffness[3, 4] = stiffness[4, 3] = .16
        stiffness[2, 2] = 2e4
        stiffness[2, 5] = stiffness[5, 2] = .18 * np.sqrt(stiffness[2, 2] * stiffness[5, 5])
    return Blade(points, stations, np.tile(stiffness, (6, 1, 1)), np.tile(mass, (6, 1, 1)))


def test_slender_uniform_cantilever_first_modes():
    mesh = BeamMesh(uniform_beam(), 16, hub_radius=0, cone_deg=0)
    f = natural_modes(mesh.k, mesh.m).hz
    beta = np.array([1.875104068711961, 4.694091132974175])
    exact = np.sort(np.r_[beta**2, beta**2 * np.sqrt(2.5)]) / (2 * np.pi)
    np.testing.assert_allclose(f, exact, rtol=3e-4)


def rotating_ritz_frequency(omega, terms):
    # Curvature polynomials integrated twice satisfy both essential root conditions.
    x, w = np.polynomial.legendre.leggauss(40)
    x, w = (x + 1) / 2, w / 2
    curvature = [Legendre.basis(i, domain=[0, 1]).convert(kind=Polynomial) for i in range(terms)]
    slopes = [p.integ(lbnd=0) for p in curvature]
    u = np.stack([v.integ(lbnd=0)(x) for v in slopes], axis=1)
    du = np.stack([v(x) for v in slopes], axis=1)
    ddu = np.stack([v(x) for v in curvature], axis=1)
    tension = omega**2 * (1 - x**2) / 2
    k = (ddu.T * w) @ ddu + (du.T * (tension * w)) @ du
    mass = (u.T * w) @ u
    return np.sqrt(linalg.eigh(k, mass, subset_by_index=[0, 0])[0][0]) / (2 * np.pi)


def test_rotating_uniform_beam_independent_ritz_solution():
    omega = 2.
    expected = rotating_ritz_frequency(omega, 10)
    assert rotating_ritz_frequency(omega, 8) == pytest.approx(expected, rel=1e-9)
    mesh = BeamMesh(uniform_beam(), 16, hub_radius=0, cone_deg=0)
    k, g, _, state = mesh.tangent(omega * 30 / np.pi)
    assert state["root_axial_N"] == pytest.approx(omega**2 / 2, rel=1e-6)
    assert quadratic_modes(k, mesh.m, g).hz[0] == pytest.approx(expected, rel=2e-4)


@pytest.mark.parametrize("rpm", [0., 12.1])
def test_coupled_stiffness_and_equilibrium_sensitivity(rpm):
    mesh = BeamMesh(uniform_beam(coupled=True), 3)
    result = evaluate(mesh, rpm)
    for values in result["zones"].values():
        np.testing.assert_allclose(values["e"], values["e_FD"], rtol=3e-4)
    if rpm:
        _, _, diff, _ = mesh.tangent(rpm, derivatives=["target"])
        plus = mesh.tangent(rpm, "target", .001)[0]
        minus = mesh.tangent(rpm, "target", -.001)[0]
        # Subtract the constant material term before comparison to resolve the much smaller prestress term.
        expected = diff["target"].toarray()
        measured = ((plus - minus) / .002 - mesh.kz["target"]).toarray()
        np.testing.assert_allclose(measured, expected, atol=4e-6, rtol=1e-4)
        assert np.max(abs(expected)) > 1e-4


@pytest.mark.parametrize("n", [2, 6])
def test_quadratic_pencil_has_signed_conjugate_pairs_and_small_residuals(n):
    k = sparse.diags([16., 16., 81., 100., 121., 144.][:n], format="csc")
    m = sparse.eye(n, format="csc")
    g = np.zeros((n, n))
    g[0, 1], g[1, 0] = -1.5, 1.5
    g = sparse.csc_matrix(g)
    spec = quadratic_modes(k, m, g, count=2, both=True)
    split = np.sqrt(16 + .75**2) + np.array([-.75, .75])
    np.testing.assert_allclose(np.sort(spec.poles.imag), np.sort(np.r_[split, -split]), rtol=1e-11)
    np.testing.assert_allclose(spec.poles.real, 0, atol=1e-11)
    residual = (m @ spec.vectors) * spec.poles**2 + (g @ spec.vectors) * spec.poles + k @ spec.vectors
    assert np.max(abs(residual)) < 1e-10


def test_spatial_inertia_matches_eccentric_section_point_masses():
    xy = np.array([[.15, -.2, 0.], [.21, .14, 0.], [-.18, .31, 0.]])
    weights = [1., 2., 1.5]
    maps = [np.c_[np.eye(3), -skew(r)] for r in xy]
    mass = sum(w * h.T @ h for w, h in zip(weights, maps))
    axis = np.array([.8, 0., .6])
    for op in [skew(axis), np.eye(3) - np.outer(axis, axis)]:
        metric, _ = sectional_metric(mass[None], op)
        expected = sum(w * h.T @ op @ h for w, h in zip(weights, maps))
        np.testing.assert_allclose(metric[0], expected, atol=1e-14)


def test_damage_interpolates_scaled_stations_and_preserves_material_couplings():
    blade = uniform_beam(coupled=True)
    blade.stiffness *= (1 + blade.stations[:, None, None])**2
    mesh = BeamMesh(blade, 2)
    selected = (blade.stations >= .35) & (blade.stations <= .55)
    soft = Blade(blade.keypoints, blade.stations, blade.stiffness * (1 - .01 * selected[:, None, None]),
                 blade.mass)
    damaged = BeamMesh(soft, 2)
    np.testing.assert_allclose(mesh.c - .01 * mesh.cz["target"], damaged.c, rtol=1e-12, atol=1e-9)
    np.testing.assert_allclose(blade.twist(np.array([0., 1.])), -np.deg2rad([17., 0.]))
    assert np.max(abs(mesh.cz["target"][:, 2, 5])) > 0
