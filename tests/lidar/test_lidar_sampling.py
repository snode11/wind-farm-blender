import math

import pytest

from wfrl.lidar.sampling import compare_grids, summarize_grid


def _motion(fps, seconds=1):
    return [dict(time_s=i / fps) for i in range(seconds * fps + 1)]


@pytest.mark.parametrize('defect', ['wrong_fps', 'irregular_motion', 'off_grid', 'duplicate_blade'])
def test_comparison_rejects_inconsistent_source_grid(defect):
    row = dict(time_s=1., blade_id=1, expected=True, passage_id='p1',
               beams={'B2': dict(valid=True, error_m=0.)})
    base = dict(motion=_motion(1, 2), measurements=[row])
    refined = dict(motion=_motion(2, 2), measurements=[row.copy()])
    if defect == 'wrong_fps':
        refined['motion'] = base['motion']
    elif defect == 'irregular_motion':
        refined['motion'][1]['time_s'] = .4
    elif defect == 'off_grid':
        refined['measurements'][0]['time_s'] = .25
    else:
        refined['measurements'].append(dict(row, expected=False))
    with pytest.raises(ValueError):
        compare_grids(base, refined, 1, 2)


def test_summary_uses_measured_rate_for_all_durations():
    rows = [dict(time_s=1., blade_id=b, expected=True, passage_id='paired',
                 beams={'B2': dict(valid=True, error_m=0.)}) for b in (1, 2)]
    summary = summarize_grid(dict(motion=_motion(2, 2), measurements=rows), math.nextafter(2., 3.))
    assert summary['sample_interval_s'] == .5
    for scope in (summary, summary['passages']['paired']):
        assert scope['expected_duration_s'] == scope['valid_duration_s'] == 1.
    with pytest.raises(ValueError, match='motion'):
        summarize_grid(dict(measurements=rows), 2)


def test_new_grid_miss_changes_are_visible():
    def data(values, fps):
        return dict(motion=_motion(fps), measurements=[dict(time_s=i/fps, blade_id=1, expected=True,
                    passage_id='p1', beams={'B2': dict(valid=v, error_m=.1 if v else None)})
                    for i, v in enumerate(values)])
    result=compare_grids(data([False,False], 10), data([False,True,False,False], 20), 10, 20)
    assert result['base']['valid_ratio']==0
    assert result['refined']['valid_ratio']==.25
    assert result['refined_minus_base']['missed_passage_count']==-1
    assert result['passage_comparison']['p1']['validity_class_changed']
    assert result['verdict']=='NUMERICAL_COMPARISON_ONLY'


def test_grid_statistics_use_expected_samples_and_preserve_missed_passages():
    def sample(time_s, passage, expected, valid, error):
        return dict(time_s=time_s, blade_id=1, passage_id=passage, expected=expected,
                    beams={"B2": dict(valid=valid, error_m=error)})

    rows = [
        sample(0., "outside", False, True, 100.),
        sample(.25, "A", True, False, None),
        sample(.5, "A", True, True, -3.),
        sample(.75, "A", True, True, 1.),
        sample(1., "B", True, False, None),
    ]
    stats = summarize_grid({"motion": _motion(4), "measurements": rows}, fps=4)
    assert (stats["expected_samples"], stats["valid_samples"]) == (4, 2)
    assert stats["valid_ratio"] == .5
    assert stats["sample_interval_s"] == .25
    assert (stats["expected_duration_s"], stats["valid_duration_s"]) == (1., .5)
    assert stats["mae_m"] == 2.
    assert stats["max_positive_bias_m"] == 1.
    assert stats["max_abs_error_m"] == stats["p95_abs_error_m"] == 3.
    assert (stats["passage_count"], stats["missed_passage_count"]) == (2, 1)
    assert set(stats["passages"]) == {"A", "B"}
    found, missed = (stats["passages"][name] for name in ("A", "B"))
    assert found["valid_ratio"] == pytest.approx(2 / 3)
    assert (found["first_valid_time_s"], found["last_valid_time_s"]) == (.5, .75)
    assert missed["missed"] and missed["expected_duration_s"] == .25
    assert missed["valid_duration_s"] == 0.
    assert missed["first_valid_time_s"] is missed["last_valid_time_s"] is None


def test_empty_grid_has_no_defined_ratio_or_error():
    stats = summarize_grid({"motion": _motion(10), "measurements": []}, fps=10)
    assert stats["valid_ratio"] is None
    assert stats["mae_m"] is stats["max_positive_bias_m"] is None
    assert stats["expected_duration_s"] == stats["valid_duration_s"] == 0.
    assert stats["passages"] == {}


@pytest.mark.parametrize("rate", [False, 0, -10, float("nan"), float("inf")])
def test_grid_requires_a_positive_finite_sampling_rate(rate):
    with pytest.raises(ValueError, match="sampling rate"):
        summarize_grid({"measurements": []}, fps=rate)


def test_valid_sample_requires_a_finite_error():
    row = dict(time_s=0., blade_id=1, passage_id="A", expected=True,
               beams={"B2": dict(valid=True, error_m=float("nan"))})
    with pytest.raises(ValueError, match="finite"):
        summarize_grid({"motion": _motion(10), "measurements": [row]}, fps=10)
