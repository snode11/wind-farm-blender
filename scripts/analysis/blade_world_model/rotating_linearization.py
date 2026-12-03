"""Compare three clamped BeamDyn blades at prescribed speed using OpenFAST 3.5.3."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import zipfile

SINGLE_THREAD = {key: "1" for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS",
                                       "VECLIB_MAXIMUM_THREADS", "MKL_NUM_THREADS")}
if __name__ == "__main__":
    os.environ.update(SINGLE_THREAD)

import numpy as np
from scipy.linalg import eig
from scipy.optimize import linear_sum_assignment

REPO = Path(__file__).resolve().parents[3]
ARCHIVE = REPO.parent / "openfast/风电叶片健康项目申报/模态核验数据/停机模态复算.zip"
BACKUP = Path.home() / ".codex/recovery/风电叶片项目_原稿与恢复索引_20261125/基线复算材料/native-pairs.tar.zst"
OPENFAST = Path("/opt/anaconda3/envs/wfrl-mac/bin/openfast")
EVIDENCE = REPO / "docs/development/blade-world-model/evidence/beam-reference"
FST = "FarmInputs/FFTest_WT1.fst"
ED = "FarmInputs/NRELOffshrBsline5MW_Onshore_ElastoDyn_8mps.dat"
BD = ["5MW_Baseline/B1_geometry.dat", "5MW_Baseline/NRELOffshrBsline5MW_BeamDyn.dat"]
MAT = ["5MW_Baseline/B1_material.dat", "5MW_Baseline/NRELOffshrBsline5MW_BeamDyn_Blade.dat"]
PASSIVE = ["5MW_Baseline/NRELOffshrBsline5MW_Blade.dat",
           "5MW_Baseline/NRELOffshrBsline5MW_Onshore_ElastoDyn_Tower.dat"]
ZONES = ("inner", "target", "outer")



def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def field(source, key):
    match = re.search(r'^\s*(\S+)\s+' + re.escape(key) + r'\s', source, flags=re.M)
    if not match:
        raise ValueError(f"missing input field {key}")
    return match[1].strip('"')


def configure(path, settings):
    source = path.read_text(encoding="utf-8")
    for key, value in settings.items():
        pattern = r'^([ \t]*)\S+([ \t]+' + re.escape(key) + r'\s)'
        source, count = re.subn(pattern, lambda m: m[1] + str(value) + m[2],
                                source, flags=re.M)
        if count != 1:
            raise ValueError(f"{path.name} field {key} has {count} matches")
    path.write_text(source, encoding="utf-8")


def extract_inputs(root, archive, backup):
    relative = [FST, ED, *BD, *MAT, *PASSIVE]
    origins = {}
    with zipfile.ZipFile(archive) as source:
        for name in relative:
            dest = root / "rotor" / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            key = "inputs/rotor/" + name
            if key in source.namelist():
                dest.write_bytes(source.read(key))
                origins[name] = "zip:" + key
            else:
                member = "./baseline-inputs/" + name
                dest.write_bytes(subprocess.check_output(["tar", "-xOf", backup, member]))
                origins[name] = "tar:" + member
        for case in ["healthy", *(z + s for z in ZONES for s in ("-minus", "-plus"))]:
            name = "material-" + case + ".dat"
            (root / name).write_bytes(source.read("inputs/single/" + name))
    common = (root / "material-healthy.dat").read_text(encoding="utf-8").split()
    if any((root / "rotor" / name).read_text(encoding="utf-8").split() != common for name in MAT):
        raise ValueError("all three blades must have the archived healthy material input")
    return origins


def skew(v):
    x, y, z = v
    return np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])


@dataclass
class Modes:
    hz: np.ndarray
    shape: np.ndarray


def modes(matrix, translations, count=8):
    poles, shapes = eig(matrix, check_finite=False)
    upper = np.flatnonzero(poles.imag > 0)
    take = upper[np.argsort(abs(poles[upper]))[:count]]
    shapes = shapes[translations][:, take]
    return Modes(abs(poles[take]) / (2 * np.pi), shapes / np.linalg.norm(shapes, axis=0))


def read_linear(path, order, omega, cone, angular_kinematics=False):
    lines = path.read_text(encoding="utf-8").splitlines()
    start = next(i for i, row in enumerate(lines) if row.startswith("A:"))
    n = int(lines[start].split()[1])
    if n != 36 * order:
        raise ValueError(f"expected only three blades with {order} free nodes, got {n} states")
    matrix = np.loadtxt(lines[start + 1:start + n + 1])
    state_start = lines.index("Order of continuous states:") + 3
    rows = lines[state_start:state_start + n]
    phase = float(next(x.split(":")[1].split()[0] for x in lines if "Azimuth:" in x))
    speed = float(next(x.split(":")[1].split()[0] for x in lines if "Rotor Speed:" in x))
    if abs(speed - omega) > 5.1e-5:
        raise ValueError("linearization header speed differs from the prescribed speed")
    # RotStates rotates the instantaneous inertial Jacobian on both sides.
    # Differentiating the axes of each rotating vector adds Tdot T^T = -[Omega]x.
    axis = np.array([np.cos(cone), 0., np.sin(cone)])
    transport = np.kron(np.eye(4 * order), -skew(omega * axis))
    all_modes = {"exported": [], "transported": []}
    if angular_kinematics:
        # For a spatial rotation increment eta, eta_dot = delta(omega) + omega x eta.
        # On a corotating steady section this cancels transport on rotation positions.
        corotating = transport.copy()
        for start in range(3, 6 * order, 6):
            corotating[start:start + 3, start:start + 3] = 0
        all_modes["corotating"] = []
    off = matrix.copy()
    tips = []
    for blade in range(1, 4):
        indices = np.array([i for i, s in enumerate(rows) if f"BD_{blade} " in s])
        desc = [rows[i] for i in indices]
        if len(desc) != 12 * order or not all(re.search(r'\sT\s+2\s+BD_', s) for s in desc):
            raise ValueError("unexpected blade state count, orientation or derivative order")
        trans = [i for i, s in enumerate(desc) if "translational displacement" in s
                 and "derivative" not in s.lower()]
        if len(trans) != 3 * order or not all(re.search(rf' in {axis_name},', desc[j])
                for j, axis_name in zip(trans, "XYZ" * order)):
            raise ValueError("unexpected translational state order")
        block = matrix[np.ix_(indices, indices)]
        off[np.ix_(indices, indices)] = 0
        all_modes["exported"].append(modes(block, trans))
        all_modes["transported"].append(modes(block + transport, trans))
        if angular_kinematics:
            all_modes["corotating"].append(modes(block + corotating, trans))
        tips.append([float(desc[j].split()[1]) for j in trans[-3:]])
    off_abs = float(np.max(abs(off)))
    if off_abs != 0:
        raise ValueError(f"blade-wise eigensolve requires uncoupled blocks; max {off_abs}")
    return all_modes, dict(azimuth_rad=phase, speed_rad_s=speed, states=n,
                           off_block_max_abs=off_abs, tip_state_xyz=tips)


def run_case(job, root, executable, check_angle, initial_angle, check_damage, angular_kinematics):
    order, refine, rpm, case = job
    with tempfile.TemporaryDirectory(prefix="openfast-", dir=root) as name:
        work = Path(name)
        shutil.copytree(root / "rotor", work, dirs_exist_ok=True)
        shutil.copyfile(root / ("material-" + case + ".dat"), work / MAT[0])
        ed = (work / ED).read_text(encoding="utf-8")
        cone = np.deg2rad(float(field(ed, "PreCone(1)")))
        if float(field(ed, "HubRad")) != 1.5 or any(float(field(ed, f"PreCone({i})")) != -2.5
                                                     for i in (1, 2, 3)):
            raise ValueError("unexpected hub geometry")
        dofs = re.findall(r'^[ \t]*\S+\s+(\w*DOF\w*)\s+-', ed, flags=re.M)
        configure(work / ED, {**dict.fromkeys(dofs, "False"), "RotSpeed": rpm, "Azimuth": initial_angle,
                              **{f"BlPitch({i})": 0 for i in (1, 2, 3)}})
        for primary in BD:
            configure(work / primary, dict(order_elem=order, refine=refine, RotStates="True",
                                           QuasiStaticInit="True", SumPrint="False", NNodeOuts=0))
        dt = float(field((work / FST).read_text(encoding="utf-8"), "DT"))
        later = int(round(check_angle / (6 * rpm * dt))) * dt
        check = (case == "healthy" or check_damage) and check_angle > 0
        stop = max(dt, later if check else dt)
        configure(work / FST, dict(CompElast=2, CompAero=0, CompInflow=0, CompServo=0,
                                   Gravity=0, Linearize="True", CalcSteady="False", LinInputs=0,
                                   LinOutputs=0, TMax=f"{stop:.10f}", TStart=f"{stop:.10f}",
                                   NLinTimes=2 if check else 1,
                                   LinTimes=f"0,{later:.10f}" if check else "0"))
        hashes = {file: digest(work / file) for file in (FST, ED, *BD, *MAT, *PASSIVE)}
        start = time.perf_counter()
        proc = subprocess.run([str(executable), Path(FST).name], cwd=(work / FST).parent,
                              capture_output=True, text=True, encoding="utf-8", env={**os.environ, **SINGLE_THREAD})
        elapsed = time.perf_counter() - start
        log = proc.stdout + proc.stderr
        if proc.returncode or "OpenFAST terminated normally" not in log:
            raise RuntimeError(f"{job} after {elapsed:.2f}s\n{log[-2200:]}")
        records = [read_linear((work / FST).with_suffix(f".{i + 1}.lin"), order,
                               rpm * np.pi / 30, cone, angular_kinematics) for i in range(2 if check else 1)]
        print(f"p{order} {rpm:g} rpm {case} {elapsed:.2f} s", flush=True)
        return job, (records, dict(case=case, order=order, refine=refine, rpm=rpm,
                                   wall_seconds=elapsed, input_sha256=hashes,
                                   samples=[r[1] for r in records]))


def match(healthy, other):
    """Complex translational MAC in each exact blade subspace of the full matrix."""
    cross = abs(healthy.shape[:, :4].conj().T @ other.shape) ** 2
    rows, cols = linear_sum_assignment(-cross)
    return other.hz[cols], cross[rows, cols]


def group_results(data, cases):
    result = {}
    base = data["healthy"][0][0][0]
    check = data["healthy"][0][1][0] if len(data["healthy"][0]) > 1 else None
    for frame, triplet in base.items():
        # Orthogonal blade supports make the triplet overlap singular values the
        # three individual absolute normalized overlaps, including at exact multiplicity.
        freq = np.array([m.hz[:4] for m in triplet])
        report = {"healthy_Hz": freq.tolist(), "spread_mHz": (1000 * np.ptp(freq, axis=0)).tolist()}
        if check:
            pairs = [match(a, b) for a, b in zip(triplet, check[frame])]
            report["azimuth_delta_mHz"] = (1000 * (np.array([p[0] for p in pairs]) - freq)).tolist()
            report["azimuth_min_subspace_MAC"] = np.min([p[1] for p in pairs], axis=0).tolist()
        for case in cases:
            paired = [match(a, b) for a, b in zip(triplet, data[case][0][0][0][frame])]
            hz = np.array([p[0] for p in paired])
            report[case] = {"Hz": hz.tolist(), "shift_mHz": (1000 * (hz - freq)).tolist(),
                            "triplet_min_subspace_MAC": np.min([p[1] for p in paired], axis=0).tolist()}
            if check and len(data[case][0]) > 1:
                # Track both states to the same initial healthy basis and keep blade identity.
                late = [match(a, b) for a, b in zip(triplet, data[case][0][1][0][frame])]
                late_hz = np.array([p[0] for p in late])
                late_base = np.array([p[0] for p in pairs])
                report[case]["later_shift_mHz"] = (1000 * (late_hz - late_base)).tolist()
                report[case]["later_triplet_min_subspace_MAC"] = np.min([p[1] for p in late], axis=0).tolist()
        for zone in ZONES:
            if zone + "-minus" in report:
                diff = np.array(report[zone + "-plus"]["Hz"]) - report[zone + "-minus"]["Hz"]
                report[zone + "_e_FD"] = (2 * diff / (.02 * freq)).tolist()
        result[frame] = report
    return result


def compare_results(model_path, native_path):
    model = json.loads(model_path.read_text(encoding="utf-8"))
    native = json.loads(native_path.read_text(encoding="utf-8"))
    if model["archive_sha256"] != native["archive_sha256"]:
        raise ValueError("Python and OpenFAST results use different input archives")
    by_rpm = {row["rpm"]: row for row in model["results"]}
    groups = []
    for record in native["groups"]:
        ref = record["exported"]
        fe = by_rpm[record["rpm"]]
        native_hz = np.array(ref["healthy_Hz"])
        pct = 100 * abs(fe["healthy_Hz"] - native_hz) / native_hz
        # Inter-blade blocks are verified zero. The other two blades are exact
        # controls for changing B1, even in a three-fold degenerate eigenspace.
        group = dict(order=record["order"], rpm=record["rpm"], healthy_error_pct=pct.tolist(),
                     frequency_pass=(pct < 1).tolist(), zones={})
        for zone in ZONES:
            if zone + "-minus" not in ref:
                continue
            local = fe["zones"][zone]
            shifts = np.array(ref[zone + "-minus"]["shift_mHz"])
            error = abs(local["minus_mHz"] - shifts[0])
            control_floor = np.maximum(np.max(abs(shifts[1:]), axis=0), ref["spread_mHz"])
            resolved = abs(shifts[0]) > np.maximum(control_floor, 1e-9)
            shift_pct = [float(100 * err / abs(val)) if ok else None
                         for err, val, ok in zip(error, shifts[0], resolved)]
            e_native = np.array(ref[zone + "_e_FD"])[0]
            group["zones"][zone] = dict(
                e_python=local["e"], e_native_FD=e_native.tolist(),
                e_cross_model_abs=abs(local["e"] - e_native).tolist(),
                python_derivative_error_pct=local["derivative_error_pct"],
                derivative_pass=(np.array(local["derivative_error_pct"]) < 1).tolist(),
                resolved_B1=resolved.tolist(), B1_shift_error_mHz=error.tolist(),
                B1_shift_error_pct=shift_pct, shift_pass=[v < 10 if v is not None else None for v in shift_pct],
                B2_B3_absolute_error_mHz=abs(shifts[1:]).tolist())
        groups.append(group)
    return dict(native_object="directly exported OpenFAST A; azimuth at first sample",
                model_sha256=digest(model_path), native_sha256=digest(native_path), groups=groups)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--archive", type=Path, default=ARCHIVE)
    p.add_argument("--backup", type=Path, default=BACKUP)
    p.add_argument("--openfast", type=Path, default=OPENFAST)
    p.add_argument("--orders", type=int, nargs="+", default=[11, 5])
    p.add_argument("--refines", type=int, nargs="+", help="one quadrature refinement per order")
    p.add_argument("--rpms", type=float, nargs="+", default=[6.9, 9, 12.1])
    p.add_argument("--zones", nargs="*", choices=ZONES, default=list(ZONES),
                   help="material zones to perturb; an empty list runs healthy blades only")
    p.add_argument("--azimuth-check-deg", type=float, default=30)
    p.add_argument("--initial-azimuth-deg", type=float, default=0)
    p.add_argument("--check-damage-azimuth", action="store_true",
                   help="also linearize damaged cases at the later azimuth")
    p.add_argument("--angular-kinematics", action="store_true",
                   help="also evaluate spatial tangent rotations on a corotating steady section")
    p.add_argument("--jobs", type=int, default=3, choices=range(1, 5))
    p.add_argument("--compare-only", action="store_true", help="compare existing JSON without a native run")
    p.add_argument("--model-json", type=Path, default=EVIDENCE / "beam.json")
    p.add_argument("--native-json", type=Path, default=EVIDENCE / "rotating.json")
    p.add_argument("--output", type=Path)
    args = p.parse_args()
    if args.compare_only:
        output = compare_results(args.model_json, args.native_json)
        path = args.output or EVIDENCE / "comparison.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(output, indent=1, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
        return
    args.output = args.output or EVIDENCE / "rotating.json"
    if any(x <= 0 for x in args.rpms) or any(x < 2 for x in args.orders):
        p.error("positive speeds and orders >= 2 are required")
    refines = args.refines or [max(1, (order - 3) // 2) for order in args.orders]
    if len(refines) != len(args.orders) or min(refines) < 1 or not 0 <= args.azimuth_check_deg <= 360:
        p.error("invalid refinement list or azimuth")
    executable = args.openfast.resolve()
    version = subprocess.check_output([str(executable), "-v"], text=True, encoding="utf-8",
                                      env={**os.environ, **SINGLE_THREAD})
    tag = re.search(r'^\s*(OpenFAST-v\S+)', version, flags=re.M)[1]
    if not tag.startswith("OpenFAST-v3.5.3"):
        p.error("the RotStates transport convention is specific to OpenFAST 3.5.3")
    cases = [z + s for z in args.zones for s in ("-minus", "-plus")]
    jobs = [(o, ref, rpm, case) for o, ref in zip(args.orders, refines)
            for rpm in args.rpms for case in ["healthy", *cases]]
    with tempfile.TemporaryDirectory(prefix="blade-linearization-") as tmp:
        root = Path(tmp)
        origins = extract_inputs(root, args.archive, args.backup)
        with ThreadPoolExecutor(max_workers=args.jobs) as workers:
            results = dict(workers.map(lambda j: run_case(j, root, executable, args.azimuth_check_deg,
                args.initial_azimuth_deg, args.check_damage_azimuth, args.angular_kinematics), jobs))
        groups = []
        for o, ref in zip(args.orders, refines):
            for rpm in args.rpms:
                by_case = {c: results[o, ref, rpm, c] for c in ["healthy", *cases]}
                groups.append(dict(order=o, refine=ref, rpm=rpm, **group_results(by_case, cases)))
    output = dict(solver=str(executable), version=tag, build=version.split("Compile Info:")[1].split("Execution Info:")[0].strip(),
                  solver_sha256=digest(executable), archive_sha256=digest(args.archive), input_sources=origins,
                  frequency_definition="abs(pole)/(2*pi); native material damping", blade_order=[1, 2, 3],
                  modes=["flap1", "edge1", "flap2", "edge2"], runs=[r[1] for r in results.values()], groups=groups)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, ensure_ascii=False, allow_nan=False, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
