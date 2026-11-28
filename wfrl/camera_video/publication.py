"""Complete-file publication with an exclusive destination name."""
from __future__ import annotations

import ctypes
import errno
import os
from pathlib import Path
import secrets
import shutil
import stat
import sys
import tempfile


def open_staging(directory, prefix, *, preserve_mode_of=None, text=False):
    """Create a new private-name staging file and return ``(path, handle)``.

    The file gets the permissions an ordinary ``open()`` would give under the
    process umask. When ``preserve_mode_of`` names an existing file, its mode
    is copied instead, so replacing a file keeps its permissions.
    """
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
    for _ in range(100):
        path = Path(directory) / f'{prefix}{secrets.token_hex(8)}'
        try:
            fd = os.open(path, flags, 0o666)
        except FileExistsError:
            continue
        break
    else:
        raise FileExistsError(errno.EEXIST, 'No unused staging name', str(directory))
    try:
        if preserve_mode_of is not None and hasattr(os, 'fchmod'):
            try:
                os.fchmod(fd, stat.S_IMODE(os.stat(preserve_mode_of).st_mode))
            except FileNotFoundError:
                pass
        if text:
            handle = os.fdopen(fd, 'w', encoding='utf-8')
        else:
            handle = os.fdopen(fd, 'wb')
    except BaseException:
        os.close(fd)
        path.unlink(missing_ok=True)
        raise
    return path, handle


def commit_exclusive(source, destination):
    """Move a same-filesystem staging file without replacing any directory entry."""
    source, destination = Path(source), Path(destination)
    if os.name == 'nt':
        os.rename(source, destination)  # Windows rename fails if the name exists.
        return
    libc = ctypes.CDLL(None, use_errno=True)
    function = None
    if sys.platform == 'darwin' and hasattr(libc, 'renamex_np'):
        function = libc.renamex_np
        function.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        args = (os.fsencode(source), os.fsencode(destination), 0x00000004)  # RENAME_EXCL
    elif sys.platform.startswith('linux') and hasattr(libc, 'renameat2'):
        function = libc.renameat2
        function.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        args = (-100, os.fsencode(source), -100, os.fsencode(destination), 1)  # RENAME_NOREPLACE
    if function is not None:
        function.restype = ctypes.c_int
        if function(*args) == 0:
            return
        code = ctypes.get_errno()
        if code not in {errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP}:
            raise OSError(code, os.strerror(code), str(destination))
    os.link(source, destination, follow_symlinks=False)
    source.unlink()


def preflight(destination):
    """Check complete-file commit and collision protection on the actual target FS."""
    destination = Path(destination)
    if os.path.lexists(destination):
        raise FileExistsError(destination)
    with tempfile.TemporaryDirectory(prefix='.wfrl-publish-check-', dir=destination.parent) as directory:
        root = Path(directory)
        source, target, collision = (root / name for name in ('source', 'target', 'collision'))
        source.write_bytes(b'wfrl publication probe')
        commit_exclusive(source, target)
        collision.write_bytes(b'preserve this entry')
        try:
            commit_exclusive(target, collision)
        except FileExistsError:
            pass
        else:
            raise OSError('Target filesystem cannot protect an occupied output name')
        if collision.read_bytes() != b'preserve this entry':
            raise OSError('Target filesystem replaced an occupied output name')


def publish(source, destination, *, before_commit=None, on_stage=None):
    """Copy to a private target-FS staging file, flush, then commit exclusively.

    Callbacks can record the staging identity at creation and verify its complete
    contents before committing, including recovery after an interrupted status write.
    """
    source, destination = Path(source), Path(destination)
    if os.path.lexists(destination):
        raise FileExistsError(destination)
    staging, identity = None, None
    try:
        staging, handle = open_staging(destination.parent, '.wfrl-video-')
        with handle:
            identity = os.fstat(handle.fileno())
            if on_stage is not None:
                on_stage(staging, identity)
            with source.open('rb') as incoming:
                shutil.copyfileobj(incoming, handle)
            handle.flush()
            os.fsync(handle.fileno())
            identity = os.fstat(handle.fileno())
        if before_commit is not None:
            before_commit(staging, identity)
        commit_exclusive(staging, destination)
    finally:
        if staging is not None:
            try:
                current = staging.lstat()
                if identity is not None and (current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino):
                    staging.unlink()
            except FileNotFoundError:
                pass
