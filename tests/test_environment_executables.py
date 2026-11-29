"""Solver tools resolve from the running Python environment before PATH."""
import os
import sys

from wfrl import executables


def _tool(folder, name):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (name + ('.exe' if os.name == 'nt' else ''))
    path.write_text('')
    path.chmod(0o755)
    return path


def test_environment_tool_wins_over_path(monkeypatch, tmp_path):
    env, elsewhere = tmp_path / 'env', tmp_path / 'elsewhere'
    monkeypatch.setattr(sys, 'executable', str(env / 'bin' / 'python'))
    local = _tool(env / 'bin', 'turbsim')
    _tool(elsewhere, 'turbsim')
    monkeypatch.setenv('PATH', str(elsewhere))
    assert os.path.samefile(executables.environment_executable('turbsim'), local)


def test_windows_conda_layout_and_missing_tool(monkeypatch, tmp_path):
    env = tmp_path / 'env'
    monkeypatch.setattr(sys, 'executable', str(env / 'python'))
    monkeypatch.setenv('PATH', '')
    library = _tool(env / 'Library' / 'bin', 'FAST.Farm')
    assert os.path.samefile(executables.environment_executable('FAST.Farm'), library)
    assert executables.environment_executable('no-such-solver') == 'no-such-solver'


def test_scratch_root_is_an_existing_directory():
    assert os.path.isdir(executables.default_scratch_root())
