"""Camera configuration and wall-clock screen capture for all runtime modes."""
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import bpy

from ..atomic_json import write_json
from ..presentation import recording_schedule, set_presentation_mode

_ACTIVE = None


def _watch_recording():
    if _ACTIVE is None:
        return None
    if _ACTIVE._closed or not _ACTIVE._session_valid():
        _ACTIVE._finish('CANCELLED', '录制源窗口或场景已变化')
        return .25 if _ACTIVE is not None else None
    return .25


def _ensure_recording_watch():
    if not bpy.app.timers.is_registered(_watch_recording):
        bpy.app.timers.register(_watch_recording, first_interval=.25, persistent=True)


def _stop_recording(_unused=None):
    if _ACTIVE is not None:
        _ACTIVE._finish('CANCELLED', '场景重载、撤销或功能关闭')
    if _ACTIVE is None and bpy.app.timers.is_registered(_watch_recording):
        bpy.app.timers.unregister(_watch_recording)


class WFRL_OT_PresentationMode(bpy.types.Operator):
    bl_idname = 'wfrl.presentation_mode'
    bl_label = 'Toggle Presentation / Development'
    bl_description = '切换演示/开发界面：隐藏或显示工具栏、工具标题栏和操作手柄，不影响仿真或训练'

    def execute(self, context):
        properties, chrome = [], []
        try:
            if context.workspace is None or context.scene is None:
                raise ValueError('演示模式需要有效的工作区和场景')
            for owner, key in ((context.workspace, 'presentation_mode'),
                               (context.scene, 'wfrl_presentation_mode')):
                properties.append((owner, key, key in owner, owner.get(key)))
            if context.screen:
                for area in context.screen.areas:
                    if area.type == 'VIEW_3D':
                        space = area.spaces.active
                        for name in ('show_region_toolbar', 'show_region_tool_header', 'show_gizmo'):
                            chrome.append((space, name, getattr(space, name)))
            set_presentation_mode(context, not context.workspace.get('presentation_mode', False))
        except Exception as exc:
            errors = [str(exc)]
            for owner, key, present, value in properties:
                try:
                    if present:
                        owner[key] = value
                    elif key in owner:
                        del owner[key]
                except Exception as error:
                    errors.append(f'{key} 恢复失败：{error}')
            for space, name, value in chrome:
                try:
                    setattr(space, name, value)
                except Exception as error:
                    errors.append(f'{name} 恢复失败：{error}')
            self.report({'ERROR'}, '; '.join(errors))
            return {'CANCELLED'}
        return {'FINISHED'}


def _directory(scene):
    if scene.wfrl_capture_directory.startswith('//') and not bpy.data.filepath:
        raise ValueError('请先保存 .blend 文件，或为截图和录制目录选择绝对路径')
    directory = Path(bpy.path.abspath(scene.wfrl_capture_directory)).expanduser()
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _screenshot(path):
    """Publish a window PNG only after Blender has completed the file."""
    with TemporaryDirectory(prefix='.wfrl-capture-', dir=path.parent) as temporary:
        pending = Path(temporary) / path.name
        if 'FINISHED' not in bpy.ops.screen.screenshot(filepath=str(pending)):
            raise RuntimeError('Blender cancelled the screenshot')
        if not pending.is_file() or pending.stat().st_size == 0:
            raise RuntimeError('Blender did not save a complete screenshot')
        pending.replace(path)


class WindowRequired:
    @classmethod
    def poll(cls, context):
        return not bpy.app.background and context.window is not None


class WFRL_OT_CaptureScreenshot(WindowRequired, bpy.types.Operator):
    bl_idname = 'wfrl.capture_screenshot'
    bl_label = 'Save Screenshot'
    bl_description = 'Save the current Blender window at its screen resolution, including source labels'

    def execute(self, context):
        try:
            path = _directory(context.scene) / f'wfrl-{time.time_ns()}.png'
            _screenshot(path)
            context.scene['wfrl_capture_status'] = str(path)
            self.report({'INFO'}, f'Saved {path.name}')
        except (ValueError, OSError, RuntimeError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


class WFRL_OT_CaptureRecording(WindowRequired, bpy.types.Operator):
    bl_idname = 'wfrl.capture_recording'
    bl_label = 'Record PNG Sequence'
    bl_description = 'Record the visible window on wall-clock time; never advances backend steps. Esc stops'

    def execute(self, context):
        global _ACTIVE
        if _ACTIVE is not None:
            self.report({'WARNING'}, 'A recording is already active')
            return {'CANCELLED'}
        scene = context.scene
        try:
            interval, self._total = recording_schedule(scene.wfrl_capture_fps, scene.wfrl_capture_duration)
            self._directory = _directory(scene) / f'recording-{time.time_ns()}'
            self._directory.mkdir()
        except (ValueError, OSError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        self._scene = scene
        self._scene_name = getattr(scene, 'name', '')
        self._window = context.window
        self._closed = False
        self._index = 0
        self._frames = []
        self._started = time.monotonic()
        self._duration = scene.wfrl_capture_duration
        self._fps = scene.wfrl_capture_fps
        self._interval = interval
        self._next_capture = self._started + interval
        self._manager = context.window_manager
        self._timer = None
        _ACTIVE = self
        try:
            self._timer = self._manager.event_timer_add(interval, window=context.window)
            scene['wfrl_capture_status'] = 'RECORDING / Esc to stop'
            self._capture(0.0)
            self._manager.modal_handler_add(self)
            _ensure_recording_watch()
        except Exception as exc:
            self._finish('FAILED', str(exc))
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if self._closed:
            return {'CANCELLED'}
        if not self._session_valid():
            self._finish('CANCELLED', '录制源窗口或场景已变化')
            return {'CANCELLED'}
        if event.type == 'ESC':
            self._finish('CANCELLED')
            return {'CANCELLED'}
        # Blender Event does not expose its originating timer. Gate any TIMER
        # event by our monotonic deadline so other operators cannot oversample.
        if event.type != 'TIMER':
            return {'PASS_THROUGH'}
        now = time.monotonic()
        elapsed = now - self._started
        if elapsed >= self._duration or self._index >= self._total:
            return {'FINISHED'} if self._finish('COMPLETE') else {'CANCELLED'}
        if now < self._next_capture:
            return {'PASS_THROUGH'}
        try:
            self._capture(elapsed)
            # Keep the deadline on the start-time grid, strictly after this event.
            next_tick = int(elapsed / self._interval) + 1
            self._next_capture = self._started + next_tick * self._interval
            if self._next_capture <= now:
                self._next_capture = self._started + (next_tick + 1) * self._interval
        except Exception as exc:
            self._finish('FAILED', str(exc))
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'PASS_THROUGH'}

    def _capture(self, elapsed):
        if not self._session_valid():
            raise ReferenceError('录制源窗口或场景已变化')
        frame = self._scene.frame_current
        path = self._directory / f'{self._index:06d}.png'
        _screenshot(path)
        self._frames.append({'file': path.name, 'elapsed_s': elapsed,
                             'display_frame': frame})
        self._index += 1
        self._scene['wfrl_capture_status'] = f'RECORDING {elapsed:.1f}/{self._duration:.1f}s / {self._index} frames'

    def _session_valid(self):
        try:
            self._scene.frame_current
            return (self._window in list(self._manager.windows)
                    and self._window.scene == self._scene)
        except (ReferenceError, RuntimeError):
            return False

    def _finish(self, status, error=''):
        global _ACTIVE
        first_close = not self._closed
        self._closed = True
        if not first_close and _ACTIVE is not self:
            return
        cleanup_errors = []
        try:
            if self._timer is not None:
                self._manager.event_timer_remove(self._timer)
            self._timer = None
        except ReferenceError:
            self._timer = None
        except RuntimeError as exc:
            cleanup_errors.append(str(exc))
        if not cleanup_errors:
            try:
                if bpy.app.timers.is_registered(_watch_recording):
                    bpy.app.timers.unregister(_watch_recording)
            except RuntimeError as exc:
                cleanup_errors.append(str(exc))
        if first_close:
            self._finish_error = ''
            self._finish_label = f'{status} / {self._index} PNG frames / {self._directory}'
            try:
                write_json(self._directory / 'manifest.json', {
                    'status': status, 'requested_fps': self._fps, 'duration_s': self._duration,
                    'error': error or None,
                    'format': 'PNG window sequence', 'clock': 'wall-clock',
                    'note': 'Actual capture timestamps retained; slow captures drop samples, never control steps.',
                    'frames': self._frames})
            except (OSError, ValueError) as exc:
                self._finish_label = f'Manifest write failed: {exc}'
                self._finish_error = self._finish_label
                self.report({'ERROR'}, self._finish_error)
        label = self._finish_label
        if cleanup_errors:
            try:
                _ensure_recording_watch()
            except RuntimeError as exc:
                cleanup_errors.append(str(exc))
            label = 'FAILED / 录制计时器清理待重试：' + '; '.join(cleanup_errors)
            self.report({'ERROR'}, label)
        try:
            self._scene['wfrl_capture_status'] = label
        except ReferenceError:
            pass
        if not cleanup_errors:
            if _ACTIVE is self:
                _ACTIVE = None
            self._scene = self._window = self._manager = None
        return not cleanup_errors and not self._finish_error

    def cancel(self, context):
        if _ACTIVE is self:
            self._finish('CANCELLED')


class WFRL_PT_Presentation(bpy.types.Panel):
    bl_idname = 'WFRL_PT_presentation'
    bl_label = 'WFRL / Views & Capture'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'Item'

    @classmethod
    def poll(cls, context):
        from .. import farm_flex
        return not farm_flex.is_active(context.scene)

    def draw(self, context):
        scene, layout = context.scene, self.layout
        row = layout.row(align=True)
        for name in ('World', 'Top'):
            row.operator('wfrl.select_camera', text=name).camera_name = 'WFRL.Camera.' + name
        layout.prop(scene, 'wfrl_show_wake', text='Wake visible')
        layout.prop(scene, 'wfrl_wake_display', text='Wake display')
        layout.label(text='Cinematic: wind-tunnel filaments (SYNTH)')
        if scene.wfrl_wake_display == 'CINEMATIC':
            box = layout.box()
            if scene.get('wfrl_scene_kind') == 'live':
                box.label(text='Backend inflow / 后端来流')
                box.label(text='SYNTH trails / 尾迹形状为示意')
                if not scene.get('wfrl_cinematic_inflow_valid', False):
                    box.label(text='Waiting for valid inflow / 等待来流数据')
            controls = box.column()
            controls.enabled = scene.get('wfrl_scene_kind') != 'live'
            controls.prop(scene, 'wfrl_cinematic_wind_mode')
            if scene.wfrl_cinematic_wind_mode == 'FRONT':
                controls.prop(scene, 'wfrl_cinematic_reference')
                controls.prop(scene, 'wfrl_cinematic_offset', slider=True)
            else:
                controls.prop(scene, 'wfrl_cinematic_seed')
                controls.prop(scene, 'wfrl_cinematic_interval')
            if scene.get('wfrl_scene_kind') != 'live':
                box.label(text='Visual wind only / 不修改仿真来风')
        layout.label(text='Green lines: illustration, not FAST.Farm wind')
        presenting = context.workspace.get('presentation_mode', False)
        layout.operator('wfrl.presentation_mode', text='显示编辑工具 / 开发模式' if presenting else '隐藏编辑工具 / 演示模式')
        layout.label(text='当前：演示模式' if presenting else '当前：开发模式')
        layout.prop(scene, 'wfrl_capture_directory')
        layout.operator('wfrl.capture_screenshot')
        layout.prop(scene, 'wfrl_capture_fps')
        layout.prop(scene, 'wfrl_capture_duration')
        row = layout.row()
        row.enabled = _ACTIVE is None
        row.operator('wfrl.capture_recording')
        layout.label(text='PNG window sequence / screen resolution')
        layout.label(text=scene.get('wfrl_capture_status', 'Capture ready'))
        from .. import animation_render_ui
        animation_render_ui.draw(layout, context)


CLASSES = (WFRL_OT_PresentationMode,
           WFRL_OT_CaptureScreenshot, WFRL_OT_CaptureRecording, WFRL_PT_Presentation)


def register_properties():
    from bpy.app.handlers import persistent
    scene = bpy.types.Scene
    scene.wfrl_capture_directory = bpy.props.StringProperty(name='Output folder', subtype='DIR_PATH', default='//wfrl-captures/')
    scene.wfrl_capture_fps = bpy.props.IntProperty(name='Capture FPS', min=1, max=30, default=10)
    scene.wfrl_capture_duration = bpy.props.FloatProperty(name='Duration (seconds)', min=.1, max=3600, default=10)
    persistent(_stop_recording)
    for handlers in (bpy.app.handlers.load_pre, bpy.app.handlers.undo_pre, bpy.app.handlers.redo_pre):
        if _stop_recording not in handlers:
            handlers.append(_stop_recording)


def unregister_properties():
    _stop_recording()
    for handlers in (bpy.app.handlers.load_pre, bpy.app.handlers.undo_pre, bpy.app.handlers.redo_pre):
        if _stop_recording in handlers:
            handlers.remove(_stop_recording)
    for name in ('wfrl_capture_directory', 'wfrl_capture_fps', 'wfrl_capture_duration'):
        if hasattr(bpy.types.Scene, name):
            delattr(bpy.types.Scene, name)


def status_for(scene):
    from ..home_state import TaskStatus
    job = _ACTIVE
    if job is None:
        return TaskStatus('recording')
    valid = not job._closed and job._session_valid()
    try:
        owned = job._scene == scene
    except ReferenceError:
        owned = False
    return TaskStatus('recording', True, owned, 'RECORDING' if valid else 'CANCELLING',
                      job._scene_name, '', '')
