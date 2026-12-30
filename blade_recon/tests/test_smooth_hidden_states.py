"""Offline hidden-state checks on synthetic data only."""

from copy import deepcopy
import json
from pathlib import Path
import sys

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from blade_recon import recon
from blade_recon.model import BladeTemplate, STATE_NAMES, TurbineConfig
from scripts.reconstruction import smooth_hidden_states as smoother


def synthetic(count=600):
    """11 rpm at 10 fps. Only the bottom arc provides noisy image measurements."""
    rng = np.random.default_rng(857)
    cfg = TurbineConfig(n_sections=35)
    t = np.arange(count) / 10.
    azimuth = 180. + 11 * 6 * t
    degrees = (azimuth[:, None] + 120 * np.arange(3)) % 360
    visible = (degrees >= 122) & (degrees <= 238)
    c, s = np.cos(np.deg2rad(degrees)), np.sin(np.deg2rad(degrees))
    time = t[:, None]
    pitch = 6. + .6 * np.sin(.18 * time)
    flap = (4. + .35 * np.sin(.16 * time) + (.65 + .08 * np.cos(.23 * time)) * c
            + .14 * s + [.17, -.05, -.12] + .025 * np.cos(2 * np.deg2rad(degrees)))
    edge = (.06 * np.cos(.24 * time) + .12 * c + (.76 + .05 * np.sin(.2 * time)) * s
            + [-.04, .01, .03])
    second = .2 * c + .04 * np.sin(time)
    rows = []
    for i, seen in enumerate(visible):
        state = [float(azimuth[i])] + [20.] * 3 + [8.] * 3 + [-1.] * 3 + [.8] * 3
        std = [.1] + [None] * 12
        for b in np.flatnonzero(seen):
            for start, value, noise in ((1, pitch[i, 0], .12), (4, flap[i, b] - second[i, b], .06),
                                        (7, edge[i, b], .035), (10, second[i, b], .04)):
                state[start+b] = float(value + rng.normal(scale=noise))
                std[start+b] = noise
        rows.append(dict(frame=100 + i, t=float(t[i]), state=state,
                         observed_sections=np.repeat(seen[:, None], cfg.n_sections, axis=1).astype(int).tolist(),
                         reconstruction_valid=bool(seen.any()), observation_std=std,
                         posterior_std=[.09] * 13, solver={'success': True}))
    return dict(turbine=cfg.to_dict(), state_names=STATE_NAMES, fps=10, frames=rows), visible, flap, edge


def states(data):
    return np.array([row['state'] for row in data['frames']])


def test_hidden_rmse_and_exact_preservation():
    data, visible, flap, edge = synthetic()
    original = deepcopy(data)
    result = smoother.smooth(data)
    assert data == original
    before, after = states(data), states(result)
    np.testing.assert_array_equal(after[:, 0], before[:, 0])
    assert np.all((after >= recon.LB) & (after <= recon.UB))
    np.testing.assert_array_equal(after[:, 10:13][~visible], 0.)
    posterior = np.array([r['posterior_std'] for r in result['frames']], object)
    np.testing.assert_array_equal(posterior[:, 0], .09)
    for start in (1, 4, 7, 10):
        group = np.s_[:, start:start+3]
        np.testing.assert_array_equal(after[group][visible], before[group][visible])
        np.testing.assert_array_equal(posterior[group][visible], .09)
        assert all(v is None for v in posterior[group][~visible])
    audit = result['hidden_state_smoothing']
    for stats in audit['channels'].values():
        assert stats['measurements'] == int(visible.sum())
    expected = [(data['frames'][i]['frame'], b) for i, b in zip(*np.nonzero(~visible))]
    assert [(r['frame'], r['blade']) for r in audit['replacements']] == expected

    # Exclude the prefix with no previous observation of that blade from both RMSEs.
    last = np.maximum.accumulate(np.where(visible, np.arange(len(visible))[:, None], -1), axis=0)
    i, b = np.nonzero(~visible & (last >= 0))
    for name, truth, extract in (
            ('total_flap', flap, lambda x: x[:, 4:7] + x[:, 10:13]),
            ('edge', edge, lambda x: x[:, 7:10])):
        held = extract(before)[last[i, b], b]
        predicted = extract(after)[i, b]
        hold_rmse = np.sqrt(np.mean((held - truth[i, b]) ** 2))
        smooth_rmse = np.sqrt(np.mean((predicted - truth[i, b]) ** 2))
        print(f'{name} n={len(i)} hold={hold_rmse:.6f} m smooth={smooth_rmse:.6f} m')
        assert smooth_rmse < hold_rmse


def test_pitch_bound_rejection_matches_missing_observations():
    data, visible, _, _ = synthetic(120)
    missing = deepcopy(data)
    bad = list(zip(*np.nonzero(visible)))[::3]
    for j, (i, b) in enumerate(bad):
        data['frames'][i]['state'][1+b] = (-4.999, 89.999)[j % 2]
        missing['frames'][i]['observation_std'][1+b] = None
    result = smoother.smooth(data)
    audit = result['hidden_state_smoothing']
    assert audit['channels']['pitch']['excluded_at_bounds'] == len(bad)
    assert audit['channels']['pitch']['measurements'] == int(visible.sum()) - len(bad)
    control = states(smoother.smooth(missing))
    np.testing.assert_array_equal(states(result), control)
    for i, b in bad:
        row = result['frames'][i]
        assert row['posterior_std'][1+b] is None
        assert row['state'][4+b] == data['frames'][i]['state'][4+b]
        assert row['posterior_std'][4+b] == .09
        assert 5 < row['state'][1+b] < 7
    print(f'pitch rejected={len(bad)} max difference vs missing=',
          np.max(np.abs(states(result)[:, 1:4] - control[:, 1:4])))


def test_future_measurements_huber_and_image_uncertainty():
    data, _, _, _ = synthetic(8)
    rows = data['frames']
    rows[0]['reconstruction_valid'] = False
    for row in rows[1:]:
        row['state'][1] = 6.
    rows[4]['state'][1] = 60.
    robust = smoother.smooth(data)
    assert robust['frames'][4]['state'][1] == 60.
    predicted = robust['frames'][0]['state'][1]
    assert 6 < predicted < 7
    rows[4]['observation_std'][1] = 100.
    uncertain = smoother.smooth(data)['frames'][0]['state'][1]
    assert abs(uncertain - 6.) < abs(predicted - 6.)


def test_outer_gate_validity_and_both_flap_modes():
    data, _, _, _ = synthetic(6)
    outer = BladeTemplate(TurbineConfig.from_dict(data['turbine'])).xi > .4
    assert outer.sum() == 20
    rows = data['frames']
    rows[0]['observed_sections'][0] = [0] * len(outer)
    rows[0]['observed_sections'][0][-3:] = [1] * 3
    rows[1]['observed_sections'][0] = (~outer).astype(int).tolist()
    rows[1]['observed_sections'][0][-2:] = [1] * 2
    rows[2]['reconstruction_valid'] = False
    rows[3]['observation_std'][10] = None
    rows[4]['state'][4] = 12.
    rows[5]['state'][10] = -3.
    result = smoother.smooth(data)
    stats = result['hidden_state_smoothing']['channels']
    assert stats['pitch']['measurements'] == stats['edge']['measurements'] == 4
    assert stats['total_flap']['measurements'] == 1
    assert stats['total_flap']['excluded_at_bounds'] == 2
    assert result['frames'][0]['state'][10] == rows[0]['state'][10]
    for row in result['frames'][1:]:
        assert row['state'][10] == 0.
        assert row['posterior_std'][4] is row['posterior_std'][10] is None
    std = np.array([r['observation_std'] for r in rows], float)
    *_, sigma = smoother._measurements(states(data), std, np.ones((6, 3), bool),
                                      smoother.CHANNELS['total_flap'])
    assert sigma[0, 0] == pytest.approx(np.hypot(.06, .04))


@pytest.mark.parametrize('count', [1, 120])
def test_never_visible_blade_borrows_shared_motion(count):
    data, _, _, _ = synthetic(count)
    for row in data['frames']:
        row['observed_sections'][2] = [0] * data['turbine']['n_sections']
        row['state'][3] = 75.
    result = smoother.smooth(data)
    json.dumps(result, allow_nan=False)
    for stats in result['hidden_state_smoothing']['channels'].values():
        assert stats['measurements_by_blade'][2] == 0
    assert np.all((states(result)[:, 3] > 5) & (states(result)[:, 3] < 7))
    assert np.all(states(result)[:, 12] == 0)


def test_no_measurements_preserves_input_and_marks_channels():
    data, _, _, _ = synthetic(8)
    for row in data['frames']:
        row['observation_std'] = [None] * 13
    result = smoother.smooth(data)
    json.dumps(result, allow_nan=False)
    audit = result.pop('hidden_state_smoothing')
    assert result == data
    assert not audit['replacements']
    assert all(s['status'] == 'unchanged_no_measurements' for s in audit['channels'].values())


def test_bounds_and_clipped_prediction():
    np.testing.assert_array_equal(smoother.LB, recon.LB)
    np.testing.assert_array_equal(smoother.UB, recon.UB)
    data, _, _, _ = synthetic(80)
    for row in data['frames']:
        row['state'][4:7] = [11.9] * 3
        row['state'][10:13] = [2.9] * 3
    after = states(smoother.smooth(data))
    assert np.any(after[:, 4:7] == 12.)
    assert np.all((after >= recon.LB) & (after <= recon.UB))


def test_cli_writes_new_file_only(tmp_path):
    data, _, _, _ = synthetic(5)
    source, target = tmp_path / 'recon.json', tmp_path / 'out' / 'recon.json'
    source.write_text(json.dumps(data), encoding='utf-8')
    args = ['--recon', str(source), '--output']
    smoother.main(args + [str(target)])
    output = json.loads(target.read_text(encoding='utf-8'))
    assert output['frames'] == smoother.smooth(data)['frames']
    assert output['hidden_state_smoothing']['replacements']
    for path in (source, target):
        with pytest.raises(SystemExit) as error:
            smoother.main(args + [str(path)])
        assert error.value.code == 2
    assert json.loads(source.read_text(encoding='utf-8')) == data
    assert json.loads(target.read_text(encoding='utf-8')) == output
