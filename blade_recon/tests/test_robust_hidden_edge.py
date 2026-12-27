"""Partial-arc edge extrapolation and hidden-blade CLI behavior."""
import json
import math
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import recon


def arc_rmse():
    rng = np.random.default_rng(42)
    xi = np.linspace(0, 1, 40)
    seen = np.zeros((3, len(xi)), bool)
    seen[0] = True
    psi = np.arange(360)
    truth = .04 + .35 * np.sin(np.radians(psi)) + .03 * np.cos(np.radians(psi))
    hidden = psi[(psi < 120) | (psi > 240)]
    errors = [[], []]
    for _ in range(20):
        priors = recon.PhysPrior(), recon.PhysPrior(robust_hidden_edge=True)
        x = np.zeros(13)
        for angle in range(120, 241, 6):
            x[0] = angle
            x[7] = truth[angle] + rng.normal(0, .25)
            for prior in priors:
                prior.update(x, seen, xi)
        for prior, residuals in zip(priors, errors):
            for angle in hidden:
                he = prior._h(angle, 0)[1]
                residuals.append(prior.edge.predict(he)[0] - truth[angle])
    return np.sqrt(np.mean(np.square(errors), axis=1))


def test_noisy_visible_arc_reduces_hidden_rmse_before_clipping():
    plain, robust = arc_rmse()
    assert robust < plain


def test_default_matches_weighted_rls_and_edge_switch_preserves_flap():
    plain = recon.PhysPrior(robust_hidden_flap=True)
    both = recon.PhysPrior(robust_hidden_flap=True, robust_hidden_edge=True)
    assert isinstance(plain.edge, recon.RLS)
    assert isinstance(both.edge, recon.EdgePrior)
    ref = recon.RLS(3)
    xi = np.linspace(0, 1, 40)
    rng = np.random.default_rng(13)
    for angle in range(0, 360, 10):
        x = rng.normal(size=13)
        x[0] = angle
        seen = rng.random((3, len(xi))) < np.array([.05, .4, .9])[:, None]
        for b in range(3):
            weight = seen[b, xi > .4].mean()
            if weight >= .15:
                phase = math.radians(angle + 120 * b)
                ref.update([1., math.sin(phase), math.cos(phase)], x[7 + b], weight)
        plain.update(x, seen, xi)
        both.update(x, seen, xi)
    np.testing.assert_array_equal(plain.edge.th, ref.th)
    np.testing.assert_array_equal(plain.edge.P, ref.P)
    a, b = SimpleNamespace(), SimpleNamespace()
    plain.apply(a, 30.)
    both.apply(b, 30.)
    for field in ('mu', 'sig'):
        np.testing.assert_array_equal(np.delete(getattr(a, field), np.s_[7:10]),
                                      np.delete(getattr(b, field), np.s_[7:10]))
    for blade in range(3):
        h = both._h(30. + 120 * blade, blade)[1]
        mean, std = both.edge.predict(h)
        assert b.mu[7 + blade] == mean
        assert b.sig[7 + blade] == math.hypot(both.SIG_EDGE, std)


def test_hidden_edge_warmup_then_bounded_prediction_at_each_blade_phase():
    prior = recon.PhysPrior(robust_hidden_edge=True)
    last = np.zeros(13)
    last[7:10] = [.15, -.3, .4]
    xp = np.zeros(13)
    for _ in range(6):
        prior.edge.update([1., 0., -1.], .1)
    for b in range(3):
        prior.set_hidden_edge(xp, b, last)
    np.testing.assert_array_equal(xp[7:10], last[7:10])

    prior.edge.update([1., 0., -1.], .1)
    prior.edge.th[:] = [.1, 3., .25]
    for b in range(3):
        prior.set_hidden_edge(xp, b, last)
    np.testing.assert_allclose(xp[7:10], [.35, recon.UB[8], recon.LB[9]])


@pytest.mark.parametrize('options', [(), ('--robust-hidden-edge',),
                                     ('--robust-hidden-edge', '--robust-hidden-flap'),
                                     ('--robust-hidden-edge', '--flap2-prior')])
def test_cli_params_and_missing_image_fallback(tmp_path, monkeypatch, options):
    from test_startup_recon import make_case

    source, out = tmp_path / 'input', tmp_path / 'out'
    make_case(source, [(0, 0.), (1, .1)], [True, False])
    monkeypatch.setattr(sys, 'argv', ['recon.py', '--data', str(source), '--out', str(out), *options])
    recon.main()
    payload = json.loads((out / 'recon.json').read_text())
    params = payload['params']
    if not options:
        assert 'robust_hidden_edge' not in params and 'robust_hidden_edge_params' not in params
        return
    assert params['robust_hidden_edge'] is True
    assert params['robust_hidden_edge_params'] == dict(
        prior_mean_m=[0., 0., 0.], prior_std_m=[.5, 1., .3], forgetting_factor=.99,
        scatter_weight=10, scatter_std_m=.1, iterations=5, edge_std_m=.12)
    assert params.get('robust_hidden_flap', False) is ('--robust-hidden-flap' in options)
    assert ('flap2_prior_std_m' in params) == ('--flap2-prior' in options)
    first, missing = payload['frames']
    assert first['reconstruction_valid'] and not missing['reconstruction_valid']
    xi = recon.Rotor(recon.TurbineConfig.from_dict(payload['turbine'])).tpl.xi
    seen = np.array(first['observed_sections'])[:, xi > .4].mean(axis=1) >= .15
    assert seen.any()
    expected = np.where(seen, first['state'][7:10], 0.)
    np.testing.assert_array_equal(missing['state'][7:10], expected)
    if '--robust-hidden-flap' in options:
        np.testing.assert_array_equal(missing['state'][10:13], np.zeros(3))
