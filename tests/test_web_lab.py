"""网页作业合同。使用真实场景、驱动步进和原生文件读取器，求解器由内存环境代替。"""
from collections import deque
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from wfrl import fastfarm_driver as fd, web_lab as lab
from wfrl.fastfarm_clock import coupling_timestamp
from wfrl.solver_outputs import SolverOutputs

EXAMPLE = Path(__file__).resolve().parents[1] / "docs/proposal/platform/interface/examples/request.json"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def job():
    return read(EXAMPLE)


def test_check_plan_without_runtime(monkeypatch, capsys, job):
    monkeypatch.setattr(lab, "SceneRuntime", lambda *a, **kw: pytest.fail("unexpected solver"))
    assert lab.main(["check", str(EXAMPLE)]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert (plan["dt"], plan["start_iter"], plan["reset_exchanges"], plan["first_control_s"]) == (3, 34, 35, 105)
    assert (plan["max_steps"], plan["control_steps"], plan["sample_count"]) == (46, 45, 121)
    assert plan["operations"] == job["operations"]


@pytest.mark.parametrize("speed,direction", [(3, 270), (6.4, 300)])
def test_minimum_speed_by_direction(job, speed, direction):
    job["inflow"].update(speed_mps=speed, direction_deg=direction)
    scene = lab.check(job).scene
    assert (scene.wind_speed, scene.wind_direction) == (speed, direction)


def test_rotated_layout_rejects_low_speed(job):
    job["inflow"].update(speed_mps=6.3, direction_deg=300)
    with pytest.raises(lab.LabError) as exc:
        lab.check(job)
    error = exc.value.error
    assert (error["code"], error["field"]) == ("OUT_OF_RANGE", "/inflow/speed_mps")
    assert "非 270°" in error["message"] and "[6.4, 25] m/s" in error["message"]


@pytest.mark.parametrize("field,value,code", [
    ("/version", "other", "INVALID_REQUEST"),
    ("/example_note", "demo", "INVALID_REQUEST"),
    ("/request_id", "demo\n", "INVALID_REQUEST"),
    ("/scene_id", "other", "UNSUPPORTED_CASE"),
    ("/control_mode", "rl", "UNSUPPORTED_CONTROL"),
    ("/inflow/kind", "bts", "UNSUPPORTED_CASE"),
    ("/inflow/speed_mps", "8", "INVALID_REQUEST"),
    ("/inflow/speed_mps", 2.9, "OUT_OF_RANGE"),
    ("/inflow/speed_mps", 25.1, "OUT_OF_RANGE"),
    ("/inflow/direction_deg", 360, "OUT_OF_RANGE"),
    ("/inflow/direction_deg", -1, "OUT_OF_RANGE"),
    ("/timing", None, "INVALID_REQUEST"),
    ("/timing/duration_s", 603, "INVALID_TIME"),
    ("/timing/duration_s", 241, "INVALID_TIME"),
    ("/timing/warmup_s", 102, "INVALID_TIME"),
    ("/timing/warmup_s", 119, "INVALID_TIME"),
    ("/timing/sample_interval_s", 0, "INVALID_TIME"),
    ("/timing/sample_interval_s", .2, "INVALID_TIME"),
    ("/timing/sample_interval_s", 1.75, "INVALID_TIME"),
    ("/operations", [], "INVALID_REQUEST"),
    ("/operations/0", False, "INVALID_REQUEST"),
    ("/operations/0/turbine_id", "T4", "INVALID_REQUEST"),
    ("/operations/0/operation_id", "", "INVALID_REQUEST"),
    ("/operations/0/channel", "collective_pitch", "UNSUPPORTED_CONTROL"),
    ("/operations/0/channel", "torque", "UNSUPPORTED_CONTROL"),
    ("/operations/0/target_deg", True, "INVALID_REQUEST"),
    ("/operations/0/target_deg", float("nan"), "INVALID_REQUEST"),
    ("/operations/0/target_deg", float("inf"), "INVALID_REQUEST"),
    ("/operations/0/target_deg", -40.01, "OUT_OF_RANGE"),
    ("/operations/0/effective_time_s", 117, "INVALID_TIME"),
    ("/operations/0/effective_time_s", 122, "INVALID_TIME"),
    ("/operations/0/effective_time_s", 240, "INVALID_TIME"),
])
def test_rejection(job, field, value, code):
    *parts, key = field[1:].split("/")
    parent = job
    for part in parts:
        parent = parent[int(part) if isinstance(parent, list) else part]
    parent[int(key) if isinstance(parent, list) else key] = value
    with pytest.raises(lab.LabError) as exc:
        lab.check(job)
    error = exc.value.error
    assert (error["code"], error["field"]) == (code, field)
    assert error["message"].strip()


def test_missing_extra_and_duplicates(job):
    del job["inflow"]["kind"]
    with pytest.raises(lab.LabError) as exc:
        lab.check(job)
    assert exc.value.error["field"] == "/inflow/kind"
    job["inflow"].update(kind="steady", **{"a~/b": 0})
    with pytest.raises(lab.LabError) as exc:
        lab.check(job)
    assert exc.value.error["field"] == "/inflow/a~0~1b"
    del job["inflow"]["a~/b"]
    job["operations"].append(job["operations"][0].copy())
    for key in ("operation_id", "turbine_id"):
        with pytest.raises(lab.LabError) as exc:
            lab.check(job)
        assert exc.value.error["field"] == "/operations/1/" + key
        job["operations"][1]["operation_id"] = "other"


def test_case_clock_and_control_bounds_are_derived(monkeypatch, job):
    from wfcrl.environments.data_cases import DefaultControl
    monkeypatch.setattr(DefaultControl, "yaw", (-12, 12, 2))
    monkeypatch.setattr(lab.Scene, "make_case", lambda self: SimpleNamespace(dt=4, t_init=111))
    assert lab.check(job).first_control_s == 116
    job["operations"][0]["target_deg"] = 13
    with pytest.raises(lab.LabError) as exc:
        lab.check(job)
    assert exc.value.error["code"] == "OUT_OF_RANGE"


class FakeFarm:
    """AEC 接口逐台接收驱动约束后的增量。关闭后首次等待时补写合成回读的末两行。"""

    def __init__(self, root):
        self.farm = root / "loaded" / "FarmInputs" / "fixture_iter7.fstf"
        self.farm.parent.mkdir(parents=True)
        self.requested, self.applied, self.closed = [], [], []
        self.pending, self.waits = {}, []
        self.unfinished = None
        self.power_unit = "kW"
        self.yaw = np.zeros(3, dtype=np.float32)
        self.invalid_at = self.fail_at = self.omit_power = self.gap = None
        self.mismatch = self.close_failure = self.block = self.broken = False
        self.feedback = lambda t: 10 if t >= 230 else 0

    def build(self, rt):
        from wfcrl.fastfarm_direction import rotate_layout
        self.scene = scene = rt.scene
        driver = rt.driver
        driver.case_dir = self.farm.parent.parent
        driver.max_steps, driver.n = rt.max_steps, scene.n
        driver.controls, driver.act_bounds = scene.controls, {"yaw": (-5., 5.)}
        driver.yaw_duty_sliding = True
        driver.yaw_duty_window, driver.yaw_duty_limit = fd.YAW_DUTY_WINDOW, fd.YAW_DUTY_LIMIT
        driver._yaw_win = deque(maxlen=driver.yaw_duty_window)
        driver.agents = ["turbine_1", "turbine_2", "turbine_3"]
        driver._idx = {a: i for i, a in enumerate(driver.agents)}
        driver.done, driver._steps = False, 0
        case = scene.make_case()
        self.start = int(np.ceil(case.t_init / case.dt)) + 1
        self.end = (self.start - 1 + rt.max_steps) * case.dt
        interface = SimpleNamespace(_num_iter=self.start, max_iter=self.end // case.dt)
        driver.env = driver._uenv = SimpleNamespace(
            agent_selection=driver.agents[0], last=lambda: (None, 0., False, False, {}),
            agent_name_mapping=driver._idx, farm_case=case, mdp=SimpleNamespace(interface=interface), rewards={})

        def receive(cmd):
            if interface._num_iter * case.dt == self.fail_at:
                raise RuntimeError("step failed")
            index = driver._idx[driver.env.agent_selection]
            delta = cmd["yaw"].item()
            self.applied.append(delta)
            if not self.block:
                self.yaw[index] += delta
            driver.env.agent_selection = driver.agents[(index + 1) % 3]
            if index == 2:
                interface._num_iter += 1

        driver.env.step = receive
        positions, _ = rotate_layout([[t.x, t.y, 0.] for t in scene.turbines], scene.wind_direction)
        loaded = dict(farm_file=dict(path=str(self.farm)),
                      farm_settings=dict(DT_Low=case.dt, TMax=self.end, Mod_AmbWind=2),
                      turbines=[dict(id=t.id, position_m=p.tolist()) for t, p in zip(scene.turbines, positions)],
                      settings=dict(HWindSpeed=scene.wind_speed + self.mismatch, WindType=1,
                                    PropagationDir=0, VFlowAng=0))
        wind = dict(loaded_inputs=loaded, application=dict(
            wind_direction=dict(value=scene.wind_direction, status="applied")))
        outputs = driver._solver_outputs = SolverOutputs.__new__(SolverOutputs)
        outputs.definitions = [{} for _ in scene.turbines]
        outputs.start(loaded)

        def measure(reward=0.):
            stamp = coupling_timestamp(interface._num_iter, case.dt)
            return dict(yaw_command=self.yaw.copy(), yaw_command_valid=[True, stamp["value"] != self.invalid_at, True],
                        solver_clock=stamp, done=driver.done, wind_conditions=wind)

        driver._read = measure
        driver.reset = lambda **kw: measure()
        driver.close = self.close
        step = driver.step

        def capture(yaw, *args):
            assert yaw.shape == (3,)
            self.requested.append(yaw.copy())
            return step(yaw, *args)

        driver.step = capture
        self.outputs = outputs

    def close(self, **options):
        self.closed.append(options)
        if self.close_failure:
            raise RuntimeError("close failed")
        if self.broken or self.fail_at is not None or self.mismatch:
            return
        for i, reader in enumerate(self.outputs.readers):
            power = self.omit_power != i
            rows = ["Time YawPzn BlPitch1 BlPitchC1 BlPitchC2 BlPitchC3 GenTq RotSpeed Azimuth"
                    + (" GenPwr" if power else ""),
                    "(s) (deg) (deg) (deg) (deg) (deg) (kN-m) (rpm) (deg)"
                    + (f" ({self.power_unit})" if power else "")]
            for tick in range(self.end * 4 + 1):
                t = tick / 4
                if i == 1 and t == self.gap:
                    continue
                yaw = self.feedback(t) if i == 1 else 0
                rows.append(f"{t} {yaw} 1 8 9 10 12.5 10 {(350 + 60*t) % 360}"
                            + (f" {i * 1250}" if power else ""))
            reader.path.write_text("\n".join(rows[:-2]) + "\n", encoding="utf-8")
            if i != self.unfinished:
                self.pending[reader.path] = "\n".join(rows[-2:]) + "\n"

    def sleep(self, seconds):
        self.waits.append(seconds)
        for path, tail in self.pending.items():
            with path.open("a", encoding="utf-8") as stream:
                stream.write(tail)
        self.pending.clear()


@pytest.fixture
def farm(monkeypatch, tmp_path):
    farm = FakeFarm(tmp_path)
    monkeypatch.setattr(lab.SceneRuntime, "_build_driver", lambda rt: farm.build(rt))
    monkeypatch.setattr(lab, "time", SimpleNamespace(monotonic=lambda: sum(farm.waits), sleep=farm.sleep))
    return farm


def execute(job, tmp_path):
    plan = lab.check(job)
    outcome = lab.run(plan, "demo", tmp_path)
    assert outcome == read(tmp_path / "demo/outcome.json")
    assert outcome == {"state": "completed", "result_ref": "result.json", "error": None}
    return read(tmp_path / "demo/result.json")


def test_example_real_duty_and_native_export(farm, tmp_path, capsys):
    assert lab.main(["run", str(EXAMPLE), "--run-id", "demo", "--out", str(tmp_path)]) == 0
    root = tmp_path / "demo"
    assert {p.name for p in root.iterdir()} == {"case.json", "outcome.json", "result.json"}
    assert json.loads(capsys.readouterr().out) == read(root / "outcome.json")
    result = read(root / "result.json")
    case = read(root / result["source"]["case_ref"])
    assert case["request"] == read(EXAMPLE)
    assert case["case_dir"] == str(farm.farm.parent.parent)
    assert case["turbine_mapping"]["T2"]["output"] == str(farm.farm.with_name("fixture_iter7.T2.out"))
    assert case["scene"]["sensors"] == []
    assert farm.closed == [dict(purge=False, strict=True)]
    assert farm.waits == [0.1]
    commands = result["control"]["commands"]
    assert [c["sim_time_s"] for c in commands] == list(range(120, 163, 3))
    assert [c["delta_deg"]["value"] for c in commands] == [5.] + [0.] * 13 + [5.]
    assert [c["command_deg"]["value"] for c in commands] == [5.] * 14 + [10.]
    op, = result["control"]["operations"]
    assert (op["dispatch"], op["tracking"]) == ("limited", "reached")
    assert op["reason"]
    expected = np.zeros((45, 3))
    expected[5:20, 1] = 5
    np.testing.assert_array_equal(farm.requested, expected)
    expected[6:19, 1] = 0
    np.testing.assert_array_equal(np.reshape(farm.applied, (-1, 3)), expected)
    assert len(result["samples"]) == 121
    first, last = result["samples"][0], result["samples"][-1]
    assert first["sim_time_s"] == 120 and last["sim_time_s"] == 240 and last["play_time_s"] == 120
    t1 = first["turbines"]["T1"]
    assert t1["power_mw"] == dict(value=0., valid=True, source="GenPwr")
    assert first["farm_power_mw"] == dict(value=3.75, valid=True, source="sum:GenPwr")
    assert t1["torque_nm"]["value"] == 12500 and t1["rotor_speed_rpm"]["value"] == 10
    missing = dict(value=None, valid=False, source=None, reason="missing")
    assert t1["pitch_measured_deg"] == [dict(value=1., valid=True, source="BlPitch1"), missing, missing]
    assert t1["wind_speed_mps"] == t1["wind_direction_deg"] == missing
    assert t1["azimuth_deg"]["value"] == 7550
    assert last["turbines"]["T2"]["yaw_measured_deg"]["value"] == 10
    assert last["farm_power_mw"]["value"] == 3.75


def test_native_timeout_shares_deadline_and_keeps_last_error(job, farm, tmp_path):
    farm.unfinished = 2
    outcome = lab.run(lab.check(job), "demo", tmp_path)
    assert sum(farm.waits) == pytest.approx(60)
    assert outcome == read(tmp_path / "demo/outcome.json")
    assert outcome["state"] == "failed" and outcome["result_ref"] is None
    assert outcome["error"]["code"] == "EXPORT_FAILED"
    assert "Output did not finish at 240 s" in outcome["error"]["message"]
    assert "fixture_iter7.T3.out" in outcome["error"]["message"]
    assert not (tmp_path / "demo/result.json").exists()


def test_native_grid_error_is_not_retried(monkeypatch, job, farm, tmp_path):
    read_table = lab.read_native_table

    def off_grid(path, end):
        names, units, data = read_table(path, end)
        data[1, 0] = 0.2
        return names, units, data

    monkeypatch.setattr(lab, "read_native_table", off_grid)
    outcome = lab.run(lab.check(job), "demo", tmp_path)
    assert farm.waits == [0.1]
    assert outcome["error"]["code"] == "EXPORT_FAILED"
    assert "采样网格" in outcome["error"]["message"]


def test_native_unit_mismatch_is_not_retried(job, farm, tmp_path):
    farm.power_unit = "W"
    sample = execute(job, tmp_path)["samples"][-1]
    assert farm.waits == [0.1]
    assert sample["turbines"]["T1"]["power_mw"] == dict(
        value=None, valid=False, source="GenPwr", reason="unverified")


def test_missing_power_and_rotated_layout(job, farm, tmp_path):
    farm.omit_power = 1
    job["inflow"].update(speed_mps=11, direction_deg=300)
    job["timing"]["sample_interval_s"] = 12
    original = deepcopy(job)
    result = execute(job, tmp_path)
    assert job == original and farm.scene.wind_direction == 300
    assert result["layout_m"]["T2"] == [504, 0, 0]
    assert result["samples"][1]["turbines"]["T2"]["azimuth_deg"]["value"] == 8270
    sample = result["samples"][0]
    assert sample["turbines"]["T2"]["power_mw"]["reason"] == "missing"
    assert sample["farm_power_mw"] == dict(value=None, valid=False, source="sum:GenPwr", reason="incomplete_farm")


@pytest.mark.parametrize("gap,tracking", [(None, "not_reached"), (238.25, "unverified")])
def test_native_tracking_between_playback_samples(job, farm, tmp_path, gap, tracking):
    farm.feedback = lambda t: 6 if t == 238.25 else 5
    farm.gap = gap
    job["operations"][0]["target_deg"] = 5
    op, = execute(job, tmp_path)["control"]["operations"]
    assert (op["dispatch"], op["tracking"]) == ("sent", tracking)
    assert op["reason"]


@pytest.mark.parametrize("blocked,dispatch", [(True, "not_sent"), (False, "unverified")])
def test_command_evidence(job, farm, tmp_path, blocked, dispatch):
    farm.block = blocked
    if not blocked:
        farm.invalid_at = 123
    control = execute(job, tmp_path)["control"]
    op, = control["operations"]
    assert (op["dispatch"], op["tracking"]) == (dispatch, "unverified")
    assert control["commands"][0]["delta_deg"]["valid"] is blocked


def test_multiple_turbines_and_late_split(job, farm, tmp_path):
    job["operations"] += [dict(job["operations"][0], operation_id="t1", turbine_id="T1",
                               effective_time_s=234, target_deg=-10)]
    result = execute(job, tmp_path)
    commands = [c for c in result["control"]["commands"] if c["operation_id"] == "t1"]
    assert [c["delta_deg"]["value"] for c in commands] == [-5, -5]
    assert result["control"]["operations"][1]["dispatch"] == "sent"


@pytest.mark.parametrize("attr,value,code", [
    ("fail_at", 123, "RUN_FAILED"), ("close_failure", True, "RUN_FAILED"),
    ("mismatch", True, "RESULT_MISMATCH"), ("broken", True, "EXPORT_FAILED"),
])
def test_failure_closes_and_reports(job, farm, tmp_path, attr, value, code):
    setattr(farm, attr, value)
    outcome = lab.run(lab.check(job), "demo", tmp_path)
    assert farm.closed == [dict(purge=False, strict=True)]
    assert outcome == read(tmp_path / "demo/outcome.json")
    assert outcome["state"] == "failed" and outcome["result_ref"] is None
    assert outcome["error"]["code"] == code
    assert not (tmp_path / "demo/result.json").exists()


def test_refuse_overwrite_and_path_escape(job, farm, tmp_path):
    (tmp_path / "demo").mkdir()
    existing = tmp_path / "demo/outcome.json"
    existing.write_text("keep", encoding="utf-8")
    for run_id in ("demo", "../demo"):
        with pytest.raises(lab.LabError) as exc:
            lab.run(lab.check(job), run_id, tmp_path)
        assert exc.value.error["code"] == "INVALID_REQUEST"
    assert not farm.closed and existing.read_text(encoding="utf-8") == "keep"


def test_one_missing_time_does_not_shift_other_samples(job, farm, tmp_path):
    farm.gap = 139
    samples = execute(job, tmp_path)["samples"]
    assert samples[18]["farm_power_mw"]["valid"]
    assert samples[19]["turbines"]["T2"]["power_mw"]["reason"] == "missing"
    assert samples[19]["farm_power_mw"]["reason"] == "incomplete_farm"
    assert samples[20]["farm_power_mw"]["valid"]


def test_shortest_job_and_exact_bounds(job, farm, tmp_path):
    job["timing"].update(duration_s=108, warmup_s=105, sample_interval_s=.25)
    job["inflow"].update(speed_mps=25, direction_deg=0)
    job["operations"][0].update(target_deg=-40, effective_time_s=105)
    result = execute(job, tmp_path)
    assert len(result["samples"]) == 13
    assert result["control"]["commands"][0]["delta_deg"]["value"] == -5
    assert result["control"]["operations"][0]["tracking"] == "not_reached"
    np.testing.assert_array_equal(farm.requested, [[0, -5, 0]])


def test_write_failure_has_no_result_ref(monkeypatch, job, farm, tmp_path):
    write = lab._write

    def fail_result(path, value):
        if path.name == "result.json":
            raise OSError("write failed")
        write(path, value)

    monkeypatch.setattr(lab, "_write", fail_result)
    outcome = lab.run(lab.check(job), "demo", tmp_path)
    assert outcome == read(tmp_path / "demo/outcome.json")
    assert outcome["state"] == "failed" and outcome["result_ref"] is None
    assert outcome["error"]["code"] == "EXPORT_FAILED"


def test_rejected_cli_creates_no_job(tmp_path, capsys):
    path = tmp_path / "bad.json"
    path.write_text("{", encoding="utf-8")
    assert lab.main(["run", str(path), "--run-id", "demo", "--out", str(tmp_path)]) == 2
    error = json.loads(capsys.readouterr().err)
    assert error["code"] == "INVALID_REQUEST" and error["field"] is None
    assert not (tmp_path / "demo").exists()
