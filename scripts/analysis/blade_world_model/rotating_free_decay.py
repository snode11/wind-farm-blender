#!/usr/bin/env python3
"""NREL 5 MW 单叶小脉冲释放、随叶根自由振动识别与转动频率比较。"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from time import perf_counter
from zipfile import ZipFile

THREADS = dict.fromkeys(("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
                         "VECLIB_MAXIMUM_THREADS"), "1")
if __name__ == "__main__":
    os.environ.update(THREADS)

import numpy as np
from scipy import linalg, signal

if __package__:
    from . import modal_convergence as modal, oma, operating_pilot as pilot
    from . import rotating_linearization as linear
else:
    import modal_convergence as modal
    import oma
    import operating_pilot as pilot
    import rotating_linearization as linear

BASE = linear.REPO / "docs/development/blade-world-model/evidence"
OUTPUT = BASE / "rotating-free-decay"
STC = "FarmInputs/pulse.stc"
FORCES = "FarmInputs/pulse.dat"
DT = 0.0025
FS = 50
START, PEAK, RELEASE = 1.0, 1.06, 1.12
END = 65
TIP_FORCE = (750., 1100.)
TIP = ["TipTDxr", "TipTDyr", "TipTDzr"]
MOMENTS = ["RootMxr", "RootMyr"]
LOAD_CHANNELS = ["BStC1_B1_Fxl", "BStC1_B1_Fyl"]
MODE_BANDS = ((0.55, 0.85), (0.90, 1.30), (1.65, 2.30), (3.30, 4.20))


def force_attachment():
    """StrucCtrl v3.5.3 的规定力输入，叶根参考系内 z=61.5 m。"""
    lines = ["StrucCtrl", "NREL 5 MW tip pulse", "Input control", "False Echo"]
    def section(name, fields, overrides=None):
        lines.append(name)
        values = overrides or {}
        lines.extend(f"{values.get(key, 0)} {key}" for key in fields.split())

    section("Degrees of freedom", "StC_DOF_MODE StC_X_DOF StC_Y_DOF StC_Z_DOF",
            {"StC_DOF_MODE": 4, **dict.fromkeys(("StC_X_DOF", "StC_Y_DOF", "StC_Z_DOF"), "False")})
    section("Attachment", "StC_P_X StC_P_Y StC_P_Z", {"StC_P_Z": 61.5})
    section("Initial displacement", "StC_X_DSP StC_Y_DSP StC_Z_DSP StC_Z_PreLd")
    section("Stops", "StC_X_PSP StC_X_NSP StC_Y_PSP StC_Y_NSP StC_Z_PSP StC_Z_NSP")
    section("Passive properties", " ".join(f"StC_{axis}_{key}" for key in ("M", "K", "C", "KS", "CS")
                                          for axis in ("X", "Y", "Z", "XY") if axis != "XY" or key == "M"))
    section("Spring table", "Use_F_TBL NKInpSt", {"Use_F_TBL": "False"})
    lines.extend(("Spring table data", "X K_X Y K_Y Z K_Z", "m N m N m N"))
    section("Control", "StC_CMODE StC_CChan StC_SA_MODE StC_X_C_HIGH StC_X_C_LOW StC_Y_C_HIGH "
            "StC_Y_C_LOW StC_Z_C_HIGH StC_Z_C_LOW StC_X_C_BRAKE StC_Y_C_BRAKE StC_Z_C_BRAKE",
            {"StC_CChan": "0 0 0", "StC_SA_MODE": 1})
    section("TLCD", " ".join(f"{key}_{axis}" for axis in ("X", "Y")
                             for key in ("L", "B", "area", "area_ratio", "headLossCoeff", "rho")))
    section("Prescribed force series", "PrescribedForcesCoordSys PrescribedForcesFile",
            {"PrescribedForcesCoordSys": 2, "PrescribedForcesFile": '"pulse.dat"'})
    return ("\n".join(lines) + "\n").encode()


def rotor_inputs(archive):
    with ZipFile(archive) as source:
        files = {name: source.read("inputs/rotor/" + name) for name in
                 (linear.FST, linear.ED, *linear.BD, *linear.MAT, *linear.PASSIVE)}
        damaged = source.read("inputs/single/material-target-minus.dat")
        healthy = source.read("inputs/single/material-healthy.dat")
    if any(files[key].split() != healthy.split() for key in linear.MAT):
        raise ValueError("三叶健康材料与归档单叶不一致")
    with ZipFile(pilot.ARCHIVE) as aux:
        files[pilot.SERVO] = aux.read("fixed/case/" + pilot.SERVO)
    return files, damaged


def clamped_elastodyn(source, rpm, outlists=()):
    ed = source.decode()
    locks = re.findall(r"^[ \t]*\S+\s+(\w*DOF\w*)\s+-", ed, re.M)
    if not {"GenDOF", "DrTrDOF", "YawDOF", "TwFADOF1", "TwSSDOF1"}.issubset(locks):
        raise ValueError("缺少锁定自由度")
    if any(float(linear.field(ed, k)) != v for k, v in
           [("HubRad", 1.5), ("ShftTilt", -5), *[(f"PreCone({i})", -2.5) for i in (1, 2, 3)]]):
        raise ValueError("归档轮毂、轴倾角或预锥角不符")
    settings = {**dict.fromkeys(locks, "False"), "RotSpeed": rpm, "Azimuth": 0,
                **{f"BlPitch({i})": 0 for i in (1, 2, 3)}}
    return pilot.edit(source, settings, outlists)


def time_deck(base, damaged, order, rpm, case="healthy", end=END, dt=DT, amplitude=1.0):
    files = base.copy()
    files[linear.ED] = clamped_elastodyn(base[linear.ED], rpm,
                                         [["RotSpeed", "BlPitch1", "BlPitch2", "BlPitch3"]])
    files[linear.FST] = pilot.edit(base[linear.FST], dict(
        CompElast=2, CompAero=0, CompInflow=0, CompServo=1, Gravity=0,
        Linearize="False", CalcSteady="False", DT=dt, TStart=0, TMax=end,
        DT_Out=1 / FS, OutFileFmt=1, SumPrint="False"))
    for blade, key in enumerate(linear.BD):
        # 刚性支撑下各叶独立。只在 1 号叶输出观测量。
        settings = dict(order_elem=order, refine=(order - 3) // 2, rhoinf=0.8,
                        NNodeOuts=0, QuasiStaticInit="True", SumPrint="False")
        files[key] = pilot.edit(base[key], settings, [[*TIP, *MOMENTS] if blade == 0 else [], []])
    if case == "target-minus":
        files[linear.MAT[0]] = damaged
    elif case != "healthy":
        raise ValueError(case)
    files[pilot.SERVO] = pilot.edit(base[pilot.SERVO], dict(
        PCMode=0, VSContrl=0, YCMode=0, GenModel=1, TimGenOn=99999,
        HSSBrMode=0, AfCmode=0, CCmode=0, NumBStC=1, BStCfiles='"pulse.stc"'),
        [[*LOAD_CHANNELS, "GenTq"]])
    files[STC] = force_attachment()
    fx, fy = np.array(TIP_FORCE) * amplitude
    rows = [(0., 0., 0.), (START, 0., 0.), (PEAK, fx, fy), (RELEASE, 0., 0.),
            (max(end, RELEASE + 1), 0., 0.)]
    files[FORCES] = "".join(f"{t:g} {x:g} {y:g} 0 0 0 0\n" for t, x, y in rows).encode()
    return files


def write_deck(root, files):
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(data)


def native(root, executable, filename, timeout=None):
    start = perf_counter()
    result = subprocess.run([str(executable), filename], cwd=root, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                            env={**os.environ, **THREADS}, timeout=timeout)
    elapsed = perf_counter() - start
    if result.returncode or "OpenFAST terminated normally" not in result.stdout:
        raise RuntimeError(f"{executable.name} {elapsed:.2f}s\n{result.stdout[-3000:]}")
    return elapsed, result.stdout


def text_output(path):
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.split()[:1] == ["Time"]:
                names = line.split()
                units = f.readline().split()
                if len(set(names)) != len(names) or len(names) != len(units):
                    raise ValueError(f"输出通道不唯一: {names}")
                return names, units, np.loadtxt(f, ndmin=2)
    raise ValueError("缺少原生输出表头")


def linear_reference(base, order, rpm, solver):
    """单独生成无脉冲、无 ServoDyn 的独立对照 A。"""
    files = {k: v for k, v in base.items() if k != pilot.SERVO}
    files[linear.ED] = clamped_elastodyn(files[linear.ED], rpm)
    for key in linear.BD:
        files[key] = pilot.edit(files[key], dict(order_elem=order, refine=(order-3)//2,
            QuasiStaticInit="True", RotStates="True", SumPrint="False", NNodeOuts=0))
    files[linear.FST] = pilot.edit(files[linear.FST], dict(
        CompElast=2, CompInflow=0, CompAero=0, CompServo=0, Gravity=0, Linearize="True",
        CalcSteady="False", NLinTimes=1, LinTimes=0, LinInputs=0, LinOutputs=0,
        TMax=0.00125, TStart=0.00125))
    with tempfile.TemporaryDirectory(prefix="decay-reference-") as tmp:
        root = Path(tmp)
        write_deck(root, files)
        fst = root / linear.FST
        elapsed, _ = native(fst.parent, solver, fst.name)
        groups, info = linear.read_linear(fst.with_suffix(".1.lin"), order, rpm*np.pi/30,
                                          np.deg2rad(-2.5), angular_kinematics=True)
    return dict(order=order, rpm=rpm, wall_s=elapsed, input_sha256=hashes(files), **info,
                exported_Hz=groups["exported"][0].hz[:4].tolist(),
                diagnostic_Hz=groups["corotating"][0].hz[:4].tolist())


def hashes(files):
    return {name: sha256(data).hexdigest() for name, data in files.items()}


def remove_equilibrium(values, lag=1):
    """差分精确消去每通道的常值平衡点，保留非零、非整周期的指数极点。"""
    data = np.asarray(values, dtype=float)
    if data.ndim == 1:
        data = data[:, None]
    if data.ndim != 2 or not 1 <= lag < len(data) or not np.isfinite(data).all():
        raise ValueError("需要有限的等间隔样本与有效差分间隔")
    return data[lag:] - data[:-lag]


def modal_input(values, fs):
    data = remove_equilibrium(values, lag=max(1, round(.08 * fs)))
    # 有效卷积仅使用窗口内自由响应，常系数 FIR 对每个指数模态只改变幅相。
    taps = signal.firwin(2 * round(.50 * fs) + 1, 6., fs=fs, window=("kaiser", 7))
    if len(data) <= len(taps):
        raise ValueError("窗口短于滤波器")
    filtered = signal.convolve(data, taps[:, None], mode="valid", method="direct")
    scale = np.sqrt(np.mean(filtered**2, axis=0))
    if np.any(scale == 0) or not np.isfinite(scale).all():
        raise ValueError("窗口或通道信息不足")
    return filtered / scale, scale


def era_modes(values, fs, bands=MODE_BANDS, order=20):
    """确定性多输出 ERA，按独立宽频带内的重建振动能量选择衰减共轭极点。"""
    y, scales = modal_input(values, fs)
    rows = round(.8 * fs)
    if len(y) < 3 * rows or order < 2 or order >= rows * y.shape[1]:
        raise ValueError("ERA 窗口或阶数无效")
    h = np.lib.stride_tricks.sliding_window_view(y, rows, axis=0)
    h = np.ascontiguousarray(h.transpose(2, 1, 0).reshape(rows*y.shape[1], -1))
    u, s, vt = linalg.svd(h[:, :-1], full_matrices=False, check_finite=False)
    rank = min(order, np.count_nonzero(s > s[0]*1e-10))
    if rank < 2:
        raise ValueError("无可识别的振荡")
    u, length, v = u[:, :rank], np.sqrt(s[:rank]), vt[:rank].T
    a = ((u.T @ h[:, 1:] @ v) / length[:, None]) / length
    roots = linalg.eigvals(a)
    roots = roots[(abs(roots) < 1) & (roots.imag > 1e-8)]
    if not len(roots):
        raise ValueError("无衰减复极点")
    poles = fs * np.log(roots)
    prop = np.array([oma.pole_properties(p) for p in poles])
    # 用所有衰减振荡一起回归，避免把一个模态的能量归给相邻的弱噪声极点。
    waves = np.exp(np.arange(len(y))[:, None] / fs * poles)
    design = np.column_stack((np.ones(len(y)), waves.real, waves.imag))
    coeff = linalg.lstsq(design, y, lapack_driver="gelsy")[0][1:]
    weight = (abs(waves)**2).sum(axis=0) * (coeff[:len(roots)]**2 + coeff[len(roots):]**2).sum(axis=1)
    result = []
    for lo, hi in bands:
        inds = np.flatnonzero((prop[:, 0] > lo) & (prop[:, 0] < hi) & (prop[:, 2] < .1))
        if not len(inds):
            raise ValueError(f"频带 {lo:g}–{hi:g} Hz 中无可识别衰减极点")
        j = inds[np.argmax(weight[inds])]
        amplitudes = scales * np.hypot(coeff[j], coeff[len(roots)+j])
        result.append(dict(fn_Hz=prop[j, 0], fd_Hz=prop[j, 1], zeta=prop[j, 2],
                           filtered_channel_amplitudes=amplitudes.tolist(),
                           lambda_per_s=[poles[j].real, poles[j].imag]))
    return result


def identify(record, fs=FS):
    names, values = record["names"], record["values"]
    t = values[:, names.index("Time")].astype(float)
    if not np.allclose(np.diff(t), 1/fs, atol=1e-7, rtol=0) or t[0] != 0 or t[-1] < 62.:
        raise ValueError("需要从零开始、至少 62 s 的等间隔记录")
    obs = values[:, [names.index("B1" + k) for k in [*TIP[:2], *MOMENTS]]]
    def window(start, end):
        return obs[(t >= start) & (t <= end)]

    start, end = 1.4, t[-1]
    full = window(start, end)
    primary = era_modes(full, fs)
    runs = []
    # 高阶模态衰减较快；早期三窗覆盖全部四阶，低阶另用互不相交的长窗。
    for left, right, bands in [(1.4, 12.4, MODE_BANDS), (3.4, 14.4, MODE_BANDS),
                               (5.4, 16.4, MODE_BANDS), (1.4, 21.4, MODE_BANDS[:2]),
                               (21.42, 41.42, MODE_BANDS[:2]), (41.44, 61.44, MODE_BANDS[:2])]:
        runs.append(dict(start_s=left, end_s=right, modes=era_modes(window(left, right), fs, bands)))
    diag = oma.ssi_cov(modal_input(full, fs)[0], fs, rows=48, orders=(12, 16, 20, 24, 28),
                       band=(MODE_BANDS[0][0], MODE_BANDS[-1][1]))
    for i, ((lo, hi), row) in enumerate(zip(MODE_BANDS, primary)):
        ax, ay = row["filtered_channel_amplitudes"][:2]
        row["tip_x_fraction"] = ax**2 / (ax**2 + ay**2)
        if (ax > ay) != (i in (0, 2)):
            raise ValueError("叶尖挥舞、摆振方向与识别频带不符")
        sample = [r["modes"][i]["fn_Hz"] for r in runs if len(r["modes"]) > i]
        row["window_minmax_Hz"] = [min(sample), max(sample)]
        row["window_span_pct"] = 100*np.ptp(sample)/row["fn_Hz"]
        row["max_window_deviation_pct"] = 100 * float(np.max(abs(np.array(sample)/row["fn_Hz"] - 1)))
        family = [m for m in diag if lo < m["fn_hz"] < hi and m["stable"] and m["streak"] >= 3]
        streak = max((m["streak"] for m in family), default=0)
        tracks = {m["track"] for m in family if m["streak"] == streak}
        row["ssi"] = None
        if len(tracks) == 1:
            track = [m for m in family if m["track"] in tracks]
            row["ssi"] = dict(fn_Hz=float(np.median([m["fn_hz"] for m in track])),
                              zeta=float(np.median([m["zeta"] for m in track])),
                              orders=[m["order"] for m in track], max_streak=streak)
    return dict(window_s=[start, end], observables=["B1" + k for k in [*TIP[:2], *MOMENTS]],
                era_order=20, era_rows=round(.8 * fs), modes=primary, windows=runs)


def read_run(root, files, order, rpm, case, elapsed):
    fst = root / linear.FST
    names, units, values = text_output(fst.with_suffix(".out"))
    if not np.isfinite(values).all() or values.shape != (END*FS + 1, len(names)):
        raise ValueError("原生记录不完整")
    time = values[:, names.index("Time")]
    if not np.allclose(time, np.arange(len(time))/FS, atol=1e-8, rtol=0):
        raise ValueError("原生输出采样时钟不符")
    def channels(wanted, unit):
        ix = [names.index(name) for name in wanted]
        if any(units[j] != unit for j in ix):
            raise ValueError(f"通道单位不符 {wanted}")
        return values[:, ix]

    speed = channels(["RotSpeed"], "(rpm)")
    pitch = channels([f"BlPitch{i}" for i in (1, 2, 3)], "(deg)")
    torque = channels(["GenTq"], "(kN-m)")
    if np.max(abs(speed-rpm)) > .00002 or np.max(abs(pitch)) or np.max(abs(torque)):
        raise ValueError("转速、桨距或发电机力矩边界不符")
    force = 1000*channels(LOAD_CHANNELS, "(kN)")
    if np.max(abs(force[time >= RELEASE])) or np.max(abs(force[time <= START])):
        raise ValueError("自由段或初始平衡段的规定力非零")
    if not np.allclose(force.max(axis=0), TIP_FORCE, rtol=2e-5):
        raise ValueError("规定力峰值不符")
    tip = channels(["B1" + k for k in TIP], "(m)")
    pre = tip[(time >= .5) & (time < START)]
    equilibrium = pre.mean(axis=0)
    excursion = np.linalg.norm(tip - equilibrium, axis=1)
    if max(excursion) >= .001*61.5:
        raise ValueError(f"叶尖微扰幅值超限 {max(excursion):.6g} m")
    # 原生输出通道为单精度；时间按验证过的双精度等步长时钟重建。
    stored = values[:, 1:].astype(np.float32)
    record = dict(names=names, units=units, values=np.column_stack((time, stored)))
    fitted = identify(record)
    if fitted["modes"][1]["max_window_deviation_pct"] >= .05:
        raise ValueError("一阶摆振的时窗识别离散度超出 0.05%")
    measured = dict(order=order, refine=(order-3)//2, rpm=rpm, case=case,
                    native_wall_s=elapsed, input_sha256=hashes(files),
                    native_output_sha256=linear.digest(fst.with_suffix(".out")),
                    samples=len(time), record_span_s=[time[0], time[-1]], fs_Hz=FS,
                    dt_integrator_s=DT, force_peak_N=force.max(axis=0).tolist(),
                    force_max_after_release_N=float(np.max(abs(force[time >= RELEASE]))),
                    rpm_minmax=[float(speed.min()), float(speed.max())],
                    pitch_max_abs_deg=float(np.max(abs(pitch))), gen_torque_max_abs_kNm=float(np.max(abs(torque))),
                    prepulse_equilibrium_tip_m=equilibrium.tolist(), prepulse_tip_ptp_m=np.ptp(pre, axis=0).tolist(),
                    max_tip_excursion_m=float(max(excursion)), identification=fitted)
    return measured, record


def time_run(base, damage, solver, order, rpm, case):
    with tempfile.TemporaryDirectory(prefix="rotating-decay-") as tmp:
        root = Path(tmp)
        files = time_deck(base, damage, order, rpm, case)
        write_deck(root, files)
        fst = root / linear.FST
        elapsed, _ = native(fst.parent, solver, fst.name)
        data = read_run(root, files, order, rpm, case, elapsed)
    print(f"p{order} {rpm:g} rpm {case} {elapsed:.1f} s", flush=True)
    return data


def fine_pilot_inputs(archive):
    with ZipFile(archive) as z:
        beam = modal.Mesh(1, 37, 17).geometry(z.read("inputs/single/11/beam.dat").decode())
        beam = modal.field(modal.field(beam, "rhoinf", 0.8), "SumPrint", "False")
        beam = beam.split(" OutList")[0] + ' OutList\n"TipTDxr,TipTDyr,TipTDzr"\nEND\n'
        driver = z.read("inputs/single/case.dvr").decode()
        for key, value in (("end", 1.12), ("dt", DT), ("z", 1.5), ("fx", 750), ("fy", 1100)):
            driver = modal.field(driver, key, value)
        return {modal.PRIMARY: beam.encode(), modal.PROPERTIES: z.read("inputs/single/material-healthy.dat"),
                "case.dvr": driver.encode()}


def fine_cost(root, files, solver, elapsed, log):
    names, _, out = text_output(root / "case.out")
    if "Program terminated normally" not in log or names != ["Time", *TIP]:
        raise ValueError("单叶计时未正常结束")
    final = out[-1, 0]
    # 取初始化以外的原生积分 CPU 时间，避免将一次性初始化成本外推到全程。
    match = re.search(r"Simulation CPU Time:\s*([\d.Ee+-]+)\s*(seconds|minutes)", log)
    if not match:
        raise ValueError("没有积分 CPU 计时")
    march = float(match[1]) * (60 if match[2] == "minutes" else 1)
    version = re.search(r"Running BeamDyn Driver[^\n]+", log)
    estimate = march*END/final
    return dict(order=37, refine=17, rpm=0, dt_s=DT, driver=str(solver),
                driver_sha256=linear.digest(solver), banner=version[0].strip() if version else "",
                input_sha256=hashes(files), wall_s=elapsed, march_cpu_s=march, simulated_s=final,
                steps=len(out)-1, tip_ptp_m=np.ptp(out[:, 1:], axis=0).tolist(),
                planned_record_s=END, projected_single_process_s=estimate,
                projected_by_total_wall_s=elapsed*END/final, budget_s=1800,
                within_budget=bool(elapsed*END/final <= 1800))


def time_fine_grid(archive, solver):
    files = fine_pilot_inputs(archive)
    with tempfile.TemporaryDirectory(prefix="decay-single-timing-") as tmp:
        root = Path(tmp)
        write_deck(root, files)
        elapsed, log = modal.native_run(solver, "case.dvr", root)
        return fine_cost(root, files, solver, elapsed, log)


def frequencies(run):
    return np.array([m["fn_Hz"] for m in run["identification"]["modes"]])


def pct(candidate, reference):
    return 100*(np.asarray(candidate)/reference - 1)


def parked_gate(run, reference, single):
    order = run["order"]
    parked = np.array(single["grids"][f"m1-p{order}-t{(order-3)//2}"]["healthy_Hz"])
    f = frequencies(run)
    errors = dict(vs_KM_pct=pct(f, parked), vs_A_pct=pct(f, reference["exported_Hz"]))
    if any(np.max(abs(err)) >= .05 for err in errors.values()):
        raise ValueError(f"停机四阶未通过 0.05% 验证: {errors}")
    return dict(order=order, KM_Hz=parked, **errors)


def run_key(order, rpm, case):
    return f"p{order}_{rpm:g}_{case}".replace(".", "p")


def references(archive):
    paths = dict(single=BASE / "modal-convergence/single.json", beam=linear.EVIDENCE / "beam.json",
                 rotating=linear.EVIDENCE / "rotating.json", azimuth=linear.EVIDENCE / "azimuth.json")
    sources = {name: json.loads(path.read_text(encoding="utf-8")) for name, path in paths.items()}
    archive_hash = linear.digest(archive)
    if any(sources[name]["archive_sha256"] != archive_hash for name in ("beam", "rotating", "azimuth")):
        raise ValueError("参照模型与时域算例的输入归档不同")
    return sources, {str(path.relative_to(linear.REPO)): linear.digest(path) for path in paths.values()}


def compare(runs, local_refs, sources):
    beam = {r["rpm"]: r for r in sources["beam"]["results"]}
    exported = {(r["order"], r["rpm"]): r["exported"] for r in sources["rotating"]["groups"]}
    diagnostic = {(r["order"], r["rpm"]): r["corotating"] for r in sources["azimuth"]["groups"]}
    native = {(r["order"], r["rpm"]): r for r in local_refs}
    rows = []
    slopes = []
    for order in sorted({r["order"] for r in runs}):
        zero = None
        group = []
        for r in sorted((r for r in runs if r["case"] == "healthy" and r["order"] == order),
                        key=lambda r: r["rpm"]):
            rpm = r["rpm"]
            key = order, rpm
            f = frequencies(r)
            if key in native:
                a, kin = native[key]["exported_Hz"], native[key]["diagnostic_Hz"]
            else:
                a, kin = exported[key]["healthy_Hz"][0], diagnostic[key]["healthy_Hz"][0]
            by_method = dict(time=f, exported=np.array(a), diagnostic=np.array(kin),
                             beam=np.array(beam[rpm]["healthy_Hz"]))
            if rpm == 0:
                zero = by_method
            x = (rpm / 60)**2
            row = dict(order=order, rpm=rpm, Hz=by_method,
                       ref_minus_time_pct={k: pct(v, f) for k, v in by_method.items() if k != "time"},
                       southwell=({k: (v**2-zero[k]**2)/x for k, v in by_method.items()} if x else None))
            rows.append(row)
            if rpm:
                group.append(row)
        x = np.array([(r["rpm"]/60)**2 for r in group])
        fits = {}
        for key in zero:
            delta = np.array([r["Hz"][key]**2-zero[key]**2 for r in group])
            fits[key] = x @ delta/(x @ x)
        diff = np.array([r["Hz"]["exported"]**2-r["Hz"]["time"]**2 for r in group])
        diff0 = zero["exported"]**2-zero["time"]**2
        slopes.append(dict(order=order, K_fit=fits, delta_K= fits["exported"] - fits["time"],
                           max_residual_Hz2=np.max(abs(diff-diff0-x[:, None]*(fits["exported"]-fits["time"])), axis=0)))
    shifts = []
    for r in (r for r in runs if r["case"] == "target-minus"):
        key = r["order"], r["rpm"]
        healthy = next(h for h in runs if (h["order"], h["rpm"]) == key and h["case"] == "healthy")
        changes = {name for name, digest in healthy["input_sha256"].items()
                   if r["input_sha256"].get(name) != digest}
        if changes != {linear.MAT[0]} or r["input_sha256"].keys() != healthy["input_sha256"].keys():
            raise ValueError("损伤配对的时域输入必须仅变更 1 号叶材料")
        paired = {i: [] for i in range(4)}
        for a, b in zip(r["identification"]["windows"], healthy["identification"]["windows"]):
            if (a["start_s"], a["end_s"]) != (b["start_s"], b["end_s"]):
                raise ValueError("损伤配对窗口不一致")
            for i, (ma, mb) in enumerate(zip(a["modes"], b["modes"])):
                paired[i].append(1000*(ma["fn_Hz"]-mb["fn_Hz"]))
        shifts.append(dict(order=key[0], rpm=key[1], time_mHz=1000*(frequencies(r)-frequencies(healthy)),
                           exported_mHz=exported[key]["target-minus"]["shift_mHz"][0],
                           diagnostic_mHz=diagnostic[key]["target-minus"]["shift_mHz"][0],
                           beam_mHz=beam[key[1]]["zones"]["target"]["minus_mHz"],
                           paired_window_minmax_mHz=[[min(v),max(v)] for v in paired.values()]))
    return dict(rows=rows, southwell_fit=slopes, target_minus=shifts)


def solver_identity(solver):
    with tempfile.TemporaryDirectory(prefix="decay-version-") as cwd:
        version = subprocess.check_output([str(solver), "-v"], cwd=cwd, text=True, encoding="utf-8",
                                          env={**os.environ, **THREADS})
    tag = re.search(r"^\s*(OpenFAST-v\S+)", version, re.M)
    if not tag or not tag[1].startswith("OpenFAST-v3.5.3"):
        raise ValueError("参照 A 的运动学约定要求 OpenFAST v3.5.3")
    return dict(path=str(solver), sha256=linear.digest(solver), version=tag[1],
                build=version.split("Compile Info:")[1].split("Execution Info:")[0].strip())


def save_experiment(out, results, local_refs, gates, fine, solver, archive, sources,
                    source_hashes, jobs, rotating_wall_s):
    if any(sources[name]["solver_sha256"] != solver["sha256"] for name in ("rotating", "azimuth")):
        raise ValueError("时域求解器与归档转动 A 的可执行文件不同")
    runs = [v[0] for v in results]
    records = [v[1] for v in results]
    first = records[0]
    arrays = dict(time_s=first["values"][:, 0], names=np.array(first["names"]),
                  units=np.array(first["units"]))
    for run, record in zip(runs, records):
        if (record["names"] != first["names"] or record["units"] != first["units"]
                or not np.array_equal(record["values"][:, 0], arrays["time_s"])):
            raise ValueError("算例之间的通道或时钟不一致")
        key = run_key(run["order"], run["rpm"], run["case"])
        arrays[key] = record["values"][:, 1:].astype(np.float32)
        run["record_key"] = key
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out, prefix=".decay-") as staging:
        records_path = Path(staging) / "records.npz"
        np.savez_compressed(records_path, **arrays)
        data = dict(solver=solver, runtime=modal.runtime(), archive=str(archive),
                    archive_sha256=linear.digest(archive), servo_template_archive=str(pilot.ARCHIVE),
                    servo_template_member="fixed/case/" + pilot.SERVO,
                    servo_template_archive_sha256=linear.digest(pilot.ARCHIVE),
                    reference_sha256=source_hashes, native_job_limit=jobs, rotating_batch_wall_s=rotating_wall_s,
                    modes=["flap1", "edge1", "flap2", "edge2"], blade=1,
                    acquisition=dict(duration_s=END, fs_Hz=FS, step_s=DT, rhoinf=.8, QSI=True,
                                     hub_radius_m=1.5, precone_deg=-2.5, shaft_tilt_deg=-5,
                                     attachment_from_root_m=[0,0,61.5], local_force_peak_N=[*TIP_FORCE,0],
                                     pulse_times_s=[START, PEAK, RELEASE], gravity=0, aerodynamic_loads=False),
                    records_sha256=linear.digest(records_path), runs=runs, parked_gate=gates,
                    fine_grid_timing=fine, linearizations=local_refs, comparison=compare(runs, local_refs, sources))
        meta = Path(staging) / "frequencies.json"
        modal.write_json(meta, data)
        if records_path.stat().st_size + meta.stat().st_size >= 1_000_000:
            raise ValueError("证据超过 1 MB")
        os.replace(records_path, out / records_path.name)
        os.replace(meta, out / meta.name)


def reidentify(out):
    data = json.loads((out / "frequencies.json").read_text(encoding="utf-8"))
    path = out / "records.npz"
    if linear.digest(path) != data["records_sha256"]:
        raise ValueError("时域记录 SHA-256 不符")
    with np.load(path, allow_pickle=False) as bank:
        for run in data["runs"]:
            values = np.column_stack((bank["time_s"], bank[run["record_key"]]))
            record = dict(names=bank["names"].tolist(), values=values)
            actual = identify(record, run["fs_Hz"])
            for a, b in zip(actual["modes"], run["identification"]["modes"]):
                np.testing.assert_allclose([a["fn_Hz"], a["zeta"]], [b["fn_Hz"], b["zeta"]],
                                           rtol=5e-8, atol=1e-10)
            print(run["record_key"], " ".join(f"{m['fn_Hz']:.6f}" for m in actual["modes"]))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--archive", type=Path, default=linear.ARCHIVE)
    p.add_argument("--openfast", type=Path, default=linear.OPENFAST)
    p.add_argument("--beamdyn", type=Path, default=modal.BIN / "beamdyn_driver")
    p.add_argument("--output", type=Path, default=OUTPUT)
    p.add_argument("--jobs", type=int, default=4, choices=range(1, 5))
    p.add_argument("--skip-damage", action="store_true", help="只计算健康叶片")
    p.add_argument("--reidentify", action="store_true", help="只从 NPZ 复算并核对识别值")
    args = p.parse_args()
    if args.reidentify:
        reidentify(args.output)
        return
    solver = solver_identity(args.openfast)
    base, damage = rotor_inputs(args.archive)
    sources, source_hashes = references(args.archive)
    results, local_refs, gates = [], [], []

    def validate_zero(order):
        result = time_run(base, damage, args.openfast, order, 0, "healthy")
        ref = linear_reference(base, order, 0, args.openfast)
        gates.append(parked_gate(result[0], ref, sources["single"]))
        results.append(result)
        local_refs.append(ref)

    validate_zero(11)
    fine = time_fine_grid(args.archive, args.beamdyn)
    orders = [11]
    if fine["within_budget"]:
        validate_zero(37)
        orders.append(37)
    jobs = [(o, rpm, "healthy") for o in orders for rpm in (6.9, 9, 12.1)]
    if not args.skip_damage:
        jobs.append((11, 9, "target-minus"))
    start = perf_counter()
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        results.extend(pool.map(lambda job: time_run(base, damage, args.openfast, *job), jobs))
    elapsed = perf_counter() - start
    if 37 in orders:
        local_refs.extend(linear_reference(base, 37, rpm, args.openfast) for rpm in (6.9, 9, 12.1))
    save_experiment(args.output, results, local_refs, gates, fine, solver, args.archive,
                    sources, source_hashes, args.jobs, elapsed)


if __name__ == "__main__":
    main()
