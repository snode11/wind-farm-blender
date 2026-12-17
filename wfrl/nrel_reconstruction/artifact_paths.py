"""Locate signed NREL artifacts and publish complete output files atomically.

Frozen records keep their original spelling and bytes.  Only callers' paths
are relocated; verifying historical code may return a saved snapshot rather
than the current, subsequently edited implementation.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import stat
import uuid


NREL_DIRECTORY = Path("outputs/nrel-video-single-blade")
STAGE_DIRECTORIES = {
    "20261002-first": "stages/01-first-run",
    "20261002-second": "stages/02-second-run",
    "20261003-diagnostics": "stages/03-diagnostics",
    "20261003-p3-center-scale": "stages/04-p3-center-scale",
    "20261003-p4-greville": "stages/05-p4-greville",
    "20261003-p5-observation": "stages/06-p5-observation",
    "review-for-webgpt-20261002": "review/20261002-initial-materials",
}
MIGRATION_ORIGINALS = Path("review/layout-migration-20261003/originals")
REVIEW_FILES = {
    "review-for-webgpt-20261002.zip",
    "20261003-diagnostics-review.zip",
    "20261003-p3-center-scale-review.zip",
    "20261003-p3-center-scale-review.verification.json",
    "20261003-p4-greville-review.zip",
    "20261003-p4-greville-review.zip.sha256",
    "20261003-p5-observation-review.zip",
    "20261003-p5-observation-review.zip.sha256",
    "20261003-p5-observation-review.zip.validation.json",
}


def repository_root(start: str | os.PathLike | None = None) -> Path:
    """Find an enclosing checkout or source archive containing project tools."""
    candidate = Path(start if start is not None else __file__).resolve()
    if candidate.is_file():
        candidate = candidate.parent
    for parent in (candidate, *candidate.parents):
        if ((parent / "wfrl").is_dir()
                and ((parent / ".git").exists()
                     or ((parent / "pyproject.toml").is_file() and (parent / "scripts").is_dir()))):
            return parent
    raise FileNotFoundError(f"Cannot find WFRL repository above {candidate}")


def _recorded_relative(value: str | os.PathLike, root: Path) -> Path | None:
    """Extract repository-relative NREL paths, including another checkout."""
    path = Path(value).expanduser()
    parts = path.parts
    for index in range(len(parts) - 1):
        if parts[index:index + 2] == ("outputs", "nrel-video-single-blade"):
            return Path(*parts[index + 2:])
    if not path.is_absolute() and parts and (parts[0] in STAGE_DIRECTORIES or parts[0] in REVIEW_FILES):
        return path
    try:
        return path.relative_to(root / NREL_DIRECTORY)
    except ValueError:
        return None


def relocated_path(value: str | os.PathLike, *, root: str | os.PathLike | None = None) -> Path:
    """Return the current location of an old absolute or relative artifact path.

    Other relative paths are resolved against the checkout. New paths are idempotent;
    records may be read without modifying their JSON or requiring old symlinks.
    """
    checkout = Path(root).resolve() if root is not None else repository_root()
    relative = _recorded_relative(value, checkout)
    if relative is not None:
        if relative.parts and relative.parts[0] in STAGE_DIRECTORIES:
            relative = Path(STAGE_DIRECTORIES[relative.parts[0]], *relative.parts[1:])
        elif relative.parts and (relative.parts[0] in REVIEW_FILES
                                 or relative.parts[0].endswith(".zip")
                                 or ".zip." in relative.parts[0]):
            relative = Path("review", relative)
        return (checkout / NREL_DIRECTORY / relative).resolve()
    path = Path(value).expanduser()
    return (path if path.is_absolute() else checkout / path).resolve()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def frozen_path(value: str | os.PathLike, expected_sha256: str, *,
                root: str | os.PathLike | None = None) -> Path:
    """Locate bytes matching a historical signature, or fail explicitly.

    The current relocated file is tried first, then its visible migration
    original.  Saved experiment implementations can verify a historical source
    signature after current code changes, without claiming current source
    identity.  The returned path tells callers which bytes were verified.
    """
    checkout = Path(root).resolve() if root is not None else repository_root()
    current = relocated_path(value, root=checkout)
    candidates = [current]
    relative = _recorded_relative(value, checkout)
    nrel_root = checkout / NREL_DIRECTORY
    if relative is not None:
        # Backup paths retain the pre-migration stage names.
        for old, new in STAGE_DIRECTORIES.items():
            try:
                relative = Path(old) / relative.relative_to(new)
                break
            except ValueError:
                pass
        candidates.append(nrel_root / MIGRATION_ORIGINALS / relative)
    try:
        source_relative = current.relative_to(checkout)
    except ValueError:
        source_relative = None
    if source_relative is not None and source_relative.parts[:1] in {("wfrl",), ("scripts",), ("tests",), ("docs",)}:
        candidates.append(nrel_root / MIGRATION_ORIGINALS / "repository" / source_relative)
        for snapshot in ("stages/02-second-run/baseline-code",
                         "stages/05-p4-greville/implementation",
                         "stages/06-p5-observation/implementation",
                         "review/20261002-initial-materials/optional_code"):
            candidates.append(nrel_root / snapshot / source_relative)
    for candidate in dict.fromkeys(candidates):
        if candidate.is_file() and _sha256(candidate) == expected_sha256:
            return candidate
    raise RuntimeError(f"No saved artifact matches frozen SHA256 {expected_sha256}: {value}")


@contextmanager
def atomic_path(path, *, exclusive=False):
    """Yield an owned staging path; publish only after its writer has closed it.

    Each artifact is atomic independently. This is not a multi-file transaction.
    Exclusive publication preserves create-only semantics without a check race.
    """
    path = Path(path)
    temporary = None
    try:
        while temporary is None:
            candidate = path.with_name(f".{path.stem}-{uuid.uuid4().hex}{path.suffix}")
            try:
                descriptor = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
            except FileExistsError:
                continue
            temporary = candidate
            os.close(descriptor)
        yield temporary
        if not exclusive:
            try:
                mode = path.lstat().st_mode
            except FileNotFoundError:
                pass
            else:
                if stat.S_ISREG(mode):
                    temporary.chmod(stat.S_IMODE(mode))
        # Windows fsync (FlushFileBuffers) needs a writable handle; "r+b" neither truncates nor changes bytes.
        with temporary.open("r+b") as handle:
            os.fsync(handle.fileno())
        if exclusive:
            os.link(temporary, path)
        else:
            os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@contextmanager
def atomic_open(path, mode="w", **kwargs):
    """Open a text or binary artifact for atomic replacement or exclusive creation."""
    if mode not in {"w", "wb", "x", "xb"}:
        raise ValueError("Atomic artifact mode must be w, wb, x or xb")
    with atomic_path(path, exclusive=mode.startswith("x")) as temporary:
        if mode.endswith("b"):
            handle = temporary.open("wb", **kwargs)
        else:
            handle = temporary.open("w", encoding=kwargs.pop("encoding", "utf-8"), **kwargs)
        with handle:
            yield handle


def atomic_write_text(path, text, **kwargs):
    with atomic_open(path, **kwargs) as handle:
        return handle.write(text)


def save_image(image, path, **kwargs):
    with atomic_path(path) as temporary:
        image.save(temporary, **kwargs)


def save_numpy(writer, path, *args, **kwargs):
    with atomic_open(path, "wb") as handle:
        writer(handle, *args, **kwargs)


def save_figure(figure, path, **kwargs):
    from matplotlib import pyplot as plt
    try:
        with atomic_path(path) as temporary:
            figure.savefig(temporary, **kwargs)
    finally:
        plt.close(figure)
