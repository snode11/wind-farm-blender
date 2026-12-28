"""Image-only bound counts and same-frame pitch comparisons."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bound_diagnostics import annotate_bound_diagnostics
from recon import LB, UB, STATE_NAMES


def frame(**observations):
    state = [0.0] * len(STATE_NAMES)
    std = [None] * len(STATE_NAMES)
    for name, (value, sigma) in observations.items():
        i = STATE_NAMES.index(name)
        state[i], std[i] = value, sigma
    return {'state': state, 'observation_std': std, 'reconstruction_valid': False}


def diagnose(rows):
    result = {'state_names': STATE_NAMES, 'frames': rows}
    annotate_bound_diagnostics(result, LB, UB)
    return result['bound_diagnostics']


def test_inclusive_bounds_count_each_frame_once_and_preserve_solution():
    hit = frame(psi=(90.0, 0.1), pitch0=(-4.999, 0.0), pitch1=(89.999, 0.1),
                flap0=(-2.999, 0.2), edge2=(2.0, 0.1), flap2_1=(3.0, 0.1))
    outside = frame(pitch0=(-4.99899, 0.1), pitch1=(89.99899, 0.1), edge0=(-1.99899, 0.2))
    original = json.loads(json.dumps(hit))
    summary = diagnose([hit, outside, frame()])
    assert hit['active_bounds'] == [
        {'state': 'pitch0', 'side': 'lower'}, {'state': 'pitch1', 'side': 'upper'},
        {'state': 'flap0', 'side': 'lower'}, {'state': 'edge2', 'side': 'upper'},
        {'state': 'flap2_1', 'side': 'upper'},
    ]
    assert hit == dict(original, active_bounds=hit['active_bounds'])
    assert outside['active_bounds'] == []
    assert summary['total_frames'] == 3
    assert summary['bound_frames'] == 1
    assert summary['bound_frame_fraction'] == 1 / 3
    assert summary['alarm'] is True
    assert set(summary['by_state']) == set(STATE_NAMES[1:])
    assert summary['by_state']['pitch0'] == {'lower': 1, 'upper': 0}
    assert summary['by_state']['pitch1'] == {'lower': 0, 'upper': 1}
    assert summary['by_state']['edge0'] == {'lower': 0, 'upper': 0}
    assert summary['pitch_identified_count'] == 4
    assert summary['pitch_lower_count'] == 1


def test_unidentified_bounds_and_null_std_do_not_use_posterior():
    prior = frame(pitch0=(-5.0, None), pitch1=(90.0, float('nan')),
                  flap1=(12.0, float('inf')), edge0=(-2.0, None))
    prior['posterior_std'] = [0.1] * len(STATE_NAMES)
    rows = [prior, dict(prior, observation_std=None)]
    summary = diagnose(rows)
    assert all(row['active_bounds'] == [] for row in rows)
    assert summary['bound_frames'] == summary['pitch_identified_count'] == 0
    assert summary['pitch_lower_count'] == 0
    assert summary['pitch_spread_deg'] == {
        'by_frame': [None, None], 'frame_count': 0, 'mean': None, 'max': None}
    assert summary['alarm'] is False


def test_pitch_spread_uses_only_identified_blades_in_each_frame():
    rows = [frame(pitch0=(2, 0.1), pitch1=(8, 0.2), pitch2=(90, None)),
            frame(pitch2=(4, 0.1)),
            frame(pitch0=(4, 0.1), pitch1=(4, 0.1), pitch2=(4, 0.1))]
    summary = diagnose(rows)
    assert summary['pitch_identified_count'] == 6
    assert summary['pitch_spread_deg'] == {
        'by_frame': [6, None, 0], 'frame_count': 2, 'mean': 3.0, 'max': 6}


def test_alarm_requires_more_than_five_percent_of_all_frames():
    rows = [frame(pitch2=(-5, 0.1))] + [frame() for _ in range(19)]
    summary = diagnose(rows)
    assert summary['alarm_threshold'] == summary['bound_frame_fraction'] == 0.05
    assert summary['alarm'] is False
    assert diagnose(rows[:-1])['alarm'] is True


def test_empty_sequence():
    summary = diagnose([])
    assert summary['total_frames'] == summary['bound_frames'] == 0
    assert summary['bound_frame_fraction'] == 0.0
    assert summary['alarm'] is False
    assert summary['pitch_spread_deg'] == {
        'by_frame': [], 'frame_count': 0, 'mean': None, 'max': None}
    assert all(counts == {'lower': 0, 'upper': 0} for counts in summary['by_state'].values())
    json.dumps(summary, allow_nan=False)
