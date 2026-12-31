"""X100 recording ownership across blade, replay and backend mode changes."""
from pathlib import Path
import importlib
import sys
import threading
import time
from unittest.mock import patch

import bpy

sys.dont_write_bytecode = True
sys.path.append(str(Path(__file__).resolve().parent))
import _native

assert bpy.app.background
MODULE = _native.addon_module()
addon = importlib.import_module(MODULE)
farm = importlib.import_module(MODULE + '.farm_flex')
runtime = importlib.import_module(MODULE + '.runtime')
clearance = importlib.import_module(MODULE + '.clearance_replay')
radar = importlib.import_module(MODULE + '.radar_x100.runtime')
atomic_json = importlib.import_module(MODULE + '.atomic_json')
output = _native.output_directory()
if MODULE == 'wfrl_blender':
    addon.register()
_native.check_addon_root(addon)


def finish_recording(session):
    deadline = time.monotonic() + 5
    while not session.stop_recording():
        assert time.monotonic() < deadline, 'Recording did not finish'
        time.sleep(.005)
    assert session.scene['wfrl_x100_record_state'] == 'COMPLETE'


def assert_bound(session, flex, model):
    scene = session.scene
    assert scene.wfrl_blade_model == flex.model == session.sampler.model == model
    assert farm.active_for(scene) is flex and session.sampler.flex is flex
    assert radar.session_for(scene) is session and session.display_valid
    assert session.frame.provenance['geometry_id'] == session.sampler.geometry_id


def assert_blocked(session, flex, fanout):
    scene = session.scene
    frame = session.frame
    scene.wfrl_blade_model = 'rootkink'
    assert scene['wfrl_blade_model_error'] == '请先结束 X100 记录，再切换叶片外形'
    assert_bound(session, flex, 'nrel5mw')
    assert session.frame is frame and session.fanout is fanout


def assert_loads_blocked(session, flex, fanout):
    scene = session.scene
    frame = session.frame
    position = scene.frame_current, scene.frame_subframe
    state = session.recording_state()
    reason = '请先结束 X100 记录，再加载结果包'
    assert bpy.ops.wfrl.load_demo.poll() and bpy.ops.wfrl.load_dual_beam.poll()
    loaded = []
    for name, load, error in (
        ('MAPPO', bpy.ops.wfrl.load_demo, RuntimeError),
        ('dual', lambda: addon.load_demo_scene(farm.default_dual_package()), ValueError),
    ):
        try:
            load()
        except error as exc:
            assert reason in str(exc)
        else:
            loaded.append(name)
            continue
        assert scene['wfrl_home_load_error'] == reason
        assert_bound(session, flex, 'nrel5mw')
        assert (scene.frame_current, scene.frame_subframe) == position
        assert session.frame is frame and session.fanout is fanout
        assert session.recording_state() == state
    radar.tick()
    assert not loaded and not fanout.failure, (state, loaded, fanout.failure)
    assert session.recording_state() == state


def assert_modes_blocked(session, flex, fanout):
    scene = session.scene
    frontend = runtime.get_state()
    selection = runtime.desired_mode(), frontend.mode, frontend.connection
    reader = clearance.reader_for(scene)
    position = scene.frame_current, scene.frame_subframe
    frame, state = session.frame, session.recording_state()
    assert reader is not None and bpy.ops.wfrl.connection_mode.poll()
    for mode in ('replay', 'demo', 'interactive_training', 'formal_training'):
        try:
            result = bpy.ops.wfrl.connection_mode(mode=mode)
        except RuntimeError as exc:
            result = str(exc)
        radar.tick()
        current = runtime.get_state()
        assert '请先结束 X100 记录，再切换后端模式' in result, (
            mode, result, current is frontend, current.connection, fanout.failure)
        assert current is frontend
        assert (runtime.desired_mode(), current.mode, current.connection) == selection
        assert clearance.reader_for(scene) is reader
        assert (scene.frame_current, scene.frame_subframe) == position
        assert_bound(session, flex, 'nrel5mw')
        assert session.frame is frame and session.fanout is fanout
        assert session.recording_state() == state and not fanout.failure


try:
    addon.load_demo_scene(farm.default_package())
    scene = bpy.context.scene
    scene.wfrl_x100_source = 'SIMULATION'
    scene.wfrl_x100_candidates = 64
    session = radar.start(scene)
    flex = farm.active_for(scene)
    assert_bound(session, flex, 'nrel5mw')
    path = output / 'recording'
    session.start_recording(path)
    fanout = session.fanout
    recorder = fanout.recorder
    identities = [session.frame.identity]
    assert_blocked(session, flex, fanout)
    assert_loads_blocked(session, flex, fanout)
    assert_modes_blocked(session, flex, fanout)
    scene.wfrl_blade_model = 'nrel5mw'
    assert not scene.get('wfrl_blade_model_error')
    for step in (2, 3, 5):
        scene.frame_set(scene.frame_current + step)
        radar.tick()
        assert_bound(session, flex, 'nrel5mw')
        assert session.fanout is fanout and not fanout.stopping.is_set()
        assert session.recording_state() == 'RECORDING'
        assert session.frame.sequence > identities[-1][-1]
        identities.append(session.frame.identity)

    # Keep the writer alive while checking geometry changes.
    release = threading.Event()
    close = recorder.close

    def held_close():
        assert release.wait(5), 'Timed out waiting for geometry checks'
        close()

    with patch.object(recorder, 'close', held_close):
        try:
            assert not session.stop_recording()
            assert session.recording_state() == 'FINALIZING'
            assert_blocked(session, flex, fanout)
            assert_loads_blocked(session, flex, fanout)
            assert_modes_blocked(session, flex, fanout)
        finally:
            release.set()
        finish_recording(session)
    assert recorder.state == 'COMPLETE'
    replay = radar.recording.Replay(path)
    assert len(replay.rows) == len(identities)
    for index, identity in enumerate(identities):
        saved = replay.frame(index)
        assert saved.identity == identity
        assert saved.provenance['geometry_id'] == session.sampler.geometry_id

    assert scene.get('wfrl_home_load_error') == '请先结束 X100 记录，再加载结果包'
    position = scene.frame_current
    assert bpy.ops.wfrl.load_demo() == {'FINISHED'}
    assert 'wfrl_home_load_error' not in scene
    assert farm.active_for(scene) is not flex
    assert bpy.ops.wfrl.connection_mode(mode='replay') == {'FINISHED'}
    assert runtime.desired_mode() == runtime.get_state().mode == 'replay'
    assert runtime.get_state().connection == 'DISCONNECTED' and farm.active_for(scene) is None
    assert bpy.ops.wfrl.connection_mode(mode='demo') == {'FINISHED'}
    assert runtime.desired_mode() == runtime.get_state().mode == 'demo'
    assert runtime.get_state().connection == 'OFFLINE RESULTS'
    assert farm.ready_for(scene) is not None and Path(scene['wfrl_farm_flex_path']) == farm.default_package()
    scene.frame_set(position)
    session = radar.start(scene)
    flex = farm.active_for(scene)
    assert_bound(session, flex, 'nrel5mw')
    source_time = session.frame.time.source_time_s
    scene.wfrl_blade_model = 'rootkink'
    assert not scene.get('wfrl_blade_model_error')
    current = radar.session_for(scene)
    assert current is not session and farm.active_for(scene) is not flex
    assert_bound(current, farm.active_for(scene), 'rootkink')
    assert current.sampler.geometry_id != session.sampler.geometry_id
    assert current.frame.time.source_time_s == source_time

    scene.wfrl_x100_location[0] += .1
    assert current.pending_configuration() == ('安装位置',)
    scene.wfrl_blade_model = 'nrel5mw'
    assert scene.wfrl_blade_model == farm.active_for(scene).model == 'nrel5mw'
    assert scene['wfrl_x100_error'] == '叶片外形已切换；请应用 X100 配置后使用新外形'
    radar.tick()
    assert radar.session_for(scene) is current and current.pending_configuration() == ('安装位置',)
    assert current.frame is None and not current.display_valid
    applied = radar.start(scene)
    assert not applied.pending_configuration()
    assert_bound(applied, farm.active_for(scene), 'nrel5mw')

    addon.load_demo_scene(farm.default_dual_package())
    assert 'wfrl_home_load_error' not in scene
    assert Path(scene['wfrl_farm_flex_path']) == farm.default_dual_package()

    scene.wfrl_x100_source = 'REPLAY'
    scene.wfrl_x100_path = str(path)
    playback = radar.start(scene)
    playback.start_recording(output / 'rerecording')
    scene.wfrl_blade_model = 'rootkink'
    radar.tick()
    assert scene.wfrl_blade_model == farm.active_for(scene).model == 'rootkink'
    assert radar.session_for(scene) is playback and playback.recording_state() == 'RECORDING'
    assert bpy.ops.wfrl.load_demo() == {'FINISHED'}
    assert Path(scene['wfrl_farm_flex_path']) == farm.default_package()
    radar.tick()
    assert radar.session_for(scene) is playback and playback.recording_state() == 'RECORDING'
    finish_recording(playback)

    atomic_json.write_json(output / 'result.json', dict(status='PASS', addon_file=addon.__file__,
        recording_state=recorder.state, frames_read=len(replay.rows), finalizing_blocked=True,
        automatic_resample=True, pending_configuration_reapplied=True, replay_switch_allowed=True,
        result_loads_blocked=True, result_load_resumed=True, replay_load_allowed=True,
        backend_modes_blocked=True, backend_replay_demo_restored=True))
    print('X100_BLADE_SHAPE_PASS', flush=True)
finally:
    addon.unregister()
