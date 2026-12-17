import os

import numpy as np
from PIL import Image
import pytest

from wfrl.nrel_reconstruction import artifact_paths


def test_staged_path_is_published_only_after_a_successful_exit(tmp_path):
    target = tmp_path / "contour.bin"
    target.write_bytes(b"original")
    with artifact_paths.atomic_path(target) as staged:
        staged.write_bytes(b"complete contour")
        assert target.read_bytes() == b"original"
    assert target.read_bytes() == b"complete contour"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize("exists", [False, True])
def test_aborted_writer_discards_only_its_staging_file(tmp_path, exists):
    target = tmp_path / "slice.csv"
    if exists:
        target.write_bytes(b"previous")
    with pytest.raises(OSError, match="interrupted"):
        with artifact_paths.atomic_open(target, "wb") as stream:
            stream.write(b"partial")
            raise OSError("interrupted")
    if exists:
        assert target.read_bytes() == b"previous"
    assert list(tmp_path.iterdir()) == ([target] if exists else [])


def test_exclusive_writers_preserve_the_first_published_record(tmp_path):
    target = tmp_path / "review.json"
    with pytest.raises(FileExistsError):
        with artifact_paths.atomic_open(target, "x") as pending:
            pending.write("unpublished")
            assert not target.exists()
            with artifact_paths.atomic_open(target, "x") as first:
                first.write("first complete record")
            assert target.read_text(encoding="utf-8") == "first complete record"
    assert target.read_text(encoding="utf-8") == "first complete record"
    assert list(tmp_path.iterdir()) == [target]


def test_text_numpy_and_image_artifacts_reopen_at_the_requested_paths(tmp_path):
    text = tmp_path / "標註.txt"
    artifact_paths.atomic_write_text(text, "葉尖 Δ")
    assert text.read_bytes() == "葉尖 Δ".encode("utf-8")

    array = np.array([[3, -4]], dtype=np.int16)
    archive = tmp_path / "contour.npz"
    artifact_paths.save_numpy(np.savez_compressed, archive, contour=array)
    with np.load(archive, allow_pickle=False) as data:
        assert data.files == ["contour"]
        assert data["contour"].dtype == array.dtype
        np.testing.assert_array_equal(data["contour"], array)

    path = tmp_path / "mask.png"
    mask = Image.new("L", (2, 1))
    mask.putdata([0, 255])
    artifact_paths.save_image(mask, path)
    with Image.open(path) as image:
        assert image.format == "PNG"
        assert image.size == mask.size
        assert image.tobytes() == mask.tobytes()
    assert set(tmp_path.iterdir()) == {text, archive, path}


def _require_writable_fsync(monkeypatch):
    """Make POSIX fsync reject read-only descriptors like Windows FlushFileBuffers does."""
    synced = []
    real = os.fsync
    if os.name == "nt":
        def fsync(fd):
            real(fd)
            synced.append(fd)
    else:
        fcntl = pytest.importorskip("fcntl")

        def fsync(fd):
            if fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY:
                raise OSError(9, "Bad file descriptor (read-only handle)")
            real(fd)
            synced.append(fd)
    monkeypatch.setattr(os, "fsync", fsync)
    return synced


@pytest.mark.parametrize("exclusive", [False, True])
def test_staged_path_syncs_through_a_writable_handle(tmp_path, monkeypatch, exclusive):
    synced = _require_writable_fsync(monkeypatch)
    target = tmp_path / "contour.bin"
    with artifact_paths.atomic_path(target, exclusive=exclusive) as staged:
        staged.write_bytes(b"complete contour")
    assert target.read_bytes() == b"complete contour"
    assert len(synced) == 1
    assert list(tmp_path.iterdir()) == [target]
