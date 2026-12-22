"""File export and owned RTSP processes, independent of Blender's UI thread."""
from __future__ import annotations

import atexit
import ctypes
import errno
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from typing import NamedTuple
import unicodedata


def video_path(value):
    path = Path(value).expanduser().resolve()
    if not path.is_file() or path.suffix.lower() != '.mp4':
        raise ValueError('请选择已有的 MP4 相机视频')
    return path


def executable(value, name):
    if value:
        path = Path(value).expanduser()
        if path.is_file():
            return str(path.resolve())
        raise ValueError(f'{name} 路径不存在，请在视频输出设置中重新选择')
    path = shutil.which(name)
    if path:
        return path
    raise ValueError(f'未找到 {name}，请在视频输出设置中选择可执行文件')


def server_config(port, lan=False):
    if not 1024 <= int(port) <= 65535:
        raise ValueError('RTSP 端口必须在 1024–65535 之间')
    host = '0.0.0.0' if lan else '127.0.0.1'
    return (f'logLevel: info\nrtspAddress: {host}:{int(port)}\nrtspTransports: [tcp]\n'
            'writeQueueSize: 8192\nrtmp: no\nhls: no\nwebrtc: no\nsrt: no\n'
            'moq: no\napi: no\nmetrics: no\npprof: no\nplayback: no\n'
            'authMethod: internal\nauthInternalUsers:\n'
            '  - user: any\n    ips: [127.0.0.1, "::1"]\n    permissions:\n'
            '      - action: publish\n        path: windfarm/camera1\n'
            '  - user: any\n    ips: []\n    permissions:\n'
            '      - action: read\n        path: windfarm/camera1\n'
            'paths:\n  windfarm/camera1:\n    source: publisher\n    overridePublisher: no\n')


def _spawn(command, log):
    options = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
    return subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log,
                            stderr=subprocess.STDOUT, **options)


def _tail(handle):
    size = os.fstat(handle.fileno()).st_size
    # Logs are diagnostics, not permanent frame archives.
    offset = max(0, size - 8192)
    if hasattr(os, 'pread'):
        data = os.pread(handle.fileno(), 8192, offset)
    else:
        # A separate open keeps the child process's shared write offset intact.
        with open(handle.name, 'rb') as reader:
            reader.seek(offset)
            data = reader.read(8192)
    text = data.decode('utf-8', errors='replace')
    if size > 1024 * 1024:
        handle.seek(0)
        handle.truncate()
    return text


class Stream:
    def __init__(self):
        self.server = self.publisher = None
        self.directory = None
        self.logs = []
        self.state = 'STOPPED'
        self.message = 'RTSP 未启动'
        self.url = ''
        self._stop_thread = None
        self._stop_result = None

    def _settle_stop(self):
        if self._stop_result is not None and (
                self._stop_thread is None or not self._stop_thread.is_alive()):
            self._state, self.message = self._stop_result
            self._stop_result = None

    @property
    def state(self):
        self._settle_stop()
        return self._state

    @state.setter
    def state(self, value):
        self._state = value

    @property
    def active(self):
        self._settle_stop()
        return (self._state == 'STOPPING'
                or (self._stop_thread is not None and self._stop_thread.is_alive())
                or self.server is not None or self.publisher is not None)

    def start(self, video, ffmpeg='', mediamtx='', port=8554, lan=False):
        if self.active:
            raise RuntimeError('RTSP 已在运行，请先停止')
        path = video_path(video)
        ffmpeg = executable(ffmpeg, 'ffmpeg')
        mediamtx = executable(mediamtx, 'mediamtx')
        config = server_config(port, lan)
        self.url = f'rtsp://127.0.0.1:{int(port)}/windfarm/camera1'
        self.command = [ffmpeg, '-hide_banner', '-loglevel', 'warning', '-nostdin',
                        '-re', '-stream_loop', '-1', '-i', str(path), '-map', '0:v:0',
                        '-an', '-c:v', 'copy', '-progress', 'pipe:1',
                        '-rtsp_transport', 'tcp', '-f', 'rtsp', self.url]
        self.directory = tempfile.TemporaryDirectory(prefix='wfrl-rtsp-')
        config_path = Path(self.directory.name) / 'mediamtx.yml'
        try:
            config_path.write_text(config, encoding='utf-8')
            for _ in range(2):
                self.logs.append(tempfile.NamedTemporaryFile(mode='w+b', dir=self.directory.name,
                                                             suffix='.log', delete=False))
            self.server = _spawn([mediamtx, str(config_path)], self.logs[0])
        except BaseException:
            self._release()
            raise
        self.state, self.message = 'STARTING', '正在启动 RTSP…'
        self.deadline = time.monotonic() + 15

    def poll(self):
        if not self.active or self.state == 'STOPPING':
            return
        if self.state == 'ERROR':
            if all(process is None or process.poll() is not None
                   for process in (self.publisher, self.server)):
                self._release()
            return
        server_log = _tail(self.logs[0])
        if self.server.poll() is not None:
            return self.fail('RTSP 服务退出；检查端口是否被占用。' + server_log[-600:])
        listening = 'listener opened on' in server_log or 'started with listeners on' in server_log
        if self.publisher is None and listening:
            try:
                self.publisher = _spawn(self.command, self.logs[1])
            except OSError as exc:
                return self.fail(str(exc))
        if self.publisher is not None:
            publisher_log = _tail(self.logs[1])
            if self.publisher.poll() is not None:
                return self.fail('推流失败：' + publisher_log[-600:])
            if 'is publishing to path' in server_log and 'frame=' in publisher_log:
                self.state, self.message = 'RUNNING', '正在循环输出所选视频'
        if self.state == 'STARTING' and time.monotonic() > self.deadline:
            self.fail('RTSP 启动超时，请检查视频格式和工具路径')

    def fail(self, message):
        self.stop(error=message)

    def stop(self, *, error=''):
        if not self.active or self.state == 'STOPPING':
            return
        worker = threading.Thread(target=self._stop_processes, args=(error,),
                                  name='wfrl-rtsp-stop', daemon=True)
        self._stop_thread = worker
        self.state, self.message = 'STOPPING', error or '正在停止 RTSP…'
        try:
            worker.start()
        except BaseException as exc:
            if worker.ident is None:
                self._stop_thread = None
                self.state, self.message = 'ERROR', f'{error} 无法启动 RTSP 停止线程：{exc}'.strip()
            raise

    def _stop_processes(self, error):
        processes = [process for process in (self.publisher, self.server)
                     if process is not None and process.poll() is None]
        for method in ('terminate', 'kill'):
            for process in processes:
                try:
                    getattr(process, method)()
                except OSError:
                    pass  # A failed signal must never prevent stopping the other process.
            deadline = time.monotonic() + 2
            for process in processes:
                try:
                    process.wait(timeout=max(0., deadline - time.monotonic()))
                except (OSError, subprocess.TimeoutExpired):
                    pass
            processes = [process for process in processes if process.poll() is None]
            if not processes:
                break
        if processes:
            self._stop_result = 'ERROR', error + ' RTSP 进程未退出，仍保留进程控制。'
            return
        try:
            self._release()
        except OSError as exc:
            error = f'{error} RTSP 临时文件清理失败：{exc}'.strip()
        self._stop_result = ('ERROR', error) if error else ('STOPPED', 'RTSP 已停止')

    def _release(self):
        for log in self.logs:
            log.close()
        self.logs = []
        try:
            if self.directory:
                self.directory.cleanup()
        finally:
            self.directory = None
            self.publisher = self.server = None

    def close(self):
        if self._stop_thread is not None and self._stop_thread.is_alive():
            self._stop_thread.join(timeout=4.1)
        elif self.active:
            self._stop_processes('')
        self._settle_stop()


_publish_lock = threading.Lock()


def _entry_stat(target):
    try:
        return target.lstat()
    except FileNotFoundError:
        return None


def _publish_target_stat(target):
    info = _entry_stat(target)
    if info is not None and not stat.S_ISREG(info.st_mode):
        raise ValueError(f'视频输出目标必须是普通文件：{target}')
    return info


def _publish_path_key(path):
    name = str(path)
    if sys.platform == 'darwin':
        return unicodedata.normalize('NFD', name.casefold())
    return os.path.normcase(name)


class _PublishTarget(NamedTuple):
    requested: Path
    path: Path
    ancestor: Path
    ancestor_stat: os.stat_result
    original: os.stat_result | None


def _publish_ancestor(target):
    for parent in target.parents:
        try:
            info = parent.stat()
        except FileNotFoundError:
            if _entry_stat(parent) is not None:
                raise ValueError(f'视频输出目录链接无效：{parent}') from None
            continue
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f'视频输出目录无效：{parent}')
        return parent, info
    raise ValueError(f'视频输出目录无效：{target.parent}')


def validate_publish_targets(targets):
    """Validate and freeze independent destinations without creating anything."""
    paths, files, plan = {}, {}, []
    for target in (Path(value).absolute() for value in targets):
        if target.name in {'', '..'} or (os.name == 'nt' and target.is_reserved()):
            raise ValueError(f'无效的视频输出文件名：{target}')
        try:
            resolved = target.parent.resolve() / target.name
            ancestor, ancestor_stat = _publish_ancestor(target)
            if resolved.parent != target.parent:
                ancestor, ancestor_stat = _publish_ancestor(resolved)
            info = _publish_target_stat(resolved)
        except (OSError, RuntimeError) as exc:
            raise ValueError(f'无法访问视频输出路径：{target}（{exc}）') from exc
        key = _publish_path_key(resolved)
        identity = (info.st_dev, info.st_ino) if info is not None and info.st_ino else None
        duplicate = paths.get(key) or files.get(identity)
        if duplicate is not None:
            raise ValueError(f'视频输出目标重复：{duplicate} 与 {target}')
        paths[key] = resolved
        plan.append(_PublishTarget(target, resolved, ancestor, ancestor_stat, info))
        if identity is not None:
            files[identity] = target
    for path in paths.values():
        for parent in path.parents:
            if _publish_path_key(parent) in paths:
                raise ValueError(f'视频输出文件和目录冲突：{parent} 与 {path}')
    return tuple(plan)


def _file_stamp(info):
    if info is None:
        return None
    # ctime is left out: extended attributes, links and renames change it without changing the contents.
    return info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns


def _verify_publish_target(output):
    target = output.requested
    try:
        ancestor_stat = output.ancestor.lstat()
        same_parent = (target.parent.resolve() == output.path.parent
                       and stat.S_ISDIR(ancestor_stat.st_mode)
                       and os.path.samestat(ancestor_stat, output.ancestor_stat))
    except (OSError, RuntimeError) as exc:
        raise RuntimeError(f'无法核对视频输出目标的目录：{target}（{exc}）') from exc
    if not same_parent:
        raise RuntimeError(f'视频输出目标的目录已发生变化：{target}')
    if _file_stamp(_entry_stat(output.path)) != _file_stamp(output.original):
        raise RuntimeError(f'视频输出目标在预检后发生变化：{target}')


def _capture_down_entry(target, captured, expected, retained):
    """Move a live entry atomically and verify the entry that actually moved."""
    conflict = f'视频输出目标已被其他写入更改：{target}'
    if _file_stamp(_entry_stat(target)) != expected:
        raise RuntimeError(conflict)
    try:
        os.replace(target, captured)
        if _file_stamp(captured.lstat()) != expected:
            raise RuntimeError(conflict)
    except BaseException as exc:
        retained.add(captured.parent)
        try:
            if _entry_stat(captured) is not None:
                _commit_export(captured, target)
                captured.unlink(missing_ok=True)
        except BaseException as recovery_error:
            raise RuntimeError(f'{exc}。恢复失败：{recovery_error}。请检查 {target} 和暂存路径 {captured}') from recovery_error
        retained.discard(captured.parent)
        raise


def _commit_down_outputs(staged, retained):
    for _, output in staged:
        _verify_publish_target(output)
    originals = {output.path: _file_stamp(output.original) for _, output in staged}
    attempted, published = [], set()
    publishing = None
    try:
        for temporary, output in staged:
            _verify_publish_target(output)
            target = output.path
            staged_stat = temporary.lstat()
            if not stat.S_ISREG(staged_stat.st_mode):
                raise ValueError(f'视频输出暂存文件必须是普通文件：{temporary}')
            original = originals[target]
            stamp = _file_stamp(staged_stat)
            backup = temporary.with_name('previous') if original is not None else None
            attempted.append((temporary, target, backup, stamp))
            if backup is not None:
                _capture_down_entry(target, backup, original, retained)
            publishing = target
            _commit_export(temporary, target)
            published.add(target)
            publishing = None
    except BaseException as exc:
        recovery_errors = []
        for temporary, target, backup, stamp in reversed(attempted):
            if temporary.parent in retained:
                continue
            try:
                if target in published or (publishing == target and _file_stamp(_entry_stat(target)) == stamp):
                    _capture_down_entry(target, temporary.with_name('rollback'), stamp, retained)
                backup_info = _entry_stat(backup) if backup is not None else None
                if backup_info is not None:
                    if _file_stamp(backup_info) != originals[target]:
                        raise RuntimeError(f'视频输出备份已发生变化：{backup}')
                    _commit_export(backup, target)
            except BaseException as error:
                if backup is not None:
                    retained.add(backup.parent)
                    recovery_errors.append(f'{error}。请检查 {target} 和备份路径 {backup}')
                else:
                    recovery_errors.append(str(error))
        if recovery_errors:
            raise RuntimeError(f'{exc}。恢复失败：' + '；'.join(recovery_errors)) from exc
        raise


def cleanup_owned_directories(owned):
    """Retry removal only while a private directory still has its acquired identity."""
    errors = []
    for directory, expected in tuple(owned.items()):
        try:
            current = _entry_stat(directory)
            if current is None:
                del owned[directory]
                continue
            if not stat.S_ISDIR(current.st_mode) or not os.path.samestat(current, expected):
                del owned[directory]
                raise RuntimeError(f'暂存目录归属已改变，保留路径：{directory}')
            shutil.rmtree(directory)
        except (OSError, RuntimeError) as exc:
            errors.append(f'{directory}：{exc}')
        else:
            del owned[directory]
    if errors:
        raise RuntimeError('暂存清理失败：' + '；'.join(errors))


def publish_staged(movies, sidecar_path, sidecar, label, *, preflight=None, cleanup=None):
    """Move private rendered movies and JSON to per-destination staging.

    A Path sidecar is an already completed private JSON file.
    Preflight records which destination entries the caller authorized overwriting.
    When omitted, the destinations are frozen when publication begins.
    Invalid targets raise ValueError before staging. Overwriting moves the existing entry
    aside before exclusive publication. On failure, restore prior entries where possible
    and retain displaced entries whose restoration fails.
    """
    from .atomic_json import write_json

    outputs = [(source, Path(target).absolute()) for source, target in movies]
    outputs.append((sidecar if isinstance(sidecar, Path) else None, Path(sidecar_path).absolute()))
    with _publish_lock:
        requested = tuple(target for _, target in outputs)
        if preflight is None:
            preflight = validate_publish_targets(requested)
        elif requested != tuple(output.requested for output in preflight):
            raise ValueError('视频输出目标与预检路径不一致')
        staged, retained = [], set()
        owned = {} if cleanup is None else cleanup
        failure = None
        try:
            for output in preflight:
                _verify_publish_target(output)
            for (source, _), output in zip(outputs, preflight):
                target = output.path
                target.parent.mkdir(parents=True, exist_ok=True)
                directory = Path(tempfile.mkdtemp(prefix='.wfrl-down-', dir=target.parent))
                owned[directory] = directory.lstat()
                temporary = directory / 'new'
                staged.append((temporary, output))
                if source is None:
                    write_json(temporary, sidecar)
                else:
                    shutil.move(str(source), str(temporary))
            _commit_down_outputs(staged, retained)
        except BaseException as exc:
            failure = exc
            if isinstance(exc, (OSError, ValueError, TypeError, RuntimeError)):
                raise RuntimeError(f'{label}写出失败：{exc}') from exc
            raise
        finally:
            # Recovery backups require user inspection and are never deletion retries.
            for directory in retained:
                owned.pop(directory, None)
            try:
                cleanup_owned_directories(owned)
            except RuntimeError as exc:
                if failure is not None:
                    raise RuntimeError(f'{label}写出失败：{failure}；{exc}') from failure
                raise


def _commit_export(source, destination):
    """Publish complete bytes under an exclusive target name on the same filesystem."""
    if os.name == 'nt':
        os.rename(source, destination)
        return
    libc = ctypes.CDLL(None, use_errno=True)
    function = None
    if sys.platform == 'darwin' and hasattr(libc, 'renamex_np'):
        function = libc.renamex_np
        function.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        args = (os.fsencode(source), os.fsencode(destination), 0x00000004)
    elif sys.platform.startswith('linux') and hasattr(libc, 'renameat2'):
        function = libc.renameat2
        function.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        args = (-100, os.fsencode(source), -100, os.fsencode(destination), 1)
    if function is not None:
        function.restype = ctypes.c_int
        if function(*args) == 0:
            return
        code = ctypes.get_errno()
        if code not in {errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP}:
            raise OSError(code, os.strerror(code), str(destination))
    if os.path.isdir(source) and not os.path.islink(source):
        # Directories cannot be hard linked. Claim the name exclusively; rename then replaces
        # the claimed directory atomically and fails if anything was written into it.
        os.mkdir(destination)
        try:
            os.rename(source, destination)
        except OSError:
            try:
                os.rmdir(destination)
            except OSError:
                pass  # Another writer's content stays at the destination.
            raise
        return
    os.link(source, destination, follow_symlinks=False)


class Export:
    def __init__(self):
        self.thread = None
        self.state = 'IDLE'
        self._state_lock = threading.Lock()
        self.cancelled = threading.Event()
        self.done_bytes = self.total_bytes = 0
        self.message = '导出所选视频为 MP4'
        self.error = ''
        self.source_path = self.output_path = ''
        self._source_identity = None
        self._staging = None
        self._exit_janitor = None
        self._result = None

    @staticmethod
    def _identity(stat):
        identity = stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns
        return identity if os.name == 'nt' else (*identity, stat.st_ctime_ns)

    def _workers_active(self):
        return any(worker is not None and worker.is_alive()
                   for worker in (self.thread, self._exit_janitor))

    def _settle(self):
        with self._state_lock:
            if self._result is not None and not self._workers_active():
                self._state, self.message, self.error, self.output_path = self._result
                self._result = None

    @property
    def state(self):
        self._settle()
        return self._state

    @state.setter
    def state(self, value):
        self._state = value

    @property
    def active(self):
        self._settle()
        return self._workers_active()

    def start(self, video, output):
        if self.active:
            raise RuntimeError('已有视频正在导出')
        source, target = video_path(video), Path(os.path.abspath(Path(output).expanduser()))
        if target.suffix.lower() != '.mp4':
            raise ValueError('输出文件必须使用 .mp4 后缀')
        if target == source or os.path.lexists(target):
            raise FileExistsError('目标文件已存在，请另选文件名；不会覆盖源视频')
        if not target.parent.is_dir():
            raise ValueError('输出目录不存在')
        identity = self._identity(source.stat())
        self.cancelled.clear()
        self.done_bytes, self.total_bytes = 0, identity[2]
        self.message, self.error, self.state = '正在导出 MP4…', '', 'RUNNING'
        self.source_path, self.output_path = str(source), ''
        self._source_identity = identity
        self._staging = dict(owned={}, ready=threading.Event())
        if os.name == 'posix':
            self._exit_janitor = threading.Thread(target=self._cleanup_on_exit,
                                                 args=(self._staging,),
                                                 name='wfrl-export-cleanup', daemon=True)
            self._exit_janitor.start()
        self.thread = threading.Thread(target=self._copy, args=(source, target), daemon=True)
        try:
            self.thread.start()
        except Exception:
            self._staging['ready'].set()
            raise

    def _copy(self, source, target):
        stage = self._staging
        directory = None
        owned = stage['owned'] if stage is not None else {}
        terminal, message, error, output = 'FAILED', '', '', ''
        try:
            if self.cancelled.is_set():
                raise InterruptedError
            # A private directory identifies incomplete copies even after a bounded shutdown.
            directory = Path(tempfile.mkdtemp(prefix='.wfrl-video-export-', dir=target.parent))
            owned[directory] = directory.lstat()
            if stage is not None:
                stage['directory'] = directory
            if self.cancelled.is_set():
                raise InterruptedError
            marker, staging = directory / 'owner.json', directory / 'video.part'
            with marker.open('x', encoding='utf-8') as handle:
                owned[marker] = os.fstat(handle.fileno())
                json.dump(dict(source=str(source), destination=str(target)), handle)
            if self.cancelled.is_set():
                raise InterruptedError
            with source.open('rb') as incoming, staging.open('xb') as outgoing:
                owned[staging] = os.fstat(outgoing.fileno())
                if (self._source_identity is not None and
                        self._identity(os.fstat(incoming.fileno())) != self._source_identity):
                    raise ValueError('源视频在导出期间发生变化，请等待源文件写入完成后重试')
                while block := incoming.read(4 * 1024 * 1024):
                    if self.cancelled.is_set():
                        raise InterruptedError
                    outgoing.write(block)
                    self.done_bytes += len(block)
                if self.cancelled.is_set():
                    raise InterruptedError
                outgoing.flush()
                os.fsync(outgoing.fileno())
                if self._source_identity is not None and (
                        self._identity(os.fstat(incoming.fileno())) != self._source_identity
                        or self._identity(source.stat()) != self._source_identity
                        or self.done_bytes != self.total_bytes):
                    raise ValueError('源视频在导出期间发生变化，请等待源文件写入完成后重试')
            with self._state_lock:
                if self.cancelled.is_set():
                    raise InterruptedError
                self.state, self.message = 'COMMITTING', '正在提交 MP4…'
            _commit_export(staging, target)
            terminal, message, output = 'SUCCEEDED', '已导出：' + str(target), str(target)
        except InterruptedError:
            terminal, message = 'CANCELLED', '导出已取消'
        except Exception as exc:
            message = error = str(exc)
        finally:
            try:
                self._discard_staging(directory, owned)
            except OSError as exc:
                if terminal == 'SUCCEEDED':
                    message += '；暂存清理失败：' + str(exc)
                else:
                    terminal, error = 'FAILED', f'暂存清理失败：{exc}'
                    message = error
            with self._state_lock:
                self._result = terminal, message, error, output
            if stage is not None:
                stage['ready'].set()

    @classmethod
    def _discard_staging(cls, directory, owned):
        if directory is None or not cls._is_owned(directory, owned):
            return
        for path in (directory / 'video.part', directory / 'owner.json'):
            if cls._is_owned(path, owned):
                path.unlink(missing_ok=True)
        if cls._is_owned(directory, owned):
            try:
                directory.rmdir()
            except FileNotFoundError:
                pass

    @classmethod
    def _cleanup_on_exit(cls, stage):
        stage['ready'].wait()
        if stage.get('exit'):
            try:
                cls._discard_staging(stage.get('directory'), stage['owned'].copy())
            except OSError:
                pass  # Preserve any entries whose ownership or removal could not be established.

    @staticmethod
    def _is_owned(path, owned):
        expected = owned.get(path)
        if expected is None:
            return False
        try:
            current = path.lstat()
        except FileNotFoundError:
            return False
        return (current.st_dev, current.st_ino) == (expected.st_dev, expected.st_ino)

    def stop(self, timeout=.05):
        with self._state_lock:
            worker = self.thread
            if self._workers_active() and self._state == 'RUNNING':
                self.cancelled.set()
                self.state, self.message = 'CANCELLING', '取消已请求，等待文件 I/O 结束'
        if worker is not None:
            worker.join(timeout=max(0., timeout))
        return not self.active

    def close(self):
        self.stop(timeout=0)
        with self._state_lock:
            if self._state != 'CANCELLING' or self._exit_janitor is None:
                return
            self._staging['exit'] = True
            self._staging['ready'].set()
            janitor = self._exit_janitor
        janitor.join(timeout=.2)

    def status(self):
        self._settle()
        with self._state_lock:
            return (self._state, self._workers_active(), self.done_bytes, self.total_bytes,
                    self.error, self.output_path, self.message)


stream = globals().get('stream') or Stream()
export = globals().get('export') or Export()


def shutdown():
    stream.stop()
    export.stop(timeout=0)


def _close():
    export.close()
    stream.close()


atexit.register(_close)


def status_for(scene=None):
    """Immutable values for global file-copy and streaming consumers."""
    return (*export.status(), stream.state, stream.active, stream.message, stream.url)
