"""List live FAST.Farm processes for probe cleanup checks on every platform."""
import psutil


def _basename(value):
    """Final path component, splitting on both ``/`` and ``\\``."""
    return str(value).replace('\\', '/').rsplit('/', 1)[-1]


def running_fastfarm():
    """Return ``(pid, name)`` for live processes whose executable is FAST.Farm.

    Matching uses the executable name or the first command-line token, so
    processes that merely mention FAST.Farm in their arguments are ignored.
    Zombies and processes that exit or deny access during the scan are skipped.
    """
    found = []
    for process in psutil.process_iter(['pid', 'name', 'exe', 'cmdline', 'status']):
        info = process.info
        if info.get('status') == psutil.STATUS_ZOMBIE:
            continue
        candidates = [info.get('name'), info.get('exe'), *(info.get('cmdline') or [])[:1]]
        names = {_basename(value) for value in candidates if value}
        if any(name.lower().startswith('fast.farm') for name in names):
            found.append((info['pid'], info.get('name') or ''))
    return found


def describe(processes):
    """Short text for probe output."""
    return ', '.join(f'{name or "?"}[{pid}]' for pid, name in processes) or '无'
