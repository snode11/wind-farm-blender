#!/usr/bin/env python3
"""Plan matched NREL 5 MW cases and time bounded native operating records."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import platform
import struct
import subprocess
import sys
import tempfile
import time
from zipfile import ZipFile

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
WM = ROOT.parent / "openfast/glue-codes/fast-farm/world_model"
ARCHIVE = WM / "examples/nrel5mw/reference-data.zip"
CONTROLLER = (
    ROOT / "outputs/validation/world-model-validation-79d6iyba/reference_DISCON.dll"
)
BIN = Path(sys.executable).parent

SEEDS = (271828183, 314159269, 161803399)
CASES = {
    "healthy": (None, (0.35, 0.55), 0.0),
    "b1_target_1": (1, (0.35, 0.55), -0.01),
    "b1_inner_1": (1, (0.15, 0.35), -0.01),
    "b1_outer_1": (1, (0.55, 0.75), -0.01),
    "b2_target_1": (2, (0.35, 0.55), -0.01),
    "b3_target_1": (3, (0.35, 0.55), -0.01),
    "b1_target_5": (1, (0.35, 0.55), -0.05),
}
REFINE = {5: 1, 11: 4, 13: 5, 15: 6, 17: 7}
FS = 40
EFFECTIVE = 600
FAMILIES = (
    "TDxr",
    "TDyr",
    "RDxr",
    "RDyr",
    "RDzr",
    "MxL",
    "MyL",
    "TAxr",
    "TAyr",
    "TAzr",
)
NODE_UNITS = dict(
    zip(
        FAMILIES,
        (
            "(m)",
            "(m)",
            "(-)",
            "(-)",
            "(-)",
            "(N-m)",
            "(N-m)",
            "(m/s^2)",
            "(m/s^2)",
            "(m/s^2)",
        ),
    )
)
ED_CHANNELS = ["Azimuth", "RotSpeed", "BlPitch1", "BlPitch2", "BlPitch3"]
ACTUATORS = ["GenTq", "GenPwr", "BlPitchC1", "BlPitchC2", "BlPitchC3"]
WIND_CHANNELS = ["Wind1VelX", "Wind1VelY", "Wind1VelZ"]
FST = "FarmInputs/FFTest_WT1.fst"
ED = "FarmInputs/NRELOffshrBsline5MW_Onshore_ElastoDyn_8mps.dat"
SERVO = "FarmInputs/NRELOffshrBsline5MW_Onshore_ServoDyn_WT1.dat"
INFLOW = "FarmInputs/InflowWind.dat"
GEOMETRY = "5MW_Baseline/NRELOffshrBsline5MW_BeamDyn.dat"
MATERIAL = "5MW_Baseline/NRELOffshrBsline5MW_BeamDyn_Blade.dat"
WIND_TEMPLATE = "FarmInputs/seed137.inp"
STABILITY = {
    "window_s": 30,
    "windows": 3,
    "RotSpeed": 0.5,
    "BlPitch": 0.4,
    "tip_TDxr": 0.25,
}
PARKED = {
    "single_p11_fn": (0.68649, 1.08279, 1.94949, 3.74513),
    "rotor_p5_fd": (
        0.644,
        0.693,
        0.695,
        0.723,
        1.087,
        1.101,
        2.0381,
        2.0382,
        2.069,
        2.754,
        3.763,
        3.785,
    ),
}


def order_distances(rpm=9.0):
    result = {}
    for name, values in PARKED.items():
        result[name] = []
        for f in values:
            n = round(f * 60 / rpm)
            h = n * rpm / 60
            result[name].append(
                {
                    "reference_hz": f,
                    "nearest_order": n,
                    "order_hz": h,
                    "absolute_gap_hz": round(abs(f - h), 6),
                }
            )
    return result


def save(path, obj, *, compact=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", dir=path.parent, delete=False, encoding="utf-8"
    ) as out:
        try:
            json.dump(
                obj,
                out,
                ensure_ascii=False,
                allow_nan=False,
                indent=None if compact else 2,
                separators=(",", ":") if compact else None,
            )
            out.write("\n")
        except BaseException:
            Path(out.name).unlink(missing_ok=True)
            raise
    os.replace(out.name, path)


def file_hash(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def digest(data):
    return hashlib.sha256(data).hexdigest()


@lru_cache(maxsize=1)
def material_api():
    spec = importlib.util.spec_from_file_location(
        "archived_material_case", WM / "material_case.py"
    )
    module = importlib.util.module_from_spec(spec)
    original = sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode = True
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = original
    return module


def edit(data, fields, outlists=()):
    api = material_api()
    rows = data.decode("latin1").splitlines(keepends=True)
    for name, value in fields.items():
        api.replace(rows, api.scalar(rows, name), str(value))
    starts = [i for i, row in enumerate(rows) if row.split()[:1] == ["OutList"]]
    if outlists and len(starts) != len(outlists):
        raise ValueError("unexpected OutList layout")
    for start, names in reversed(list(zip(starts, outlists))):
        end = next(
            i
            for i in range(start + 1, len(rows))
            if rows[i].strip().split()[:1] == ["END"]
        )
        rows[start + 1 : end] = [f'"{name}"\n' for name in names]
    return "".join(rows).encode("latin1")


def source_files(archive, controller):
    with ZipFile(archive) as z:
        files = {
            n.removeprefix("fixed/case/"): z.read(n)
            for n in z.namelist()
            if n.startswith("fixed/case/") and not n.endswith("/")
        }
    files["5MW_Baseline/DISCON.dll"] = controller.read_bytes()
    return files


def wind_input(base, seed, seconds):
    # The nonperiodic box includes advection across the full 680 m grid.
    return edit(
        base[WIND_TEMPLATE],
        {
            "RandSeed1": seed,
            "UsableTime": seconds + 10,
            "AnalysisTime": math.ceil((seconds + 100) / 60) * 60,
        },
    )


def case_files(base, seed, case, order, seconds):
    blade, zone, h = CASES[case]
    skip = {
        FST,
        GEOMETRY,
        MATERIAL,
        WIND_TEMPLATE,
        "FarmInputs/Case.fstf",
        "5MW_Baseline/B1_geometry.dat",
        "5MW_Baseline/B1_material.dat",
    }
    files = {k: v for k, v in base.items() if k not in skip}
    fst_fields = {"TMax": seconds, "DT_Out": 1 / FS, "OutFileFmt": 2}
    selected = []
    for b in (1, 2, 3):
        prop = f"material_B{b}.dat"
        label = f"beam_B{b}.dat"
        rows = base[MATERIAL].decode("latin1").splitlines(keepends=True)
        if b == blade:
            selected = material_api().material(rows, *zone, h)
        files[f"5MW_Baseline/{prop}"] = "".join(rows).encode("latin1")
        files[f"5MW_Baseline/{label}"] = edit(
            base[GEOMETRY],
            {
                "BldFile": f'"{prop}"',
                "refine": REFINE[order],
                "order_elem": order,
                "SumPrint": "False",
                "NNodeOuts": 0,
            },
            [[], FAMILIES],
        )
        fst_fields[f"BDBldFile({b})"] = f'"../5MW_Baseline/{label}"'
    files[FST] = edit(base[FST], fst_fields)
    files[ED] = edit(base[ED], {}, [ED_CHANNELS])
    files[SERVO] = edit(
        base[SERVO],
        {"PCMode": 5, "VSContrl": 5, "DLL_FileName": '"../5MW_Baseline/DISCON.dll"'},
        [ACTUATORS],
    )
    files[INFLOW] = edit(
        base[INFLOW],
        {"FileName_BTS": f'"../../../wind/s{seed}.bts"', "WindVziList": 90.0},
        [WIND_CHANNELS],
    )
    return files, selected


def record_id(seed, case, order):
    return f"s{seed}_{case}_p{order}"


def plan(base, args):
    seconds = args.transient + EFFECTIVE
    stations_all = material_api().material(
        base[MATERIAL].decode("latin1").splitlines(keepends=True), 0, 1, 0
    )
    refine = REFINE[args.order]
    span = np.interp(
        np.arange((len(stations_all) - 1) * refine + 1) / refine,
        np.arange(len(stations_all)),
        stations_all,
    ).tolist()
    decks, records = {}, []
    for seed in SEEDS:
        for case, (blade, zone, h) in CASES.items():
            files, stations = case_files(base, seed, case, args.order, seconds)
            checks = {k: digest(v) for k, v in sorted(files.items())}
            # Refer to a common inventory and retain only differences per record.
            if not decks:
                decks = checks
            records.append(
                {
                    "id": record_id(seed, case, args.order),
                    "seed": seed,
                    "split_group": f"wind-{seed}",
                    "wind": f"wind/s{seed}.bts",
                    "case": case,
                    "blade": blade,
                    "span": list(zone) if blade else None,
                    "h": h,
                    "stations": stations,
                    "sha256_overrides": {
                        k: v for k, v in checks.items() if decks[k] != v
                    },
                }
            )
    return {
        "configuration": {
            "turbine": "NREL 5 MW onshore, standalone OpenFAST/BeamDyn/AeroDyn/ServoDyn DISCON",
            "order": args.order,
            "quadrature_refine": REFINE[args.order],
            "transient_s": args.transient,
            "effective_s": EFFECTIVE,
            "time_interval": "[transient, transient+600)",
            "duration_s": seconds,
            "dt_s": 0.00125,
            "sample_hz": FS,
            "initial_rpm": 9,
            "initial_pitch_deg": 0,
            "u_90m_mps": 8,
            "ti_90m": 0.08,
            "grid_yz": [69, 35],
            "wind_dt_s": 0.1,
            "wind_usable_s": seconds + 10,
            "wind_analysis_s": math.ceil((seconds + 100) / 60) * 60,
            "stationarity": STABILITY,
            "node_fields": FAMILIES,
            "elastodyn": ED_CHANNELS,
            "span_fraction_by_one_based_node": span,
            "parked_order_distances_at_9rpm": order_distances(),
            "orders_at_9rpm_hz": {str(n): n * 9 / 60 for n in range(1, 29)},
            "servodyn": ACTUATORS,
            "inflow": WIND_CHANNELS,
            "coordinate_frames": {"r": "blade root", "L": "local section"},
            "visibility": {
                "encoding": "constant true for every native blade/node/time",
                "scope": "ideal full span",
            },
            "split": "all seven cases, views and windows of a seed share one group; exploratory only",
        },
        "source_sha256": {
            str(args.archive): file_hash(args.archive),
            str(args.controller): file_hash(args.controller),
            str(args.openfast): file_hash(args.openfast),
            str(args.turbsim): file_hash(args.turbsim),
            str(WM / "material_case.py"): file_hash(WM / "material_case.py"),
        },
        "common_input_sha256": decks,
        "records": records,
        "wind_inputs": {
            f"wind/s{s}.inp": digest(wind_input(base, s, seconds)) for s in SEEDS
        },
        "wind_bts_sha256": {f"wind/s{s}.bts": None for s in SEEDS},
    }


def load_snapshot():
    import psutil

    t = psutil.cpu_times()
    tracked = {}
    watched = (
        "modal_convergence.py",
        "parked_rotor_poles.py",
        "beam_reference.py",
        "rotating_linearization.py",
        "openfast",
        "beamdyn_driver",
        "turbsim",
    )
    for p in psutil.process_iter(["name", "cmdline", "pid"]):
        if p.pid == os.getpid():
            continue
        names = [Path(x).name.lower() for x in (p.info["cmdline"] or [])]
        for w in watched:
            if w in names or (p.info["name"] or "").lower() == w:
                tracked[w] = tracked.get(w, 0) + 1
                break
    return {
        "loadavg": list(os.getloadavg()),
        "busy_cpu_s": sum(t) - t.idle,
        "external_matching": tracked,
    }


def measured(binary, inp, success):
    env = dict(
        os.environ,
        OMP_NUM_THREADS="1",
        OPENBLAS_NUM_THREADS="1",
        VECLIB_MAXIMUM_THREADS="1",
        MKL_NUM_THREADS="1",
        BLIS_NUM_THREADS="1",
        OMP_DYNAMIC="FALSE",
    )
    start = time.monotonic()
    before = load_snapshot()
    log = inp.with_suffix(".log")
    with log.open("wb") as out:
        proc = subprocess.Popen(
            [str(binary), inp.name],
            cwd=inp.parent,
            env=env,
            stdout=out,
            stderr=subprocess.STDOUT,
        )
        try:
            _, status, use = os.wait4(proc.pid, 0)
            proc.returncode = os.waitstatus_to_exitcode(status)
        except BaseException:
            proc.kill()
            proc.wait()
            raise
    elapsed = time.monotonic() - start
    after = load_snapshot()
    msg = log.read_text(errors="replace")
    if proc.returncode or success not in msg:
        raise RuntimeError(f"{inp.name}: {msg[-3500:]}")
    return {
        "solver_version": next(
            (
                s.strip()
                for s in msg.splitlines()
                if s.strip().startswith(
                    ("OpenFAST-v", "TurbSim-v", "Running TurbSim (from OpenFAST-v")
                )
            ),
            None,
        ),
        "wall_s": elapsed,
        "cpu_s": use.ru_utime + use.ru_stime,
        "rss_peak_mib": use.ru_maxrss / (1024**2 if sys.platform == "darwin" else 1024),
        "logical_cpus": os.cpu_count(),
        "load_before": before,
        "load_after": after,
        "host_busy_core_equivalents": (after["busy_cpu_s"] - before["busy_cpu_s"])
        / elapsed,
        "warnings": [
            s.strip()
            for s in msg.splitlines()
            if "warning" in s.lower() and len(s.strip()) < 260
        ][:12],
    }


def make_wind(root, base, seed, seconds, binary):
    from openfast_toolbox.io import TurbSimFile

    inp = root / "wind" / f"s{seed}.inp"
    inp.parent.mkdir(parents=True, exist_ok=True)
    inp.write_bytes(wind_input(base, seed, seconds))
    timing = measured(binary, inp, "Processing complete.")
    bts = inp.with_suffix(".bts")
    box = TurbSimFile(str(bts))
    t = box["t"]
    hub = box["u"][0, :, np.argmin(abs(box["y"])), np.argmin(abs(box["z"] - 90))]
    span = float(t[-1] - t[0])
    if box["ID"] != 7 or span < seconds + (340 + 10) / box["uRef"]:
        raise ValueError("nonperiodic box does not cover advection and record")
    return dict(
        timing,
        name=bts.name,
        input_sha256=file_hash(inp),
        bts_sha256=file_hash(bts),
        bts_bytes=bts.stat().st_size,
        samples=len(t),
        span_s=span,
        grid_yz=[len(box["y"]), len(box["z"])],
        hub_mean_mps=float(hub.mean()),
        hub_ti=float(hub.std() / hub.mean()),
        target_record_s=seconds,
        wind_aux_bytes=sum(
            p.stat().st_size for p in inp.parent.glob(inp.stem + ".*") if p != bts
        ),
    )


class NativeOutput:
    """Memory-map OpenFAST's packed, fixed step, extended-label binary format (ID 4)."""

    def __init__(self, path):
        with path.open("rb") as f:
            kind, width, nc, nt, t0, dt = struct.unpack("<hhii2d", f.read(28))
            if kind != 4 or not (0 < nc and 0 < nt and 0 < width <= 256 and dt > 0):
                raise ValueError(
                    "expected OpenFAST packed, extended-channel-name binary"
                )
            self.scale = np.fromfile(f, "<f4", nc)
            self.offset = np.fromfile(f, "<f4", nc)
            (desc_size,) = struct.unpack("<i", f.read(4))
            f.seek(desc_size, 1)

            def strings():
                return [
                    x.decode("ascii").strip()
                    for x in np.fromfile(f, f"S{width}", nc + 1)
                ]

            self.names, self.units = strings(), strings()
            self.header_bytes = f.tell()
        if path.stat().st_size != self.header_bytes + 2 * nt * nc:
            raise ValueError("incomplete native output")
        if (
            not np.isfinite(self.scale).all()
            or not np.isfinite(self.offset).all()
            or np.any(self.scale == 0)
        ):
            raise ValueError("invalid packed channel scaling")
        self.packed = np.memmap(
            path, "<i2", mode="r", offset=self.header_bytes, shape=(nt, nc)
        )
        self.time = t0 + dt * np.arange(nt)
        self.index = {name.replace("_", ""): i for i, name in enumerate(self.names[1:])}
        if len(self.index) != nc or self.names[0] != "Time":
            raise ValueError("ambiguous native channel headers")

    def read(self, names):
        indices = [self.index[n.replace("_", "")] for n in names]
        return (
            self.packed[:, indices].astype(float) - self.offset[indices]
        ) / self.scale[indices]


def check_record(out, seconds, transient):
    import re

    tip = max(
        int(m.group(1)) for n in out.names if (m := re.fullmatch(r"B1N(\d+)_?TDxr", n))
    )
    tips = [f"B{b}N{tip:03d}_TDxr" for b in (1, 2, 3)]
    for b in (1, 2, 3):
        for node in range(1, tip + 1):
            for field in FAMILIES:
                key = f"B{b}N{node:03d}{field}"
                if (
                    key not in out.index
                    or out.units[out.index[key] + 1] != NODE_UNITS[field]
                ):
                    raise ValueError(
                        f"missing or invalid blade/node channel: {b}, {node}, {field}"
                    )
    np.testing.assert_allclose(
        out.time, np.arange(seconds * FS + 1) / FS, rtol=0, atol=2e-4
    )
    signals = ED_CHANNELS + ACTUATORS + WIND_CHANNELS + tips
    data = out.read(signals)
    if not np.isfinite(data).all():
        raise ValueError("nonfinite controls or tip channels")
    ranges = {
        n: [float(x.min()), float(x.mean()), float(x.max())]
        for n, x in zip(signals, data.T)
    }
    summary = {
        "nodes_per_blade": tip,
        "visibility_mask": {
            "encoding": "constant",
            "value": True,
            "axes": ["time", "blade", "node"],
            "shape": [len(out.time), 3, tip],
            "scope": "ideal native output",
        },
        "max_packing_step_by_node_field": {
            field: max(
                float(1 / out.scale[out.index[f"B{b}N{n:03d}{field}"]])
                for b in (1, 2, 3)
                for n in range(1, tip + 1)
            )
            for field in FAMILIES
        },
        "channels_excluding_time": len(out.names) - 1,
        "samples": len(out.time),
        "outb_header_bytes": out.header_bytes,
        "range_min_mean_max": ranges,
        "native_units": {
            n: out.units[out.index[n.replace("_", "")] + 1]
            for n in signals + [f"B1N001_{f}" for f in FAMILIES]
        },
    }
    if seconds < transient + EFFECTIVE:
        summary["window"] = {
            "usable": False,
            "reason": "startup_only",
            "effective_samples": 0,
        }
        return summary
    means, checks = {}, {}
    width, count = STABILITY["window_s"], STABILITY["windows"]
    for name, tol in [
        ("RotSpeed", STABILITY["RotSpeed"]),
        *[(n, STABILITY["BlPitch"]) for n in ED_CHANNELS[2:]],
        *[(n, STABILITY["tip_TDxr"]) for n in tips],
    ]:
        x = data[:, signals.index(name)]
        tail = x[(transient - width * count) * FS : transient * FS]
        means[name] = tail.reshape(count, width * FS).mean(axis=1).tolist()
        checks[name] = bool(np.ptp(means[name]) <= tol)
    summary["window"] = {
        "usable": all(checks.values()),
        "checks": checks,
        "startup_window_means": means,
        "start_sample": transient * FS,
        "stop_sample_exclusive": (transient + EFFECTIVE) * FS,
        "effective_samples": EFFECTIVE * FS if all(checks.values()) else 0,
    }
    summary["effective_minute_means"] = {
        n: data[transient * FS : (transient + EFFECTIVE) * FS, signals.index(n)]
        .reshape(10, 60 * FS)
        .mean(axis=1)
        .tolist()
        for n in ["RotSpeed", *ED_CHANNELS[2:], "Wind1VelX", *tips]
    }
    return summary


def run_record(root, base, args, seed, case, order, seconds):
    rid = record_id(seed, case, order)
    target = root / "cases" / rid
    files, _ = case_files(base, seed, case, order, seconds)
    for name, data in files.items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    timing = measured(args.openfast, target / FST, "OpenFAST terminated normally")
    outb = (target / FST).with_suffix(".outb")
    out = NativeOutput(outb)
    summary = check_record(out, seconds, args.transient)
    return dict(
        timing,
        id=rid,
        seed=seed,
        case=case,
        order=order,
        simulated_s=seconds,
        wall_per_sim_s=timing["wall_s"] / seconds,
        cpu_per_sim_s=timing["cpu_s"] / seconds,
        outb_bytes=outb.stat().st_size,
        input_bytes=sum(map(len, files.values())),
        aux_bytes=sum(
            p.stat().st_size
            for p in target.rglob("*")
            if p.is_file()
            and p != outb
            and p.relative_to(target).as_posix() not in files
        ),
        file=outb.relative_to(root).as_posix(),
        **summary,
        input_sha256={k: digest(v) for k, v in sorted(files.items())},
    )


def pilot_demonstrations(root, records):
    if __package__:
        from .oma import native_analysis
    else:
        from oma import native_analysis
    return {
        "records": {
            r["id"]: native_analysis(root / r["file"], startup=True) for r in records
        },
        "mbc_example": native_analysis(
            root / records[0]["file"], startup=True, mbc=True
        ),
        "mbc_example_record": records[0]["id"],
    }


def cost_table(records, wind, full_wind, seconds):
    short = wind["target_record_s"]
    if full_wind:
        wind_cpu, wind_wall = full_wind["cpu_s"], full_wind["wall_s"]
        wind_bytes = full_wind["bts_bytes"] + full_wind["wind_aux_bytes"]
    else:
        ratio = math.ceil((seconds + 100) / 60) / math.ceil((short + 100) / 60)
        wind_cpu, wind_wall = wind["cpu_s"] * ratio, wind["wall_s"] * ratio
        wind_bytes = (
            round(
                wind["bts_bytes"]
                * (seconds + 10 + 680 / 9.19)
                / (short + 10 + 680 / 9.19)
            )
            + wind["wind_aux_bytes"]
        )
    rows = []
    for order in sorted({r["order"] for r in records}):
        group = [r for r in records if r["order"] == order]
        cpu = float(np.mean([r["cpu_per_sim_s"] for r in group]))
        wall = float(np.mean([r["wall_per_sim_s"] for r in group]))
        r = group[0]
        op = (
            2 * (seconds * FS + 1) * r["channels_excluding_time"]
            + r["outb_header_bytes"]
        )
        # Retain inputs, native logs and summary JSON alongside each output.
        record_bytes = (
            op + max(g["input_bytes"] + g["aux_bytes"] for g in group) + 65536
        )
        rows.append(
            {
                "order": order,
                "refine": REFINE[order],
                "cpu_s_per_sim_s": cpu,
                "wall_s_per_sim_s": wall,
                "cpu_rate_range": [
                    min(g["cpu_per_sim_s"] for g in group),
                    max(g["cpu_per_sim_s"] for g in group),
                ],
                "native_cpu_h": 21 * cpu * seconds / 3600,
                "wind_cpu_h": 3 * wind_cpu / 3600,
                "total_cpu_h": (21 * cpu * seconds + 3 * wind_cpu) / 3600,
                "record_outb_bytes": op,
                "record_retained_bytes": record_bytes,
                "total_outb_bytes": 21 * op,
                "total_retained_bytes": 21 * record_bytes + 3 * wind_bytes + 1024**2,
                "wall_h": {
                    str(k): {
                        "shared_load": (wind_wall + math.ceil(21 / k) * seconds * wall)
                        / 3600,
                        "exclusive_core_estimate": (
                            wind_cpu + math.ceil(21 / k) * seconds * cpu
                        )
                        / 3600,
                    }
                    for k in (4, 8, 16)
                },
            }
        )
    return {
        "native_seconds_per_record": seconds,
        "records": 21,
        "unique_winds": 3,
        "wind_basis": "measured"
        if full_wind
        else "same grid; extrapolated by analysis length",
        "one_full_wind_s": {"cpu": wind_cpu, "wall": wind_wall},
        "one_full_wind_bytes_with_aux": wind_bytes,
        "rows": rows,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    group = parser.add_mutually_exclusive_group(required=True)
    for flag in ("plan", "pilot", "run"):
        group.add_argument("--" + flag, action="store_true")
    parser.add_argument("--confirm-full-run", action="store_true")
    parser.add_argument(
        "--output-root",
        type=Path,
        help="new external directory (default: unique temporary directory)",
    )
    parser.add_argument("--order", type=int, choices=list(REFINE), default=5)
    parser.add_argument(
        "--pilot-orders", type=int, choices=list(REFINE), nargs="+", default=[5, 11]
    )
    parser.add_argument(
        "--pilot-seconds", type=int, choices=range(30, 61), default=30, metavar="30..60"
    )
    parser.add_argument("--transient", type=int, default=120)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument(
        "--measure-full-wind",
        action="store_true",
        help="time one full wind box during the pilot",
    )
    parser.add_argument("--archive", type=Path, default=ARCHIVE)
    parser.add_argument(
        "--controller",
        type=Path,
        default=CONTROLLER,
        help="standalone Bladed ABI NREL DISCON library",
    )
    parser.add_argument("--openfast", type=Path, default=BIN / "openfast")
    parser.add_argument("--turbsim", type=Path, default=BIN / "turbsim")
    args = parser.parse_args(argv)
    if args.run and not args.confirm_full_run:
        parser.error("--run requires --confirm-full-run")
    if args.transient < 120 or not 1 <= args.jobs <= (4 if args.pilot else 16):
        parser.error("transient must be >= 120 s and the worker count within bounds")
    if len(set(args.pilot_orders)) != len(args.pilot_orders):
        parser.error("pilot grid orders must be distinct")
    for name in ("archive", "controller", "openfast", "turbsim"):
        setattr(args, name, getattr(args, name).resolve(strict=True))
    root = args.output_root
    if root is None:
        root = Path(tempfile.mkdtemp(prefix="wind-oma-")).resolve()
    else:
        root = root.resolve()
        if root.is_relative_to(ROOT) or root.is_relative_to(WM.parents[2]):
            parser.error("choose a new directory outside both repositories")
        root.mkdir(parents=True, exist_ok=False)
    print(root, flush=True)
    base = source_files(args.archive, args.controller)
    manifest = plan(base, args)
    save(root / "case_manifest.json", manifest)
    if args.plan:
        return
    total = args.transient + EFFECTIVE
    if args.pilot:
        wind = make_wind(root, base, SEEDS[0], args.pilot_seconds, args.turbsim)
        print(f"Short wind ready ({wind['wall_s']:.1f} s)", flush=True)
        save(root / "wind_timing.json", wind)
        jobs = [
            (SEEDS[0], c, o, args.pilot_seconds)
            for o in args.pilot_orders
            for c in ("healthy", "b1_target_1")
        ]
    else:
        with ThreadPoolExecutor(max_workers=min(args.jobs, len(SEEDS))) as workers:
            winds = list(
                workers.map(
                    lambda s: make_wind(root, base, s, total, args.turbsim), SEEDS
                )
            )
        manifest["wind_bts_sha256"] = {
            "wind/" + w["name"]: w["bts_sha256"] for w in winds
        }
        save(root / "case_manifest.json", manifest)
        jobs = [(s, c, args.order, total) for s in SEEDS for c in CASES]

    def execute(job):
        rec = run_record(root, base, args, *job)
        save(root / "cases" / rec["id"] / "record.json", rec)
        print(f"{rec['id']} ({rec['wall_s']:.1f} s)", flush=True)
        return rec

    with ThreadPoolExecutor(max_workers=args.jobs) as workers:
        records = list(workers.map(execute, jobs))
    if args.pilot:
        save(root / "pilot_oma.json", pilot_demonstrations(root, records), compact=True)
        full = (
            make_wind(root / "wind_benchmark", base, SEEDS[0], total, args.turbsim)
            if args.measure_full_wind
            else None
        )
        if full:
            key = "wind/" + full["name"]
            if (
                manifest["wind_inputs"][key.replace(".bts", ".inp")]
                != full["input_sha256"]
            ):
                raise ValueError(
                    "full wind benchmark differs from the planned wind input"
                )
            manifest["wind_bts_sha256"][key] = full["bts_sha256"]
            save(root / "case_manifest.json", manifest)
        save(
            root / "pilot_timing.json",
            {
                "host": platform.uname().machine,
                "os": platform.platform(),
                "parallel_records": args.jobs,
                "threads_per_native_process": 1,
                "short_wind": wind,
                "full_wind": full,
                "native": records,
            },
        )
        save(root / "cost.json", cost_table(records, wind, full, total))


if __name__ == "__main__":
    main()
