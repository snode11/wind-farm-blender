"""网页风场实验室的单次作业入口。任务编号、队列和状态序号由网页侧管理。"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, replace
import json
import math
from pathlib import Path
import re
import sys
import time

import numpy as np

from wfrl import paths
from wfrl.mpi_runtime import configure_local_mpi
from wfrl.scene import Scene, SceneError, load_scene
from wfrl.scene.runtime import SceneRuntime
from wfrl.solver_outputs import read_native_table


@dataclass(frozen=True)
class Rules:
    """待双方确认。偏航误差按 DISCON.F90 的一阶偏航律估算，保持时长为建议判据。"""

    scene_id: str = "turb3_row"
    turbines: tuple = ("T1", "T2", "T3")
    inflow: str = "steady"
    mode: str = "manual_target"
    channel: str = "yaw"
    speed_mps: tuple = (3, 25)
    # 待双方确认。非 270° 来向需重建网格，低风速所需的低分辨率网格比模板更细。
    min_rotated_speed_mps: float = 6.4
    direction_deg: tuple = (0, 360)
    max_duration_s: int = 600
    native_interval_s: float = 0.25
    tolerance_deg: float = 0.5
    hold_s: int = 10

    @property
    def yaw(self):
        # WFCRL 注册环境时会导入 mpi4py，须先配置本机传输。
        configure_local_mpi()
        from wfcrl.environments.data_cases import DefaultControl
        return DefaultControl.yaw


RULES = Rules()
VERSION = "windlab.draft.1"
NATIVE_TIMEOUT_S = 60.0
NATIVE_RETRY_INTERVAL_S = 0.1


class LabError(Exception):
    def __init__(self, code, message, field=None):
        super().__init__(message)
        self.error = dict(code=code, message=message, field=field)


def _require(ok, field, message, code="INVALID_REQUEST"):
    if not ok:
        raise LabError(code, message, field)


def _keys(obj, path, required, optional=()):
    _require(isinstance(obj, dict), path, "须为 JSON 对象")
    for key in required:
        _require(key in obj, f"{path}/{key}", "缺少必填字段")
    for key in obj:
        escaped = key.replace("~", "~0").replace("/", "~1")
        _require(key in required or key in optional, f"{path}/{escaped}", "未知字段")


def _identifier(value, field):
    _require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]+", value),
             field, "编号只允许英文字母、数字、下划线和连字符")


def _number(value, field):
    _require(type(value) is int or (type(value) is float and math.isfinite(value)),
             field, "须为有限数值")
    return value


def _choice(value, expected, field, code):
    _require(isinstance(value, str), field, "须为字符串")
    _require(value == expected, field, f"当前仅支持 {expected}", code)


@dataclass
class Plan:
    request: dict
    scene: Scene
    dt: int
    start_iter: int
    max_steps: int

    @property
    def first_control_s(self):
        return (self.start_iter + 1) * self.dt

    @property
    def layout(self):
        return {t.id: [t.x, t.y, 0] for t in self.scene.turbines}

    @property
    def sample_count(self):
        timing = self.request["timing"]
        return int((timing["duration_s"] - timing["warmup_s"]) / timing["sample_interval_s"]) + 1

    def summary(self):
        return dict(request_id=self.request["request_id"], scene_id=self.scene.name,
                    inflow=self.request["inflow"], timing=self.request["timing"], dt=self.dt,
                    start_iter=self.start_iter, reset_exchanges=self.start_iter + 1,
                    first_control_s=self.first_control_s, max_steps=self.max_steps,
                    control_steps=self.max_steps - 1, sample_count=self.sample_count,
                    operations=self.request["operations"])


def check(request):
    _keys(request, "", ("version", "request_id", "scene_id", "inflow", "timing",
                        "control_mode", "operations"), ("example_note",))
    _require(request["version"] == VERSION, "/version", f"版本须为 {VERSION}")
    if "example_note" in request:
        note = request["example_note"]
        _require(isinstance(note, str) and note.startswith("待双方确认"),
                 "/example_note", "样例说明须以“待双方确认”开头")
    _identifier(request["request_id"], "/request_id")
    _identifier(request["scene_id"], "/scene_id")
    _choice(request["scene_id"], RULES.scene_id, "/scene_id", "UNSUPPORTED_CASE")
    _choice(request["control_mode"], RULES.mode, "/control_mode", "UNSUPPORTED_CONTROL")
    wind = request["inflow"]
    _keys(wind, "/inflow", ("kind", "speed_mps", "direction_deg"))
    _choice(wind["kind"], RULES.inflow, "/inflow/kind", "UNSUPPORTED_CASE")
    speed = _number(wind["speed_mps"], "/inflow/speed_mps")
    direction = _number(wind["direction_deg"], "/inflow/direction_deg")
    low, high = RULES.speed_mps
    minimum = low if direction == 270 else RULES.min_rotated_speed_mps
    _require(minimum <= speed <= high, "/inflow/speed_mps",
             f"270° 来向的风速范围为 [{low}, {high}] m/s，非 270° 来向为 "
             f"[{RULES.min_rotated_speed_mps}, {high}] m/s", "OUT_OF_RANGE")
    low, high = RULES.direction_deg
    _require(low <= direction < high, "/inflow/direction_deg",
             f"来向范围 [{low}, {high})°", "OUT_OF_RANGE")

    try:
        base = load_scene(Path(paths.ROOT) / "scenes" / f"{RULES.scene_id}.yaml")
        scene = replace(base, wind_speed=speed, wind_direction=direction, sensors=[])
        _require(scene.name == RULES.scene_id and scene.backend == "fastfarm"
                 and tuple(t.id for t in scene.turbines) == RULES.turbines
                 and scene.turbulence is None and not scene.live_direction,
                 "/scene_id", "场景或机号映射不可用", "UNSUPPORTED_CASE")
        _require(scene.controls == [RULES.channel], "/control_mode",
                 "场景控制权限不匹配", "UNSUPPORTED_CONTROL")
        lo, hi, _ = RULES.yaw
        case = scene.make_case()
    except (OSError, SceneError) as exc:
        raise LabError("UNSUPPORTED_CASE", str(exc), "/scene_id") from exc

    timing = request["timing"]
    _keys(timing, "/timing", ("duration_s", "warmup_s", "sample_interval_s"))
    dt = case.dt
    start = math.ceil(case.t_init / dt)
    first = (start + 1) * dt
    end = _number(timing["duration_s"], "/timing/duration_s")
    warm = _number(timing["warmup_s"], "/timing/warmup_s")
    interval = _number(timing["sample_interval_s"], "/timing/sample_interval_s")
    _require(first < end <= RULES.max_duration_s and end % dt == 0, "/timing/duration_s",
             f"总时长须在 ({first}, {RULES.max_duration_s}] s 且为 {dt} s 的整数倍", "INVALID_TIME")
    _require(first <= warm < end and warm % dt == 0, "/timing/warmup_s",
             f"预热须在 [{first}, {end}) s 且为 {dt} s 的整数倍", "INVALID_TIME")
    _require(0 < interval <= end - warm and interval % RULES.native_interval_s == 0
             and (end - warm) % interval == 0, "/timing/sample_interval_s",
             f"采样间隔须为 {RULES.native_interval_s} s 的整数倍并整除预热后的时长", "INVALID_TIME")

    ops = request["operations"]
    _require(isinstance(ops, list) and ops, "/operations", "须为非空操作数组")
    ids, turbines = set(), set()
    for i, op in enumerate(ops):
        p = f"/operations/{i}"
        _keys(op, p, ("operation_id", "turbine_id", "channel", "target_deg", "effective_time_s"))
        _identifier(op["operation_id"], p + "/operation_id")
        _require(op["operation_id"] not in ids, p + "/operation_id", "操作编号重复")
        ids.add(op["operation_id"])
        _choice(op["channel"], RULES.channel, p + "/channel", "UNSUPPORTED_CONTROL")
        tid = op["turbine_id"]
        _require(tid in RULES.turbines, p + "/turbine_id", "未知机号")
        _require(tid not in turbines, p + "/turbine_id", "同机同通道只能指定一个目标")
        turbines.add(tid)
        target = _number(op["target_deg"], p + "/target_deg")
        _require(lo <= target <= hi, p + "/target_deg", f"偏航目标范围 [{lo}, {hi}]°", "OUT_OF_RANGE")
        when = _number(op["effective_time_s"], p + "/effective_time_s")
        _require(warm <= when < end and when % dt == 0, p + "/effective_time_s",
                 f"生效时刻须在 [{warm}, {end}) s 且为 {dt} s 的整数倍", "INVALID_TIME")
    return Plan(request, scene, dt, start, int(end / dt) - start)


def _missing(source=None, reason="missing"):
    return dict(value=None, valid=False, source=source, reason=reason)


def _reading(value, source):
    if value is None or not math.isfinite(value):
        return _missing(source, "invalid")
    return dict(value=float(value), valid=True, source=source)


def _command(measure, i):
    values, valid = measure.get("yaw_command"), measure.get("yaw_command_valid")
    if values is None or valid is None or not valid[i] or not math.isfinite(values[i]):
        return None
    return float(values[i])


@dataclass
class Action:
    op: dict
    index: int
    invalid: bool = False
    limited: bool = False
    first_sent_s: float | None = None
    at_target_s: float | None = None

    def delta(self, now, before, bounds):
        if now < self.op["effective_time_s"]:
            return 0.
        if before is None:
            self.invalid = True
            return 0.
        target = self.op["target_deg"]
        # 驱动以 float32 传递增量，已到达该精度下的目标时不重复下发尾差。
        if self.at_target_s is not None and np.float32(before) == np.float32(target):
            return 0.
        return float(np.clip(target - before, *bounds))

    def record(self, now, before, after, requested):
        actual = None if after is None else after - before
        if actual is None:
            self.invalid = True
        else:
            if actual != 0 and self.first_sent_s is None:
                self.first_sent_s = now
            if actual == 0 or np.float32(after) != np.float32(before + np.float32(requested)):
                self.limited = True
            if np.float32(after) == np.float32(self.op["target_deg"]):
                self.at_target_s = now
        return dict(operation_id=self.op["operation_id"], sim_time_s=now,
                    delta_deg=_reading(actual, "diff:yaw_command"),
                    command_deg=_reading(after, "yaw_command"))

    def result(self, native):
        if self.invalid:
            return dict(self.op, dispatch="unverified", tracking="unverified", reason="偏航指令读数无效")
        if self.first_sent_s is None:
            return dict(self.op, dispatch="not_sent", tracking="unverified", reason="未执行非零增量")
        dispatch = "limited" if self.limited else "sent"
        reasons = ["存在被清零或受限的增量"] if self.limited else []
        tracking = "not_reached"
        yaw = native.columns.get("YawPzn")
        first = int(self.first_sent_s / RULES.native_interval_s) + 1
        if yaw is None or not np.isfinite(yaw[first:]).all():
            tracking = "unverified"
            reasons.append("下发后的原生偏航回读不完整")
        elif self.at_target_s is None:
            reasons.append("累计指令未达到目标")
        else:
            # 达标等价于指令到位后，最后一个完整保持窗口全部在容差内。
            count = math.ceil(RULES.hold_s / RULES.native_interval_s) + 1
            start = (len(yaw) - count) * RULES.native_interval_s
            if start > self.at_target_s and np.all(
                    np.abs(yaw[-count:] - self.op["target_deg"]) <= RULES.tolerance_deg):
                tracking = "reached"
            else:
                reasons.append("结束前未在容差内连续保持足够时长")
        return dict(self.op, dispatch=dispatch, tracking=tracking, reason="；".join(reasons) or None)


def _verify(plan, wind):
    from wfcrl.fastfarm_direction import rotate_layout
    loaded = wind["loaded_inputs"]
    settings, farm = loaded["settings"], loaded["farm_settings"]
    direction = wind["application"]["wind_direction"]
    positions, _ = rotate_layout(list(plan.layout.values()), plan.scene.wind_direction)
    turbines = loaded["turbines"]
    _require(settings["WindType"] == 1 and farm["Mod_AmbWind"] == 2, "/inflow/kind",
             "实际加载的来流不是稳态风", "RESULT_MISMATCH")
    _require(settings["HWindSpeed"] == plan.scene.wind_speed, "/inflow/speed_mps",
             "加载风速与请求不符", "RESULT_MISMATCH")
    _require(direction["value"] == plan.scene.wind_direction
             and direction["status"] in ("input_file", "applied", "MATCHES_FIXED_COORDINATES")
             and settings["PropagationDir"] == settings["VFlowAng"] == 0,
             "/inflow/direction_deg", "实际来向与请求不符", "RESULT_MISMATCH")
    _require([t["id"] for t in turbines] == list(plan.layout)
             and np.allclose([t["position_m"] for t in turbines], positions, rtol=0, atol=1e-3),
             "/scene_id", "机号或旋转后的机位与场景不符", "RESULT_MISMATCH")
    _require(farm["DT_Low"] == plan.dt and farm["TMax"] == plan.request["timing"]["duration_s"],
             "/timing/duration_s", "实际求解时长或控制周期与计划不符", "RESULT_MISMATCH")
    return Path(loaded["farm_file"]["path"]).resolve()


def _solve(plan, run_id):
    runtime = SceneRuntime(plan.scene, max_steps=plan.max_steps)
    try:
        runtime.reset()
        driver = runtime.driver
        farm = _verify(plan, runtime.last_measure["wind_conditions"])
        readers = driver._solver_outputs.readers
        _require(len(readers) == len(driver.agents) == driver.n == plan.scene.n
                 and all(driver._uenv.agent_name_mapping[agent] == i
                         for i, agent in enumerate(driver.agents)),
                 "/scene_id", "环境机号映射与场景不匹配", "RESULT_MISMATCH")
        mapping = {tid: dict(index=i, agent=driver.agents[i], output=str(readers[i].path))
                   for i, tid in enumerate(plan.layout)}
        _require(all(
            Path(item["output"]) == farm.with_name(f"{farm.stem}.{tid}.out")
            for tid, item in mapping.items()), "/scene_id", "原生文件与加载的机组不匹配", "RESULT_MISMATCH")
        actions = [Action(op, mapping[op["turbine_id"]]["index"]) for op in plan.request["operations"]]
        commands = []
        bounds = driver.act_bounds["yaw"]
        for step in range(plan.max_steps):
            now = runtime.last_measure["solver_clock"]["value"]
            if now != plan.first_control_s + step * plan.dt:
                raise LabError("RUN_FAILED", "求解时钟未按控制周期推进")
            if step == plan.max_steps - 1:
                break
            if runtime.done:
                raise LabError("RUN_FAILED", "求解器提前结束")
            delta = np.zeros(plan.scene.n)
            before = {}
            for action in actions:
                i = action.index
                before[i] = _command(runtime.last_measure, i)
                delta[i] = action.delta(now, before[i], bounds)
            runtime.step(yaw_delta=delta)
            for action in actions:
                i = action.index
                if delta[i] != 0:
                    after = _command(runtime.last_measure, i)
                    commands.append(action.record(now, before[i], after, delta[i]))
        wind = runtime.last_measure["wind_conditions"]
        _require(_verify(plan, wind) == farm, None, "加载算例发生变化", "RESULT_MISMATCH")
        case = dict(run_id=run_id, request=plan.request, scene=plan.scene.to_dict(),
                    turbine_mapping=mapping, case_dir=str(driver.case_dir), wind_conditions=wind,
                    solver=dict(plan.summary(), yaw_step_bounds_deg=bounds,
                                yaw_duty_window=driver.yaw_duty_window, yaw_duty_limit=driver.yaw_duty_limit,
                                clock=runtime.last_measure["solver_clock"]),
                    provisional=dict(asdict(RULES), yaw_bounds_deg=RULES.yaw[:2]))
        return case, actions, commands
    finally:
        runtime.close(purge=False, strict=True)


CHANNELS = {"YawPzn": ("deg", 1), "BlPitch1": ("deg", 1), "GenPwr": ("kW", .001),
            "GenTq": ("kN-m", 1000), "RotSpeed": ("rpm", 1), "Azimuth": ("deg", 1)}


@dataclass
class Native:
    present: np.ndarray
    columns: dict

    def sample(self, tick):
        def read(name):
            if name not in self.columns:
                return _missing()
            if not self.present[tick]:
                return _missing(name)
            if self.columns[name] is None:
                return _missing(name, "unverified")
            return _reading(self.columns[name][tick], name)

        return dict(yaw_measured_deg=read("YawPzn"),
                    pitch_measured_deg=[read("BlPitch1"), _missing(), _missing()],
                    power_mw=read("GenPwr"), torque_nm=read("GenTq"),
                    rotor_speed_rpm=read("RotSpeed"), azimuth_deg=read("Azimuth"),
                    wind_speed_mps=_missing(), wind_direction_deg=_missing())


def _native(path, end, deadline):
    # 最后一次 MPI 交换结束时，FAST.Farm 可能仍在写入末尾样本。
    while True:
        try:
            table = read_native_table(path, end)
            break
        except (OSError, ValueError):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(NATIVE_RETRY_INTERVAL_S, remaining))
            if time.monotonic() >= deadline:
                raise

    names, units, data = table
    interval = RULES.native_interval_s
    times = data[:, 0]
    if np.any(times % interval) or times[-1] != end:
        raise ValueError(f"{path} 的原生时间与采样网格不符")
    ticks = (times / interval).astype(int)
    present = np.zeros(ticks[-1] + 1, dtype=bool)
    present[ticks] = True
    columns = {}
    for name, (unit, scale) in CHANNELS.items():
        if name not in names:
            continue
        index = names.index(name)
        if units[index] != unit:
            columns[name] = None
            continue
        values = np.full(len(present), np.nan)
        values[ticks] = data[:, index] * scale
        if name == "Azimuth":
            # 缺行后无法确认累计圈数，保留缺口前可追溯的展开角。
            values[ticks[0]:] = np.unwrap(values[ticks[0]:], period=360.)
        columns[name] = values
    return Native(present, columns)


def _export(plan, case, actions, commands):
    request = plan.request
    timing = request["timing"]
    warm, end, step = timing["warmup_s"], timing["duration_s"], timing["sample_interval_s"]
    deadline = time.monotonic() + NATIVE_TIMEOUT_S
    native = {tid: _native(item["output"], end, deadline)
              for tid, item in case["turbine_mapping"].items()}
    operations = [a.result(native[a.op["turbine_id"]]) for a in actions]
    samples = []
    for i in range(plan.sample_count):
        now = warm + i * step
        tick = int(now / RULES.native_interval_s)
        turbines = {tid: table.sample(tick) for tid, table in native.items()}
        powers = [t["power_mw"]["value"] for t in turbines.values()]
        total = (_missing("sum:GenPwr", "incomplete_farm") if None in powers
                 else _reading(math.fsum(powers), "sum:GenPwr"))
        samples.append(dict(sim_time_s=now, play_time_s=now - warm, turbines=turbines, farm_power_mw=total))
    return dict(version=VERSION, request_id=request["request_id"], run_id=case["run_id"],
                source=dict(kind="job", scene_id=plan.scene.name, case_ref="case.json"),
                layout_m=plan.layout, timing=dict(warmup_s=warm, control_interval_s=plan.dt,
                    sample_interval_s=step, clip_start_s=warm, clip_end_s=end),
                control=dict(operations=operations, commands=commands),
                power_basis="instantaneous_GenPwr", samples=samples)


def _write(path, value):
    staged = path.with_suffix(".tmp")
    try:
        staged.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def run(plan, run_id, out):
    _identifier(run_id, None)
    directory = Path(out) / run_id
    try:
        directory.mkdir(parents=True)
    except FileExistsError as exc:
        raise LabError("INVALID_REQUEST", "该运行编号的目录已存在，拒绝覆盖") from exc
    except OSError as exc:
        raise LabError("EXPORT_FAILED", f"无法创建输出目录：{exc}") from exc

    stage = "RUN_FAILED"
    try:
        case, actions, commands = _solve(plan, run_id)
        stage = "EXPORT_FAILED"
        _write(directory / "case.json", case)
        _write(directory / "result.json", _export(plan, case, actions, commands))
        outcome = dict(state="completed", result_ref="result.json", error=None)
        _write(directory / "outcome.json", outcome)
        return outcome
    except Exception as exc:
        error = exc.error if isinstance(exc, LabError) else LabError(stage, str(exc) or type(exc).__name__).error
        outcome = dict(state="failed", result_ref=None, error=error)
        try:
            _write(directory / "outcome.json", outcome)
        except OSError as write_error:
            raise LabError("EXPORT_FAILED", f"无法写出作业结局：{write_error}") from write_error
        return outcome


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    for name in ("check", "run"):
        command = modes.add_parser(name)
        command.add_argument("request", type=Path)
        if name == "run":
            command.add_argument("--run-id", required=True)
            command.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        try:
            request = json.loads(args.request.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError) as exc:
            raise LabError("INVALID_REQUEST", f"无法读取请求：{exc}") from exc
        plan = check(request)
        if args.mode == "check":
            result = plan.summary()
        else:
            result = run(plan, args.run_id, args.out)
    except LabError as exc:
        print(json.dumps(exc.error, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(result.get("state") == "failed")


if __name__ == "__main__":
    sys.exit(main())
