"""Render the T1 Down synthetic view to MP4 or a PNG sequence with EEVEE (GPU).

The scene renders with Blender's own animation render, so every frame passes
through the ``frame_change_pre`` handler of :mod:`scene`. MP4 goes to a temporary
prefix and is moved to the chosen path when the render completes. A JSON
sidecar next to the output records the schedule, the imaging settings and the
per-frame blade state in output pixels.
"""
import glob
import json
import os
import shutil
import tempfile

import bpy

from . import plan as planning
from . import scene as synth
from . import shapes

SIDECAR_SCHEMA = 'wfrl.down_synth.export.v1'
_JOB = {}


def busy():
    return bool(_JOB)


def job_status():
    return dict(_JOB)


def frame_records(plan, width, height):
    """Per-frame blade state; tip coordinates in output pixels (x right, y down)."""
    records = []
    for frame in range(1, plan['frames'] + 1):
        time_s = planning.frame_time(plan, frame)
        state = planning.state_at(plan, time_s)
        record = dict(frame=frame, time_s=round(time_s, 6), visible=state['visible'])
        if state['visible']:
            record.update(pass_index=state['pass_index'], level=round(state['level'], 4),
                          progress=round(state['progress'], 4), rpm=state['rpm'],
                          tip_px=[round(state['tip_u'] * height, 2), round(state['tip_v'] * height, 2)])
        records.append(record)
    del width
    return records


def _settings_dict(settings):
    names = ('preset', 'gain', 'contrast', 'saturation', 'tint', 'fog', 'fog_color', 'rain', 'rain_angle_deg',
             'snow', 'lens_drops', 'noise', 'blur_px', 'vignette', 'motion_blur', 'shutter', 'weather_seed',
             'texture_seed', 'background_image', 'show_tower', 'stamp', 'stamp_start', 'camera_label')
    out = {}
    for name in names:
        value = getattr(settings, name)
        out[name] = list(value) if hasattr(value, '__len__') and not isinstance(value, str) else value
    return out


def sidecar(scene, output, fmt):
    plan = synth.current_plan(scene)
    render = scene.render
    width = render.resolution_x * render.resolution_percentage // 100
    height = render.resolution_y * render.resolution_percentage // 100
    return dict(
        schema=SIDECAR_SCHEMA, output=os.path.basename(output), format=fmt,
        resolution=[width, height], fps=plan['fps'], frames=plan['frames'],
        engine=render.engine, renderer=_gpu_renderer(),
        note='合成示意画面：叶片形态取自 T1 Down 参考图轮廓并按挠度等级插值，与风机几何、相机参数和物理规律无关。',
        coordinates='tip_px 为叶尖在输出画面中的像素坐标，x 向右、y 向下，原点在左上角',
        levels=list(shapes.LEVELS), plan=plan, imaging=_settings_dict(scene.wfrl_synth),
        frames_state=frame_records(plan, width, height))


def _gpu_renderer():
    try:
        from ..manual_down_render import gpu_renderer
        return gpu_renderer()
    except Exception:
        return 'unknown'


def _configure(scene, fmt, temp_dir, percentage):
    render = scene.render
    render.resolution_percentage = percentage
    render.use_compositing = render.use_sequencer = render.use_multiview = False
    render.use_border = render.use_crop_to_border = False
    render.pixel_aspect_x = render.pixel_aspect_y = 1
    render.engine = 'BLENDER_EEVEE'
    scene.frame_step = 1
    settings = render.image_settings
    if fmt == 'MP4':
        settings.media_type = 'VIDEO'
        settings.file_format = 'FFMPEG'
        settings.color_mode = 'RGB'
        render.ffmpeg.format = 'MPEG4'
        render.ffmpeg.codec = 'H264'
        render.ffmpeg.constant_rate_factor = 'HIGH'
        render.ffmpeg.ffmpeg_preset = 'GOOD'
        render.ffmpeg.gopsize = render.fps
        render.ffmpeg.audio_codec = 'NONE'
        render.filepath = os.path.join(temp_dir, 'synth_')
    else:
        settings.media_type = 'IMAGE'
        settings.file_format = 'PNG'
        settings.color_mode = 'RGB'
        settings.color_depth = '8'
        render.filepath = os.path.join(temp_dir, 'frame_')
    render.use_file_extension = True
    render.use_overwrite = True
    # The per-pixel sensor noise follows the output pixel grid.
    synth.set_noise_grid(scene, render.resolution_x * percentage / 100, render.resolution_y * percentage / 100)


def _finish_outputs(job):
    temp, output, fmt = job['temp'], job['output'], job['format']
    if fmt == 'MP4':
        found = sorted(glob.glob(os.path.join(temp, 'synth_*')))
        if not found:
            raise RuntimeError('渲染结束但没有找到视频文件')
        if os.path.exists(output):
            os.remove(output)
        shutil.move(found[-1], output)
    else:
        frames = sorted(glob.glob(os.path.join(temp, 'frame_*.png')))
        if not frames:
            raise RuntimeError('渲染结束但没有找到 PNG 帧')
        os.makedirs(output, exist_ok=True)
        for path in glob.glob(os.path.join(output, 'frame_*.png')):
            os.remove(path)
        for path in frames:
            shutil.move(path, os.path.join(output, os.path.basename(path)))
    path = job['sidecar_path']
    with open(path, 'w', encoding='utf-8') as handle:
        json.dump(job['sidecar'], handle, ensure_ascii=False, indent=1)


def _restore(job):
    scene = job.get('scene')
    try:
        render = scene.render
        render.filepath, render.resolution_percentage = job['saved_filepath'], job['saved_percentage']
    except (ReferenceError, AttributeError):
        pass
    shutil.rmtree(job.get('temp', ''), ignore_errors=True)


def _remove_handlers():
    for handlers, function in ((bpy.app.handlers.render_complete, _on_complete),
                               (bpy.app.handlers.render_cancel, _on_cancel)):
        if function in handlers:
            handlers.remove(function)


def _end(message, ok):
    job = dict(_JOB)
    _JOB.clear()
    _remove_handlers()
    _restore(job)
    scene = job.get('scene')
    try:
        scene['wfrl_down_synth_export'] = message
        scene['wfrl_down_synth_export_ok'] = ok
    except (ReferenceError, TypeError, AttributeError):
        pass
    return job


@bpy.app.handlers.persistent
def _on_complete(scene, *args):
    job = _JOB
    if not job or scene != job.get('scene'):
        return
    try:
        _finish_outputs(job)
    except (OSError, RuntimeError) as exc:
        _end(f'导出失败：{exc}', False)
        return
    _end(f'已导出：{job["output"]}', True)


@bpy.app.handlers.persistent
def _on_cancel(scene, *args):
    if _JOB and scene == _JOB.get('scene'):
        _end('导出已取消', False)


def output_paths(filepath, fmt):
    root, ext = os.path.splitext(bpy.path.abspath(filepath))
    if fmt == 'MP4':
        output = root + '.mp4'
    else:
        output = (root if ext.lower() not in ('.png', '.mp4') else root) + '_frames'
    return output, root + '.json'


def start(context, scene, filepath, fmt='MP4', percentage=100, blocking=None):
    """Render the whole schedule; returns ``(ok, message)``."""
    if _JOB:
        return False, '已有 Down 仿真画面导出在进行'
    ok, message = synth.validate(scene)
    if not ok:
        return False, message
    if synth.rebuild_plan(scene) is None:
        return False, scene.get('wfrl_down_synth_error', '叶片序列无效')
    output, sidecar_path = output_paths(filepath, fmt)
    os.makedirs(os.path.dirname(output) or '.', exist_ok=True)
    temp = tempfile.mkdtemp(prefix='wfrl_down_synth_')
    _JOB.update(scene=scene, output=output, sidecar_path=sidecar_path, format=fmt, temp=temp,
                saved_filepath=scene.render.filepath, saved_percentage=scene.render.resolution_percentage)
    try:
        _configure(scene, fmt, temp, percentage)
        synth.apply_look(scene)
        _JOB['sidecar'] = sidecar(scene, output, fmt)
    except (RuntimeError, ValueError, KeyError, AttributeError) as exc:
        _end(f'导出准备失败：{exc}', False)
        return False, f'导出准备失败：{exc}'
    blocking = bpy.app.background if blocking is None else blocking
    if blocking:
        try:
            # The render reads the current frame from the context scene.
            with bpy.context.temp_override(scene=scene):
                bpy.ops.render.render(animation=True, scene=scene.name)
            _finish_outputs(_JOB)
        except (RuntimeError, OSError) as exc:
            _end(f'导出失败：{exc}', False)
            return False, f'导出失败：{exc}'
        _end(f'已导出：{output}', True)
        return True, output
    bpy.app.handlers.render_complete.append(_on_complete)
    bpy.app.handlers.render_cancel.append(_on_cancel)
    window = context.window
    try:
        with context.temp_override(window=window, scene=scene):
            result = bpy.ops.render.render('INVOKE_DEFAULT', animation=True, scene=scene.name)
    except RuntimeError as exc:
        _end(f'无法启动渲染：{exc}', False)
        return False, f'无法启动渲染：{exc}'
    if 'CANCELLED' in result:
        _end('无法启动渲染', False)
        return False, '无法启动渲染'
    scene['wfrl_down_synth_export'] = f'正在渲染 {scene.frame_end} 帧…'
    return True, output


def unregister():
    _remove_handlers()
    if _JOB:
        _end('扩展已卸载，导出中止', False)
