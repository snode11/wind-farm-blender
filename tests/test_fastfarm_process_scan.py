"""Probe cleanup checks find live FAST.Farm executables only."""
from types import SimpleNamespace

import psutil

from scripts.experiments import fastfarm_processes


def _proc(pid, name=None, exe=None, cmdline=None, status=psutil.STATUS_RUNNING):
    return SimpleNamespace(info={'pid': pid, 'name': name, 'exe': exe,
                                 'cmdline': cmdline, 'status': status})


def test_running_fastfarm_matches_executable_and_skips_others(monkeypatch):
    procs = [
        _proc(1, 'FAST.Farm', '/opt/bin/FAST.Farm', ['FAST.Farm', 'case.fstf']),
        _proc(2, 'FAST.Farm.exe', None, None),
        _proc(3, None, None, [r'C:\\bin\\FAST.Farm_x64.exe', 'case.fstf']),
        _proc(4, 'python', '/usr/bin/python', ['python', 'run_FAST.Farm.py']),
        _proc(5, 'FAST.Farm', status=psutil.STATUS_ZOMBIE),
        _proc(6, None, None, None),
    ]
    monkeypatch.setattr(fastfarm_processes.psutil, 'process_iter', lambda attrs: iter(procs))
    found = fastfarm_processes.running_fastfarm()
    assert [pid for pid, _ in found] == [1, 2, 3]
    assert fastfarm_processes.describe(found) == 'FAST.Farm[1], FAST.Farm.exe[2], ?[3]'
    assert fastfarm_processes.describe([]) == '无'
