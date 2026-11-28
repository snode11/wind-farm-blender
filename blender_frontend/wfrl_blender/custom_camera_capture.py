"""Explicit capture with main-thread GPU access and detached PNG workers.

A sequence evaluates the existing FarmFlex geometry without recording telemetry
or comparison trails. One image group is encoded at a time while the event loop
remains available. Files stay incomplete until every group and source guard pass.
"""
from contextlib import contextmanager
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from . import performance
import json
import math
import os
import struct
import tempfile
import uuid
import zlib
import time
import threading
import weakref

from . import custom_camera_diagnostics as diagnostics

from . import camera_projection as projection, custom_cameras as core
from . import custom_camera_preview as preview, playback
from .atomic_json import write_json

_ACTIVE = None
_TERMINALS = OrderedDict()
_WRITERS = globals().get('_WRITERS', weakref.WeakSet())


def active():
    return _ACTIVE is not None and not _ACTIVE.closed


def progress():
    if not active():
        return ''
    return _progress(_ACTIVE)


def _progress(job):
    if getattr(job, '_finish_result', None) is not None:
        return '正在结束图像写入…'
    total = len(job.times)
    text = f'已完成 {job.index}/{total} 组'
    if job.in_group:
        work = '压缩并写入' if job._writer is not None else '生成'
        text += f'；正在{work}第 {job.index+1}/{total} 组'
    elif job.index < total:
        text += f'；下一组 {job.index+1}/{total}'
    if job.index < total:
        text += '；目标 ' + preview.clock_text(job.times[job.index], job.frame, job.subframe)
    return text + ('；取消请求已接受，将在当前组完成后停止' if job.cancel_requested else '；Esc / 取消将在当前组完成后生效')


@performance.timed("camera.write_png")
def write_png(path, width, height, rgba_bottom_up):
    """Publish complete PNG bytes exclusively; only flip GPU rows, no gamma pass."""
    if len(rgba_bottom_up) != width * height * 4:
        raise ValueError('GPU 像素长度与图像尺寸不一致')
    def chunk(kind, data):
        return struct.pack('!I', len(data)) + kind + data + struct.pack('!I', zlib.crc32(kind+data) & 0xffffffff)
    stride = width * 4
    rows = b''.join(b'\0'+rgba_bottom_up[y*stride:(y+1)*stride] for y in range(height-1,-1,-1))
    payload = (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('!2I5B',width,height,8,6,0,0,0))
               + chunk(b'sRGB',b'\0') + chunk(b'IDAT',zlib.compress(rows,6)) + chunk(b'IEND',b''))
    from .video_output import _commit_export
    path = Path(path)
    with tempfile.TemporaryDirectory(prefix='.wfrl-png-', dir=path.parent) as directory:
        staged = Path(directory) / path.name
        with staged.open('xb') as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        _commit_export(staged, path)


class ImageWriter:
    """Own only detached pixel bytes and paths; never access Blender or GPU data."""
    def __init__(self, images):
        self.images = tuple(images)
        self.done = threading.Event()
        self.cancelled = threading.Event()
        self.error = None
        self.thread = threading.Thread(target=self._write, name='wfrl-camera-png', daemon=True)
        _WRITERS.add(self)
        self.thread.start()

    def _write(self):
        try:
            for path, width, height, pixels in self.images:
                if self.cancelled.is_set():
                    break
                path.parent.mkdir(exist_ok=True)
                write_png(path, width, height, pixels)
        except Exception as exc:
            self.error = exc
        finally:
            self.images = ()
            self.done.set()

    def cancel(self):
        self.cancelled.set()


def _matrix(matrix):
    return [[float(value) for value in row] for row in matrix]


def current_time(scene):
    from . import clearance_replay
    value = clearance_replay.sample(scene)
    return float(value['time_s']) if value else None


def preflight(context, times=None):
    """One read-only check used by summary, directory entry and actual capture."""
    from .panels.custom_cameras import installation_block_reason
    from . import farm_flex
    scene = context.scene
    errors = []
    if active():
        errors.append('已有图像采集事务')
    elif any(writer.thread.is_alive() for writer in tuple(_WRITERS)):
        errors.append('上一组图像正在结束写盘，请稍后重试')
    if any(obj.get('wfrl_custom_draft') for obj in scene.objects):
        errors.append('请先确认或取消相机草稿')
    reason = installation_block_reason(scene)
    if reason:
        errors.append(reason)
    if scene.display_settings.display_device != 'sRGB':
        errors.append('PNG 输出要求 sRGB 显示设备')
    cameras = core.enabled_cameras(scene)
    if not cameras:
        errors.append('没有参与相机；请安装并勾选参与三路预览与采集')
    sizes = {}
    max_size = None
    try:
        import bpy
        if not bpy.app.background:
            import gpu
            max_size = gpu.capabilities.max_texture_size_get()
    except (ImportError, RuntimeError):
        pass  # Allocation and capability checks remain mandatory at draw time.
    try:
        core._root(scene)
        context.view_layer.update()
        core.validate_native_state(scene, depsgraph=context.evaluated_depsgraph_get())
        # Recheck installation constraints after ruling out invalid native
        # matrices, so geometry queries never operate on NaN poses.
        core.validate_layout(scene, core.layout_dict(scene))
        for cam in cameras:
            p = core.validate_parameters(core.parameters(cam))
            sizes[int(cam['wfrl_custom_slot'])] = projection.resolution(p.fov, p.vfov, p.output_long_edge_px, max_size)
    except (ValueError, RuntimeError, KeyError, TypeError) as exc:
        errors.append(str(exc))
    farm = farm_flex.active_for(scene) if farm_flex.is_active(scene) else None
    bounds = (float(farm.times[0]), float(farm.times[-1])) if farm else None
    if times is not None:
        if not times or len(times) > projection.MAX_SAMPLES:
            errors.append('无效采样清单或超过采样数量上限')
        if bounds is None:
            errors.append('时间序列需要正式 FarmFlex 回放；静态场景可导出当前时刻')
        elif any(isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t)
                 or t < bounds[0] or t > bounds[1] for t in times):
            errors.append(f'序列时间必须位于 {bounds[0]}–{bounds[1]} s；请重新设置范围')
    return {'errors': errors, 'sizes': sizes, 'bounds': bounds,
            'samples': 1 if times is None else len(times), 'cameras': len(cameras),
            'pixels_per_group': sum(w*h for w,h in sizes.values()), 'gpu_texture_limit': max_size}


def require_preflight(context, times=None):
    result = preflight(context, times)
    if result['errors']:
        raise ValueError('；'.join(result['errors']))
    return result


@contextmanager
def readonly_frame_handlers():
    """Suspend only this add-on's timeline observers during explicit evaluation.

    Third-party Blender callbacks remain registered. Their mutations are checked
    by the capture guard. Restoration happens in finally before any event yield.
    """
    import bpy
    saved = []
    for handlers in (bpy.app.handlers.frame_change_pre, bpy.app.handlers.frame_change_post):
        owned = [(i, handler) for i,handler in enumerate(handlers)
                 if getattr(handler,'__module__','').startswith(__package__+'.')]
        for _i,handler in owned:
            handlers.remove(handler)
        saved.append((handlers,owned))
    try:
        yield
    finally:
        for handlers,owned in saved:
            for i,handler in owned:
                if handler not in handlers:
                    handlers.insert(min(i,len(handlers)),handler)


class Capture:
    @property
    def closed(self):
        if getattr(self, '_finish_result', None) is not None:
            self._publish_finish()
        return self._closed

    @closed.setter
    def closed(self, value):
        self._closed = value

    def __init__(self, context, directory, times=None):
        global _ACTIVE
        from .panels.custom_cameras import session_identity, installation_block_reason, _ACTIVE as controller
        from . import farm_flex, clearance_replay
        from .home_state import can_start
        allowed, reason = can_start('camera_capture', context.scene)
        if not allowed:
            raise ValueError(reason)
        require_preflight(context, times)
        if controller and controller.stage not in {'WATCH','LAYOUT'}:
            raise ValueError('请先确认或取消相机草稿')
        reason = installation_block_reason(context.scene)
        if reason:
            raise ValueError(reason)
        directory = Path(directory).expanduser().resolve()
        if not directory.is_dir():
            raise ValueError('请选择已有输出目录；采集将在其中创建唯一子目录')
        self.scene, self.window, self.area = context.scene, context.window, context.area
        self.identity = session_identity(self.scene)
        self.cameras = core.enabled_cameras(self.scene)
        if not self.cameras:
            raise ValueError('请先安装并启用至少一个自定义相机')
        for camera in self.cameras:
            core.validate_parameters(core.parameters(camera))
            core._root(self.scene)
        self.layout = core.layout_dict(self.scene)
        self.layout_hash = core.layout_hash(self.layout)
        self.live_layout_hash = core.live_layout_hash(self.scene, self.layout)
        self.frame, self.subframe = self.scene.frame_current, self.scene.frame_subframe
        self.time = current_time(self.scene)
        self.farm = farm_flex.active_for(self.scene) if farm_flex.is_active(self.scene) else None
        self.reader = self.farm.readers['T1'] if self.farm else clearance_replay.reader_for(self.scene)
        self.times = [self.time] if times is None else list(times)
        self.sequence = times is not None
        self.farm_sequence = (self.sequence and self.farm is not None
                              and self.scene.get('wfrl_scene_kind') != 'manual')
        self.view_layer = context.view_layer if self.farm_sequence else None
        self.time_mapping = self._time_mapping() if self.farm_sequence else None
        self._context_invalidated = False
        self.render_target = preview.RenderTargetPool() if self.sequence else None
        if not self.times:
            raise ValueError('时间清单为空')
        if self.sequence:
            if self.farm is None or self.reader is None:
                raise ValueError('时间序列需要已加载的正式 FarmFlex 回放；静止场景可导出当前帧')
            if any(not isinstance(t,(int,float)) or not math.isfinite(t)
                   or t < self.farm.times[0] or t > self.farm.times[-1] for t in self.times):
                raise ValueError(f'序列时间必须位于 {self.farm.times[0]}–{self.farm.times[-1]} s')
        self.playing = bool(self.window and playback.is_playing(self.scene))
        self.closed, self.index, self.error = False, 0, ''
        self.in_group, self.cancel_requested = False, False
        self._writer = self._pending_records = None
        self.cancel_accepted_at = None
        self.cancel_stopped_at = None
        self.capture_id = uuid.uuid4().hex
        self.path = directory / f'capture_{datetime.now():%Y%m%d_%H%M%S}_{self.capture_id[:10]}'
        self.original_time_property = self.scene.get('wfrl_clearance_time_s')
        self.profile = preview.render_profile(self.scene)
        self.expected_frame = (self.frame,self.subframe)
        self._clock_invalidated = False
        self.source = {'source_package_id': str(self.farm.path) if self.farm and hasattr(self.farm,'path') else self.scene.get('wfrl_farm_flex_path'),
            'manifest_hash': self.scene.get('wfrl_farm_manifest_sha256'),
            'geometry_signature': self.layout['model_signature'],
            'source_status': self.scene.get('wfrl_fidelity', 'missing: static scene'),
            'replay_session_id': ':'.join(map(str,self.identity))}
        self.manifest = {'schema_version':2, 'capture_id':self.capture_id, 'status':'incomplete',
            'requested_times_s':self.times, 'completed_samples':0,
            'active_camera_ids':[f"C{cam['wfrl_custom_slot']}" for cam in self.cameras],
            'camera_layout_hash':self.layout_hash, 'render_profile':self.profile, **self.source,
            'matrix_convention':'row-major; column vectors; metres; T_destination_from_source',
            'pixel_convention':'top-left pixel centre (0,0); boundaries -.5 and W/H-.5',
            'distortion':'ideal undistorted pinhole; not calibrated physical lens'}
        self._play(False)
        self.playback_generation = playback.generation()
        try:
            from .video_output import _commit_export
            with tempfile.TemporaryDirectory(prefix='.wfrl-capture-', dir=directory) as staging:
                staged = Path(staging) / self.path.name
                staged.mkdir()
                write_json(staged/'layout.json',self.layout)
                write_json(staged/'manifest.json',self.manifest)
                _commit_export(staged, self.path)
        except Exception:
            self._play(self.playing)
            raise
        _ACTIVE = self

    def _play(self, playing):
        import bpy
        if not self.window:
            return
        from . import native_camera_views
        session=native_camera_views._ACTIVE
        override=(session.playback_context() if session and session.window==self.window
                  and session.scene==self.scene else None)
        override=override or {'window':self.window,'screen':self.window.screen}
        with bpy.context.temp_override(**override):
            owner = playback.owner_scene()
            live = playback.any_playing()
            if (owner is not None and owner != self.scene) or (live and owner is None):
                return
            if playing and not live:
                bpy.ops.screen.animation_play()
            elif not playing and live:
                bpy.ops.screen.animation_cancel(restore_frame=False)

    def same_session(self):
        from .panels.custom_cameras import session_identity
        try:
            import bpy
            same = (self.window in list(bpy.context.window_manager.windows)
                and self.window.scene == self.scene and self.area in list(self.window.screen.areas)
                and self.area.type == 'VIEW_3D' and session_identity(self.scene) == self.identity)
            if same and getattr(self, 'farm_sequence', False):
                same = (not getattr(self, '_context_invalidated', False)
                        and self.view_layer in list(self.scene.view_layers)
                        and self.window.view_layer == self.view_layer)
            return same
        except (ReferenceError,RuntimeError):
            return False

    def _require_render_context(self, context):
        if not getattr(self, 'farm_sequence', False):
            return
        try:
            matches = (context.window == self.window and context.scene == self.scene
                       and context.area == self.area and context.view_layer == self.view_layer)
        except (AttributeError, ReferenceError, RuntimeError):
            matches = False
        if not matches:
            self._context_invalidated = True
            raise RuntimeError('采集绘制上下文已变化，采集未完成')

    def _time_mapping(self):
        if 'wfrl_clearance_timebase_fps' in self.scene:
            timebase = float(self.scene['wfrl_clearance_timebase_fps'])
        else:
            render = self.scene.render
            if not math.isfinite(render.fps_base) or render.fps_base <= 0:
                raise ValueError('无效的采集时间映射')
            timebase = render.fps / render.fps_base
        source_start = float(self.reader.start_s)
        if not math.isfinite(timebase) or timebase <= 0 or not math.isfinite(source_start):
            raise ValueError('无效的采集时间映射')
        return self.scene.frame_start, timebase, source_start

    def _time_mapping_unchanged(self):
        if not getattr(self, 'farm_sequence', False):
            return True
        try:
            return self._time_mapping() == self.time_mapping
        except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
            return False

    def guard(self):
        from .panels.custom_cameras import installation_block_reason
        if not self.same_session():
            detail = '、视图层' if getattr(self, 'farm_sequence', False) else ''
            raise RuntimeError(f'场景、窗口{detail}或回放会话已变化，采集未完成')
        reason=installation_block_reason(self.scene)
        if reason:raise RuntimeError(reason)
        if not self._clock_unchanged():
            raise RuntimeError('采集时刻被外部操作改变，采集未完成')
        try:
            core.validate_native_state(self.scene)
        except ValueError as exc:
            raise RuntimeError(f'采集期间{exc}，采集未完成') from exc
        layout = core.layout_dict(self.scene)
        if core.layout_hash(layout) != self.layout_hash:
            raise RuntimeError('采集期间相机布局已变化，采集未完成')
        if core.live_layout_hash(self.scene, layout=layout) != self.live_layout_hash:
            raise RuntimeError('采集期间原生相机姿态或镜头已变化，采集未完成')
        if preview.render_profile(self.scene) != self.profile:
            raise RuntimeError('采集期间颜色设置已变化，采集未完成')

    def _clock_unchanged(self):
        """Restore only the timeline and playback state still owned by capture."""
        owner = playback.owner_scene()
        playing = ((owner is None or owner == self.scene)
                   and self.window.screen.is_animation_playing)
        return (not getattr(self, '_clock_invalidated', False)
                and not playing and playback.generation() == self.playback_generation
                and self._time_mapping_unchanged()
                and (self.scene.frame_current, self.scene.frame_subframe) == self.expected_frame)

    def evaluate(self, frame, subframe, sim_time):
        if self.farm is None:
            return
        import bpy
        with readonly_frame_handlers():
            self.scene.frame_set(frame,subframe=subframe)
            actual = (self.scene.frame_current, self.scene.frame_subframe)
            if not math.isclose(sum(actual), frame + subframe, rel_tol=0., abs_tol=1e-7):
                self._clock_invalidated = True
                raise RuntimeError('采集求值时刻被外部回调改变，采集未完成')
            self.expected_frame = actual
            self.farm.update(self.scene,sim_time_s=sim_time,record_telemetry=False,update_comparison=False)
            layer = self.view_layer if getattr(self, 'farm_sequence', False) else bpy.context.view_layer
            layer.update()

    def request_cancel(self):
        if self.closed or self.cancel_requested:
            return
        self.cancel_requested = True
        self.cancel_accepted_at = time.perf_counter()
        diagnostics.record('cancel_accepted', completed=self.index, in_group=self.in_group)
        if not self.in_group:
            self.finish()

    def step(self, context):
        if self.closed:
            return True
        if getattr(self, '_finish_result', None) is not None:
            return False
        if self.cancel_requested and not self.in_group:
            self.finish()
            return True
        self.in_group = True
        try:
            return self._step_group(context)
        except Exception as exc:
            self.finish(error=str(exc))
            raise
        finally:
            if self._writer is None:
                self.in_group = False
                if self.cancel_requested and not self.closed:
                    self.finish()

    def _step_group(self, context):
        if self._writer is not None:
            return self._poll_write()
        self._require_render_context(context)
        self.guard()
        at = self.times[self.index]
        if self.sequence:
            mapping = self.time_mapping if getattr(self, 'farm_sequence', False) else self._time_mapping()
            start, timebase, source_start = mapping
            mapped = start + (at - source_start) * timebase
            frame = math.floor(mapped)
            self.evaluate(frame, mapped - frame, at)
            self.guard()
            self._require_render_context(context)
        images=preview.render_group(context,self.cameras,target=self.render_target,create_texture=False)
        try:
            self.guard()
            self._require_render_context(context)
            records=[]
            packets=[]
            motion = self.reader.at(at).get('motion') if self.reader is not None and at is not None else None
            for camera in self.cameras:
                slot=int(camera['wfrl_custom_slot'])
                image=images[slot]
                p=image.params
                relative=f'C{slot}/frame_{self.index:06d}.png'
                packets.append((self.path/relative, image.width, image.height, bytes(image.rgba())))
                scales=projection.pixel_scales(p.fov,p.vfov,image.width,image.height)
                record={'capture_id':self.capture_id,'sample_index':self.index,'time_s':at,
                    'time_missing_reason':None if at is not None else 'static scene; no simulation clock',
                    'scene_frame':self.scene.frame_current,'scene_subframe':self.scene.frame_subframe,
                    **self.source,'camera_id':f'C{slot}','active_camera_ids':self.manifest['active_camera_ids'],
                    'camera_layout_hash':self.layout_hash,
                    'simulation_state_hash':image.state_hash,
                    'nacelle_pose':_matrix(self.scene.objects[core.ROOT_NAME].matrix_world),
                    'turbine_yaw':motion.get('yaw_deg') if motion else None,
                    'rotor_azimuth':motion.get('azimuth_deg') if motion else None,
                    'blade_pitch':motion.get('pitch_deg') if motion else None,
                    'T_world_from_camera_blender':_matrix(image.world),
                    'T_camera_blender_from_world':_matrix(image.view),
                    'T_camera_cv_from_world':projection.cv_from_world(image.view),
                    'K':projection.intrinsics(p.fov,p.vfov,image.width,image.height),
                    'P':_matrix(image.projection),'image_width':image.width,'image_height':image.height,
                    'projection_scale_x':scales[0],'projection_scale_y':scales[1],
                    'hfov_requested':p.fov,'vfov_requested':p.vfov,
                    'hfov_effective':math.degrees(2*math.atan(1/image.projection[0][0])),
                    'vfov_effective':math.degrees(2*math.atan(1/image.projection[1][1])),
                    'render_profile':self.profile,'color_management':self.profile['color_management'],
                    'image_encoding':self.profile['image_encoding'],
                    'image_relative_path':relative,'capture_status':'complete'}
                records.append(record)
            self._pending_records = records
            self._writer = ImageWriter(packets)
        finally:
            for image in images.values():image.free()
        return False

    def _poll_write(self):
        self.guard()
        writer = self._writer
        if writer.thread.is_alive():
            return False
        self._writer = None
        records, self._pending_records = self._pending_records, None
        if writer.error is not None:
            raise writer.error
        if writer.cancelled.is_set():
            raise InterruptedError('图像写入已取消，采集未完成')
        rows = ''.join(json.dumps(r,ensure_ascii=False,allow_nan=False)+os.linesep for r in records).encode('utf-8')
        with (self.path/'frames.jsonl').open('ab', buffering=0) as stream:
            stream.seek(0, os.SEEK_END)
            committed = stream.tell()
            try:
                if stream.write(rows) != len(rows):
                    raise OSError('采集帧索引未完整写入')
            except Exception:
                stream.truncate(committed)
                raise
        self.index += 1
        self.manifest['completed_samples'] = self.index
        # The frame index tracks every group. Sparse checkpoints bound rewrites
        # of the full schedule, and finish always writes the exact final count.
        if (self.index & (self.index - 1)) == 0:
            write_json(self.path/'manifest.json',self.manifest)
        if self.cancel_requested:
            self.finish()
            return True
        if self.index==len(self.times):
            self.finish(success=True)
            return True
        return False

    def finish(self,success=False,error='',restore=True):
        if self.closed or getattr(self, '_finish_result', None) is not None:return
        same=self.same_session()
        try:
            if success and self._writer is not None:
                success = False
                error = error or '图像写入尚未提交，采集未完成'
            clock_unchanged = same and self._clock_unchanged()
            if success and not clock_unchanged:
                success = False
                error = error or '场景或采集时刻已变化，采集未完成'
            if restore and clock_unchanged:
                self._play(False)
                if self.sequence:
                    self.evaluate(self.frame,self.subframe,self.time)
                owned = (not getattr(self, 'farm_sequence', False)
                         or (self.same_session() and self._clock_unchanged()))
                if owned:
                    if self.original_time_property is None:
                        if 'wfrl_clearance_time_s' in self.scene:del self.scene['wfrl_clearance_time_s']
                    else:self.scene['wfrl_clearance_time_s']=self.original_time_property
                    self._play(self.playing)
                else:
                    success = False
                    error = (error + '；' if error else '') + '恢复期间场景或采集时刻已变化，采集未完成'
        except Exception as exc:
            success=False
            error=f'{error} 恢复失败：{exc}'
        finally:
            if self._writer is not None:
                self._writer.cancel()
            self.in_group = False
            self.error=error
            self._finish_result = success, same, error
            interval = self._publish_finish()
            if interval is not None:
                try:
                    import bpy
                except ImportError:
                    pass
                else:
                    # Finalization must survive removal of the modal timer and file
                    # loads; the PNG thread never accesses Blender or publishes UI.
                    callback = self._publish_finish
                    timers = bpy.app.timers
                    timers.register(callback, first_interval=interval, persistent=True)
                    self._finish_timer = timers, callback

    def _publish_finish(self):
        global _ACTIVE
        if getattr(self, '_finish_result', None) is None:
            return
        success, same, error = self._finish_result
        pending_cleanup = False
        for resource in ('gpu', 'ui'):
            flag = '_released_' + resource
            if getattr(self, flag, False):
                continue
            try:
                if resource == 'gpu' and self.render_target is not None:
                    self.render_target.free()
                    self.manifest['gpu_target_usage'] = self.render_target.usage()
                elif resource == 'ui' and getattr(self, 'ui_operator', None):
                    self.ui_operator.remove_timer()
            except Exception as exc:
                pending_cleanup, success = True, False
                detail = f'{resource} 资源清理失败：{exc}'
                if detail not in error:
                    error = (error + '；' if error else '') + detail
            else:
                setattr(self, flag, True)
        self.error = error
        self._finish_result = success, same, error
        if pending_cleanup or (self._writer is not None and self._writer.thread.is_alive()):
            return .03
        timer = getattr(self, '_finish_timer', None)
        if timer is not None:
            timers, callback = timer
            if timers.is_registered(callback):
                timers.unregister(callback)
            self._finish_timer = None
        success, same, error = self._finish_result
        self._finish_result = None
        self._writer = self._pending_records = None
        self.closed = True
        if self.cancel_requested:
            self.cancel_stopped_at = time.perf_counter()
            diagnostics.record('cancel_stopped', completed=self.index)
            self.manifest['cancel_accepted_at'] = self.cancel_accepted_at
            self.manifest['cancel_stopped_at'] = self.cancel_stopped_at
            self.manifest['cancel_accept_to_stop_s'] = self.cancel_stopped_at - self.cancel_accepted_at
        if _ACTIVE is self:_ACTIVE=None
        self.error=error or ('用户取消：已停止' if self.cancel_requested else '')
        self.manifest['status']='complete' if success and same else 'incomplete'
        self.manifest['error']=self.error or (None if success else 'cancelled / invalid session')
        try:
            write_json(self.path/'manifest.json',self.manifest)
        except Exception as exc:
            success = False
            error = (error + '；' if error else '') + f'采集清单写入失败：{exc}'
            self.error = self.manifest['error'] = error
            self.manifest['status'] = 'incomplete'
        if same and self.same_session():
            from .home_state import TaskStatus
            stage = 'SUCCEEDED' if success else 'CANCELLED' if self.cancel_requested and not error else 'FAILED'
            try:
                key, name = self.scene.as_pointer(), self.scene.name
            except (AttributeError, ReferenceError):
                pass
            else:
                _TERMINALS[key] = (self.scene, TaskStatus(
                    'capture', False, True, stage, name, error, output=str(self.path)))
                _TERMINALS.move_to_end(key)
                while len(_TERMINALS) > 8:
                    _TERMINALS.popitem(last=False)


def shutdown(restore=True):
    if active():_ACTIVE.finish(error='场景重载 / 功能关闭',restore=restore)
    _TERMINALS.clear()
    for writer in tuple(_WRITERS):
        writer.cancel()


def status_for(scene):
    from .home_state import TaskStatus
    job = _ACTIVE
    if job is None or job.closed:
        previous = _TERMINALS.get(scene.as_pointer())
        if previous is not None:
            try:
                if previous[0] == scene:
                    return previous[1]
            except ReferenceError:
                _TERMINALS.pop(scene.as_pointer(), None)
        return TaskStatus('capture')
    return TaskStatus('capture', True, job.scene == scene,
                      'FINALIZING' if getattr(job, '_finish_result', None) is not None else
                      'CANCELLING' if job.cancel_requested else 'CAPTURING',
                      job.scene.name, getattr(job, 'error', ''), _progress(job), str(job.path))
