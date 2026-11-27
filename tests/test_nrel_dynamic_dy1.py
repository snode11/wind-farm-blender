"""DY1 must not turn missing image terms into successful measurements."""
import pytest

from scripts.nrel_dynamic_dy1 import ambiguity_summary, checked_grid, checked_image_size


def row(q, distance, d, valid=True):
    return {'q_m': q, 'native_mean_distance_px': distance,
            'candidate_d_m': d, 'valid_image_terms': valid}


def test_missing_candidates_do_not_win_or_make_zero_error():
    values = [row([0, 0], None, 12, False), row([.25, 0], 4, 5)]
    result = ambiguity_summary(values, 3)
    assert result['best_q_m'] == [.25, 0]
    assert result['d_range_m'] == [5, 5]
    assert result['equivalent_state_count'] == 1


def test_range_uses_all_equivalent_states_not_only_optimizer_choice():
    result = ambiguity_summary([row([0, 0], 4, 1), row([.5, 0], 2, 4),
                                row([-.5, 0], 7, -2)], 3)
    assert result['d_range_m'] == [1, 4]
    assert result['search_boundary_best'] is True
    assert result['not_a_confidence_interval'] is True


def test_unavailable_is_null_and_invalid_tolerance_rejected():
    assert ambiguity_summary([row([0, 0], None, 0, False)], 3)['d_range_m'] is None
    with pytest.raises(ValueError):
        ambiguity_summary([], -1)


def test_search_boundary_follows_the_candidate_grid_extent():
    edge = ambiguity_summary([row([0, 0], 4, 1), row([.3, 0], 2, 4), row([-.3, 0], 7, -2)], 3)
    inner = ambiguity_summary([row([0, 0], 2, 1), row([.3, 0], 4, 4), row([-.3, 0], 7, -2)], 3)
    assert edge['search_boundary_best'] is True
    assert inner['search_boundary_best'] is False


def test_grid_must_be_finite_and_strictly_increasing():
    assert checked_grid([-.5, -.25, 0, .25, .5]) == [-.5, -.25, 0, .25, .5]
    for bad in ([0], [0, 0], [.5, -.5], [0, float('nan')], ['0', 1], [True, 2], (0, 1)):
        with pytest.raises(ValueError):
            checked_grid(bad)


def test_native_scale_comes_from_each_calibrated_image():
    calibration = {('C1', 42): {'width': 1920, 'height': 1080},
                   ('C2', 42): {'width': 3840, 'height': 2160}}
    size, scale = checked_image_size([320, 180], calibration)
    assert size == (320, 180) and scale == {('C1', 42): 6.0, ('C2', 42): 12.0}
    for bad in ([320, 240], [3840, 2160], [320.0, 180], [1, 1]):
        with pytest.raises(ValueError):
            checked_image_size(bad, calibration)
