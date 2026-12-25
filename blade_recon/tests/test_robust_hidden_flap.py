"""Visible tip fitting, hidden flap assignment and CLI contracts."""
import math
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import recon


def test_clean_turns_recover_tip_amplitude_and_apply_uncertainty():
    prior = recon.PhysPrior(robust_hidden_flap=True)
    xi, seen = np.linspace(0, 1, 40), np.ones((3, 40), bool)
    for psi in np.arange(0., 1080., 6.):
        x = np.zeros(13)
        x[0] = psi
        c = np.cos(np.radians(psi + 120 * np.arange(3)))
        x[4:7] = 3.5 + .20 * c + [.3, -.1, -.2]
        x[10:13] = .15 * c
        prior.update(x, seen, xi)
    np.testing.assert_allclose(prior.flap.th, [3.5, .35, -.1, -.2], atol=.001)
    fitter = SimpleNamespace()
    prior.apply(fitter, 0.)
    for b in range(3):
        h = prior._h(120 * b, b)[0]
        mean, sp = prior.flap.predict(h)
        cov = np.linalg.inv(prior.flap.A / prior.flap.s2 + np.diag([1/9, 4, 1, 1]))
        assert sp == pytest.approx(np.sqrt(h @ cov @ h))
        assert fitter.mu[4+b] == mean
        assert fitter.sig[4+b] == math.hypot(.4, sp)
        assert fitter.mu[10+b] == 0.
        assert fitter.sig[10+b] == .3
        xp = np.zeros(13)
        prior.set_hidden_flap(xp, b, np.full(13, np.nan))
        assert xp[4+b] == mean and xp[10+b] == 0.


def test_noisy_bottom_arc_limits_spurious_top_extrapolation():
    robust, plain = recon.PhysPrior(robust_hidden_flap=True), recon.PhysPrior()
    xi, seen = np.linspace(0, 1, 40), np.zeros((3, 40), bool)
    visible = []
    for psi in np.linspace(125., 235., 56):
        for noise in (-1.5, 1.5):
            for b in range(3):
                seen[:] = False
                seen[b] = True
                x = np.zeros(13)
                x[0] = psi - b * 120
                x[4+b] = 3. - 2.5 * (math.cos(math.radians(psi)) + .85) + noise
                visible.append(x[4+b])
                for prior in (plain, robust):
                    prior.update(x, seen, xi)
    for b in range(3):
        top = robust._h(0., b)[0]
        assert abs(robust.flap.predict(top)[0] - np.mean(visible)) < 1.
        assert abs(plain.flap.predict(top)[0] - np.mean(visible)) > 1.


def test_outer_gate_weight_and_hidden_warmup_bounds():
    prior = recon.PhysPrior(robust_hidden_flap=True)
    xi = np.array([.1, .4, .5, .6, .7, .8])
    seen = np.zeros((3, len(xi)), bool)
    seen[:, :2] = True
    seen[1, -1] = True
    x = np.arange(13, dtype=float)
    prior.update(x, seen, xi)
    assert prior.flap.n_upd == 1 and prior.flap.n == .25
    h = np.array(prior._h(120., 1)[0])
    np.testing.assert_array_equal(prior.flap.A, .25 * np.outer(h, h))
    np.testing.assert_array_equal(prior.flap.v, .25 * h * (x[5] + x[11]))
    last = np.zeros(13)
    last[4:7], last[10:13] = [2., 11., -2.], [.5, 2., -2.]
    for b in range(3):
        prior.set_hidden_flap(x, b, last)
    np.testing.assert_array_equal(x[4:7], [2.5, 12., -3.])
    np.testing.assert_array_equal(x[10:13], np.zeros(3))


def test_switch_off_matches_weighted_rls_and_preserves_edge_pitch():
    plain = recon.PhysPrior()
    off = recon.PhysPrior(robust_hidden_flap=False)
    robust = recon.PhysPrior(robust_hidden_flap=True)
    ref = recon.RLS(4)
    ref.th[0] = 3.
    xi = np.linspace(0, 1, 40)
    rng = np.random.default_rng(13)
    for k in range(60):
        x = rng.normal(size=13)
        x[0] = 7.26 * k
        seen = rng.random((3, 40)) < [.05, .4, .9][k % 3]
        for b in range(3):
            weight = seen[b, xi > .4].mean()
            if weight >= .15:
                ref.update(plain._h(x[0] + 120*b, b)[0], x[4+b], weight)
        for prior in (plain, off, robust):
            prior.update(x, seen, xi)
        for prior in (plain, off):
            np.testing.assert_array_equal(prior.flap.th, ref.th)
            np.testing.assert_array_equal(prior.flap.P, ref.P)
        fit = [SimpleNamespace() for _ in range(3)]
        for prior, fitter in zip((plain, off, robust), fit):
            prior.apply(fitter, x[0])
        for field in ('mu', 'sig'):
            expected, disabled, enabled = (getattr(f, field) for f in fit)
            np.testing.assert_array_equal(expected, disabled)
            np.testing.assert_array_equal(expected[1:4], enabled[1:4])
            np.testing.assert_array_equal(expected[7:10], enabled[7:10])


def test_missing_image_uses_last_observed_tip_before_ready(tmp_path):
    from test_startup_recon import make_case, run_traced

    make_case(tmp_path / 'input', [(0, 0.), (1, .1)], [True, False])
    payload, _ = run_traced(recon, tmp_path / 'input', tmp_path / 'out', ('--robust-hidden-flap',))
    assert payload['params']['robust_hidden_flap'] is True
    assert 'flap2_prior_std_m' not in payload['params']
    first, missing = payload['frames']
    assert first['reconstruction_valid'] and not missing['reconstruction_valid']
    x = np.array(first['state'])
    xi = recon.Rotor(recon.TurbineConfig.from_dict(payload['turbine'])).tpl.xi
    seen = np.array(first['observed_sections'])[:, xi > .4].mean(axis=1) >= .15
    assert seen.any()
    tip = np.where(seen, x[4:7] + x[10:13], 3.)
    np.testing.assert_array_equal(missing['state'][4:7], np.clip(tip, -3., 12.))
    np.testing.assert_array_equal(missing['state'][10:13], np.zeros(3))


def test_flap_options_conflict_before_reading_inputs(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(sys, 'argv', ['recon.py', '--data', 'unused', '--out', str(tmp_path / 'out'),
                                     '--robust-hidden-flap', '--flap2-prior'])
    with pytest.raises(SystemExit) as exc:
        recon.main()
    assert exc.value.code == 2
    error = capsys.readouterr().err.split('error:')[-1]
    assert '--robust-hidden-flap' in error and '--flap2-prior' in error
    assert not (tmp_path / 'out').exists()
