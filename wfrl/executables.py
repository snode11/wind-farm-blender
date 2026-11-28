"""Locate solver executables and scratch space of the running Python environment."""
import os
from pathlib import Path
import shutil
import sys
import tempfile


def environment_executable(name):
    """Prefer the tool installed beside this Python (conda bin, Scripts, Library/bin), then PATH.

    Returns the bare name when nothing is found so the caller reports the missing tool.
    """
    root = Path(sys.executable).parent
    for folder in (root, root / "Scripts", root / "Library" / "bin"):
        found = shutil.which(name, path=str(folder))
        if found:
            return found
    return shutil.which(name) or name


def default_scratch_root():
    """Short macOS scratch path for solver inputs; the system temporary directory elsewhere."""
    if sys.platform == "darwin" and os.path.isdir("/private/tmp"):
        return "/private/tmp"
    return tempfile.gettempdir()
