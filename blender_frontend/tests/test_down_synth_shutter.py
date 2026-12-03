"""Compare the rolling blade strip with independent, single-time blade outlines at each sensor row."""
from types import SimpleNamespace

import numpy as np
import pytest

from wfrl_blender.down_synth import geometry, plan


def row_error(schedule, start, width, height, readout, segment=None):
    aspect = schedule['aspect']
    scale = width / aspect
    offset = (height - scale) / 2
    exposure = geometry.exposure_outline(schedule, plan.state_at(schedule, start), aspect, width, height,
                                         readout, segment)
    assert exposure is not None
    faces = exposure.face_starts
    y0, y1 = exposure.rows[faces], exposure.rows[faces + 1]
    errors = []
    for row in range(height):
        t = start + (readout / 1000) * row / max(height - 1, 1)
        state = plan.state_at(schedule, t)
        if segment is not None and state['visible'] and schedule['passes'][state['pass_index']]['segment'] != segment:
            state = dict(state, visible=False)
        left, right, v = geometry.blade_outline(state, aspect)
        for fraction in (.125, .5, .875):
            y = (row + fraction - offset) / scale
            i = faces[(y0 <= y) & (y < y1)]
            if not len(v) or y < v[0] or y >= v[-1]:
                assert not len(i)
                continue
            assert len(i) == 1
            weight = (y - exposure.rows[i]) / (exposure.rows[i + 1] - exposure.rows[i])
            for edge, ref in ((exposure.left, left), (exposure.right, right)):
                actual = edge[i] + weight * (edge[i + 1] - edge[i])
                errors.append(abs(actual.item() - np.interp(y, v, ref)) * scale)
    assert errors and max(errors) < .05, max(errors, default=None)
    return max(errors)


@pytest.mark.parametrize(('width', 'height', 'shape', 'direction'), [
    (2688, 1520, 'STEP', 'DOWN'), (1280, 720, 'SAWTOOTH', 'UP'), (512, 180, 'STEP', 'UP'),
])
def test_rows_include_slope_sway_and_climb_jumps(width, height, shape, direction, record_property):
    config = plan.PlanConfig(passes=1, level=2.3, track_y=.51, track_slope=.1, tip_sway=.02, tip_sway_hz=10,
                             rpm=24, span_deg=24, climb=True, climb_count=6, climb_width=.3, climb_shape=shape,
                             climb_direction=direction, climb_px_min=200, climb_px_max=200)
    schedule = plan.build_plan(config)
    entry = schedule['passes'][0]
    start = entry['t_center'] - .032
    offsets = [plan.state_at(schedule, t)['climb'] for t in np.linspace(start, start + .05, 128)]
    assert np.ptp(offsets) > .05
    record_property('max_row_error_px', row_error(schedule, start, width, height, 50))


def test_partial_readout_and_empty_gap(frontend_module):
    export = frontend_module('wfrl_blender.down_synth.export')
    config = plan.PlanConfig(passes=2, level=1, fps=120, span_deg=1, rpm=40, track_slope=-.1, tip_sway=.02)
    schedule = plan.build_plan(config)
    entry = schedule['passes'][0]
    start = entry['t_center'] - .035
    assert not any(plan.state_at(schedule, t)['visible'] for t in (start, start + .05))
    row_error(schedule, start, 640, 360, 50)
    gap = entry['t_exit'] + .001
    assert geometry.exposure_outline(schedule, plan.state_at(schedule, gap), config.aspect, 640, 360, 50) is None
    records = list(export.frame_records(schedule, 640, 360, config.aspect, 50))
    assert any('blade_bbox_px' in r and not plan.state_at(schedule, plan.frame_time(schedule, r['frame']))['visible']
               for r in records)
    assert all('tip_px' not in r and 'blade_bbox_px' not in r for r in records if not r['visible'])


def test_segment_cut_clips_rows_and_snapshots_select_the_readout(frontend_module):
    export = frontend_module('wfrl_blender.down_synth.export')
    config = plan.PlanConfig(fps=60, passes=1, level=1, lead_in_s=0, length_mode='DURATION',
                             duration_s=.25, tip_sway=.02)
    first = plan.build_plan(config)
    config.level, config.duration_s = 4, .6
    joined = plan.concat_plans([first, plan.build_plan(config)])
    a, b = joined['segments']
    a['settings'], b['settings'] = {'rolling_shutter_ms': 50}, {}
    last = plan.frame_time(joined, a['frame_end'])
    # The exposure starts inside the first pass and ends inside a different pass of the next segment.
    assert [plan.state_at(joined, t)['pass_index'] for t in (last, last + .05)] == [0, 1]
    row_error(joined, last - .015, 640, 360, 50, a['index'])
    records = list(export.frame_records(joined, 640, 360, config.aspect))
    global_plan = joined | {'segments': [a | {'settings': {}}, b]}
    global_records = list(export.frame_records(global_plan, 640, 360, config.aspect))
    assert records[:a['frame_end']] != global_records[:a['frame_end']]
    assert records[a['frame_end']:] == global_records[a['frame_end']:]


def test_nested_segments_keep_shutter_and_frame_records(frontend_module):
    export = frontend_module('wfrl_blender.down_synth.export')

    def clip(duration, **values):
        return plan.build_plan(plan.PlanConfig(fps=30, length_mode='DURATION', duration_s=duration, **values))

    prefix = clip(.1, lead_in_s=0)
    fast = clip(.43, lead_in_s=.265, rpm=40, span_deg=1)
    empty = clip(.13)
    tail = clip(.65, lead_in_s=0, level=4, tip_sway_hz=3)
    flat = plan.concat_plans([prefix, fast, empty, tail])
    inner = plan.concat_plans([fast, empty, tail])
    for a, b, readout in zip(flat['segments'][1:], inner['segments'], (50, 0, 20)):
        a['settings'] = b['settings'] = dict(rolling_shutter_ms=readout, camera_label=f'camera-{readout}')
    nested = plan.concat_plans([prefix, plan.concat_plans([inner])])
    assert nested['segments'] == flat['segments']
    assert nested['passes'] == flat['passes']
    args = 640, 360, flat['aspect']
    records = list(export.frame_records(flat, *args))
    assert list(export.frame_records(nested, *args)) == records
    assert not records[11]['visible'] and plan.state_at(flat, plan.frame_time(flat, 12))['visible']


def test_global_shutter_and_offscreen_readout(frontend_module):
    export = frontend_module('wfrl_blender.down_synth.export')
    schedule = plan.build_plan(plan.PlanConfig(passes=1, level=4, track_y=.8, tip_sway=.02))
    state = plan.state_at(schedule, schedule['passes'][0]['t_center'])
    aspect = schedule['aspect']
    old = geometry.blade_outline(state, aspect)
    global_shutter = geometry.exposure_outline(schedule, state, aspect, 1280, 720, 0)
    for edge, ref in zip((global_shutter.left, global_shutter.right, global_shutter.rows), old):
        np.testing.assert_array_equal(edge, ref)
    # In a tight vertical crop the whole blade is below the last sensor row.
    crop = geometry.exposure_outline(schedule, state, aspect, 1280, 60, 50)
    scale, offset = export.frame_mapping(aspect, 1280, 60)
    assert crop.bbox_px(scale, offset, 1280, 60) is None
    last = plan.state_at(schedule, state['time_s'] + .05)
    assert crop.left[0] == pytest.approx(last['tip_u'] + last['tip_sway'])
    assert crop.rows[0] == last['tip_v']


def test_seed_clock_preserves_frame_spacing(frontend_module):
    synth = frontend_module('wfrl_blender.down_synth.scene')
    offset = SimpleNamespace(default_value=(0., 0., 0.))
    tree = SimpleNamespace(nodes={'Sensor sequence': SimpleNamespace(inputs=[None, offset])})
    scene = SimpleNamespace(compositing_node_group=tree)
    for seed in (0, 1, 2, 2**24 + 1, 2**31 - 1):
        start = synth._prepare_noise_clock(scene, seed, 0)
        assert 0 <= start < 1024
        address = offset.default_value
        assert synth._prepare_noise_clock(scene, seed, 256) == start and offset.default_value != address
        for t in (0, 10, 3600, 400000):
            a, b = [np.float32(synth._prepare_noise_clock(scene, seed, t + dt)) for dt in (0, 1 / 120)]
            assert b - a == pytest.approx(37 / 120, abs=.001)
    assert synth._prepare_noise_clock(scene, 1, 2) == 74
