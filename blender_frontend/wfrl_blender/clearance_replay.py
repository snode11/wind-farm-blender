"""Offline result playback driven only by Blender's existing timeline."""
import math

_READERS = {}
_END_REQUEST = None


def _stop_finished_playback():
    """A queued end callback must not stop a newly selected/restarted clip."""
    from . import playback
    global _END_REQUEST
    request, _END_REQUEST = _END_REQUEST, None
    if request is None:
        return
    scene, generation, reader = request
    if (playback.generation() == generation and playback.is_playing(scene)
            and reader_for(scene) is reader and scene.frame_current >= scene.frame_end):
        playback.cancel(scene)


def _queue_finished_playback(scene):
    import bpy
    from . import playback
    global _END_REQUEST
    if bpy.app.background or not playback.is_playing(scene):
        return
    reader = reader_for(scene)
    if reader is None:
        return
    _END_REQUEST = (scene, playback.generation(), reader)
    if not bpy.app.timers.is_registered(_stop_finished_playback):
        bpy.app.timers.register(_stop_finished_playback, first_interval=0)


def reader_for(scene):
    try:
        if scene.get('wfrl_scene_kind') != 'clearance_replay':
            return None
        if scene.get('wfrl_farm_flex_path'):
            from . import farm_flex
            if farm_flex.active_for(scene) is None:
                return None
        return _READERS.get(scene.as_pointer())
    except ReferenceError:
        return None


def clear(scene, reason='回放数据未就绪'):
    _READERS.pop(scene.as_pointer(), None)
    scene['wfrl_flex_active'] = False
    scene['wfrl_clearance_status'] = reason
    scene.wfrl_clearance_show_config = True
    errors = []
    try:
        from .clearance_visual import reset_beams
        reset_beams(scene)
    except Exception as exc:
        errors.append(exc)
    try:
        from . import tip_tracking
        tip_tracking.reset(scene, 'replay_clear')
    except ImportError:
        pass
    except Exception as exc:
        errors.append(exc)
    if errors:
        for error in errors[1:]:
            errors[0].add_note(f'Replay cleanup also failed: {error}')
        raise errors[0]


def _timebase_fps(scene):
    if 'wfrl_clearance_timebase_fps' in scene:
        timebase = scene['wfrl_clearance_timebase_fps']
    else:
        fps, base = scene.render.fps, scene.render.fps_base
        if (type(fps) not in (int, float) or type(base) not in (int, float)
                or not math.isfinite(fps) or not math.isfinite(base) or base <= 0):
            raise ValueError('Invalid replay timebase')
        timebase = fps / base
    if type(timebase) not in (int, float) or not math.isfinite(timebase) or timebase <= 0:
        raise ValueError('Invalid replay timebase')
    return timebase


def simulation_time(scene, reader):
    """Map a finite timeline position using the saved simulation timebase."""
    timebase = _timebase_fps(scene)
    elapsed = (scene.frame_current + scene.frame_subframe - scene.frame_start) / timebase
    time_s = reader.start_s + elapsed
    if not math.isfinite(time_s):
        raise ValueError('Invalid replay time')
    return min(reader.end_s, max(reader.start_s, time_s))


def timeline_position(scene, reader, time_s):
    """Return the frame and subframe for a time within the bound clip."""
    timebase = _timebase_fps(scene)
    if not reader.start_s <= time_s <= reader.end_s:
        raise ValueError('Time outside replay range')
    position = scene.frame_start + (float(time_s) - reader.start_s) * timebase
    if not math.isfinite(position):
        raise ValueError('Invalid replay time')
    frame = math.floor(position)
    return frame, position - frame


def sample(scene):
    reader = reader_for(scene)
    if reader is None:
        return None
    # The timeline's simulation mapping is fixed when a clip is loaded. Render
    # FPS controls playback speed, not which saved observation a frame means.
    return reader.at(simulation_time(scene, reader))


def load(scene, path, demo, *, restoring=False):
    if scene.get("wfrl_scene_kind") == "manual":
        raise ValueError("请先返回原场景，再加载净空回放")
    from . import runtime, playback
    if not (restoring and runtime.has_backend_session()) and not runtime.configuration_editable(scene):
        raise ValueError('Stop the active backend before loading results')
    try:
        from ._vendor.lidar.replay import ReplayPackage, ReplayReader
    except ImportError:
        from wfrl.lidar.replay import ReplayPackage, ReplayReader
    package = ReplayPackage.load(path)
    reader = ReplayReader(package)
    tid = package.manifest['turbine_id']
    if scene.objects.get(f'WFRL.Turbine.{tid}.Rotor') is None:
        raise ValueError('Load matching turbine scene first: ' + tid)
    if package.manifest['segment']['id'] != {'normal': 'normal', 'near_tower': 'close'}[demo]:
        raise ValueError('Package Demo does not match selected clip')
    from .turbine_geometry import geometry_data
    geometry = geometry_data()['scalars']
    model = package.manifest['model']
    if (not isinstance(model, dict) or model.get('id') != 'nrel5mw'
            or not math.isclose(model.get('tower_height_m', -1), geometry['TowerHt'], abs_tol=.01)
            or not math.isclose(model.get('rotor_radius_m', -1), geometry['TipRad'], abs_tol=.01)):
        raise ValueError('Result package turbine geometry does not match this scene')
    if any(any(abs(v) > 1e-8 for v in row['nacelle_orientation_deg'][:2]) for row in package.motion):
        raise ValueError('This rigid replay view does not support nacelle roll/pitch motion')
    calibration = package.manifest['calibration']
    origin = calibration['origin_m']
    directions = calibration['beam_directions']
    def vector(value):
        return (isinstance(value, list) and len(value) == 3
                and all(type(v) in (int, float) and math.isfinite(v) for v in value))
    if (not vector(origin) or not isinstance(directions, list) or len(directions) != 3
            or not all(vector(d) and 0 < sum(v*v for v in d) < math.inf for d in directions)):
        raise ValueError('Invalid radar mounting calibration')
    from mathutils import Vector
    from .clearance_visual import ensure_radar
    from . import farm_flex, tip_tracking
    yaw_root = scene.objects.get(f'WFRL.Turbine.{tid}.YawRoot')
    if yaw_root is None or yaw_root.parent is None:
        raise ValueError('Missing radar mount for turbine: ' + tid)
    previous = farm_flex.active_for(scene)
    if previous is not None:
        previous_path = farm_flex.saved_package(scene)
        previous_tid = scene.get('wfrl_clearance_turbine', 'T1')
        timeline = _farm_timeline_state(scene)
        frame, subframe = scene.frame_current, scene.frame_subframe
    playback.cancel(scene)
    clear(scene)
    farm_flex.detach(scene)
    try:
        # Detaching restores the rigid tower top before the mount is positioned.
        local_origin = Vector(origin) - yaw_root.parent.location - yaw_root.location
        ensure_radar(scene, tid, local_origin, directions)
    except Exception as error:
        if previous is not None:
            try:
                try:
                    restored = farm_flex.attach(scene, previous_path)
                finally:
                    _restore_farm_timeline(scene, timeline)
                    scene['wfrl_clearance_turbine'] = previous_tid
                restored.visible_turbines = previous.visible_turbines
                _READERS[scene.as_pointer()] = restored.readers[previous_tid]
                scene.frame_set(frame, subframe=subframe)
            except Exception as recovery_error:
                error.add_note(f'Farm replay recovery failed: {recovery_error}')
        raise
    tip_tracking.disable(scene, 'standalone_replay')
    if 'wfrl_farm_flex_path' in scene:
        del scene['wfrl_farm_flex_path']
    runtime.enter_result_replay(scene=scene, restoring=restoring)
    timebase = (scene.get('wfrl_clearance_timebase_fps')
                if scene.get('wfrl_scene_kind') == 'clearance_replay' else None)
    if type(timebase) not in (int, float) or not math.isfinite(timebase) or timebase <= 0:
        timebase = scene.render.fps / scene.render.fps_base
    scene['wfrl_clearance_timebase_fps'] = timebase
    scene['wfrl_scene_kind'] = 'clearance_replay'
    scene['wfrl_clearance_turbine'] = tid
    scene['wfrl_clearance_demo'] = demo
    scene['wfrl_clearance_status'] = 'READY'
    scene.wfrl_clearance_show_config = False
    scene.frame_start = 1
    scene.frame_end = max(2, 1 + math.ceil((reader.end_s-reader.start_s) * timebase))
    _READERS[scene.as_pointer()] = reader
    scene.frame_set(1)
    update(scene)


def update(scene, depsgraph=None):
    if scene.get('wfrl_scene_kind') != 'clearance_replay':
        return
    if reader_for(scene) is not None:
        # The native player clamps dropped frames before evaluating the end.
        # Python frame callbacks alone cannot see a terminal frame it skipped.
        if getattr(scene, 'playback_loop_mode', None) != 'STOP_END_FRAME':
            scene.playback_loop_mode = 'STOP_END_FRAME'
        frame = min(scene.frame_end, max(scene.frame_start, scene.frame_current))
        if frame != scene.frame_current:
            # Native timeline edits must obey the same bounds as the replay slider.
            scene.frame_set(frame)
            return
    try:
        value = sample(scene)
    except (ValueError, TypeError, ArithmeticError) as error:
        try:
            clear(scene, '回放数据未就绪：' + str(error))
        except Exception as cleanup_error:
            error.add_note(f'Replay cleanup failed: {cleanup_error}')
        raise
    if value is None:
        return
    from .clearance_visual import update_beams
    from .radar_feedback import beam_activity
    tid = scene['wfrl_clearance_turbine']
    motion = value['motion']
    prefix = f'WFRL.Turbine.{tid}'
    yaw = scene.objects.get(prefix + '.YawRoot')
    rotor = scene.objects.get(prefix + '.Rotor')
    from . import farm_flex
    readers = (farm_flex.active_for(scene).readers if farm_flex.is_active(scene)
               else {tid: reader_for(scene)})
    for radar_tid, radar_reader in readers.items():
        update_beams(scene, radar_tid, beam_activity(radar_reader, value['time_s']))
    if not farm_flex.is_active(scene):
        if 'nacelle_position_m' in motion:
            from mathutils import Vector
            yaw.location = Vector(motion['nacelle_position_m']) - yaw.parent.location
        yaw.rotation_euler.z = math.radians(motion['yaw_deg'])
        rotor.rotation_euler.x = math.radians(motion['azimuth_deg'])
        for index, pitch in enumerate(motion['pitch_deg'], 1):
            blade = scene.objects.get(prefix + f'.Blade{index}')
            if blade:
                blade.rotation_euler.z = -math.radians(pitch)
    scene['wfrl_clearance_time_s'] = value['time_s']
    if scene.frame_current >= scene.frame_end:
        _queue_finished_playback(scene)


def on_load_pre(_):
    """File loads release parsed packages even when no replay is attached."""
    global _END_REQUEST
    _END_REQUEST = None
    _READERS.clear()
    from . import farm_flex
    farm_flex.clear_package_cache()


def _farm_timeline_state(scene):
    """Retain the saved simulation mapping separately from output playback FPS."""
    fields = ('frame_start', 'frame_end', 'frame_step', 'sync_mode', 'use_preview_range',
              'frame_preview_start', 'frame_preview_end')
    return (scene.render.fps, scene.render.fps_base,
            'wfrl_clearance_timebase_fps' in scene,
            scene.get('wfrl_clearance_timebase_fps'),
            {name: getattr(scene, name) for name in fields})


def _restore_farm_timeline(scene, saved):
    fps, base, has_timebase, timebase, fields = saved
    scene.render.fps, scene.render.fps_base = fps, base
    for name, value in fields.items():
        setattr(scene, name, value)
    if not has_timebase:
        if 'wfrl_clearance_timebase_fps' in scene:
            del scene['wfrl_clearance_timebase_fps']
    elif type(timebase) in (int, float) and math.isfinite(timebase) and timebase > 0:
        scene['wfrl_clearance_timebase_fps'] = timebase


def on_load(_):
    global _END_REQUEST
    _END_REQUEST = None
    _READERS.clear()
    import bpy
    from .blade_root_display import scenes_with_other_shape
    # One scene drives shared turbines. A scene that asks for another shape than they show waits.
    scenes = sorted(bpy.data.scenes, key=lambda scene: scene.get('wfrl_scene_kind') == 'clearance_replay'
                    and bool(scenes_with_other_shape(scene)))
    for scene in scenes:
        if scene.get('wfrl_scene_kind') == 'clearance_replay':
            demo = scene.get('wfrl_clearance_demo', 'normal')
            frame = scene.frame_current
            subframe = scene.frame_subframe
            path = getattr(scene, 'wfrl_clearance_' + demo + '_path', '')
            try:
                if scene.get('wfrl_farm_flex_path'):
                    from . import farm_flex, runtime
                    runtime.enter_result_replay(scene=scene, restoring=True)
                    candidate = farm_flex.saved_package(scene)
                    expected = scene.get('wfrl_farm_manifest_sha256')
                    if expected:
                        import hashlib
                        actual = hashlib.sha256((candidate/'manifest.json').read_bytes()).hexdigest()
                        if actual != expected:
                            raise ValueError('保存场景与结果包不匹配，不能替换模型或数据')
                    # attach initializes the reader to T1. Restore the saved
                    # observation turbine so a T2/T3 camera never shows T1's
                    # cards after reopening the file.
                    turbine = scene.get('wfrl_clearance_turbine', 'T1')
                    timeline = _farm_timeline_state(scene)
                    try:
                        preview = farm_flex.attach(scene, candidate)
                    finally:
                        _restore_farm_timeline(scene, timeline)
                    if turbine in preview.readers:
                        scene['wfrl_clearance_turbine'] = turbine
                        _READERS[scene.as_pointer()] = preview.readers[turbine]
                    scene.frame_set(frame, subframe=subframe)
                    continue
                load(scene, bpy.path.abspath(path), demo, restoring=True)
                scene.frame_set(frame, subframe=subframe)
            except (ValueError, OSError, ImportError, KeyError, TypeError, ReferenceError, RuntimeError) as exc:
                clear(scene, '回放数据未就绪：' + str(exc))


def on_history_pre(_):
    """Release replay references before native undo/redo replaces Blender IDs."""
    from . import farm_flex, playback, tip_tracking, native_camera_views
    global _END_REQUEST
    _END_REQUEST = None
    native_camera_views.on_history_pre(_)
    owner = playback.owner_scene()
    if owner is not None and reader_for(owner) is not None:
        playback.cancel(owner)
    farm_flex.detach(restore=False)
    tip_tracking.on_load_pre(_)
    _READERS.clear()


def on_history_post(_):
    """Restore saved replay identity and clock after native undo/redo."""
    import bpy
    from . import farm_flex, native_camera_views
    native_camera_views.on_history_post(_)
    states = [(scene, scene.render.fps, scene.render.fps_base, scene.sync_mode,
               scene.use_preview_range, scene.frame_start, scene.frame_end,
               scene.frame_current, scene.frame_subframe,
               {i for i, tid in enumerate(('T1', 'T2', 'T3'))
                if (obj := scene.objects.get(f'WFRL.Turbine.{tid}.Tower')) is not None
                and not obj.hide_render}) for scene in bpy.data.scenes
              if scene.get('wfrl_scene_kind') == 'clearance_replay']
    on_load(_)
    for scene, fps, base, sync, preview, start, end, frame, subframe, visible in states:
        scene.render.fps, scene.render.fps_base = fps, base
        scene.sync_mode, scene.use_preview_range = sync, preview
        scene.frame_start, scene.frame_end = start, end
        active = farm_flex.active_for(scene)
        if active is not None:
            active.visible_turbines = visible
            active.cache.clear()
        scene.frame_set(frame, subframe=subframe)


_HANDLERS = (('frame_change_post', update), ('load_pre', on_load_pre), ('load_post', on_load),
             ('undo_pre', on_history_pre), ('redo_pre', on_history_pre),
             ('undo_post', on_history_post), ('redo_post', on_history_post))


def register():
    import bpy
    from bpy.app.handlers import persistent
    for name, callback in _HANDLERS:
        handlers = getattr(bpy.app.handlers, name)
        persistent(callback)
        if callback not in handlers:
            handlers.append(callback)
    from . import tip_tracking
    tip_tracking.register()


def unregister():
    import bpy
    import sys
    global _END_REQUEST
    _END_REQUEST = None
    errors = []
    def attempt(callback):
        try:
            callback()
        except Exception as exc:
            errors.append(exc)
    from . import radar_feedback
    attempt(radar_feedback.unregister)
    farm = sys.modules.get(__package__ + '.farm_flex')
    if farm is not None:
        attempt(farm.clear_package_cache)
        attempt(farm.detach)
    from . import tip_tracking
    attempt(tip_tracking.unregister)
    _READERS.clear()
    if bpy.app.timers.is_registered(_stop_finished_playback):
        attempt(lambda: bpy.app.timers.unregister(_stop_finished_playback))
    for name, callback in _HANDLERS:
        handlers = getattr(bpy.app.handlers, name)
        if callback in handlers:
            handlers.remove(callback)
    if errors:
        raise RuntimeError('Clearance replay cleanup failed: ' + '; '.join(map(str, errors)))
