"""Farm selection and the asynchronous screen layout share one rollback boundary."""
from contextlib import contextmanager
import sys
from unittest.mock import Mock

import pytest

import wfrl_blender
from wfrl_blender import cameras
from blender_frontend.tests.test_ct_replay_view_transactions import Object, views
from blender_frontend.tests.test_dd_async_layout_recovery import Area, layout_runtime


@pytest.fixture
def farm_split(views, layout_runtime, monkeypatch, stub_module):
    r = layout_runtime
    r.scene = r.window.scene = r.context.scene = views.scene
    r.scene['wfrl_view_layout'] = 'SINGLE'
    r.preview = views.preview
    monkeypatch.setitem(sys.modules, 'wfrl_blender.cameras', cameras)
    monkeypatch.setattr(wfrl_blender, 'cameras', cameras)
    monkeypatch.setattr(cameras, 'demo_view_areas', lambda scene: r.screen.areas)
    monkeypatch.setattr(cameras, 'ensure_gimbal', views.cameras.ensure_gimbal)
    monkeypatch.setattr(cameras, 'down_gimbal', views.cameras.down_gimbal)
    stub_module('wfrl_blender.native_camera_views', frame_gate=lambda *args: None)

    def select(turbine, angle='DOWN'):
        operator = views.panel.WFRL_OT_FarmFlexView()
        operator.report, operator.turbine, operator.angle = Mock(), turbine, angle
        return operator.execute(r.context)

    def split(mode='DOWN'):
        operator = views.panel.WFRL_OT_FarmSplitView()
        operator.report, operator.mode = Mock(), mode
        return operator.execute(r.context)

    views.panel.bpy.ops.wfrl.farm_flex_view.side_effect = select
    r.select, r.open_split = select, split
    return r


def finish_layout(runtime):
    for _ in range(30):
        if not runtime.timers:
            break
        callback, = runtime.timers
        if callback() is None:
            runtime.timers.remove(callback)
    assert not runtime.timers
    assert cameras._LAYOUT_JOB is None


def fail_framing(*_args):
    raise RuntimeError('split framing failed')


def farm_selection(r):
    rotors = [r.scene.objects[f'WFRL.Turbine.T{i}.Rotor'] for i in (1, 2, 3)]
    return (r.scene.camera.name, tuple(sorted(r.preview.visible_turbines)),
            tuple(i for i, obj in enumerate(rotors) if not obj.hide_get()),
            tuple(i for i, obj in enumerate(rotors) if not obj.hide_render))


def viewport_state(screen):
    result = []
    for area in sorted(screen.areas, key=lambda a: (a.x, a.y)):
        space = area.spaces.active
        view = space.region_3d
        result.append(((area.x, area.y, area.width, area.height), space.camera.name,
                       space.use_local_camera, view.view_perspective, view.view_camera_zoom,
                       tuple(view.view_camera_offset)))
    return result


@pytest.mark.parametrize(('initial', 'camera', 'visible'), [
    ('all', 'WFRL.Camera.FarmFlexOverview', (0, 1, 2)),
    ('T2', 'WFRL.Camera.T2.Gimbal', (1,)),
])
def test_async_framing_failure_restores_farm_selection(farm_split, monkeypatch, initial, camera, visible):
    r = farm_split
    assert r.select(initial) == {'FINISHED'}
    expected = (camera, visible, visible, visible)
    assert farm_selection(r) == expected
    previous_view = viewport_state(r.screen)
    previous_preset = r.scene['wfrl_farm_view']
    assert r.open_split() == {'FINISHED'}
    assert len(r.screen.areas) == 2
    assert farm_selection(r) == ('WFRL.Camera.T1.Gimbal', (0,), (0,), (0,))
    monkeypatch.setattr(cameras, 'fill_camera_view', fail_framing)
    finish_layout(r)
    assert len(r.screen.areas) == 1
    assert r.scene['wfrl_view_layout_error'] == 'split framing failed'
    assert farm_selection(r) == expected
    assert r.scene['wfrl_camera'] == camera and r.scene['wfrl_farm_view'] == previous_preset
    assert r.scene['wfrl_view_layout'] == 'SINGLE'
    assert viewport_state(r.screen) == previous_view


def test_failed_split_restores_recreated_viewport(farm_split, monkeypatch):
    r = farm_split
    area = r.context.area
    area.height = 300
    r.screen.areas.append(Area(0, 300, 800, 300, 'second original view'))
    r.scene['wfrl_view_layout'] = 'DUAL'
    assert r.select('T2') == {'FINISHED'}
    space = r.screen.areas[1].spaces.active
    space.camera = r.scene.objects['WFRL.Camera.Top']
    space.use_local_camera = True
    space.region_3d.view_perspective = 'ORTHO'
    space.region_3d.view_camera_zoom = 32.
    previous = viewport_state(r.screen)
    assert r.open_split() == {'FINISHED'}
    monkeypatch.setattr(cameras, 'fill_camera_view', fail_framing)
    finish_layout(r)
    assert viewport_state(r.screen) == previous
    assert r.scene['wfrl_view_layout_error'] == 'split framing failed'


def test_deferred_visibility_restoration_uses_the_calling_window(farm_split, monkeypatch):
    r = farm_split
    context = sys.modules['bpy'].context
    override = context.temp_override
    current_window = r.window

    @contextmanager
    def use_window(**values):
        nonlocal current_window
        previous, current_window = current_window, values['window']
        try:
            with override(**values):
                yield
        finally:
            current_window = previous

    monkeypatch.setattr(context, 'temp_override', use_window)
    other_window = object()
    hidden = {id(r.window): False, id(other_window): True}
    rotor = r.scene.objects['WFRL.Turbine.T2.Rotor']
    rotor.hide_get = lambda: hidden[id(current_window)]
    rotor.hide_set = lambda value: hidden.__setitem__(id(current_window), value)
    assert r.select('all') == {'FINISHED'}
    assert r.open_split() == {'FINISHED'}
    assert hidden == {id(r.window): True, id(other_window): True}
    current_window = other_window
    monkeypatch.setattr(cameras, 'fill_camera_view', fail_framing)
    finish_layout(r)
    assert hidden == {id(r.window): False, id(other_window): True}


def test_closing_another_demo_view_does_not_block_farm_rollback(farm_split, monkeypatch):
    r = farm_split

    class ClosingArea(Area):
        def __getattribute__(self, name):
            if name == 'spaces' and self.closed:
                raise ReferenceError('Area removed')
            return super().__getattribute__(name)

    other = ClosingArea(0, 0, 800, 600, 'another window')
    other.closed = False
    monkeypatch.setattr(cameras, 'demo_view_areas', lambda scene: [*r.screen.areas, other])
    assert r.select('all') == {'FINISHED'}
    assert r.open_split() == {'FINISHED'}
    other.closed = True
    monkeypatch.setattr(cameras, 'fill_camera_view', fail_framing)
    finish_layout(r)
    assert farm_selection(r) == ('WFRL.Camera.FarmFlexOverview', (0, 1, 2), (0, 1, 2), (0, 1, 2))
    assert r.scene['wfrl_view_layout_error'] == 'split framing failed'


def test_farm_split_does_not_claim_layout_started_by_nested_view(farm_split, monkeypatch):
    r = farm_split
    assert r.select('all') == {'FINISHED'}
    r.preview.update.side_effect = lambda scene: cameras.set_view_layout(r.context, 'DUAL',
        camera_names=('WFRL.Camera.T2.Gimbal', 'WFRL.Camera.Top'))
    assert r.open_split() == {'CANCELLED'}
    assert farm_selection(r) == ('WFRL.Camera.FarmFlexOverview', (0, 1, 2), (0, 1, 2), (0, 1, 2))
    r.preview.update.side_effect = None
    assert r.select('T2') == {'FINISHED'}
    monkeypatch.setattr(cameras, 'fill_camera_view', fail_framing)
    finish_layout(r)
    assert farm_selection(r) == ('WFRL.Camera.T2.Gimbal', (1,), (1,), (1,))


def test_sync_failure_after_splitting_restores_overview(farm_split, monkeypatch):
    r = farm_split
    assert r.select('all') == {'FINISHED'}
    previous = viewport_state(r.screen)
    timers = sys.modules['bpy'].app.timers
    register = timers.register

    def fail_once(*args, **kwargs):
        monkeypatch.setattr(timers, 'register', register)
        raise RuntimeError('timer registration failed')

    monkeypatch.setattr(timers, 'register', fail_once)
    assert r.open_split() == {'CANCELLED'}
    finish_layout(r)
    assert farm_selection(r) == ('WFRL.Camera.FarmFlexOverview', (0, 1, 2), (0, 1, 2), (0, 1, 2))
    assert r.scene['wfrl_view_layout_error'] == 'timer registration failed'
    assert viewport_state(r.screen) == previous


def test_new_nacelle_camera_cleanup_retries_only_the_remaining_data(farm_split, views, monkeypatch):
    r = farm_split
    name = 'WFRL.Camera.T1.NacelleGimbal'
    allocated_data = []

    def ensure_camera(scene, turbine):
        assert turbine == 'T1' and name not in scene.objects
        camera = scene.objects[name] = Object(name)
        camera.data.users = 1
        allocated_data.append(camera.data)
        return camera

    def remove_object(camera, *, do_unlink):
        assert do_unlink and r.scene.objects[camera.name] is camera
        del r.scene.objects[camera.name]
        camera.data.users = 0

    def defer_data_removal(data):
        assert allocated_data == [data] and data.users == 0
        views.panel.bpy.data.cameras.remove = allocated_data.remove
        raise RuntimeError('camera data busy')

    views.panel.bpy.data.objects.remove = remove_object
    views.panel.bpy.data.cameras.remove = defer_data_removal
    monkeypatch.setattr(cameras, 'ensure_nacelle_gimbal', ensure_camera)
    monkeypatch.setattr(cameras, 'restore_nacelle_view', lambda camera: None)
    assert r.select('all') == {'FINISHED'}
    assert r.open_split('NACELLE') == {'FINISHED'} and name in r.scene.objects
    monkeypatch.setattr(cameras, 'fill_camera_view', fail_framing)
    finish_layout(r)
    assert name not in r.scene.objects and not allocated_data
    assert farm_selection(r) == ('WFRL.Camera.FarmFlexOverview', (0, 1, 2), (0, 1, 2), (0, 1, 2))
    assert r.scene['wfrl_view_layout_error'] == 'split framing failed'


def test_successful_farm_split_keeps_selection_through_later_layout_failure(farm_split, monkeypatch):
    r = farm_split
    assert r.select('all') == {'FINISHED'}
    assert r.open_split() == {'FINISHED'}
    finish_layout(r)
    assert r.scene['wfrl_view_layout'] == 'DUAL' and not r.scene['wfrl_view_layout_error']
    assert farm_selection(r) == ('WFRL.Camera.T1.Gimbal', (0,), (0,), (0,))
    pair = viewport_state(r.screen)
    assert [state[1:4] for state in pair] == [
        ('WFRL.Camera.T1.Gimbal', True, 'CAMERA'), ('WFRL.Camera.T1.FrontQuarter', True, 'CAMERA')]
    cameras.set_view_layout(r.context, 'SINGLE', camera_names=(r.scene.camera.name,))
    monkeypatch.setattr(cameras, 'fill_camera_view', fail_framing)
    finish_layout(r)
    assert viewport_state(r.screen) == pair
    assert farm_selection(r) == ('WFRL.Camera.T1.Gimbal', (0,), (0,), (0,))
