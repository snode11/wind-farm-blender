"""Driver fallback diagnostics and cleanup ownership without simulator processes."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace as NS
from unittest.mock import Mock

import numpy as np
import pytest

from wfrl import fastfarm_driver as module
from wfrl.viz import wakevtk
from wfcrl import environments


def driver_with_interface(interface):
    driver = module.FastFarmDriver.__new__(module.FastFarmDriver)
    driver.env = NS(mdp=NS(interface=interface))
    driver.n = 2
    return driver


def assert_logged(caplog, error, context):
    records = [record for record in caplog.records if record.name == module.__name__]
    assert any(context in record.getMessage() and record.exc_info
               and record.exc_info[1] is error for record in records)
    assert type(error).__name__ in caplog.text
    assert str(error) in caplog.text


def constructor_env(interface):
    return NS(
        mdp=NS(interface=interface, farm_case=NS(xcoords=[0.], ycoords=[0.], dt=3.)),
        possible_agents=["T1"],
        action_space=lambda agent: {"yaw": NS(low=np.array([-5.]), high=np.array([5.]))},
        observation_space=lambda agent: {"yaw": object()},
    )


def test_driver_import_preserves_external_caller_paths(tmp_path):
    root = Path(__file__).resolve().parents[1]
    check = """
import os, sys
from pathlib import Path
from types import ModuleType
start = Path.cwd()
requested = Path("requested-replay").resolve()
package = ModuleType("wfcrl")
package.environments = ModuleType("wfcrl.environments")
rewards = ModuleType("wfcrl.rewards")
rewards.StepPercentage = object
sys.modules.update({"wfcrl": package, "wfcrl.rewards": rewards})
before = {k: v for k, v in os.environ.items() if k.startswith("OMPI_")}
from wfrl.fastfarm_driver import FastFarmDriver
assert Path.cwd() == start and Path("requested-replay").resolve() == requested
assert {k: v for k, v in os.environ.items() if k.startswith("OMPI_")} == before
"""
    env = {k: v for k, v in os.environ.items() if not k.startswith("OMPI_")}
    result = subprocess.run([sys.executable, "-B", "-c", check], cwd=tmp_path,
                            env=dict(env, PYTHONPATH=str(root)), text=True, capture_output=True)
    assert result.returncode == 0, result.stderr


def backend_case(monkeypatch, case_path, *, create=True):
    def make(*args, **kwargs):
        inputs = case_path / "FarmInputs"
        if create:
            inputs.mkdir(parents=True)
            (inputs / "Case.fstf").touch()
        interface = NS(_simul_file=str(inputs / "Case.fstf"))
        env = constructor_env(interface)
        env.close = lambda: None
        return env

    monkeypatch.setattr(environments, "make", make)
    monkeypatch.setattr(module, "check_mpi_launcher", lambda: None)
    return module.FastFarmDriver("Dec_Turb1_Row1_Fastfarm")


@pytest.mark.parametrize("handoff", ["after-purge", "before-purge", "queued-retry"])
def test_purge_preserves_reassigned_case_directory(tmp_path, monkeypatch, handoff):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "__simul__" / "fastfarm" / "shared-name"
    driver = backend_case(monkeypatch, path)
    if handoff == "after-purge":
        assert driver.close(purge=True)
        assert not path.exists()
    elif handoff == "queued-retry":
        with monkeypatch.context() as patch:
            patch.setattr(shutil, "rmtree", Mock(side_effect=PermissionError("busy")))
            patch.setattr("time.sleep", lambda _: None)
            assert driver.close(purge=True)
    if path.exists():
        path.rename(path.with_name("retired-case"))
    path.mkdir()
    successor = path / "next-run"
    successor.write_bytes(b"owned by the next run")
    assert driver.close(purge=True)
    assert successor.read_bytes() == b"owned by the next run"


@pytest.mark.parametrize("location", ["__simul__-other/fastfarm/case",
                                      "__simul__/fastfarm/preexisting", "__simul__/fastfarm"])
def test_purge_requires_a_new_case_below_the_backend_root(tmp_path, monkeypatch, location):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / location
    (path / "FarmInputs").mkdir(parents=True)
    saved = path / "FarmInputs" / "Case.fstf"
    saved.write_bytes(b"preexisting")
    driver = backend_case(monkeypatch, path, create=False)
    assert driver.close(purge=True)
    assert saved.read_bytes() == b"preexisting"


def test_purge_rechecks_ownership_when_detaching_case(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "__simul__" / "fastfarm" / "shared-name"
    driver = backend_case(monkeypatch, path)
    rename = Path.rename

    def hand_over(source, destination):
        if source == path:
            rename(source, path.with_name("retired"))
            path.mkdir()
            (path / "next-run").write_bytes(b"successor")
        return rename(source, destination)

    monkeypatch.setattr(Path, "rename", hand_over)
    assert driver.close(purge=True)
    assert (path / "next-run").read_bytes() == b"successor"


def test_purge_does_not_follow_a_replacement_symlink(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "__simul__" / "fastfarm" / "case"
    driver = backend_case(monkeypatch, path)
    retired = path.rename(tmp_path / "relocated-case")
    path.symlink_to(retired, target_is_directory=True)
    assert driver.close(purge=True)
    assert path.is_symlink()
    assert (retired / "FarmInputs" / "Case.fstf").exists()


def test_missing_case_path_is_an_optional_capability(monkeypatch, caplog):
    monkeypatch.setattr(environments, "make", lambda *a, **kw: constructor_env(NS()))
    monkeypatch.setattr(wakevtk, "case_dir_of", Mock(side_effect=AssertionError("no case file")))
    driver = module.FastFarmDriver("fixture_floris", yaw_duty_sliding=False)
    assert driver.case_dir is None
    assert not caplog.records


def test_invalid_case_path_logs_the_type_and_keeps_cleanup_path_unset(monkeypatch, caplog):
    monkeypatch.setattr(environments, "make", lambda *a, **kw: constructor_env(NS(_simul_file=object())))
    driver = module.FastFarmDriver("fixture_floris", yaw_duty_sliding=False)
    assert driver.case_dir is None
    assert "TypeError" in caplog.text and "算例目录" in caplog.text


def test_case_directory_programming_error_propagates(monkeypatch):
    monkeypatch.setattr(environments, "make", lambda *a, **kw: constructor_env(NS(_simul_file="case.fstf")))
    error = RuntimeError("case resolver is broken")
    monkeypatch.setattr(wakevtk, "case_dir_of", Mock(side_effect=error))
    with pytest.raises(RuntimeError) as raised:
        module.FastFarmDriver("fixture_floris", yaw_duty_sliding=False)
    assert raised.value is error


@pytest.mark.parametrize("value,exception", [
    ([], IndexError), (["invalid"], ValueError), ([object()], TypeError),
    ([10 ** 400], OverflowError),
])
def test_malformed_floris_wind_logs_before_using_fallback(value, exception, caplog):
    driver = driver_with_interface(NS(fi=NS(floris=NS(flow_field=NS(wind_speeds=value)))))
    assert driver._freestream(fallback=8.) == 8.
    assert exception.__name__ in caplog.text and "FLORIS" in caplog.text


def test_missing_floris_wind_attribute_logs_before_fallback(caplog):
    driver = driver_with_interface(NS(fi=NS()))
    assert np.isnan(driver._freestream())
    assert "AttributeError" in caplog.text


def test_valid_floris_wind_is_not_replaced_by_fallback(caplog):
    driver = driver_with_interface(NS(fi=NS(floris=NS(flow_field=NS(wind_speeds=[9.])))))
    assert driver._freestream(fallback=8.) == 9.
    assert not caplog.records


def test_unexpected_floris_failure_is_not_a_missing_wind_reading():
    class FlowField:
        @property
        def wind_speeds(self):
            raise RuntimeError("flow field is broken")

    driver = driver_with_interface(NS(fi=NS(floris=NS(flow_field=FlowField()))))
    with pytest.raises(RuntimeError, match="flow field is broken"):
        driver._freestream(fallback=8.)


@pytest.mark.parametrize("fault", ["missing", "empty"])
def test_inflow_file_failures_log_real_parser_errors(tmp_path, fault, caplog):
    path = tmp_path / "InflowWind.dat"
    if fault == "empty":
        path.touch()
    driver = driver_with_interface(NS(_inflow_file=str(path)))
    assert driver._freestream(fallback=8.) == 8.
    assert str(path) in caplog.text
    assert ("EmptyFileError" if fault == "empty" else "FileNotFoundError") in caplog.text


@pytest.mark.parametrize("error_type", [KeyError, TypeError, ValueError, OverflowError])
def test_inflow_conversion_failures_are_diagnosed(tmp_path, monkeypatch, caplog, error_type):
    from wfcrl import simul_utils
    path = tmp_path / "fixture.dat"
    path.write_text("nonempty input", encoding="utf-8")
    error = error_type("inflow value unavailable")
    monkeypatch.setattr(simul_utils, "read_inflow_info", Mock(side_effect=error))
    driver = driver_with_interface(NS(_inflow_file=str(path)))
    assert np.isnan(driver._freestream())
    assert_logged(caplog, error, "入流文件")


def test_unexpected_inflow_reader_failure_propagates(tmp_path, monkeypatch):
    from wfcrl import simul_utils
    path = tmp_path / "fixture.dat"
    path.write_text("nonempty input", encoding="utf-8")
    monkeypatch.setattr(simul_utils, "read_inflow_info", Mock(side_effect=RuntimeError("reader bug")))
    driver = driver_with_interface(NS(_inflow_file=str(path)))
    with pytest.raises(RuntimeError, match="reader bug"):
        driver._freestream(fallback=8.)


@pytest.mark.parametrize("error_type", [KeyError, IndexError, TypeError, ValueError, OverflowError])
def test_unavailable_raw_measure_is_logged_and_remains_missing(caplog, error_type):
    error = error_type("measurement unavailable")
    driver = driver_with_interface(NS(measure_map={"torque": 5}, get_measure=Mock(side_effect=error)))
    assert driver._raw_measure("torque") is None
    assert_logged(caplog, error, "torque")


def test_raw_measure_conversion_failure_logs_channel(caplog):
    driver = driver_with_interface(NS(measure_map={"torque": 5}, get_measure=lambda name: ["bad", 2.]))
    assert driver._raw_measure("torque") is None
    assert "ValueError" in caplog.text and "torque" in caplog.text


def test_unsupported_measure_does_not_call_interface_or_log(caplog):
    get_measure = Mock(side_effect=AssertionError("unsupported channel"))
    driver = driver_with_interface(NS(measure_map={}, get_measure=get_measure))
    assert driver._raw_measure("torque") is None
    get_measure.assert_not_called()
    assert not caplog.records


def test_unexpected_measurement_error_propagates():
    driver = driver_with_interface(NS(measure_map={"torque": 5},
                                      get_measure=Mock(side_effect=RuntimeError("measurement bug"))))
    with pytest.raises(RuntimeError, match="measurement bug"):
        driver._raw_measure("torque")


@pytest.mark.parametrize("strict", [False, True])
def test_drain_and_close_failures_are_both_logged_and_close_is_attempted(caplog, strict):
    drain_error = ValueError("drain failed")
    close_error = RuntimeError("close failed")
    driver = driver_with_interface(NS())
    driver._started, driver.done, driver._steps = True, False, 0
    driver.max_steps, driver.n, driver.controls = 2, 1, ["yaw"]
    driver.env.last = Mock(side_effect=drain_error)
    driver.env.close = Mock(side_effect=close_error)
    driver._purge_case = Mock()
    if strict:
        with pytest.raises(ValueError) as raised:
            driver.close(purge=True, strict=True)
        assert raised.value is drain_error
        driver._purge_case.assert_not_called()
        with pytest.raises(RuntimeError, match="previously failed"):
            driver.close(strict=True)
        driver.env.last.assert_called_once()
    else:
        assert driver.close(purge=True) is False
        driver._purge_case.assert_not_called()
    assert driver.cleanup_error is drain_error and not driver.cleanup_confirmed
    driver.env.close.assert_called_once()
    assert_logged(caplog, drain_error, "排空")
    assert_logged(caplog, close_error, "关闭")


def test_non_strict_safe_close_logs_backend_failure(caplog):
    error = RuntimeError("backend cleanup failed")
    driver = driver_with_interface(NS())
    driver.env.close = Mock(side_effect=error)
    driver._safe_close()
    assert_logged(caplog, error, "关闭")


@pytest.mark.parametrize("error_type", [PermissionError, RuntimeError])
def test_case_purge_retries_only_filesystem_errors(tmp_path, monkeypatch, caplog, error_type):
    import time
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "__simul__" / "fastfarm" / "fixture"
    driver = backend_case(monkeypatch, path)
    owner = driver._owned_case
    error = error_type("cannot delete case")
    remove = Mock(side_effect=error)
    sleep = Mock()
    monkeypatch.setattr(module, "_PENDING_PURGE", {})
    monkeypatch.setattr(shutil, "rmtree", remove)
    monkeypatch.setattr(time, "sleep", sleep)
    if error_type is PermissionError:
        driver._purge_case()
        assert remove.call_count == 3 and sleep.call_count == 2
        assert module._PENDING_PURGE == {owner.staging_path: owner}
        assert_logged(caplog, error, str(path))
    else:
        with pytest.raises(RuntimeError) as raised:
            driver._purge_case()
        assert raised.value is error
        remove.assert_called_once()
        sleep.assert_not_called()
    assert owner.staging_path.is_dir()
    assert os.path.samestat(owner.identity, owner.staging_path.stat())
