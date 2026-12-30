"""Random operating wind conditions and pitch-to-flap coupling in synth.py."""
import json
import sys
from pathlib import Path

import numpy as np

FOLDER = Path(__file__).resolve().parents[1]
if str(FOLDER) not in sys.path:
    sys.path.insert(0, str(FOLDER))
import synth


def test_default_true_state_remains_backwards_compatible():
    state = synth.true_state(0.5, rpm=12.1, pitch=(2.0, 2.0, 2.0), flap_mean=3.5, imb=(0.6, 0.0, 0.0), spin=1)
    assert np.isclose(state[0], (12.1 * 6.0 * 0.5) % 360.0)
    assert np.allclose(state[1:4], [2.0, 2.0, 2.0])
    psi = np.deg2rad(state[0] + np.array([0.0, 120.0, 240.0]))
    assert np.allclose(state[4:7], 3.5 + np.array([0.6, 0.0, 0.0]) + 0.35 * np.cos(psi))
    assert np.allclose(state[7:10], 0.30 * np.sin(psi))
    assert np.allclose(state[10:13], 0.15 * np.cos(psi))


def test_random_wind_differs_across_seeds_and_is_reproducible():
    w1 = synth.sample_wind_condition(101)
    w1_repeat = synth.sample_wind_condition(101)
    w2 = synth.sample_wind_condition(102)
    assert w1 == w1_repeat
    assert w1['rpm'] != w2['rpm']
    assert w1['psi0'] != w2['psi0']
    assert w1['flap_mean'] != w2['flap_mean']
    assert len(w1['gust_terms']) == 2


def test_pitch_flap_gain_shifts_relative_blade_flap_without_changing_mean():
    base = synth.true_state(1.0, pitch=(2.0, 3.0, 2.0), imb=(0.0, 0.0, 0.0), pitch_flap_gain=0.0)
    coupled = synth.true_state(1.0, pitch=(2.0, 3.0, 2.0), imb=(0.0, 0.0, 0.0), pitch_flap_gain=-0.36)
    delta_flap = coupled[4:7] - base[4:7]
    assert np.isclose(delta_flap.sum(), 0.0)
    assert np.allclose(delta_flap, [0.12, -0.24, 0.12])


def test_cli_random_wind_writes_distinct_trajectories_and_metadata(tmp_path, monkeypatch):
    out1 = tmp_path / 's101'
    out2 = tmp_path / 's102'
    for seed, out in [(101, out1), (102, out2)]:
        monkeypatch.setattr(sys, 'argv', [
            'synth', '--out', str(out), '--png', '--frames', '0', '5',
            '--scale', '0.05', '--random-wind', '--seed', str(seed),
            '--imb', '0', '0', '0', '--pitch', '2', '3', '2', '--pitch-flap-gain', '-0.35',
        ])
        synth.main()
    t1 = json.loads((out1 / 'truth.json').read_text(encoding='utf-8'))
    t2 = json.loads((out2 / 'truth.json').read_text(encoding='utf-8'))
    assert t1['wind_condition']['random_wind'] is True
    assert t1['wind_condition']['imb'] == [0.0, 0.0, 0.0]
    assert t1['wind_condition']['pitch_flap_gain'] == -0.35
    assert t1['frames'][0]['state'] != t2['frames'][0]['state']
