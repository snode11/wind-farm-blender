"""Render the T1 Down synthetic view to MP4 or a PNG sequence with EEVEE (GPU).

The scene renders with Blender's own animation render, called synchronously
without a render window (the interface waits until the last frame), so every
frame passes through the ``frame_change_pre`` handler of :mod:`scene`. The
window manager progress shows the rendered frame count. MP4 goes to a temporary
prefix and is moved to the chosen path when the render completes. A JSON
sidecar next to the output records the schedule, the imaging settings and the
per-frame blade state in output pixels. It is written to the temporary folder
before the first frame renders, so an annotation error costs no render time.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import tempfile

import bpy

from .. import atomic_json
from . import geometry
from . import plan as planning
from . import scene as synth
from . import shapes

SIDECAR_SCHEMA = 'wfrl.down_synth.export.v1'
COORDINATES = ('输出像素原点在左上角，x 向右、y 向下。tip_px 为含摆动和爬升的叶尖，可在画外。'
               'blade_bbox_px 为画内叶片轮廓的 [x0, y0, x1, y1]，向外取整至 0.01 像素。右、下画框边界分别为宽和高。'
               '叶片完全不可见时省略。输出宽度对应整幅合成画面宽度，宽高比不同时上下等量裁切或留边。')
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


def frame_records(plan, width, height, aspect, rolling_shutter_ms=0.0):
    """Yield per-frame blade state, projected tip and clipped outline bounds in output pixels."""
    scale, offset = frame_mapping(aspect, width, height)
    segments = iter(plan.get('segments', ()))
    segment = next(segments, None)
    index = planning.time_index(plan)
    for frame in range(1, plan['frames'] + 1):
        if segment and frame > segment['frame_end']:
            segment = next(segments, None)
        readout = (segment['settings'].get('rolling_shutter_ms', 0.0)
                   if segment and 'settings' in segment else rolling_shutter_ms)
        time_s = planning.frame_time(plan, frame)
        state = planning.state_at(plan, time_s, index)
        outline = geometry.exposure_outline(plan, state, aspect, width, height, readout,
                                            segment['index'] if segment else None, index)
        record = dict(frame=frame, time_s=round(time_s, 6), visible=outline is not None)
        if outline is not None:
            state = outline.state
            record.update(pass_index=state['pass_index'], level=round(state['level'], 4),
                          tip_sway=round(state['tip_sway'], 6), climb_px=round(state['climb'] * scale, 2),
                          progress=round(state['progress'], 4), rpm=state['rpm'],
                          tip_px=[round(float(outline.left[0]) * scale, 2),
                                  round(float(outline.rows[0]) * scale + offset, 2)])
            bbox = outline.bbox_px(scale, offset, width, height)
            if bbox is not None:
                record['blade_bbox_px'] = bbox
        yield record


def _settings_dict(settings):
    names = ('preset', 'gain', 'contrast', 'saturation', 'tint', 'ir_mode', 'ir_red_level', 'fog', 'fog_color',
             'fog_near', 'fog_light', 'rain', 'rain_angle_deg', 'precip_mode', 'nadir_u', 'nadir_v', 'weather_light',
             'snow', 'lens_drops', 'noise', 'read_noise', 'blur_px', 'vignette', 'motion_blur', 'shutter', 'weather_seed',
             'rolling_shutter_ms', 'blade_gain', 'background_mode', 'background_index', 'background_passes', 'background_seed',
             'stamp', 'stamp_start', 'camera_label',
             'fill_light', 'fill_x', 'fill_y', 'fill_width', 'fill_height', 'fill_angle_deg', 'fill_softness',
             'fill_falloff', 'fill_intensity', 'blade_light', 'tower_light', 'shadow_strength', 'shadow_offset')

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
        coordinates=COORDINATES, rolling_shutter=geometry.READOUT_CONVENTION,
        frame_aspect=aspect, frame_px_per_height=scale, frame_offset_y_px=offset,
        levels=list(shapes.LEVELS), plan=plan, imaging=_settings_dict(scene.wfrl_synth),
        frames_state=frame_records(plan, width, height, aspect, scene.wfrl_synth.rolling_shutter_ms))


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
    render.filter_size = synth.post.AA_FILTER_PX
    render.use_compositing = True
    render.use_sequencer = render.use_multiview = False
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


def _media_outputs(job):
    temp, output, fmt = Path(job['temp']), Path(job['output']), job['format']
    if fmt == 'MP4':
        found = sorted(temp.glob('synth_*'))
        if not found:
            raise RuntimeError('渲染结束但没有找到视频文件')
        return [(found[-1], output)]
    count = job['sidecar']['frames']
    if count < 1:
        raise RuntimeError('PNG 标注需要至少一帧')
    expected = {f'frame_{number:04d}.png' for number in range(1, count + 1)}
    actual = {path.name for path in temp.glob('frame_*.png') if path.is_file()}
    if actual != expected:
        details = []
        limit = 8
        for label, names in (('缺失', expected - actual), ('多余', actual - expected)):
            if names:
                preview = '、'.join(sorted(names)[:limit])
                if len(names) > limit:
                    preview += f'…（共 {len(names)} 帧）'
                details.append(f'{label}：{preview}')
        raise RuntimeError('渲染 PNG 帧与标注不一致：' + '；'.join(details))
    return [(temp / name, output / name) for name in sorted(actual)]


def _check_output_format(path, fmt):
    other_suffix = '_frames' if fmt == 'MP4' else '.mp4'
    other = path.with_name(path.stem + other_suffix)
    if os.path.lexists(other):
        raise ValueError(f'另一种格式的输出已存在：{other.name}，请更换文件名')
    if os.path.lexists(path):
        if not path.is_file():
            raise ValueError(f'无法确认 {path.name} 的格式，请更换文件名')
        try:
            with path.open(encoding='utf-8') as handle:
                metadata = json.load(handle)
        except (OSError, ValueError) as exc:
            raise ValueError(f'无法确认 {path.name} 的格式，请更换文件名') from exc
        if not isinstance(metadata, dict) or metadata.get('format') != fmt:
            raise ValueError(f'{path.name} 的格式与本次导出不一致，请更换文件名')
        name = metadata.get('output')
        if (isinstance(name, str) and name.lower().endswith(other_suffix) and Path(name).name == name
                and os.path.lexists(path.with_name(name))):
            raise ValueError(f'{path.name} 指向另一种媒体：{name}，请更换文件名')


def _write_sidecar(path, sidecar):
    if 'frames_state' not in sidecar:
        atomic_json.write_json(path, sidecar)
        return
    metadata = sidecar.copy()
    records = metadata.pop('frames_state')
    expected = metadata['frames']
    with atomic_json.write_json_array(path, metadata, 'frames_state') as append:
        count = 0
        for count, record in enumerate(records, 1):
            if record['frame'] != count or count > expected:
                raise RuntimeError(f'逐帧标注与计划不一致：第 {count} 条的帧号为 {record["frame"]}，计划共 {expected} 帧')
            append(record)
        if count != expected:
            raise RuntimeError(f'逐帧标注只有 {count} 条，计划需要 {expected} 帧')


def _stage_sidecar(job):
    staged = Path(job['temp']) / 'sidecar.json'
    _write_sidecar(staged, job['sidecar'])
    job['staged_sidecar'] = staged


def _finish_outputs(job):
    path, output = Path(job['sidecar_path']), Path(job['output'])
    media = _media_outputs(job)
    # A single publisher owns this stem while its previous media and sidecar are displaced.
    backup_dir = path.with_name(f'.{path.name}.wfrl-backup')
    try:
        backup_dir.mkdir()
    except FileExistsError as exc:
        raise RuntimeError(f'同名输出正在发布或有待恢复的备份：{backup_dir}') from exc
    backups, attempted = [], []
    created_frames = False
    try:
        _check_output_format(path, job['format'])
        staged_json = backup_dir / 'sidecar.tmp'
        # The render folder can be on another filesystem; the final rename needs a neighbour.
        shutil.copyfile(job['staged_sidecar'], staged_json)
        if job['format'] == 'MP4':
            previous = [output]
        else:
            if not output.is_dir():
                output.mkdir()
                created_frames = True
            previous = sorted(output.glob('frame_*.png'))
        for target in [*previous, path]:
            if os.path.lexists(target):
                if not target.is_file() and not target.is_symlink():
                    raise ValueError(f'输出目标不是文件：{target}')
                backup = backup_dir / target.name
                backups.append((backup, target))
                os.rename(target, backup)
        for source, target in media:
            # A move across filesystems can leave a partial destination on error.
            attempted.append(target)
            shutil.move(source, target)
        attempted.append(path)
        os.replace(staged_json, path)
    except BaseException as exc:
        recovery_errors = []
        for target in reversed(attempted):
            try:
                target.unlink(missing_ok=True)
            except OSError as error:
                recovery_errors.append(str(error))
        for backup, target in reversed(backups):
            try:
                if os.path.lexists(backup):
                    os.rename(backup, target)
            except OSError as error:
                recovery_errors.append(str(error))
        if created_frames:
            try:
                output.rmdir()
            except OSError as error:
                recovery_errors.append(str(error))
        if recovery_errors:
            raise RuntimeError(f'{exc}。恢复失败：{"，".join(recovery_errors)}。备份位置：{backup_dir}') from exc
        shutil.rmtree(backup_dir)
        raise
    shutil.rmtree(backup_dir)


def _restore(job):
    scene = job.get('scene')
    try:
        render = scene.render
        render.filepath, render.resolution_percentage = job['saved_filepath'], job['saved_percentage']
        render.resolution_x, render.resolution_y = job['saved_size']
        render.filter_size = job['saved_filter_size']
        render.use_compositing = job['saved_compositing']
    except (ReferenceError, AttributeError):
        pass
    finally:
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
    try:
        if job.get('progress'):
            bpy.context.window_manager.progress_end()
    finally:
        _restore(job)
    scene = job.get('scene')
    try:
        scene['wfrl_down_synth_export'] = message
        scene['wfrl_down_synth_export_ok'] = ok
    except (ReferenceError, TypeError, AttributeError):
        pass
    return job


def output_paths(filepath, fmt):
    root, _ = os.path.splitext(bpy.path.abspath(filepath))
    if fmt == 'MP4':
        output = root + '.mp4'
    else:
        output = root + '_frames'
    return output, root + '.json'


@contextmanager
def _job(scene, filepath, fmt, summary=''):
    """Own the temporary outputs and render state until publication or failure."""
    output, sidecar_path = output_paths(filepath, fmt)
    _check_output_format(Path(sidecar_path), fmt)
    os.makedirs(os.path.dirname(output) or '.', exist_ok=True)
    render = scene.render
    _JOB.update(scene=scene, output=output, sidecar_path=sidecar_path, format=fmt,
                saved_filepath=render.filepath, saved_percentage=render.resolution_percentage,
                saved_size=(render.resolution_x, render.resolution_y),
                saved_filter_size=render.filter_size, saved_compositing=render.use_compositing,
                temp=tempfile.mkdtemp(prefix='wfrl_down_synth_'))
    try:
        yield _JOB
    except BaseException as exc:
        _end(f'导出失败：{exc}', False)
        raise
    else:
        _end(f'已导出：{output}{summary}', True)


def _render(context, scene):
    _stage_sidecar(_JOB)
    window_manager = context.window_manager
    if window_manager is not None and not bpy.app.background:
        window_manager.progress_begin(0, scene.frame_end - scene.frame_start + 1)
        _JOB['progress'] = True
    bpy.app.handlers.render_post.append(_on_render_post)
    # The render reads the current frame from the context scene.
    with context.temp_override(scene=scene):
        result = bpy.ops.render.render(animation=True, scene=scene.name)
    if 'FINISHED' not in result:
        raise RuntimeError('Blender 未能完成渲染')
    _finish_outputs(_JOB)


def start(context, scene, filepath, fmt='MP4', size='100'):
    """Render the schedule synchronously without a render window and return (ok, message)."""
    if busy():
        return False, '已有 Down 仿真画面导出在进行'
    try:
        ok, message = synth.validate(scene)
        if not ok:
            return False, message
        if synth.rebuild_plan(scene) is None:
            return False, scene.get('wfrl_down_synth_error', '叶片序列无效')
        if str(size) not in EXPORT_SIZES:
            return False, f'不支持的导出尺寸：{size}'
        with _job(scene, filepath, fmt) as job:
            _configure(scene, fmt, job['temp'], EXPORT_SIZES[str(size)])
            synth.prepare_backgrounds(scene)
            synth.apply_look(scene)
            job['sidecar'] = sidecar(scene, job['output'], fmt)
            _render(context, scene)
            return True, job['output']
    except Exception as exc:
        return False, f'导出失败：{exc}'


def unregister():
    _remove_handlers()
    if _JOB:
        _end('扩展已卸载，导出中止', False)
