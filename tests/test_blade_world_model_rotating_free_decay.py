import numpy as np
import pytest

from scripts.analysis.blade_world_model import rotating_free_decay as decay


def damped(t, hz, zeta, phase):
    w = 2 * np.pi * hz
    return np.exp(-w*zeta*t) * np.cos(w*np.sqrt(1-zeta**2)*t + phase)


def test_step_about_new_equilibrium():
    fs = 50
    t = np.arange(-2*fs, 24*fs) / fs
    zeta = .072
    wd = 2*np.pi*1.12*np.sqrt(1-zeta**2)
    age = np.maximum(t, 0.)
    ring = np.exp(-age*2*np.pi*1.12*zeta) * (
        np.cos(wd*age) + zeta/np.sqrt(1-zeta**2)*np.sin(wd*age))
    response = 3.7 + (1-ring)
    step, ring = response[t >= 0], ring[t >= 0]
    lag = 4
    np.testing.assert_allclose(decay.remove_equilibrium(step, lag)[:, 0],
                               -(ring[lag:] - ring[:-lag]), atol=2e-15)
    pole, = decay.era_modes(step, fs, [(0.85, 1.4)], order=6)
    assert pole["fn_Hz"] == pytest.approx(1.12, rel=1e-8)
    assert pole["fd_Hz"] == pytest.approx(1.12*np.sqrt(1-zeta**2), rel=1e-8)
    assert pole["zeta"] == pytest.approx(zeta, abs=1e-8)


def test_multichannel_ringdown_with_material_damping_and_offsets():
    fs = 50
    t = np.arange(0, 64, 1/fs)
    hz = np.array([.731, 1.084, 1.997, 3.743])
    zeta = np.array([.005, .008, .014, .02])
    waves = np.array([damped(t, f, z, j*.61) for j, (f, z) in enumerate(zip(hz, zeta))])
    mix = [[1., .08, .025], [.15, 1., .04], [-.3, .12, .01], [.13, -.3, .05]]
    rng = np.random.default_rng(1057)
    y = waves.T @ mix + [2.51, -.3, 22.] + rng.normal(0, 1e-7, size=(len(t), 3))
    found = decay.era_modes(y, fs)
    np.testing.assert_allclose([row["fn_Hz"] for row in found], hz, rtol=1e-5)
    np.testing.assert_allclose([row["zeta"] for row in found], zeta, atol=2e-5)


def test_constant_and_missing_windows_do_not_supply_a_frequency():
    with pytest.raises(ValueError):
        decay.era_modes(np.ones(1000), 50)
    with pytest.raises(ValueError):
        decay.remove_equilibrium([0., np.nan, 2.])


def test_fewer_poles_than_requested_bands_is_an_error():
    t = np.arange(500) / 50
    with pytest.raises(ValueError, match="频带"):
        decay.era_modes(damped(t, .7, .01, 0), 50, [(1.0, 1.2)], order=4)


def test_parked_gate_checks_both_independent_references_for_all_four_modes():
    values = np.array([.69, 1.1, 1.95, 3.74])
    run = {"order": 11, "identification": {"modes": [{"fn_Hz": f} for f in values]}}
    single = {"grids": {"m1-p11-t4": {"healthy_Hz": values.tolist()}}}
    passed = decay.parked_gate(run, {"exported_Hz": values.tolist()}, single)
    np.testing.assert_array_equal(passed["vs_A_pct"], 0)
    changed = values.copy()
    changed[-1] *= 1.0006
    with pytest.raises(ValueError, match="停机四阶"):
        decay.parked_gate(run, {"exported_Hz": changed.tolist()}, single)
    single["grids"]["m1-p11-t4"]["healthy_Hz"] = changed.tolist()
    with pytest.raises(ValueError, match="停机四阶"):
        decay.parked_gate(run, {"exported_Hz": values.tolist()}, single)
