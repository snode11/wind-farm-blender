"""Record a series of setting snapshots and render them as one continuous clip.

While recording, a timer compares the current settings every 0.5 s; a snapshot
is committed when the settings differ from the last snapshot and have stayed
unchanged for 2 s, so dragging a slider records only its final value. The
state at the start is the first snapshot. Snapshots hold every setting of the
scene (blade schedule, look, lights, blade brightness, backgrounds and text)
except the export format and size.

The export turns each snapshot into one segment of ``PASSES_PER_SNAPSHOT``
passes. Segment plans are joined end to end (:func:`plan.concat_plans`) and
each segment carries its snapshot. The joined plan renders in one synchronous
animation render straight to MP4 (or PNG when chosen), like the normal export;
the frame handler applies the settings of a segment on its first whole frame.
Every segment starts and ends with the blade out of view, so settings and
backgrounds change only between passes. The frame rate of the first snapshot
applies to the whole clip; render-level settings (pixel blur, motion blur and
shutter) are read by Blender when the render starts and therefore follow the
first snapshot.
"""
import json
import os
import tempfile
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
_EXCLUDED = ('export_format', 'export_scale')
_RECORDING = {}     # scene name -> dict(pending, since)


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


def is_recording(scene):
    return scene is not None and scene.name in _RECORDING


def _commit(scene, snapshot):
    items = snapshots(scene)
    if items and items[-1] == snapshot:
        return False
    items.append(snapshot)
    _store(scene, items)
    return True


def _poll():
    now = time.monotonic()
    for name, state in list(_RECORDING.items()):
        scene = bpy.data.scenes.get(name)
        if scene is None or not synth.is_synth(scene):
            _RECORDING.pop(name, None)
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
    snapshot = snapshot_of(scene.wfrl_synth)
    _store(scene, [snapshot])
    _RECORDING[scene.name] = dict(pending=snapshot, since=time.monotonic())
    scene[STATUS_KEY] = ''
    if not bpy.app.timers.is_registered(_poll):
        bpy.app.timers.register(_poll, first_interval=_POLL_S)


def stop_recording(scene):
    _RECORDING.pop(scene.name, None)
    _commit(scene, snapshot_of(scene.wfrl_synth))
    count = snapshot_count(scene)
    scene[STATUS_KEY] = f'已记录 {count} 条设置，导出共 {count * PASSES_PER_SNAPSHOT} 次划过'


def stop_all():
    _RECORDING.clear()
    if bpy.app.timers.is_registered(_poll):
        bpy.app.timers.unregister(_poll)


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
        segment['settings'] = snapshot
    return joined


# ----------------------------------------------------------------------------- export

def export_recording(context, scene, filepath, fmt='MP4', size='100', passes=PASSES_PER_SNAPSHOT):
    """Render every snapshot as a segment of ``passes`` passes into one clip; returns ``(ok, message)``."""
    if export.busy():
        return False, '已有 Down 仿真画面导出在进行'
    if is_recording(scene):
        return False, '请先停止记录'
    ok, message = synth.validate(scene)
    if not ok:
        return False, message
    items = snapshots(scene)
    if not items:
        return False, '没有已记录的设置'
    if str(size) not in export.EXPORT_SIZES:
        return False, f'不支持的导出尺寸：{size}'
    size = export.EXPORT_SIZES[str(size)]
    try:
        joined = build_plan(scene, items, passes)
    except ValueError as exc:
        return False, str(exc)
    settings = scene.wfrl_synth
    saved = synth.settings_dict(settings)
    saved_plan = scene.get(synth.PLAN_KEY)
    output, sidecar_path = export.output_paths(filepath, fmt)
    os.makedirs(os.path.dirname(output) or '.', exist_ok=True)
    temp = tempfile.mkdtemp(prefix='wfrl_down_synth_')
    render = scene.render
    export._JOB.update(scene=scene, output=output, sidecar_path=sidecar_path, format=fmt, temp=temp,
                       saved_filepath=render.filepath, saved_percentage=render.resolution_percentage,
                       saved_size=(render.resolution_x, render.resolution_y))
    try:
        export._configure(scene, fmt, temp, size)
        # Load every background of every segment before the render, so switching only reassigns images,
        # and record the imaging settings of each segment for the sidecar.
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
        export._JOB['sidecar'] = dict(
            schema=SIDECAR_SCHEMA, output=os.path.basename(output), format=fmt, resolution=list(size),
            fps=joined['fps'], frames=joined['frames'], engine=render.engine,
            renderer=export._gpu_renderer(),
            note='合成示意画面：按记录的设置分段，一次渲染输出；每段在叶片不在画面时切换设置与背景。'
                 '像素模糊、运动模糊与快门在渲染开始时读取，整段沿用第一条记录。',
            coordinates='tip_px 为叶尖在输出画面中的像素坐标，x 向右、y 向下，原点在左上角',
            frame_aspect=aspect, frame_px_per_height=scale, frame_offset_y_px=offset,
            passes_per_snapshot=int(passes), plan={k: v for k, v in joined.items() if k != 'segments'},
            segments=segments, frames_state=export.frame_records(joined, *size, aspect))
    except (RuntimeError, OSError, ValueError, KeyError, AttributeError) as exc:
        _restore(scene, saved, saved_plan)
        export._end(f'导出准备失败：{exc}', False)
        return False, f'导出准备失败：{exc}'
    window_manager = context.window_manager
    if window_manager is not None and not bpy.app.background:
        window_manager.progress_begin(0, joined['frames'])
        export._JOB['progress'] = True
    bpy.app.handlers.render_post.append(export._on_render_post)
    try:
        with context.temp_override(scene=scene):
            result = bpy.ops.render.render(animation=True, scene=scene.name)
        if 'FINISHED' not in result:
            raise RuntimeError('Blender 未能完成渲染')
        export._finish_outputs(export._JOB)
    except (RuntimeError, OSError) as exc:
        _restore(scene, saved, saved_plan)
        export._end(f'导出失败：{exc}', False)
        return False, f'导出失败：{exc}'
    _restore(scene, saved, saved_plan)
    export._end(f'已导出：{output}（{len(items)} 段，{joined["frames"]} 帧）', True)
    return True, output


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
    bl_description = f'按记录的设置逐段渲染为一段视频，每条设置 {PASSES_PER_SNAPSHOT} 次划过'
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
                                       settings.export_scale)
        self.report({'INFO'} if ok else {'ERROR'}, message)
        return {'FINISHED'} if ok else {'CANCELLED'}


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
