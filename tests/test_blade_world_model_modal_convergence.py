"""用解析梁、复子空间和三叶坐标核对停机模态计算。"""

import numpy as np
import pytest
from scipy.linalg import eigh

from scripts.analysis.blade_world_model import modal_convergence as single
from scripts.analysis.blade_world_model import parked_rotor_poles as rotor


def test_modal_energy_and_central_difference():
    mass = np.diag([2., 3., 4.])
    k = np.diag([18., 48., 100.])
    kz = np.diag([9., 12., 5.])
    values, vectors = eigh(k, mass)
    minus, plus = k-.01*kz, k+.01*kz
    e = single.zone_sensitivity(vectors, values, minus, plus)
    np.testing.assert_allclose(e, [.5, .25, .05])
    fd = (np.sqrt(eigh(plus, mass)[0])-np.sqrt(eigh(minus, mass)[0]))/(.01*np.sqrt(values))
    np.testing.assert_allclose(fd, e, rtol=4e-6)
    assert single.cosine(e, 3*e) == pytest.approx(1)
    assert single.cosine([1, 0], [0, 2]) == 0


def test_curvature_with_a_jump_and_internal_section_cuts():
    edges = np.array([0, .25, 1])
    x = single.gll(3)
    s = np.r_[(x+1)/8, .25+(.375*(x+1))[1:]]
    u = np.where(s <= .25, s**2, .25**2 + (s-.25) + 2*(s-.25)**2)
    result = single.curvature_fractions(u[:, None, None], edges, 3, (0,),
                                        ((.125, .5), (0, .25), (.25, 1)))
    np.testing.assert_allclose(result[0], [4.5/13, 1/13, 12/13], atol=1e-12)


def test_all_displacement_mac_and_near_degenerate_complex_subspace():
    v = np.eye(4, dtype=complex)[:, :3]
    mix = np.array([[1, 1j], [1j, 1]]) / np.sqrt(2)
    w = v.copy()
    w[:, :2] = v[:, :2] @ mix
    w = w[:, [2, 1, 0]] * np.array([3j, .7-.2j, -.6])
    cols, mac, clusters = rotor.subspace_pair(np.array([1, 1.0002, 2]), v,
                                              np.array([2.002, 1.0004, .9999]), w)
    assert cols[2] == 0
    np.testing.assert_allclose(mac[:2], .5)
    assert len(clusters) == 1
    group = clusters[0]
    np.testing.assert_array_equal(group["indices"], [0, 1])
    np.testing.assert_allclose(group["angles_deg"], 0, atol=1e-12)
    assert group["sum_mHz"] == pytest.approx(.1)
    np.testing.assert_allclose(group["ranked_mHz"], [-.1, .2])


def test_azimuth_permutation_and_mbc_norm():
    theta = .37
    phi = theta + np.arange(3)*2*np.pi/3
    blades = np.stack([np.ones(3), np.cos(phi), np.sin(phi)], axis=1) * (1+2j)
    fixed = rotor.mbc(blades, theta)
    np.testing.assert_allclose(fixed, (1+2j)*np.diag([np.sqrt(3), np.sqrt(1.5), np.sqrt(1.5)]),
                               atol=1e-14)
    np.testing.assert_allclose(rotor.mbc(np.roll(blades, -1, axis=0), theta+2*np.pi/3),
                               fixed, atol=1e-14)
    assert np.linalg.norm(blades) == pytest.approx(np.linalg.norm(fixed))


def test_nodal_metric_counts_a_join_only_once():
    mesh = single.Mesh(2, 3, 1, "gauss")
    weights = rotor.nodal_weights(mesh, [0, .25, 1])
    s = np.r_[.125*(single.gll(3)+1), .25+.375*(single.gll(3)[1:]+1)]
    assert weights.sum() == pytest.approx(1.)
    assert weights @ s**4 == pytest.approx(.2)
