"""X100 replay controls and 3D overlay redraw scheduling."""
import sys
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest
from wfrl.radar_x100 import schema
from wfrl_blender.radar_x100 import display, runtime


class Scene(dict):
    wfrl_x100_fov = True
    def as_pointer(self): return id(self)


def _failing_replay_session():
    session = runtime.Session.__new__(runtime.Session)
    session.playing, session.mode, session.replay = True, 'REPLAY', object()
    def update():
        raise ValueError('回放路径已改变，请应用 X100 配置')
    session.update = update
    return session


def test_pause_stops_playback_even_when_position_update_fails():
    session = _failing_replay_session()
    with pytest.raises(ValueError):
        session.toggle_playback()
    assert session.playing is False


def test_replay_operators_report_unapplied_edits_instead_of_raising(frontend_module, monkeypatch):
    panels = frontend_module('wfrl_blender.panels.radar_x100')
    session = _failing_replay_session()
    session.replay = SimpleNamespace(rows=[0, 1, 2])
    session.selected_replay_index = lambda: 0
    session.seek_frame = lambda index: session.update()
    monkeypatch.setattr(frontend_module('wfrl_blender.radar_x100.runtime'), 'session_for', lambda scene: session)
    for operator in (panels.WFRL_OT_X100Play(), panels.WFRL_OT_X100Step()):
        scene, reports = Scene(), []
        operator.direction = 1
        operator.report = lambda kind, message: reports.append((kind, message))
        assert operator.execute(SimpleNamespace(scene=scene)) == {'CANCELLED'}
        assert reports == [({'ERROR'}, '回放路径已改变，请应用 X100 配置')]
        assert scene['wfrl_x100_error'] == '回放路径已改变，请应用 X100 配置'
        assert session.playing is False


def test_3d_views_redraw_only_when_overlay_inputs_change(monkeypatch):
    scene, other = Scene(), Scene()
    draws, other_draws = [], []
    windows = [SimpleNamespace(scene=scene, screen=SimpleNamespace(areas=[
                   SimpleNamespace(type='VIEW_3D', tag_redraw=lambda: draws.append(1)),
                   SimpleNamespace(type='IMAGE_EDITOR', tag_redraw=lambda: draws.append('image'))])),
               SimpleNamespace(scene=other, screen=SimpleNamespace(areas=[
                   SimpleNamespace(type='VIEW_3D', tag_redraw=lambda: other_draws.append(1))]))]
    monkeypatch.setitem(sys.modules, 'bpy', SimpleNamespace(context=SimpleNamespace(
        window_manager=SimpleNamespace(windows=windows))))
    session = SimpleNamespace(frame=object(), gpu_batch=object(), display_valid=True, closing=False)
    monkeypatch.setattr(runtime, '_SESSIONS', {scene.as_pointer(): session})
    monkeypatch.setattr(runtime, '_DRAWN', {})
    alive = {scene.as_pointer(): scene, other.as_pointer(): other}

    def tick():
        before = len(draws)
        runtime._redraw_changed_overlays(alive)
        return len(draws) - before

    assert tick() == 1                     # first overlay appears
    assert tick() == 0                     # paused: nothing changed
    session.frame = object()
    assert tick() == 1                     # new frame
    session.gpu_batch = None
    assert tick() == 1                     # display resources dropped
    scene.wfrl_x100_fov = False
    assert tick() == 1                     # FOV overlay switched off
    session.closing = True
    assert tick() == 1                     # overlay removed once on close
    assert tick() == 0
    assert other_draws == [] and 'image' not in draws


@pytest.mark.parametrize('mount, reference, axes', [
    ('NACELLE', '机舱', ('+X', '尾部', '+Y', '面向叶轮', '右侧', '+Z', '上方')),
    ('TOWER_BASE', '塔基', ('局部', 'X', 'Y', 'Z')),
    ('WORLD', '世界', ('原点', 'X', 'Y', 'Z')),
])
def test_setup_distinguishes_mount_position_from_sensor_axes(frontend_module, monkeypatch, mount, reference, axes):
    panel = frontend_module('wfrl_blender.panels.radar_x100')
    monkeypatch.setattr(panel, '_busy', lambda scene: '')
    monkeypatch.setattr(runtime, 'session_for', lambda scene: None)
    scene = SimpleNamespace(wfrl_x100_source='SIMULATION', wfrl_x100_observation_mode='GEOMETRY',
                            wfrl_x100_mount=mount, bl_rna=MagicMock())
    context = SimpleNamespace(scene=scene, region=SimpleNamespace(width=1200),
                              preferences=SimpleNamespace(system=SimpleNamespace(ui_scale=1.)))
    layout, notes = MagicMock(), MagicMock()
    layout.panel.side_effect = lambda key, **kwargs: (layout, notes if key == 'wfrl_x100_simulation_notes' else None)
    panel.WFRL_PT_X100Setup.draw(SimpleNamespace(layout=layout), context)
    labels = [call.kwargs['text'] for call in layout.label.call_args_list]
    assert any(reference in text and all(axis in text for axis in axes) for text in labels)
    notes_text = [call.kwargs['text'] for call in notes.label.call_args_list]
    assert any('点云' in text and '+X 前、+Y 左、+Z 上' in text for text in notes_text)
    assert not any('安装坐标：+X 前' in text for text in notes_text)


@pytest.fixture
def frozen_analysis(monkeypatch):
    scene = Scene()
    scene.wfrl_x100_color, scene.wfrl_x100_color_scale, scene.wfrl_x100_velocity_limit = 'RANGE', 'FIXED', 10.
    scene.wfrl_x100_analysis_roi_min = [-5., -5., -5.]
    scene.wfrl_x100_analysis_roi_max = [5., 5., 5.]
    points = np.zeros(1, dtype=schema.POINT_DTYPE)
    points['x'] = 2.
    session = runtime.Session.__new__(runtime.Session)
    session.scene, session.generation, session.frame_index = scene, 'generation', None
    session.display_valid, session.render_error = True, ''
    session.frame = schema.RadarFrame('X100', 'test', 0, 'TEST', 'GEOMETRY', points,
        spatial=dict(frame=display.SENSOR_AXES, units='m'))
    session.context = SimpleNamespace(identity=(session.generation, session.frame.identity),
        vertices=np.zeros((1, 3)), world_from_analysis=np.eye(4))
    session.analysis_key = session.analysis_retry_key = None
    session.side_query = MagicMock()
    session.side_query.query.return_value = dict(points=session.frame.xyz, indices=[0], finite=1,
        selected=1, valid=1, distance=np.array([2.]), quantiles_m=(2.,) * 5)
    session.derive_analysis((scene.wfrl_x100_analysis_roi_min, scene.wfrl_x100_analysis_roi_max))
    monkeypatch.setitem(runtime._SESSIONS, scene.as_pointer(), session)
    return session


@pytest.mark.parametrize('change', ['roi', 'context'])
def test_sidebar_shows_only_current_analysis(frontend_module, monkeypatch, frozen_analysis, change):
    panels = frontend_module('wfrl_blender.panels.radar_x100')
    monkeypatch.setattr(panels, '_busy', lambda scene: '')
    session = frozen_analysis
    context = SimpleNamespace(scene=session.scene, region=SimpleNamespace(width=600),
                              preferences=SimpleNamespace(system=SimpleNamespace(ui_scale=1.)))

    def labels():
        layout = MagicMock()
        panels.WFRL_PT_X100Display.draw(SimpleNamespace(layout=layout), context)
        return [call.kwargs['text'] for call in layout.label.call_args_list]

    current = labels()
    assert '原始 1 / 有限 1 / ROI 1 / 有效 1' in current
    assert any('min / p10 / p50 / p90 / max' in line and line.endswith('2 / 2 / 2 / 2 / 2') for line in current)
    if change == 'roi':
        session.scene.wfrl_x100_analysis_roi_min[0] = 3.
    else:
        session.context.identity = ('another-frame',)
    pending = labels()
    assert not any(' / ROI ' in line or 'p50' in line or '分位数' in line for line in pending)
    assert len([line for line in pending if '待分析' in line and '点云窗口' in line and '机舱 XZ' in line]) == 1
    session.side_query.query.assert_called_once()


def _frame_info(canvas, session):
    lines = []
    canvas._draw_frame_information(session, session.frame, {'info_top': 400}, 640, 1.,
                                   lambda value, *args, **kwargs: lines.append(value))
    return lines


def test_output_withdraws_stale_analysis_before_next_tick(frontend_module, frozen_analysis):
    output = frontend_module('wfrl_blender.radar_x100.output')
    session = frozen_analysis
    surface = SimpleNamespace(as_pointer=lambda: 1)
    canvas = output.OutputWindow(session.scene, surface, surface)
    canvas.reset('NACELLE')

    canvas.consume()
    np.testing.assert_array_equal(canvas.xy, [[2., 0.]])
    assert any('ROI 1 / 有效 1' in line for line in _frame_info(canvas, session))
    session.scene.wfrl_x100_analysis_roi_max[0] = 1.
    canvas.consume()
    assert canvas.xy.shape == (0, 2) and not len(canvas.original_indices)
    assert canvas.limits is None and not len(canvas.colors)
    lines = _frame_info(canvas, session)
    assert not any('ROI 1' in line or '饱和' in line for line in lines)
    assert any('待分析' in line for line in lines)
    session.scene.wfrl_x100_analysis_roi_max[0] = 5.
    canvas.consume()
    np.testing.assert_array_equal(canvas.xy, [[2., 0.]])
    assert any('ROI 1 / 有效 1' in line for line in _frame_info(canvas, session))
    session.side_query.query.assert_called_once()


def test_echo_color_saturation_count_uses_the_current_roi(frontend_module, frozen_analysis):
    output = frontend_module('wfrl_blender.radar_x100.output')
    session, scene = frozen_analysis, frozen_analysis.scene
    session.frame = replace(session.frame, source_kind='ENGINEERING_SIMULATION', stream='DETECTIONS')
    session.context.identity = (session.generation, session.frame.identity)
    roi = (scene.wfrl_x100_analysis_roi_min, scene.wfrl_x100_analysis_roi_max)
    session.derive_analysis(roi)
    surface = SimpleNamespace(as_pointer=lambda: 1)
    canvas = output.OutputWindow(scene, surface, surface)
    canvas.reset('NACELLE')
    canvas.distance_limit = 1.
    canvas.consume()
    assert any('ROI 1 / 有效 1 / 饱和 1' in line for line in _frame_info(canvas, session))

    scene.wfrl_x100_analysis_roi_max[0] = 1.
    session.side_query.query.return_value = dict(session.analysis_result, selected=0, valid=0,
        distance=np.array([np.nan]), quantiles_m=None)
    session.derive_analysis(roi)
    canvas.color = 'ECHO_CLASS'
    canvas.consume()
    assert any('ROI 0 / 有效 0 / 饱和 0' in line for line in _frame_info(canvas, session))
