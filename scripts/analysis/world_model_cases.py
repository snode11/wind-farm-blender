"""Tabulate the native DU40, yaw-tracking and BeamDyn comparison results."""
import argparse
from collections import deque
import csv
from pathlib import Path
import shutil

import numpy as np
import sys as _sys
_ROOT = str(Path(__file__).resolve().parents[2])
if _ROOT not in _sys.path:  # direct path runs need the repository root for scripts.*
    _sys.path.insert(0, _ROOT)

from wfcrl.simul_utils import FASTInputFile
from wfrl.inflow import file_sha256
from scripts.analysis.paired_yaw_validation import check_run, native_columns, read_json, write_json, write_rows
from scripts.experiments.yaw_fatigue_case import yaw_commands


def parked_du40(root):
    rows = []
    for variant in ("off", "official", "polar_consistent"):
        case = root / f"du-{variant}"
        receipt = read_json(case / "receipt.json")
        path = case / receipt["source"]
        if file_sha256(path) != receipt["source_sha256"] or receipt["ua"] != variant:
            raise ValueError("incorrect native source for parked UA study")
        aero = FASTInputFile(str(case / "5MW_Baseline/AD.dat"))
        blade = FASTInputFile(str(case / "5MW_Baseline/NRELOffshrBsline5MW_AeroDyn_blade.dat"))
        foil = aero["AFNames"][int(blade["BldAeroNodes"][4, 6]) - 1].strip('"')
        if not Path(foil).name.startswith("DU40_A17") or int(aero["AFAeroMod"]) != (1 if variant == "off" else 2):
            raise ValueError("unexpected node 5 airfoil or AeroDyn model")
        units = {"RotSpeed":"(rpm)", "BlPitch1":"(deg)", "AB1N005Alpha":"(deg)", "AB1N005Cl":"(-)",
                 "AB1N005Cn":"(-)", "AB1N005Vrel":"(m/s)"}
        time, values = native_columns(path, units, 60)
        mask = time >= 10.
        alpha = values["AB1N005Alpha"][mask]
        if np.any(values["RotSpeed"]) or not np.allclose(values["BlPitch1"], 90.):
            raise ValueError("expected locked and fully feathered rotor")
        rows.append(dict(variant=variant, blade=1, aero_node=5, airfoil=foil, start_s=10., end_s=60.,
                         samples=len(alpha), negative_angle_samples=int((alpha < 0).sum()),
                         alpha_min_deg=alpha.min(), alpha_max_deg=alpha.max(),
                         mean_Cl=values["AB1N005Cl"][mask].mean(), mean_rotor_normal_Cn=values["AB1N005Cn"][mask].mean(),
                         mean_relative_speed_mps=values["AB1N005Vrel"][mask].mean(), source_sha256=receipt["source_sha256"]))
    return rows


def yaw_model(case, plan, inputs):
    """Identify the executed blade model and clocks from all three native turbine decks."""
    farm = case / "FarmInputs"
    record = read_json(farm / "Case.physics.json")
    candidate = plan.get("research_beamdyn_preset")
    if candidate:
        from scripts.experiments.benchmark_beamdyn import CANDIDATES
        if record.get("schema") != "research-beamdyn-span.v1" or record["preset"] != candidate:
            raise ValueError("native research blade identity differs from protocol")
        geometry, sections = (case / record[k] for k in ("geometry", "sections"))
        baseline = farm / record["baseline_record"]
        if file_sha256(baseline) != record["baseline_sha256"]:
            raise ValueError("baseline physics identity changed")
        for path in (geometry, sections):
            if file_sha256(path) != inputs["generated_inputs_sha256"][str(path.relative_to(case))]:
                raise ValueError(f"research blade input changed: {path.name}")
        beam = FASTInputFile(str(geometry))
        blade = FASTInputFile(str(sections))
        if ((geometry.parent / beam["BldFile"].strip('"')).resolve() != sections.resolve()
                or list(map(int, beam["OutNd"])) != record["gauges"]
                or int(blade["station_total"]) != 24):
            raise ValueError("unexpected research section file, gauges or count")
        gauge_spans = blade["BeamProperties"]["span"][np.asarray(record["gauges"]) - 1]
        record = read_json(baseline)
    turbine_models = []
    for turbine in record["turbines"]:
        name = turbine["primary"]
        primary = case / name
        if file_sha256(primary) != inputs["generated_inputs_sha256"][name]:
            raise ValueError(f"native input hash mismatch: {name}")
        deck = FASTInputFile(str(primary))
        torsion = plan["physics"].get("blade_torsion", False)
        if int(deck["CompElast"]) != (2 if torsion else 1):
            raise ValueError(f"blade model differs from protocol in {name}")
        model = "ElastoDyn"
        step = float(deck["DT"])
        if torsion:
            beam = turbine["checks"]["beamdyn"]
            nominal_dt = CANDIDATES[candidate]["DT"] if candidate else beam["dt_seconds"]
            if nominal_dt != step or beam["fidelity"] != plan["physics"]["blade_torsion_fidelity"]:
                raise ValueError(f"BeamDyn profile differs from the executed input in {name}")
            model = "BeamDyn " + beam["fidelity"]
            if candidate:
                for index in (1, 2, 3):
                    applied = deck[f"BDBldFile({index})"].strip('"')
                    if (primary.parent / applied).resolve() != geometry.resolve():
                        raise ValueError(f"unexpected research blade geometry for {name}")
                if not np.allclose(gauge_spans, beam["span_fraction"], rtol=0, atol=1.e-9):
                    raise ValueError("research gauges differ from the reference physical positions")
                model = "BeamDyn " + candidate
        if float(deck["DT_Out"]) != plan["output_dt_s"]:
            raise ValueError(f"output cadence differs from protocol in {name}")
        turbine_models.append((model, step, float(deck["DT_Out"])))
    if len(turbine_models) != 3 or len(set(turbine_models)) != 1:
        raise ValueError("expected three identical structural configurations")
    model, step, cadence = turbine_models[0]
    return dict(blade_model=model, solver_dt_s=step, native_dt_s=cadence)


def long_yaw(case, protocol):
    spec = read_json(protocol)
    plan = spec["yaw_fatigue"]
    seconds, dt = plan["solver_end_s"], plan["output_dt_s"]
    farm = case / "FarmInputs"
    completion = read_json(farm / "completion.json")
    inputs = read_json(case / "inputs.json")
    if (not completion["normal_termination"] or not completion["solver_processes_exited"]
            or completion["exchanges"] * 3 != seconds
            or inputs["protocol_sha256"] != file_sha256(protocol)):
        raise ValueError("yaw case completion or protocol mismatch")
    check_run(farm, seconds, inputs["wind_sha256"])
    model = yaw_model(case, plan, inputs)
    schedule = plan.get("yaw_schedule", [])
    initial = schedule[0]["yaw_deg"] if schedule else plan["yaw_targets_deg"][1]
    expected = np.array(list(yaw_commands(initial, seconds//3, schedule, plan.get("command_rate_limit_deg_s"))))
    with (farm / "yaw_control.csv").open(encoding="utf-8") as stream:
        exchanges = list(csv.DictReader(stream))
    actual = np.array([[float(row[f"T{i}_command_deg"]) for i in (1, 2, 3)] for row in exchanges])
    if not np.array_equal([int(row["exchange"]) for row in exchanges], np.arange(1,len(expected)+1)) or not np.array_equal(actual, expected):
        raise ValueError("recorded yaw exchanges do not match protocol")
    windows = spec.get("schedule_evaluation", {}).get("steady_windows_s", [plan["window_s_inclusive"]])
    rows = []
    for i in (1, 2, 3):
        path = farm / f"Case.T{i}.out"
        time, values = native_columns(path, {"NacYaw":"(deg)", "GenPwr":"(kW)"}, seconds, dt=dt)
        for lo, hi in windows:
            if not 0 <= lo < hi <= seconds:
                raise ValueError("tracking window outside the run")
            first, stop = int(lo // 3), min(int(hi // 3) + 1, len(expected))
            target = expected[first, i-1]
            if np.any(expected[first:stop, i-1] != target):
                raise ValueError("command changes inside a tracking window")
            mask = (time >= lo) & (time <= hi)
            measured = values["NacYaw"][mask]
            error = float(np.abs((measured-target+180.) % 360.-180.).mean())
            rows.append(dict(turbine=i, start_s=lo, end_s=hi, samples=int(mask.sum()), **model,
                             target_deg=target, mean_native_yaw_deg=measured.mean(), mean_abs_yaw_error_deg=error,
                             tracking_within_0p5_deg=error <= .5, mean_power_kw=values["GenPwr"][mask].mean()))
    return rows


def benchmark_results(paths, isolated):
    rows = []
    for path in paths:
        report = read_json(path)
        digest = file_sha256(path)
        for result in report["results"]:
            checks = result.get("accuracy", {}).get("checks", {})
            failed = [name for name, check in checks.items() if not check["passed"]]
            steps = np.asarray(result.get("control_step_wall_seconds", []), dtype=float)
            clock_steps = np.asarray(result.get("control_step_realtime_clock_seconds", []), dtype=float)
            finished = result["status"] == "completed"
            if finished and (len(steps) != report["seconds"] // 3 or not np.isfinite(steps).all()
                             or (steps <= 0).any() or len(checks) != 13 * report["turbines"]):
                raise ValueError(f"incomplete timing or accuracy evidence: {path} / {result['variant']}")
            if len(clock_steps) and (clock_steps.shape != steps.shape or not np.isfinite(clock_steps).all()):
                raise ValueError(f"invalid realtime clock history in {path}")
            rows.append(dict(batch=path.parent.name, wind_m_s=result["wind_speed"], turbines=report["turbines"],
                duration_s=report["seconds"], variant=result["variant"], status=result["status"],
                accuracy_passed=len(checks)-len(failed), accuracy_total=len(checks), failed_channels="|".join(failed),
                measured_steps=len(steps), mean_step_s=steps.mean() if finished else None,
                max_step_s=steps.max() if finished else None, steps_over_3s=int((steps > 3).sum()) if finished else None,
                realtime_clock_max_s=clock_steps.max() if len(clock_steps) else None,
                realtime_clock_steps_over_3s=int((clock_steps > 3).sum()) if len(clock_steps) else None,
                isolated_solver=path.resolve() in isolated, report_sha256=digest))
    return rows


def compare_yaw_cases(reference, candidate, criteria):
    """Compare equivalent native commands, full-duration loads, and per-exchange wall time."""
    from scripts.experiments.benchmark_beamdyn import compare_metrics, summarize_metrics

    limits = read_json(criteria)
    seconds = limits["full_run_required_s"]
    if read_json(candidate / "FarmInputs/Case.physics.json").get("preset") != limits["candidate"]:
        raise ValueError("executed candidate does not match the comparison criteria")
    begin, end = limits["window_s_inclusive"]
    if end != seconds:
        raise ValueError("comparison window must reach the end of the run")
    inputs = [read_json(root / "inputs.json") for root in (reference, candidate)]
    for key in ("wind_sha256", "solver_sha256", "omp_threads"):
        if inputs[0][key] != inputs[1][key]:
            raise ValueError(f"yaw cases differ in {key}")
    left, right = (entry["generated_inputs_sha256"] for entry in inputs)
    differences = sorted(key for key in left.keys() | right.keys() if left.get(key) != right.get(key))
    allowed = {"5MW_Baseline/DW_BeamDyn.dat", "5MW_Baseline/DW_SectionProperties.dat",
               *(f"FarmInputs/FFTest_WT{i}.fst" for i in (1, 2, 3))}
    if set(differences) != allowed:
        raise ValueError(f"unexpected differences between yaw input decks: {differences}")
    histories = []
    for root in (reference, candidate):
        farm = root / "FarmInputs"
        receipt = read_json(farm / "completion.json")
        if not receipt["normal_termination"] or not receipt["solver_processes_exited"] or receipt["exchanges"]*3 != seconds:
            raise ValueError("only complete native cases can enter the transient comparison")
        check_run(farm, seconds, inputs[0]["wind_sha256"])
        with (farm / "yaw_control.csv").open(encoding="utf-8") as stream:
            recorded = list(csv.DictReader(stream))
        if [int(row["exchange"]) for row in recorded] != list(range(1, seconds // 3 + 1)):
            raise ValueError("incomplete exchange history")
        histories.append(recorded)
    def targets(history):
        return [[float(row[f"T{i}_command_deg"]) for i in (1, 2, 3)] for row in history]
    if not np.array_equal(targets(histories[0]), targets(histories[1])):
        raise ValueError("candidate control commands differ from reference")
    elapsed = np.asarray([float(row["control_step_wall_s"]) for row in histories[1]])
    if not np.isfinite(elapsed).all() or np.any(elapsed <= 0):
        raise ValueError("invalid exchange timing")
    outputs = [[summarize_metrics(root / "FarmInputs" / f"Case.T{i}.out", seconds, discard=begin,
                                  expected_dt=limits["same_native_clock_s"])
                for i in (1, 2, 3)] for root in (reference, candidate)]
    return dict(window_s=[begin, end], reference=outputs[0], candidate=outputs[1], changed_inputs=differences,
                accuracy=compare_metrics(outputs[1], outputs[0]), exchanges=len(elapsed),
                mean_control_step_s=float(elapsed.mean()), max_control_step_s=float(elapsed.max()),
                steps_over_3s=int((elapsed > 3.).sum()), criteria_sha256=file_sha256(criteria))


def failed_yaw(case, protocol, output):
    """Keep the native failure and last ten seconds per turbine outside the completed-case tables."""
    farm = case / "FarmInputs"
    log = farm / "Case.solver.log"
    text = log.read_text(encoding="utf-8", errors="replace")
    if "Aborting FAST.Farm." not in text or "FAST.Farm terminated normally." in text or (farm / "completion.json").exists():
        raise ValueError("expected an aborted FAST.Farm run")
    inputs = read_json(case / "inputs.json")
    if inputs["protocol_sha256"] != file_sha256(protocol):
        raise ValueError("failed case and protocol hashes differ")
    plan = read_json(protocol)["yaw_fatigue"]
    model = yaw_model(case, plan, inputs)
    model["native_physics_sha256"] = file_sha256(farm / "Case.physics.json")
    dt = model["native_dt_s"]
    manifest = dict(requested_end_s=plan["solver_end_s"], normal_termination=False, turbines={})
    tails = []
    for i in (1, 2, 3):
        path = farm / f"Case.T{i}.out"
        tail = deque(maxlen=round(10 / dt) + 1)
        count = 0
        with path.open(encoding="utf-8") as stream:
            names = next(line.split() for line in stream if line.split()[:1] == ["Time"])
            units = next(stream).split()
            required = {"Time":"(s)", "NacYaw":"(deg)", "RotSpeed":"(rpm)", "B1TipTDxr":"(m)"}
            cols = [names.index(name) for name in required]
            if [units[c] for c in cols] != list(required.values()):
                raise ValueError(f"unexpected native units in {path}")
            for line in stream:
                parts = line.split()
                if len(parts) != len(names) or not line.endswith("\n"):
                    if stream.read().strip():
                        raise ValueError(f"malformed interior sample in {path}")
                    break
                values = [float(parts[c].replace("D","E")) for c in cols]
                if not np.isfinite(values).all() or abs(values[0] - count*dt) > 1.e-7:
                    raise ValueError(f"incomplete native measurement history in {path}")
                tail.append(dict(turbine=i, time_s=values[0], nacelle_yaw_deg=values[1],
                                 rotor_rpm=values[2], B1_tip_TDxr_m=values[3]))
                count += 1
        manifest["turbines"][f"T{i}"] = dict(native_sha256=file_sha256(path), complete_rows=count,
                                              last_complete_s=tail[-1]["time_s"] if tail else None)
        tails.extend(tail)
    with (farm / "yaw_control.csv").open(encoding="utf-8") as stream:
        exchanges = list(csv.DictReader(stream))
    if exchanges and "control_step_wall_s" in exchanges[0]:
        seconds = np.array([float(row["control_step_wall_s"]) for row in exchanges])
        manifest["completed_control_exchanges"] = len(seconds)
        manifest["mean_control_step_s"] = float(seconds.mean())
        manifest["max_control_step_s"] = float(seconds.max())
        manifest["steps_over_3s"] = int((seconds > 3.).sum())
    output.mkdir(parents=True, exist_ok=False)
    for source, name in ((protocol,"protocol.json"), (case/"inputs.json","inputs.json"),
                         (log,"solver.log"), (farm/"yaw_control.csv","exchanges.csv")):
        shutil.copyfile(source, output/name)
    write_json(output/"native-model.json",model)
    write_json(output/"failure.json",manifest)
    if tails:
        write_rows(output/"native-tail.csv",tails)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="study", required=True)
    du = commands.add_parser("parked-du40")
    du.add_argument("--raw", type=Path, required=True)
    yaw = commands.add_parser("yaw")
    yaw.add_argument("--case", type=Path, required=True)
    yaw.add_argument("--protocol", type=Path, required=True)
    bench = commands.add_parser("benchmark")
    bench.add_argument("--reports", type=Path, nargs="+", required=True)
    bench.add_argument("--isolated", type=Path, nargs="*", default=[],
                       help="reports measured with no concurrent native solver workload")
    comparison = commands.add_parser("compare-yaw")
    for name in ("reference", "candidate", "criteria"):
        comparison.add_argument("--" + name, type=Path, required=True)
    failed = commands.add_parser("failed-yaw")
    failed.add_argument("--case", type=Path, required=True)
    failed.add_argument("--protocol", type=Path, required=True)
    for command in (du, yaw, bench, comparison, failed):
        command.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.study == "parked-du40":
        write_rows(args.output, parked_du40(args.raw))
    elif args.study == "yaw":
        write_rows(args.output, long_yaw(args.case, args.protocol))
    elif args.study == "benchmark":
        isolated = {path.resolve() for path in args.isolated}
        if not isolated.issubset({path.resolve() for path in args.reports}):
            parser.error("every isolated report must also be listed in --reports")
        write_rows(args.output, benchmark_results(args.reports, isolated))
    elif args.study == "compare-yaw":
        write_json(args.output, compare_yaw_cases(args.reference, args.candidate, args.criteria))
    else:
        failed_yaw(args.case, args.protocol, args.output)
