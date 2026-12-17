"""Atomic checkpoint writers sync staged files through a writable handle, as Windows requires."""
import os

import pytest
import torch

from wfrl import training_integrity as integrity


def require_writable_fsync(monkeypatch):
    """Make POSIX fsync reject read-only descriptors like Windows FlushFileBuffers does."""
    synced = []
    if os.name == "nt":
        real = os.fsync

        def fsync(fd):
            real(fd)
            synced.append(fd)
    else:
        fcntl = pytest.importorskip("fcntl")
        real = os.fsync

        def fsync(fd):
            if fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY:
                raise OSError(9, "Bad file descriptor (read-only handle)")
            real(fd)
            synced.append(fd)
    monkeypatch.setattr(os, "fsync", fsync)
    return synced


@pytest.mark.parametrize("exclusive", [False, True])
def test_atomic_write_syncs_through_writable_handle_without_changing_bytes(tmp_path, monkeypatch, exclusive):
    synced = require_writable_fsync(monkeypatch)
    target = tmp_path / "artifact.bin"
    payload = bytes(range(256)) * 4
    integrity.atomic_write(target, lambda temporary: temporary.write_bytes(payload),
                           lambda temporary: None, exclusive=exclusive)
    assert target.read_bytes() == payload
    assert len(synced) == 1
    assert [path.name for path in tmp_path.iterdir()] == ["artifact.bin"]


def test_checkpoint_round_trips_under_writable_fsync_requirement(tmp_path, monkeypatch):
    require_writable_fsync(monkeypatch)
    target = tmp_path / "checkpoint.pt"
    integrity.save_checkpoint_exclusive({"step": 3, "weights": torch.arange(4.0)}, target)
    loaded = torch.load(target, map_location="cpu", weights_only=False)
    assert loaded["step"] == 3 and torch.equal(loaded["weights"], torch.arange(4.0))
