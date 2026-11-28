"""Down synth blade labels and recording export options."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from wfrl_blender.down_synth import geometry, plan, shapes


@pytest.mark.parametrize(('level', 'sway', 'direction'), [(0, 0, 'UP'), (.75, .004, 'DOWN'), (4, .02, 'UP')])
def test_outline_matches_blender_strip_with_climb(level, sway, direction):
    config = plan.PlanConfig(level=level, tip_sway=sway, climb=True, climb_probability=1,
                             climb_direction=direction, climb_px_min=40, climb_px_max=40, passes=1)
    schedule = plan.build_plan(config)
    entry = schedule['passes'][0]
    state = plan.state_at(schedule, entry['t_center'])
    left, right, v = geometry.blade_outline(state, config.aspect)
    grid, left_edge, right_edge = shapes.outline(level)
    bend = state['tip_sway'] * shapes.sway_profile(grid)
    mesh_x = state['tip_u'] + np.r_[left_edge + bend, right_edge + bend] - config.aspect / 2
    mesh_y = .5 - (plan.track_v(entry, state['tip_u'], config.aspect) + state['climb'] + grid)
    np.testing.assert_allclose(np.r_[left, right] - config.aspect / 2, mesh_x)
    np.testing.assert_allclose(.5 - v, mesh_y)
    assert state['climb'] == entry['climb'] != 0
    assert all(edge.size == 0 for edge in geometry.blade_outline(plan.state_at(schedule, 0), config.aspect))


@pytest.mark.parametrize(('left', 'right', 'rows', 'height', 'bounds'), [
    ([-60, 140], [-40, 160], [0, 100], 100, [0, 20, 100, 80]),  # Both rows outside opposite sides.
    ([5, 75], [25, 95], [-20, 120], 100, [15, 0, 85, 100]),    # Both rows outside vertically.
    ([-20, 10, 130], [0, 30, 150], [0, 30, 90], 100, [0, 0, 100, 75]),
    ([.004, .004], [10.006, 10.006], [3.019, 4.001], 100, [0, 3.01, 10.01, 4.01]),
    ([-30, 100], [-20, 110], [0, 100], 10, None),              # Only the uncut outline reaches the image.
    ([-60, -40], [-10, 0], [0, 100], 100, None),                # Only touches the left boundary.
    ([10, 20], [20, 30], [-40, -10], 100, None),
])
def test_clipped_bounds_include_edge_intersections(left, right, rows, height, bounds):
    assert geometry.visible_bbox_px(np.array(left), np.array(right), np.array(rows), 100, height) == bounds


@pytest.mark.parametrize(('width', 'height'), [(2688, 1520), (1280, 720)])
def test_frame_records_label_the_swaying_tip_and_bound_the_visible_blade(frontend_module, width, height):
    export = frontend_module('wfrl_blender.down_synth.export')
    config = plan.PlanConfig(level=4, tip_sway=.02, climb=True, climb_direction='DOWN',
                             climb_probability=1, passes=1, fps=60)
    schedule = plan.build_plan(config)
    records = export.frame_records(schedule, width, height, config.aspect)
    scale = width / config.aspect
    offset = (height - scale) / 2
    in_frame = []
    for record in records:
        state = plan.state_at(schedule, plan.frame_time(schedule, record['frame']))
        if not state['visible']:
            assert 'tip_px' not in record and 'blade_bbox_px' not in record
            continue
        expected = [(state['tip_u'] + state['tip_sway']) * scale, state['tip_v'] * scale + offset]
        np.testing.assert_allclose(record['tip_px'], expected, rtol=0, atol=.005)
        if 0 < expected[0] < width and 0 < expected[1] < height:
            x0, y0, x1, y1 = record['blade_bbox_px']
            x, y = record['tip_px']
            assert 0 <= x0 <= x <= x1 <= width and 0 <= y0 <= y <= y1 <= height
            assert 0 <= y0 <= expected[1] <= y1
            in_frame.append(state)
    assert any(abs(state['tip_sway']) * scale > 5 for state in in_frame)
    assert any(state['climb'] for state in in_frame)


def test_frame_records_omit_box_when_active_blade_misses_output_crop(frontend_module):
    export = frontend_module('wfrl_blender.down_synth.export')
    config = plan.PlanConfig(track_y=.75, passes=1)
    records = export.frame_records(plan.build_plan(config), 200, 10, config.aspect)
    assert any('tip_px' in record for record in records)
    assert all('blade_bbox_px' not in record for record in records)


@pytest.fixture
def recorder(frontend_module, stub_module):
    stub_module('bpy_extras.io_utils', ExportHelper=type('ExportHelper', (), {}))
    return frontend_module('wfrl_blender.down_synth.recorder')


def test_differences_name_only_clip_wide_settings_once(recorder):
    first = dict(fps=25, blur_px=1.5, motion_blur=False, shutter=.5, gain=1)
    second = dict(first, fps=30, shutter=.75, gain=.8)
    third = dict(first, blur_px=2, motion_blur=True, shutter=.75)
    assert recorder._different_render_settings([]) == []
    assert recorder._different_render_settings([first, dict(first, gain=.8)]) == []
    scene = {recorder.SNAPSHOTS_KEY: json.dumps([first, second, third, first])}
    assert recorder.render_level_differences(scene) == ['帧率', '模糊', '运动模糊', '快门']


@pytest.mark.parametrize(('record_passes', 'change_blur'), [(None, False), (7, True)])
def test_recording_pass_count_and_operator_report(recorder, monkeypatch, record_passes, change_blur):
    class Scene(dict):
        name = 'Down'

    scene = Scene()
    settings = scene.wfrl_synth = SimpleNamespace(export_format='MP4', export_scale='720', blur_px=1.5)
    if record_passes is not None:
        settings.record_passes = record_passes
    monkeypatch.setattr(recorder.synth, 'settings_dict',
                        lambda group, exclude: {k: v for k, v in vars(group).items() if k not in exclude})
    recorder.start_recording(scene)
    settings.blur_px += int(change_blur)
    if record_passes is not None:
        settings.record_passes += 1
    recorder.stop_recording(scene)
    assert all('record_passes' not in item for item in recorder.snapshots(scene))
    count = 2 if change_blur else 1
    passes = getattr(settings, 'record_passes', recorder.PASSES_PER_SNAPSHOT)
    assert scene[recorder.STATUS_KEY] == f'已记录 {count} 条设置，导出共 {count * passes} 次划过'

    submit = Mock(return_value=(True, 'clip.mp4'))
    monkeypatch.setattr(recorder, 'export_recording', submit)
    operator = SimpleNamespace(filepath='clip.mp4', report=Mock())
    context = SimpleNamespace(scene=scene)
    assert recorder.WFRL_OT_SynthRecordExport.execute(operator, context) == {'FINISHED'}
    submit.assert_called_once_with(context, scene, 'clip.mp4', 'MP4', '720', passes)
    severity, message = operator.report.call_args.args
    assert severity == ({'WARNING'} if change_blur else {'INFO'})
    assert 'clip.mp4' in message
    if change_blur:
        assert '模糊' in message and '第一条' in message
