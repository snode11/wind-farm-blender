"""Render the T1 Down synthetic view to MP4 or a PNG sequence with EEVEE (GPU).

The scene renders with Blender's own animation render, called synchronously
without a render window (the interface waits until the last frame), so every
frame passes through the ``frame_change_pre`` handler of :mod:`scene`. The
window manager progress shows the rendered frame count. MP4 goes to a temporary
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
# Output sizes; the frame width always spans the whole synthetic frame.
EXPORT_SIZES = {'100': (2688, 1520), '720': (1280, 720), '50': (1344, 760)}
_JOB = {}


def busy():
    return bool(_JOB)


def job_status():
    return dict(_JOB)


def frame_mapping(aspect, width, height):
    """Output pixels per frame height and the vertical offset of the frame centre line."""
    scale = width / aspect
    return scale, height / 2 - scale / 2


def frame_records(plan, width, height, aspect):
    """Per-frame blade state; tip coordinates in output pixels (x right, y down)."""
    scale, offset = frame_mapping(aspect, width, height)
    records = []
    for frame in range(1, plan['frames'] + 1):
        time_s = planning.frame_time(plan, frame)
        state = planning.state_at(plan, time_s)
        record = dict(frame=frame, time_s=round(time_s, 6), visible=state['visible'])
        if state['visible']:
            record.update(pass_index=state['pass_index'], level=round(state['level'], 4),
                          tip_sway=round(state['tip_sway'], 6), climb_px=round(state['climb'] * scale, 2),
                          progress=round(state['progress'], 4), rpm=state['rpm'],
                          tip_px=[round(state['tip_u'] * scale, 2), round(state['tip_v'] * scale + offset, 2)])
        records.append(record)
    return records


def _settings_dict(settings):
    names = ('preset', 'gain', 'contrast', 'saturation', 'tint', 'fog', 'fog_color', 'rain', 'rain_angle_deg',
             'snow', 'lens_drops', 'noise', 'blur_px', 'vignette', 'motion_blur', 'shutter', 'weather_seed',
             'blade_gain', 'background_mode', 'background_index', 'background_passes', 'background_seed',
             'stamp', 'stamp_start', 'camera_label',
             'fill_light', 'fill_x', 'fill_y', 'fill_width', 'fill_height', 'fill_angle_deg', 'fill_softness',
             'fill_intensity', 'blade_light', 'tower_light', 'shadow_strength', 'shadow_offset')

    def plain(value):
        return list(value) if hasattr(value, '__len__') and not isinstance(value, str) else value

    out = {name: plain(getattr(settings, name)) for name in names}
    out['backgrounds'] = [synth.background_info(item) for item in settings.backgrounds]
    out['spots'] = [{name: plain(getattr(spot, name)) for name in
                     ('enabled', 'x', 'y', 'size', 'angle_deg', 'intensity', 'core', 'halo')}
                    for spot in settings.spots]
    return out


def sidecar(scene, output, fmt):
    plan = synth.current_plan(scene)
    render = scene.render
    width = render.resolution_x * render.resolution_percentage // 100
    height = render.resolution_y * render.resolution_percentage // 100
    aspect = synth.aspect_of(scene)
    scale, offset = frame_mapping(aspect, width, height)
    return dict(
        schema=SIDECAR_SCHEMA, output=os.path.basename(output), format=fmt,
        resolution=[width, height], fps=plan['fps'], frames=plan['frames'],
        engine=render.engine, renderer=_gpu_renderer(),
        note='合成示意画面：叶片形态取自 T1 Down 参考图轮廓并按挠度等级插值，与风机几何、相机参数和物理规律无关。',
        coordinates='tip_px 为叶尖在输出画面中的像素坐标，x 向右、y 向下，原点在左上角；'
                    '输出宽度对应整幅合成画面宽度，宽高比不同时上下等量裁切或留边',
        frame_aspect=aspect, frame_px_per_height=scale, frame_offset_y_px=offset,
        levels=list(shapes.LEVELS), plan=plan, imaging=_settings_dict(scene.wfrl_synth),
        frames_state=frame_records(plan, width, height, aspect))


def _gpu_renderer():
    try:
        from ..manual_down_render import gpu_renderer
        return gpu_renderer()
    except Exception:
        return 'unknown'


def _configure(scene, fmt, temp_dir, size):
    render = scene.render
    render.resolution_x, render.resolution_y = size
    render.resolution_percentage = 100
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
    synth.set_noise_grid(scene, *size)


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
        render.resolution_x, render.resolution_y = job['saved_size']
        synth.set_noise_grid(scene, *job['saved_size'])
    except (ReferenceError, AttributeError):
        pass
    shutil.rmtree(job.get('temp', ''), ignore_errors=True)


@bpy.app.handlers.persistent
def _on_render_post(scene, *args):
    if _JOB and scene == _JOB.get('scene'):
        _JOB['rendered'] = _JOB.get('rendered', 0) + 1
        window_manager = bpy.context.window_manager
        if window_manager is not None:
            window_manager.progress_update(_JOB['rendered'])


def _remove_handlers():
    if _on_render_post in bpy.app.handlers.render_post:
        bpy.app.handlers.render_post.remove(_on_render_post)


def _end(message, ok):
    job = dict(_JOB)
    _JOB.clear()
    _remove_handlers()
    if job.get('progress'):
        bpy.context.window_manager.progress_end()
    _restore(job)
    scene = job.get('scene')
    try:
        scene['wfrl_down_synth_export'] = message
        scene['wfrl_down_synth_export_ok'] = ok
    except (ReferenceError, TypeError, AttributeError):
        pass
    return job


def output_paths(filepath, fmt):
    root, ext = os.path.splitext(bpy.path.abspath(filepath))
    if fmt == 'MP4':
        output = root + '.mp4'
    else:
        output = (root if ext.lower() not in ('.png', '.mp4') else root) + '_frames'
    return output, root + '.json'


def start(context, scene, filepath, fmt='MP4', size='100'):
    """Render the whole schedule at an :data:`EXPORT_SIZES` key and wait; returns ``(ok, message)``.

    The render is synchronous and opens no render window, as the interactive
    render window path can crash EEVEE in Blender 5.2 mid-animation.
    """
    if _JOB:
        return False, '已有 Down 仿真画面导出在进行'
    ok, message = synth.validate(scene)
    if not ok:
        return False, message
    if synth.rebuild_plan(scene) is None:
        return False, scene.get('wfrl_down_synth_error', '叶片序列无效')
    if str(size) not in EXPORT_SIZES:
        return False, f'不支持的导出尺寸：{size}'
    size = EXPORT_SIZES[str(size)]
    output, sidecar_path = output_paths(filepath, fmt)
    os.makedirs(os.path.dirname(output) or '.', exist_ok=True)
    temp = tempfile.mkdtemp(prefix='wfrl_down_synth_')
    _JOB.update(scene=scene, output=output, sidecar_path=sidecar_path, format=fmt, temp=temp,
                saved_filepath=scene.render.filepath, saved_percentage=scene.render.resolution_percentage,
                saved_size=(scene.render.resolution_x, scene.render.resolution_y))
    try:
        _configure(scene, fmt, temp, size)
        synth.prepare_backgrounds(scene)
        synth.apply_look(scene)
        _JOB['sidecar'] = sidecar(scene, output, fmt)
    except (RuntimeError, ValueError, KeyError, AttributeError) as exc:
        _end(f'导出准备失败：{exc}', False)
        return False, f'导出准备失败：{exc}'
    window_manager = context.window_manager
    if window_manager is not None and not bpy.app.background:
        window_manager.progress_begin(0, scene.frame_end - scene.frame_start + 1)
        _JOB['progress'] = True
    bpy.app.handlers.render_post.append(_on_render_post)
    try:
        # The render reads the current frame from the context scene.
        with context.temp_override(scene=scene):
            result = bpy.ops.render.render(animation=True, scene=scene.name)
        if 'FINISHED' not in result:
            raise RuntimeError('Blender 未能完成渲染')
        _finish_outputs(_JOB)
    except (RuntimeError, OSError) as exc:
        _end(f'导出失败：{exc}', False)
        return False, f'导出失败：{exc}'
    _end(f'已导出：{output}', True)
    return True, output


def unregister():
    _remove_handlers()
    if _JOB:
        _end('扩展已卸载，导出中止', False)
