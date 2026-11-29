"""Record a series of setting snapshots and render them as one continuous clip.

While recording, a timer compares the current settings every 0.5 s; a snapshot
is committed when the settings differ from the last snapshot and have stayed
unchanged for 2 s, so dragging a slider records only its final value. The
state at the start is the first snapshot. Snapshots hold every setting of the
scene (blade schedule, look, lights, blade brightness, backgrounds and text)
except the export format, size and number of passes per snapshot.

The export turns each snapshot into one segment with the selected number of
passes. Segment plans are joined end to end (:func:`plan.concat_plans`) and
each segment carries its snapshot. The joined plan renders in one synchronous
animation render straight to MP4 (or PNG when chosen), like the normal export;
the frame handler applies the settings of a segment on its first whole frame.
Every segment starts and ends with the blade out of view, so settings and
backgrounds change only between passes. The frame rate of the first snapshot
applies to the whole clip. Blender also takes motion blur and shutter from the first snapshot.
"""
import json
import os
import time

import bpy
from bpy.props import StringProperty
from bpy_extras.io_utils import ExportHelper

from . import export
from . import plan as planning
from . import scene as synth

PASSES_PER_SNAPSHOT = 3
SNAPSHOTS_KEY = 'wfrl_down_synth_snapshots'
STATUS_KEY = 'wfrl_down_synth_record_status'
SIDECAR_SCHEMA = 'wfrl.down_synth.recording.v1'
_DEBOUNCE_S = 2.0
_POLL_S = .5
# Not part of a snapshot: output choices.
_EXCLUDED = ('export_format', 'export_scale', 'record_passes')
_RENDER_LEVEL_LABELS = (('fps', '帧率'), ('motion_blur', '运动模糊'), ('shutter', '快门'))
_RECORDING = {}     # Scene.session_uid -> dict(pending, since)


def snapshot_of(settings):
    return synth.settings_dict(settings, exclude=_EXCLUDED)


def snapshots(scene):
    try:
        return json.loads(scene.get(SNAPSHOTS_KEY) or '[]')
    except (TypeError, ValueError):
        return []


def _store(scene, items):
    scene[SNAPSHOTS_KEY] = json.dumps(items, ensure_ascii=False)


def snapshot_count(scene):
    return len(snapshots(scene))


def _different_render_settings(items):
    if len(items) < 2:
        return []
    first = items[0]
    return [label for key, label in _RENDER_LEVEL_LABELS
            if key in first and any(key in item and item[key] != first[key] for item in items[1:])]


def render_level_differences(scene) -> list[str]:
    """Names of clip-wide settings recorded with different values from the first snapshot."""
    return _different_render_settings(snapshots(scene))


def is_recording(scene):
    return scene is not None and scene.session_uid in _RECORDING


def _commit(scene, snapshot):
    if not is_recording(scene):
        return False
    items = snapshots(scene)
    if items and items[-1] == snapshot:
        return False
    items.append(snapshot)
    _store(scene, items)
    return True


def _poll():
    now = time.monotonic()
    scenes = {scene.session_uid: scene for scene in bpy.data.scenes}
    for uid, state in list(_RECORDING.items()):
        scene = scenes.get(uid)
        if scene is None or not synth.is_synth(scene):
            del _RECORDING[uid]
            continue
        if export.busy():
            continue
        current = snapshot_of(scene.wfrl_synth)
        if current != state['pending']:
            state['pending'], state['since'] = current, now
        elif now - state['since'] >= _DEBOUNCE_S and _commit(scene, current):
            _tag_redraw()
    return _POLL_S if _RECORDING else None


def _tag_redraw():
    for window in getattr(bpy.context.window_manager, 'windows', ()):
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


def start_recording(scene):
    if is_recording(scene):
        return
    snapshot = snapshot_of(scene.wfrl_synth)
    _store(scene, [snapshot])
    _RECORDING[scene.session_uid] = dict(pending=snapshot, since=time.monotonic())
    scene[STATUS_KEY] = ''
    if not bpy.app.timers.is_registered(_poll):
        bpy.app.timers.register(_poll, first_interval=_POLL_S)


def stop_recording(scene):
    if not is_recording(scene):
        return
    settings = scene.wfrl_synth
    _commit(scene, snapshot_of(settings))
    del _RECORDING[scene.session_uid]
    count = snapshot_count(scene)
    passes = getattr(settings, 'record_passes', PASSES_PER_SNAPSHOT)
    scene[STATUS_KEY] = f'已记录 {count} 条设置，导出共 {count * passes} 次划过'


def stop_all():
    _RECORDING.clear()
    if bpy.app.timers.is_registered(_poll):
        bpy.app.timers.unregister(_poll)


@bpy.app.handlers.persistent
def _on_load_pre(*args):
    stop_all()


def register():
    handlers = bpy.app.handlers.load_pre
    if _on_load_pre not in handlers:
        handlers.append(_on_load_pre)


def unregister():
    stop_all()
    handlers = bpy.app.handlers.load_pre
    if _on_load_pre in handlers:
        handlers.remove(_on_load_pre)


# ----------------------------------------------------------------------------- plan

def build_plan(scene, items, passes=PASSES_PER_SNAPSHOT):
    """Joined plan of the snapshots, each with ``passes`` passes; restores the current settings."""
    settings = scene.wfrl_synth
    saved = synth.settings_dict(settings)
    aspect = synth.aspect_of(scene)
    plans = []
    try:
        for index, snapshot in enumerate(items):
            synth.apply_settings(settings, snapshot)
            config = synth.config_from(settings, aspect)
            config.length_mode, config.passes = 'PASSES', int(passes)
            if plans:
                config.fps = plans[0]['fps']
            try:
                plans.append(planning.build_plan(config))
            except ValueError as exc:
                raise ValueError(f'第 {index + 1} 条设置：{exc}') from exc
    finally:
        synth.apply_settings(settings, saved)
    joined = planning.concat_plans(plans)
    for segment, snapshot in zip(joined['segments'], items):
        segment['settings'] = dict(rolling_shutter_ms=0.0) | snapshot
    return joined


# ----------------------------------------------------------------------------- export

def _prepare_recording(scene, joined, job, size, passes):
    settings = scene.wfrl_synth
    render = scene.render
    export._configure(scene, job['format'], job['temp'], size)
    # Preload each segment's backgrounds and capture its imaging settings for the sidecar.
    segments = []
    for segment in joined['segments']:
        synth.apply_settings(settings, segment['settings'])
        synth.prepare_backgrounds(scene)
        info = {key: value for key, value in segment.items() if key != 'settings'}
        segments.append(dict(info, imaging=export._settings_dict(settings),
                             backgrounds=[synth.background_info(item) for item in settings.backgrounds],
                             background_mode=settings.background_mode, settings=segment['settings']))
    synth.apply_settings(settings, joined['segments'][0]['settings'])
    scene[synth.PLAN_KEY] = json.dumps(joined, ensure_ascii=False)
    scene.pop(synth.SEGMENT_KEY, None)
    render.fps, render.fps_base = joined['fps'], 1.0
    scene.frame_start, scene.frame_end = 1, joined['frames']
    scene.frame_set(1)
    synth.apply_look(scene)
    aspect = synth.aspect_of(scene)
    scale, offset = export.frame_mapping(aspect, *size)
    job['sidecar'] = dict(
        schema=SIDECAR_SCHEMA, output=os.path.basename(job['output']), format=job['format'], resolution=list(size),
        fps=joined['fps'], frames=joined['frames'], engine=render.engine,
        renderer=export._gpu_renderer(),
        note='合成示意画面：按记录的设置分段，一次渲染输出；每段在叶片不在画面时切换设置与背景。'
             '帧率、运动模糊与快门整段沿用第一条记录。',
        coordinates=export.COORDINATES, rolling_shutter=export.geometry.READOUT_CONVENTION,
        frame_aspect=aspect, frame_px_per_height=scale, frame_offset_y_px=offset,
        passes_per_snapshot=int(passes), plan={k: v for k, v in joined.items() if k != 'segments'},
        segments=segments, frames_state=export.frame_records(joined, *size, aspect))


def export_recording(context, scene, filepath, fmt='MP4', size='100', passes=PASSES_PER_SNAPSHOT):
    """Render every snapshot as a segment of the requested length and return (ok, message)."""
    if export.busy():
        return False, '已有 Down 仿真画面导出在进行'
    if is_recording(scene):
        return False, '请先停止记录'
    try:
        ok, message = synth.validate(scene)
        if not ok:
            return False, message
        items = snapshots(scene)
        if not items:
            return False, '没有已记录的设置'
        if str(size) not in export.EXPORT_SIZES:
            return False, f'不支持的导出尺寸：{size}'
        joined = build_plan(scene, items, passes)
        saved = synth.settings_dict(scene.wfrl_synth)
        saved_plan = scene.get(synth.PLAN_KEY)
        summary = f'（{len(items)} 段，{joined["frames"]} 帧）'
        with export._job(scene, filepath, fmt, summary) as job:
            try:
                _prepare_recording(scene, joined, job, export.EXPORT_SIZES[str(size)], passes)
                export._render(context, scene)
            finally:
                _restore(scene, saved, saved_plan)
            return True, job['output']
    except Exception as exc:
        return False, f'导出失败：{exc}'


def _restore(scene, saved, saved_plan):
    settings = scene.wfrl_synth
    scene.pop(synth.SEGMENT_KEY, None)
    synth.apply_settings(settings, saved)
    if saved_plan:
        scene[synth.PLAN_KEY] = saved_plan
    synth.rebuild_plan(scene)
    try:
        synth.generate_ground(scene)
    except ValueError:
        pass
    synth.apply_look(scene)


# ----------------------------------------------------------------------------- operators

class WFRL_OT_SynthRecordStart(bpy.types.Operator):
    bl_idname = 'wfrl.down_synth_record_start'
    bl_label = '开始记录'
    bl_description = '记录当前设置，之后每次设置改变并稳定 2 秒再记一条'
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        scene = context.scene
        return synth.is_synth(scene) and not export.busy() and not is_recording(scene)

    def execute(self, context):
        start_recording(context.scene)
        return {'FINISHED'}


class WFRL_OT_SynthRecordStop(bpy.types.Operator):
    bl_idname = 'wfrl.down_synth_record_stop'
    bl_label = '结束记录'
    bl_description = '停止记录；当前设置与最后一条不同时补记一条'
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        return is_recording(context.scene)

    def execute(self, context):
        stop_recording(context.scene)
        return {'FINISHED'}


class WFRL_OT_SynthRecordExport(bpy.types.Operator, ExportHelper):
    bl_idname = 'wfrl.down_synth_record_export'
    bl_label = '导出录制内容'
    bl_description = '按指定的每条快照划过次数，将记录的设置逐段导出'
    bl_options = {'REGISTER'}
    filename_ext = '.mp4'
    filter_glob: StringProperty(default='*.mp4', options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        scene = context.scene
        return synth.is_synth(scene) and not export.busy() and not is_recording(scene) and \
            snapshot_count(scene) > 0

    def invoke(self, context, event):
        if not self.filepath:
            folder = bpy.path.abspath('//') if bpy.data.filepath else os.path.expanduser('~')
            self.filepath = os.path.join(folder, 'T1_Down_录制.mp4')
        return ExportHelper.invoke(self, context, event)

    def execute(self, context):
        scene = context.scene
        settings = scene.wfrl_synth
        ok, message = export_recording(context, scene, self.filepath, settings.export_format,
                                       settings.export_scale, getattr(settings, 'record_passes', PASSES_PER_SNAPSHOT))
        if not ok:
            self.report({'ERROR'}, message)
            return {'CANCELLED'}
        differences = render_level_differences(scene)
        if differences:
            self.report({'WARNING'}, f'已导出至 {message}。{"、".join(differences)}在快照间有差异，整段沿用第一条记录。')
        else:
            self.report({'INFO'}, message)
        return {'FINISHED'}


class WFRL_OT_SynthRecordClear(bpy.types.Operator):
    bl_idname = 'wfrl.down_synth_record_clear'
    bl_label = '清除记录'
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        scene = context.scene
        return synth.is_synth(scene) and not is_recording(scene) and snapshot_count(scene) > 0

    def execute(self, context):
        scene = context.scene
        scene.pop(SNAPSHOTS_KEY, None)
        scene.pop(STATUS_KEY, None)
        return {'FINISHED'}


CLASSES = (WFRL_OT_SynthRecordStart, WFRL_OT_SynthRecordStop, WFRL_OT_SynthRecordExport,
           WFRL_OT_SynthRecordClear)
