import json
import runpy
import subprocess
import sys
from types import SimpleNamespace

import pytest

from scripts.lidar import run_physics


@pytest.mark.parametrize("name", ["run_gust_preview", "run_random_gust_preview"])
def test_gust_module_entrypoint(monkeypatch, name):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setitem(sys.modules, "run_physics", None)
    monkeypatch.setattr(sys, "argv", [name, "--help"])
    with pytest.raises(SystemExit) as exit_info:
        runpy.run_module(f"scripts.lidar.{name}", run_name="__main__")
    assert exit_info.value.code == 0


@pytest.fixture
def preview(tmp_path, monkeypatch):
    exe = tmp_path / "solver"
    exe.touch()

    def prepare(*args, **kwargs):
        (tmp_path / "FarmInputs").mkdir()
        (tmp_path / "run_config.json").write_text("{}", encoding="utf-8")
        return tmp_path

    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setitem(sys.modules, "run_physics", run_physics)
    monkeypatch.setattr(run_physics, "prepare", prepare)
    monkeypatch.setattr(run_physics, "replace", lambda *args: None)
    monkeypatch.setattr(run_physics, "resolve_executable", lambda: exe)

    def invoke(*args, code=0):
        def run(*args, **kwargs):
            if isinstance(code, Exception):
                raise code
            return SimpleNamespace(returncode=code)

        monkeypatch.setattr(subprocess, "run", run)
        monkeypatch.setattr(sys, "argv", ["preview", *args])
        runpy.run_module("scripts.lidar.run_gust_preview", run_name="__main__")

    return invoke


@pytest.mark.parametrize("code", [0, 17])
def test_gust_publishes_solver_result_before_exit(preview, tmp_path, code):
    if code:
        with pytest.raises(SystemExit) as failure:
            preview("--run", code=code)
        assert failure.value.code == code
    else:
        preview("--run", code=code)
    status = json.loads((tmp_path / "exit_status.json").read_text(encoding="utf-8"))
    assert status["status"] == ("FAILED" if code else "COMPLETE")
    assert status["exit_code"] == code
    assert "skipped" not in status.get("note", "")


def test_gust_records_launch_error(preview, tmp_path):
    with pytest.raises(OSError, match="cannot execute"):
        preview("--run", code=OSError("cannot execute"))
    status = json.loads((tmp_path / "exit_status.json").read_text(encoding="utf-8"))
    assert status["status"] == "FAILED" and status["exit_code"] is None
    assert "cannot execute" in status["error"]


def test_gust_rejects_incomplete_profile_before_prepare(preview, tmp_path):
    with pytest.raises(SystemExit) as error:
        preview("--duration", "30")
    assert error.value.code == 2
    assert not (tmp_path / "FarmInputs").exists()


@pytest.mark.parametrize("duration", [36, 40])
def test_gust_prepared_profile_has_unique_ordered_knots(preview, tmp_path, duration):
    preview("--duration", str(duration))
    config = json.loads((tmp_path / "run_config.json").read_text(encoding="utf-8"))
    times = [t for t, speed in config["wind_profile"]["knots_s_mps"]]
    assert times == sorted(set(times)) and times[-1] == duration
    status = json.loads((tmp_path / "exit_status.json").read_text(encoding="utf-8"))
    assert status["status"] == "PREPARED_ONLY" and "skipped" in status["note"]
