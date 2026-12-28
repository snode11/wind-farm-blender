"""The manual motion timer survives failures and reports them on the scene."""
import pytest


@pytest.fixture
def manual_timer(frontend_module, stub_module, monkeypatch):
    helpers = {name: type(name, (), {}) for name in ('ExportHelper', 'ImportHelper')}
    stub_module('bpy_extras.io_utils', **helpers)
    control = frontend_module('wfrl_blender.manual_control')

    class Scene(dict):
        def as_pointer(self):
            return id(self)

    scenes = [Scene(wfrl_scene_kind='manual'), Scene(wfrl_scene_kind='manual'),
              Scene(wfrl_scene_kind='manual', wfrl_manual_exporting=True), Scene()]
    control.bpy.data.scenes = scenes
    paused = []
    monkeypatch.setattr(control, 'visible_scenes', lambda: {id(scenes[0]), id(scenes[2]), id(scenes[3])})
    monkeypatch.setattr(control, 'pause_all', lambda: paused.append(True))
    monkeypatch.setattr(control, '_registered', True)
    monkeypatch.setattr(control, '_motion_error', '')
    return control, scenes, paused


@pytest.mark.parametrize('error', [ValueError('missing socket'), KeyError('Bend'), RuntimeError('native')])
def test_motion_failure_keeps_timer_and_shows_one_error(manual_timer, monkeypatch, caplog, error):
    control, scenes, paused = manual_timer

    def fail():
        raise error

    monkeypatch.setattr(control, 'tick', fail)
    assert [control._timer() for _ in range(3)] == [control.IDLE_SECONDS] * 3
    assert len(paused) == 3
    assert str(error) in scenes[0]['wfrl_manual_error'] and type(error).__name__ in scenes[0]['wfrl_manual_error']
    assert all('wfrl_manual_error' not in scene for scene in scenes[1:])
    assert caplog.text.count('Manual turbine motion paused') == 1

    monkeypatch.setattr(control, 'tick', lambda: control.IDLE_SECONDS)
    control._timer()
    assert scenes[0]['wfrl_manual_error'], 'an idle tick does not prove that motion works again'
    monkeypatch.setattr(control, 'tick', lambda: control.TICK_SECONDS)
    assert control._timer() == control.TICK_SECONDS
    assert scenes[0]['wfrl_manual_error'] == ''


def test_resumed_motion_keeps_an_unrelated_export_error(manual_timer, monkeypatch):
    control, scenes, _ = manual_timer
    monkeypatch.setattr(control, '_motion_error', 'earlier motion error')
    scenes[0]['wfrl_manual_error'] = 'export failed'
    monkeypatch.setattr(control, 'tick', lambda: control.TICK_SECONDS)
    control._timer()
    assert scenes[0]['wfrl_manual_error'] == 'export failed'


def test_failure_while_pausing_still_keeps_the_timer(manual_timer, monkeypatch):
    control, scenes, _ = manual_timer

    def fail():
        raise ValueError('invalid pose')

    monkeypatch.setattr(control, 'tick', fail)
    monkeypatch.setattr(control, 'pause_all', fail)
    assert control._timer() == control.IDLE_SECONDS
    assert 'invalid pose' in scenes[0]['wfrl_manual_error']


def test_invalidated_scene_and_failed_pause_keep_timer_alive(manual_timer, monkeypatch):
    control, scenes, _ = manual_timer

    def invalidated():
        raise ReferenceError('scene removed')

    def fail_pause():
        raise RuntimeError('cannot pause')

    monkeypatch.setattr(control, 'tick', invalidated)
    monkeypatch.setattr(control, 'pause_all', fail_pause)
    assert control._timer() == control.IDLE_SECONDS
    assert 'cannot pause' in scenes[0]['wfrl_manual_error']


def test_tick_releases_deleted_pitch_clock_but_preserves_export(manual_timer, monkeypatch):
    control, scenes, _ = manual_timer
    deleted, exporting = scenes[0], scenes[2]
    monkeypatch.setattr(control, '_PITCH_TIMES', {id(deleted): 1., id(exporting): 2.})
    control.bpy.data.scenes = [exporting]
    control.tick(now=3.)
    assert control._PITCH_TIMES == {id(exporting): 2.}
