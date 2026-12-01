import math

import pytest

from wfrl_blender.down_synth import plan


def test_readout_includes_pass_endpoints_and_excludes_the_previous_segment_at_a_cut():
    left = {"segment": 0, "t_enter": .25, "t_exit": 1.}
    right = {"segment": 1, "t_enter": 1., "t_exit": 1.75}
    joined = {"fps": 4, "passes": [left, right], "segments": [
        {"frame_start": 1, "frame_end": 4}, {"frame_start": 5, "frame_end": 8},
    ]}
    windows = list(plan.readout_passes(joined, .875, 1.125))
    assert [entry for entry, _, _ in windows] == [left, right]
    assert windows[0][1] == .875
    assert math.nextafter(windows[0][2], math.inf) == 1.
    assert windows[1][1:] == (1., 1.125)
    assert list(plan.readout_passes(joined, .875, 1.125, segment=0)) == windows[:1]
    assert list(plan.readout_passes(joined, 1., 1.)) == [(right, 1., 1.)]
    assert list(plan.readout_passes(joined, 1.75, 2.)) == [(right, 1.75, 1.75)]
    assert list(plan.readout_passes(joined, 0., .125)) == []


def test_readout_keeps_the_original_frame_range_inside_a_joined_segment():
    entry = {"segment": 0, "segment_frames": [3, 4], "t_enter": 0., "t_exit": 2.}
    joined = {"fps": 4, "passes": [entry], "segments": [{"frame_start": 1, "frame_end": 8}]}
    [(found, start, end)] = plan.readout_passes(joined, 0., 2.)
    assert found == entry
    assert start == .5
    assert math.nextafter(end, math.inf) == 1.


@pytest.mark.parametrize(("height", "slope", "climb"), [
    (-1., .5, -.05), (2., -.5, .07), (.51234, -.01234, 0.),
])
def test_clamped_track_keeps_both_edges_and_signed_climb_in_frame(height, slope, climb):
    aspect = 1.75
    y, actual_slope = plan.clamp_track(height, slope, aspect, climb)
    assert y == round(y, 4)
    assert actual_slope == round(max(-plan.MAX_SLOPE, min(slope, plan.MAX_SLOPE)), 4)
    for u in (0., aspect):
        for displacement in (0., climb):
            endpoint = y + (u - aspect / 2) * actual_slope + displacement
            assert plan.TRACK_MIN_V - 1e-12 <= endpoint <= plan.TRACK_MAX_V + 1e-12
    if 0. < height < 1.:
        assert y == round(height, 4)


def test_pass_pose_uses_pass_specific_sway_and_signed_climb():
    schedule = {"aspect": 2., "config": {"tip_sway": .01, "tip_sway_hz": 4.}}
    entry = {"t_center": 1., "t_enter": .75, "speed": 2., "sway_phase": 0.,
             "tip_sway": .02, "tip_sway_hz": 1., "track_y": .5, "slope": .1,
             "climb": -.125, "climb_width": .25, "climb_count": 1, "climb_shape": "STEP"}
    assert plan.pass_pose(schedule, entry, 1.) == pytest.approx((1., .375, .02, -.125))
    assert plan.pass_pose(schedule, entry, 1.25) == pytest.approx((.5, .45, 0., 0.))
