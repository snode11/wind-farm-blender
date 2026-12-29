"""Portable input identity, native record recovery and analysis of known operating shifts."""

from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import struct
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest
import scipy
from scipy import signal

from scripts.analysis.blade_world_model import (
    bundle_runner as server,
    operating_analysis as analysis,
)
from scripts.analysis.blade_world_model import operating_pilot as pilot


def export(path, *opts):
    if not (pilot.ARCHIVE.is_file() and (pilot.WM / "material_case.py").is_file()):
        pytest.skip("native input archive and material generator unavailable")
    pilot.main(
        [
            "--export-bundle",
            str(path),
            "--outputs",
            "oma",
            "--controller",
            "/absent/DISCON.so",
            "--openfast",
            "/absent/openfast",
            "--turbsim",
            "/absent/turbsim",
            *opts,
        ]
    )
    return path


@pytest.fixture(scope="module")
def bundle(tmp_path_factory):
    return export(tmp_path_factory.mktemp("inputs") / "portable")


def isolated(script, *args):
    return subprocess.run(
        [sys.executable, "-I", "-S", "-B", str(script), *args],
        cwd=script.parent.parent,
        capture_output=True,
        text=True,
        check=True,
    )


def test_reproducible_self_contained_inputs_and_isolated_dry_run(bundle, tmp_path):
    second = export(tmp_path / "copy")
    manifest, digest = server.load_manifest(bundle)
    assert server.load_manifest(second)[1] == digest
    for root in (bundle, second):
        server.verify_bundle(root, manifest)
        assert not list(root.rglob("*.dll"))
    assert pilot.SEEDS == (271828183, 314159269, 161803399, 141421356, 173205081)
    assert len(manifest["records"]) == 35 and len(manifest["wind_inputs"]) == 5
    assert {(r["seed"], r["case"]) for r in manifest["records"]} == {
        (s, c) for s in pilot.SEEDS for c in pilot.CASES
    }
    assert manifest["configuration"]["effective_s"] == 600
    expected = pilot.ED_CHANNELS + [
        f"B{b}N{n}TD{axis}r" for b in (1, 2, 3) for n in (1, 2) for axis in ("x", "y")
    ]
    assert manifest["output_profiles"]["oma"]["channels"] == expected
    for r in manifest["records"]:
        assert r["channels_excluding_time"] == 17
        assert r["output_profiles"]["full"]["channels_excluding_time"] == 1485
        assert (
            r["estimated_outb_bytes"]
            < r["output_profiles"]["full"]["estimated_outb_bytes"]
        )
        assert all(
            f"5MW_Baseline/material_B{b}.dat" in r["input_sha256"] for b in (1, 2, 3)
        )
    r = manifest["records"][0]
    for name, src, sha in server.deck_files(manifest, r, "full"):
        server.check_hash(bundle / src, sha)
        if name.endswith("beam_B3.dat"):
            assert b'"TAzr"' in (bundle / src).read_bytes()
    # Isolated mode plus -S removes both site directories and the repository from the import path.
    code = (
        "import importlib.util,runpy,sys; assert importlib.util.find_spec('numpy') is None; "
        "runpy.run_path(sys.argv[1],run_name='portable'); assert 'numpy' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-c", code, str(bundle / server.RUNNER)],
        cwd=tmp_path,
        check=True,
    )
    assert "--controller" in isolated(bundle / server.RUNNER, "--help").stdout
    for scope in server.SCOPES:
        result = json.loads(
            isolated(
                bundle / server.RUNNER,
                "--dry-run",
                "--outputs",
                scope,
                "--jobs",
                str(os.cpu_count() or 1),
            ).stdout
        )
        assert len(result["records"]) == 35 and result["outputs"] == scope
    (second / r["wind_input"]).write_bytes(b"damaged input")
    with pytest.raises(ValueError, match="SHA-256"):
        server.verify_bundle(second, manifest)


def test_higher_order_compact_nodes_and_archived_full_deck(tmp_path):
    root = export(tmp_path / "p11", "--order", "11", "--outputs", "full")
    m, _ = server.load_manifest(root)
    r = m["records"][1]
    assert r["channels_excluding_time"] == 5805
    base = pilot.source_files(pilot.ARCHIVE)
    original, _ = pilot.case_files(base, r["seed"], r["case"], 11, 720)
    for name, path, _ in server.deck_files(m, r, "full"):
        assert original[name] == (root / path).read_bytes()
    compact = {
        name: (root / p).read_bytes() for name, p, _ in server.deck_files(m, r, "oma")
    }
    assert b"97,193 OutNd" in compact["5MW_Baseline/beam_B1.dat"]
    assert b"RtAeroPwr\n" not in compact[pilot.AD]
    assert b'"N2TDyr"' in compact["5MW_Baseline/beam_B3.dat"]
    assert m["output_profiles"]["oma"]["selected_nodes"] == [97, 193]


def elf(machine):
    return (
        b"\x7fELF"
        + bytes([2, 1, 1])
        + bytes(9)
        + struct.pack("<HHI", 3, machine, 1)
        + bytes(40)
    )


def mach(cpu):
    return struct.pack("<8I", 0xFEEDFACF, cpu, 0, 6, 0, 0, 0, 0)


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (mach(0x100000C), ("Mach-O", ["arm64"])),
        (mach(0x1000007), ("Mach-O", ["x86_64"])),
        (elf(62), ("ELF", ["x86_64"])),
        (elf(183), ("ELF", ["arm64"])),
        (
            b"MZ"
            + bytes(58)
            + struct.pack("<I", 64)
            + b"PE\0\0"
            + struct.pack("<H", 0x8664),
            ("PE", ["x86_64"]),
        ),
        (
            struct.pack(">II", 0xCAFEBABE, 2)
            + struct.pack(">5I", 0x1000007, 0, 0, 0, 0)
            + struct.pack(">5I", 0x100000C, 0, 0, 0, 0),
            ("Mach-O", ["x86_64", "arm64"]),
        ),
    ],
)
def test_controller_header(tmp_path, header, expected):
    path = tmp_path / "DISCON.so"
    path.write_bytes(header)
    assert server.controller_header(path) == expected


def test_linux_rejects_wrong_format_and_cpu_before_native_start(tmp_path, monkeypatch):
    path = tmp_path / "reference_DISCON.dll"
    monkeypatch.setattr(server.platform, "system", lambda: "Linux")
    monkeypatch.setattr(server.platform, "machine", lambda: "x86_64")
    for header, message in [
        (mach(0x100000C), "Mach-O arm64"),
        (elf(183), "ELF arm64"),
        (b"xx", "truncated"),
    ]:
        path.write_bytes(header)
        with pytest.raises(ValueError, match=message):
            server.check_controller(path)
    path.write_bytes(elf(62))
    assert server.check_controller(path)["format"] == "ELF"


def write_outb(path, names, values, dt=1 / pilot.FS):
    nt, nc = values.shape
    width = max(11, max(map(len, names)))
    low, high = values.min(axis=0), values.max(axis=0)
    scale = (60000 / np.where(high > low, high - low, 1)).astype("<f4")
    offset = (-scale * (high + low) / 2).astype("<f4")
    packed = np.rint(values * scale + offset).astype("<i2")
    raw_units = {
        "Azimuth": "(deg)",
        "RotSpeed": "(rpm)",
        **dict.fromkeys(pilot.ED_CHANNELS[2:], "(deg)"),
    }
    units = ["(s)", *(raw_units.get(n, "(m)") for n in names)]
    with path.open("wb") as f:
        f.write(struct.pack("<hhii2d", 4, width, nc, nt, 0, dt))
        f.write(scale.tobytes() + offset.tobytes() + struct.pack("<i", 0))
        for strings in (["Time", *names], units):
            for item in strings:
                f.write(item.encode("ascii").ljust(width))
        packed.tofile(f)


def commands():
    return SimpleNamespace(openfast=sys.executable, turbsim=sys.executable, jobs=2)


def fake_wind(inp):
    inp.with_suffix(".bts").write_bytes(
        b"synthetic wind identity: " + inp.name.encode("ascii")
    )


SUCCESS = {"exit_code": 0, "normal_termination": True, "cpu_s": 0.01, "wall_s": 0.02}


def test_two_step_batch_guards_perturbations_and_skips_healthy(
    bundle, tmp_path, monkeypatch, capsys
):
    manifest, digest = server.load_manifest(bundle)
    root = tmp_path / "results"
    root.mkdir()
    records = manifest["records"]
    names = manifest["output_profiles"]["oma"]["channels"]
    calls = []

    def fake_native(binary, inp, marker):
        if inp.suffix == ".inp":
            calls.append(inp.name)
            fake_wind(inp)
        else:
            calls.append(inp.parent.parent.name)
            write_outb(inp.with_suffix(".outb"), names, np.ones((28801, len(names))))
        return SUCCESS.copy()

    def run(selection):
        server.run_batch(
            commands(), bundle, root, manifest, digest, selection, "oma", Path(sys.executable)
        )

    monkeypatch.setattr(server, "measured", fake_native)
    with pytest.raises(ValueError, match="--case healthy.*--seed"):
        run([r for r in records if r["case"] == "b1_target_1" and r["seed"] in pilot.SEEDS[:4]])
    assert not calls and not list(root.iterdir())
    healthy = [r for r in records if r["case"] == "healthy"]
    run(healthy)
    assert sorted(calls) == sorted(
        [r["id"] for r in healthy] + [f"s{s}.inp" for s in pilot.SEEDS]
    )
    calls.clear()
    seeds = (pilot.SEEDS[0], pilot.SEEDS[2], pilot.SEEDS[3])
    selected = [r for r in records if r["seed"] in seeds]
    run(selected)
    assert len(calls) == 18
    assert sorted(calls) == sorted(r["id"] for r in selected if r["case"] != "healthy")
    log = capsys.readouterr().out
    assert all(f"{r['id']} skipped" in log for r in selected if r["case"] == "healthy")
    assert len(list((root / "cases").glob("*/record.json"))) == 23


def test_local_run_filters_winds_and_cases_before_native_work(
    bundle, tmp_path, monkeypatch, capsys
):
    winds, jobs = [], []

    def wind(root, base, seed, seconds, binary):
        winds.append(seed)
        return {"name": f"s{seed}.bts", "bts_sha256": "synthetic"}

    def record(root, base, args, seed, case, order, seconds):
        jobs.append((seed, case))
        return {"id": pilot.record_id(seed, case, order), "wall_s": 0}

    monkeypatch.setattr(pilot, "make_wind", wind)
    monkeypatch.setattr(pilot, "run_record", record)
    monkeypatch.setattr(server, "check_controller", lambda path: None)
    root = tmp_path / "local"
    common = [
        "--run", "--confirm-full-run",
        "--openfast", sys.executable, "--turbsim", sys.executable, "--controller", sys.executable,
    ]
    args = [*common, "--output-root", str(root)]
    with pytest.raises(SystemExit, match="2"):
        pilot.main([*args, "--seed", *map(str, pilot.SEEDS[:4])])
    assert "--case healthy" in capsys.readouterr().err
    assert not winds and not jobs and not root.exists()
    selected = pilot.SEEDS[::2]
    pilot.main([*args, "--seed", *map(str, selected), "--case", "healthy", "b1_target_5"])
    assert winds == list(selected)
    assert jobs == [(s, c) for s in selected for c in ("healthy", "b1_target_5")]
    manifest = server.read_json(root / server.MANIFEST)
    assert {n for n, value in manifest["wind_bts_sha256"].items() if value} == {
        f"wind/s{s}.bts" for s in selected
    }
    winds.clear()
    jobs.clear()
    pilot.main([*common, "--output-root", str(tmp_path / "healthy"), "--case", "healthy"])
    assert winds == list(pilot.SEEDS)
    assert jobs == [(s, "healthy") for s in pilot.SEEDS]


def test_select_full_at_runtime_from_an_oma_bundle(tmp_path, monkeypatch):
    bundle = export(tmp_path / "short", "--short-seconds", "30")
    manifest, digest = server.load_manifest(bundle)
    root = tmp_path / "results"
    root.mkdir()
    rec = manifest["records"][0]
    fields = [
        f"B{b}N{n:03d}{field}"
        for b in (1, 2, 3)
        for n in range(1, 50)
        for field in pilot.FAMILIES
    ]
    names = (
        pilot.ED_CHANNELS
        + pilot.ACTUATORS
        + pilot.WIND_CHANNELS
        + ["RtAeroFxh", "RtAeroPwr"]
        + fields
    )

    def fake_native(binary, inp, marker):
        if inp.suffix == ".inp":
            fake_wind(inp)
        else:
            case = inp.parent.parent
            assert b'"TAzr"' in (case / "5MW_Baseline/beam_B2.dat").read_bytes()
            assert b"RtAeroPwr" in (case / pilot.AD).read_bytes()
            write_outb(inp.with_suffix(".outb"), names, np.zeros((1201, len(names))))
        return SUCCESS.copy()

    monkeypatch.setattr(server, "measured", fake_native)
    perturbations = [r for r in manifest["records"] if r["case"] == "b1_target_1"]
    server.run_batch(
        commands(), bundle, root, manifest, digest, [rec, *perturbations], "full", Path(sys.executable)
    )
    assert len(perturbations) == 5
    assert all((root / "cases" / r["id"] / server.OUTB).is_file() for r in perturbations)
    info = server.read_json(root / "cases" / rec["id"] / "record.json")
    assert (
        info["run"]["outputs"] == "full"
        and info["output"]["channels_excluding_time"] == 1485
    )


def test_resume_quarantines_bad_records_and_reserves_only_pending_bytes(
    tmp_path, monkeypatch
):
    bundle = export(tmp_path / "short", "--short-seconds", "30")
    m, digest = server.load_manifest(bundle)
    root = tmp_path / "results"
    root.mkdir()
    case = m["records"][0]
    calls = []

    def fake_native(binary, inp, marker):
        calls.append(inp.suffix)
        if inp.suffix == ".inp":
            fake_wind(inp)
        else:
            names = m["output_profiles"]["oma"]["channels"]
            write_outb(inp.with_suffix(".outb"), names, np.ones((1201, len(names))))
        return SUCCESS.copy()

    monkeypatch.setattr(server, "measured", fake_native)

    def run():
        server.run_batch(
            commands(), bundle, root, m, digest, [case], "oma", Path(sys.executable)
        )

    run()
    assert calls == [".inp", ".fst"]
    real_usage = server.shutil.disk_usage
    monkeypatch.setattr(server.shutil, "disk_usage", lambda p: SimpleNamespace(free=0))
    run()
    assert calls == [".inp", ".fst"]
    target = root / "cases" / case["id"]
    output = target / server.OUTB
    with output.open("r+b") as f:
        f.seek(20)
        f.write(struct.pack("<d", 0.024))
    with pytest.raises(ValueError, match="disk space"):
        run()
    monkeypatch.setattr(server.shutil, "disk_usage", real_usage)
    run()
    assert calls == [".inp", ".fst", ".fst"]
    archived = list((root / "incomplete").rglob(server.OUTB.name))
    assert len(archived) == 1 and archived[0].stat().st_size == output.stat().st_size
    output.write_bytes(output.read_bytes()[:-2])
    run()
    assert len(list((root / "incomplete").rglob("record.json"))) == 2
    record = server.read_json(target / "record.json")
    assert record["output"]["samples"] == 1201 and record["normal_termination"]
    record["normal_termination"] = False
    server.save(target / "record.json", record)
    run()
    assert calls.count(".fst") == 4 and calls.count(".inp") == 1

    def failed_native(binary, inp, marker):
        return dict(SUCCESS, exit_code=2, normal_termination=False)

    monkeypatch.setattr(server, "measured", failed_native)
    with output.open("r+b") as f:
        f.seek(-2, 2)
        f.write(b"\x01\x02")
    with pytest.raises(ValueError, match="did not terminate normally"):
        run()
    failure = server.read_json(target / "record.json")
    assert failure["status"] == "failed" and failure["exit_code"] == 2
    assert failure["wall_s"] == SUCCESS["wall_s"] and failure["output"] is None


def synthetic_native(inp, rec, names, *, gate_failed=False, healthy_hz=1.08):
    fs = pilot.FS
    t = np.arange(720 * fs + 1) / fs
    rpm = np.where(t < 120, 9.25, 9.25 + 0.65 * np.sin(2 * np.pi * (t - 120) / 140))
    az = np.r_[0.0, np.cumsum((rpm[:-1] + rpm[1:]) * 3 / fs)] % 360
    frequency = healthy_hz if rec["case"] == "healthy" else 1.05
    rng = np.random.default_rng(rec["seed"])
    shape_rng = np.random.default_rng(19)
    response = np.zeros((len(t), 12))
    for fn, zeta in [(frequency, 0.012), (1.95, 0.04)]:
        root = np.exp(2 * np.pi * fn / fs * (-zeta + 1j * np.sqrt(1 - zeta**2)))
        x = signal.lfilter(
            [1.0], [1.0, -2 * root.real, abs(root) ** 2], rng.normal(size=len(t))
        )
        response += (x / x.std())[:, None] * shape_rng.normal(size=12)
        v = np.gradient(x)
        response += (v / v.std())[:, None] * shape_rng.normal(size=12)
    response += 0.03 * rng.normal(size=response.shape) + 0.1 * np.cos(
        7 * np.deg2rad(az[:, None])
    )
    pitch = np.zeros((len(t), 3))
    if gate_failed:
        pitch[(t >= 90) & (t < 120), 2] = 0.6
        rpm[(t >= 60) & (t < 90)] += 0.7
        response[(t >= 30) & (t < 60), 6] += 40
    write_outb(
        inp.with_suffix(".outb"),
        names,
        np.column_stack((az, rpm, pitch, 0.01 * response)),
    )


def synthetic_batch(bundle, root, *, failed=(), seeds=pilot.SEEDS, perturbations=(), shifted=None):
    m, digest = server.load_manifest(bundle)
    root.mkdir()
    cases = [
        r
        for r in m["records"]
        if (r["case"] == "healthy" and r["seed"] in seeds)
        or (r["case"], r["seed"]) in perturbations
    ]
    by_id = {r["id"]: r for r in cases}
    names = m["output_profiles"]["oma"]["channels"]

    def fake_native(binary, inp, marker):
        if inp.suffix == ".inp":
            fake_wind(inp)
        else:
            rec = by_id[inp.parent.parent.name]
            synthetic_native(
                inp, rec, names, gate_failed=rec["seed"] in failed,
                healthy_hz=0.82 if rec["seed"] == shifted else 1.08,
            )
        return dict(SUCCESS, cpu_s=None, wall_s=None)

    with patch.object(server, "measured", fake_native):
        server.run_batch(
            commands(), bundle, root, m, digest, cases, "oma", Path(sys.executable)
        )


def test_returned_synthetic_records_recover_shift_scatter_and_gates(bundle, tmp_path):
    root = tmp_path / "returned"
    # One selected seed lacks the 1.08 Hz cluster, even though its gate passed.
    synthetic_batch(
        bundle, root, failed=[pilot.SEEDS[1]], shifted=pilot.SEEDS[3],
        perturbations=[("b1_target_1", pilot.SEEDS[0])],
    )
    # Returned records can omit the large wind boxes while retaining their receipts.
    for box in (root / "wind").glob("*.bts"):
        box.unlink()
    # Even a returned perturbation outside the selected group must not be opened.
    (root / "cases" / pilot.record_id(pilot.SEEDS[4], "b1_target_1", 5)).mkdir()
    pilot.main(["--analyse", str(root), "--archive", "/absent/reference-data.zip"])
    result = server.read_json(root / "analysis.json")
    assert (root / "analysis.md").is_file()
    first, second, third, fourth, fifth = pilot.SEEDS
    assert result["seed_selection"] == {
        "registered_seeds": list(pilot.SEEDS),
        "passed_gate": [first, third, fourth, fifth],
        "selected_seeds": [first, third, fourth],
        "source": "stationarity_gate",
        "status": "selected",
    }
    assert len(result["pairs"]) == 18
    assert {p["seed"] for p in result["pairs"]} == {first, third, fourth}
    pair = next(
        p
        for p in result["pairs"]
        if p["seed"] == pilot.SEEDS[0] and p["case"] == "b1_target_1"
    )
    target = min(pair["matches"], key=lambda p: abs(p["healthy_fn_hz"] - 1.08))
    assert target["healthy_fn_hz"] == pytest.approx(1.08, abs=0.01)
    assert target["case_fn_hz"] == pytest.approx(1.05, abs=0.01)
    assert target["delta_fn_hz"] == pytest.approx(-0.03, abs=0.006)
    assert target["case_zeta"] == pytest.approx(0.012, abs=0.01)
    assert target["mac"] > 0.95
    spread = min(result["healthy_spread"], key=lambda g: abs(g["mean_fn_hz"] - 1.08))
    assert spread["n"] == 2 and spread["expected_seeds"] == 3
    assert spread["missing_seeds"] == [fourth]
    assert [m["seed"] for m in spread["members"]] == [first, third]
    sd = np.std([m["fn_hz"] for m in spread["members"]], ddof=1)
    assert spread["sd_hz"] == pytest.approx(sd)
    assert spread["c"] == pytest.approx(
        sd
        / spread["mean_fn_hz"]
        / np.sqrt(spread["mean_zeta"] / (np.pi * spread["mean_fn_hz"] * 600))
    )
    rows = {r["id"]: r for r in result["records"]}
    healthy = rows[pair["healthy_id"]]
    assert healthy["oma"]["fs_hz"] == pytest.approx(20)
    assert set(healthy["oma_checks"]) == set(healthy["setting_differences"]) == {"10", "40"}
    for hz, run in {"20": healthy["oma"], **healthy["oma_checks"]}.items():
        assert run["fs_hz"] == pytest.approx(int(hz))
        assert run["samples"] == 600 * int(hz)
        assert run["parameters"]["ssi_rows"] == 32
        assert run["parameters"]["ssi_orders"] == list(range(4, 41, 2))
        assert run["tracking"] == healthy["oma"]["tracking"]
        assert run["candidates"] and run["clusters"]
    report = (root / "analysis.md").read_text()
    assert "7P" in report and "near_orders" in report and "种子不足" in report
    near = healthy["oma"]["candidates"][target["healthy_candidate"] - 1][
        "rpm_order_windows"
    ]
    assert any(
        w["n"] == 7 and 120 <= w["start_s"] < w["stop_s_exclusive"] <= 720 for w in near
    )
    archived = rows[pilot.record_id(fifth, "healthy", 5)]
    assert archived["window"]["usable"]
    assert archived["oma"]["fs_hz"] == healthy["oma"]["fs_hz"]
    assert set(archived["oma_checks"]) == {"10", "40"}
    inactive = [r for r in rows.values() if r["status"] == "inactive"]
    assert len(inactive) == 12 and {r["seed"] for r in inactive} == {second, fifth}
    assert all(r["case"] != "healthy" and "window" not in r for r in inactive)
    assert "未启用 12 条" in report
    assert f"选定种子为 {first}、{third}、{fourth}" in report
    bad = rows[pilot.record_id(second, "healthy", 5)]
    assert bad["status"] == "stationarity_gate_failed" and bad["oma"] is None
    checks = bad["window"]["checks"]
    assert {k for k, passed in checks.items() if not passed} == {
        "RotSpeed",
        "BlPitch3",
        "B2N2_TDxr",
    }
    assert sum(r["status"] == "missing_record" for r in rows.values()) == 17
    assert all(not v["bts_present"] for v in result["wind_verification"].values())
    failed_pair = analysis.compare(
        healthy, dict(rows[pair["case_id"]], wind_bts_sha256="different")
    )
    assert failed_pair["status"] == "wind_mismatch" and not failed_pair["matches"]
    missing = analysis.compare(healthy, dict(rows[pair["case_id"]], oma=None))
    assert not missing["matches"] and missing["unmatched_healthy"]
    (root / "cases" / pair["case_id"] / pilot.ED).write_bytes(b"corrupt")
    result = analysis.analyse_results(root)
    damaged = next(r for r in result["records"] if r["id"] == pair["case_id"])
    assert damaged["status"] == "invalid_record" and "SHA-256" in damaged["reason"]
    (root / server.MANIFEST).write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="SHA-256"):
        analysis.analyse_results(root)


@pytest.mark.parametrize("problem", ["two_passed", "absent", "damaged", "short"])
def test_selection_stops_without_three_qualified_or_five_complete_records(
    bundle, tmp_path, problem
):
    root = tmp_path / "results"
    failed = pilot.SEEDS[2:] if problem == "two_passed" else ()
    seeds = pilot.SEEDS[:-1] if problem == "absent" else pilot.SEEDS
    synthetic_batch(bundle, root, failed=failed, seeds=seeds)
    last = root / "cases" / pilot.record_id(pilot.SEEDS[-1], "healthy", 5)
    if problem == "damaged":
        (last / "record.json").write_text("{", encoding="utf-8")
    elif problem == "short":
        names = server.read_json(root / server.MANIFEST)["output_profiles"]["oma"]["channels"]
        write_outb(last / server.OUTB, names, np.ones((719 * pilot.FS + 1, len(names))))
    result = analysis.analyse_results(root)
    selection = result["seed_selection"]
    if problem == "two_passed":
        assert selection["status"] == "insufficient_qualified_seeds"
        assert selection["passed_gate"] == list(pilot.SEEDS[:2])
        reason = "合格种子不足三个"
    else:
        assert selection["status"] == "incomplete_healthy_records"
        assert selection["passed_gate"] == list(pilot.SEEDS[:-1])
        row = next(r for r in result["records"] if r["id"] == last.name)
        assert row["status"] == ("missing_record" if problem == "absent" else "invalid_record")
        reason = "健康记录不全"
    assert selection["selected_seeds"] == []
    assert result["pairs"] == result["healthy_spread"] == []
    assert sum(r["status"] == "pending_seed_selection" for r in result["records"]) == 30
    report = (root / "analysis.md").read_text(encoding="utf-8")
    assert "待选种子 30 条" in report and f"{reason}，不计算跨种子散布" in report


def test_selection_uses_registration_and_windows_only():
    healthy = {
        s: {"window": {"usable": True, "reason": None}, "oma": None}
        for s in reversed(pilot.SEEDS)
    }
    assert analysis.select_seeds(healthy)["selected_seeds"] == list(pilot.SEEDS[:3])
    for reason in ("startup_only", "insufficient_effective_window"):
        healthy[pilot.SEEDS[-1]]["window"] = {"usable": False, "reason": reason}
        assert analysis.select_seeds(healthy)["status"] == "incomplete_healthy_records"


def test_order_11_uses_three_explicit_seeds(tmp_path, capsys):
    bundle = export(tmp_path / "p11", "--order", "11")
    root = tmp_path / "results"
    seeds = list(pilot.SEEDS[::2])
    synthetic_batch(bundle, root, seeds=seeds, perturbations=[("b1_target_1", seeds[0])])
    args = ["--analyse", str(root), "--seed"]
    for invalid in (seeds[:2], [*seeds[:2], seeds[0]], pilot.SEEDS[:4]):
        with pytest.raises(SystemExit, match="2"):
            pilot.main([*args, *map(str, invalid)])
        assert "three distinct" in capsys.readouterr().err
    pilot.main([*args, *map(str, seeds)])
    result = server.read_json(root / "analysis.json")
    assert result["order"] == 11
    assert result["seed_selection"] == {
        "registered_seeds": list(pilot.SEEDS), "passed_gate": seeds,
        "selected_seeds": seeds, "source": "command_line", "status": "selected",
    }
    assert {p["seed"] for p in result["pairs"]} == set(seeds)
    assert any(p["matches"] for p in result["pairs"])
    assert result["healthy_spread"]
    assert all(g["expected_seeds"] == 3 for g in result["healthy_spread"])
    assert "命令行给定" in (root / "analysis.md").read_text(encoding="utf-8")


def test_analysis_json_records_postprocessing_environment(tmp_path):
    record = {"id": "s17_healthy_p5", "seed": 17, "case": "healthy"}
    manifest = {
        "format": "openfast-operating-bundle-v1",
        "configuration": {
            "order": 5,
            "purpose": "operating",
            "sample_hz": pilot.FS,
            "required_effective_s": pilot.EFFECTIVE,
            "stationarity": pilot.STABILITY,
        },
        "records": [record],
    }
    manifest_path = tmp_path / server.MANIFEST
    server.save(manifest_path, manifest)
    digest = server.file_hash(manifest_path)
    (tmp_path / server.CHECKSUM).write_text(
        f"{digest}  {server.MANIFEST}\n", encoding="ascii"
    )
    run = {"case_manifest_sha256": digest, "outputs": "oma"}
    server.save(tmp_path / "run.json", run)

    subprocess.run(
        [sys.executable, "-B", pilot.__file__, "--analyse", str(tmp_path)],
        cwd=tmp_path,
        check=True,
    )
    result = server.read_json(tmp_path / "analysis.json")
    source_dir = Path(analysis.__file__).parent
    sources = (
        "operating_analysis.py", "oma.py", "operating_pilot.py",
        "bundle_runner.py", "modal_convergence.py",
    )
    assert result.pop("implementation_sha256") == {
        name: sha256((source_dir / name).read_bytes()).hexdigest() for name in sources
    }
    assert result.pop("runtime") == {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "numpy": np.__version__,
        "scipy": scipy.__version__,
    }
    assert result == {
        **run,
        "order": 5,
        "purpose": "operating",
        "required_effective_s": 600,
        "matching": {"max_relative_frequency_difference": 0.12, "minimum_mac": 0.65},
        "c_basis": "healthy matched seeds, sample SD (ddof=1), mean fn and mean zeta, T=600 s",
        "order_proximity_hz": 2 / 600,
        "wind_verification": {},
        "seed_selection": {
            "registered_seeds": list(pilot.SEEDS),
            "passed_gate": [],
            "selected_seeds": [],
            "source": "stationarity_gate",
            "status": "incomplete_healthy_records",
        },
        "records": [dict(record, status="missing_record")],
        "pairs": [],
        "healthy_spread": [],
    }


def cluster_record(seed, frequencies, *, rotated=False, case="healthy"):
    vectors = [(1, 1), (1, -1)] if rotated else [(1, 0), (0, 1)]
    modes = [
        {
            "candidate": i + 1,
            "fn_hz": f,
            "zeta": 0.01,
            "near_orders": [7 + i],
            "usable": True,
            "ssi_shape": {
                "components_re_im": {"x": [x, 0], "y": [y, 0]}
            },
        }
        for i, (f, (x, y)) in enumerate(zip(frequencies, vectors))
    ]
    return {
        "seed": seed,
        "id": f"{seed}_{case}",
        "case": case,
        "status": "analysed",
        "wind_bts_sha256": "same",
        "oma": {"candidates": modes, "clusters": analysis.cluster_modes(modes)},
    }


def test_doublet_is_one_cluster_even_when_its_basis_rotates():
    healthy = cluster_record(1, [1.084, 1.086])
    case = cluster_record(1, [1.086, 1.0832], rotated=True, case="b1_target_1")
    pair = analysis.compare(healthy, case)
    assert pair["status"] == "matched"
    (match,) = pair["matches"]
    assert match["mac"] == pytest.approx(1)
    assert match["near_orders"] == [7, 8]
    assert match["delta_fn_hz"] == pytest.approx(-0.0004)
    assert match["delta_sum_fn_hz"] == pytest.approx(-0.0008)
    assert match["healthy_candidate"] is match["case_candidate"] is None
    assert all("delta_fn_hz" not in c for c in case["oma"]["candidates"])
    (diff,) = analysis.setting_differences(healthy["oma"], case["oma"])
    assert diff["difference_hz"] == pytest.approx(-0.0004)
    assert diff["difference_percent"] == pytest.approx(-0.04 / 1.085)
    assert diff["near_orders"] == [7, 8]


def test_cluster_span_is_bounded_and_unspecified_rejections_are_excluded():
    modes = [
        dict(candidate=i, usable=i != 4, fn_hz=f, zeta=0.01, near_orders=[i])
        for i, f in enumerate([1.06, 1.03, 1.0, 1.01], 1)
    ]
    groups = analysis.cluster_modes(modes)
    assert [g["candidates"] for g in groups] == [[3, 2], [1]]
    assert groups[0]["near_orders"] == [2, 3]


def test_missing_fdd_pole_sets_cluster_minimum_but_cannot_form_a_cluster_alone():
    missing = ["no_matching_fdd_peak"]
    modes = [
        dict(candidate=i, usable=not reasons, reasons=reasons, fn_hz=f,
             zeta=0.01 * i, near_orders=[i])
        for i, (f, reasons) in enumerate([
            (1.03, []),
            (1.0, missing),
            (1.01, [*missing, "unresolved_rotor_harmonic"]),
            (1.02, ["insufficient_decay_time"]),
            (1.04, missing),
            (1.05, missing),
        ], 1)
    ]
    (group,) = analysis.cluster_modes(modes)
    assert group["candidates"] == [2, 1]
    assert group["pole_count"] == 2 and group["usable_pole_count"] == 1
    assert group["fn_hz"] == pytest.approx(1.015)
    assert group["zeta"] == pytest.approx(0.015)
    assert group["near_orders"] == [1, 2]
    assert not modes[1]["usable"] and modes[1]["reasons"] == ["no_matching_fdd_peak"]

    row = dict(seed=1, case="healthy", status="analysed", oma_checks={},
               setting_differences={}, oma={"candidates": modes, "clusters": [group]})
    report = analysis.markdown(
        {"records": [row], "outputs": "oma", "pairs": [], "healthy_spread": [],
         "seed_selection": analysis.select_seeds({})}
    )
    clusters, outside = report.split("### 接近谐波但未入簇的候选")
    assert "2（仅缺 FDD 峰）、1" in clusters
    assert "#2 " not in outside
    assert all(f"#{i} ({i}P)" in outside for i in (3, 4, 5, 6))


def test_matching_uses_full_doublets_when_usable_shapes_are_orthogonal():
    a = cluster_record(1, [1.084, 1.086])
    b = cluster_record(2, [1.083, 1.086])
    for row, index in ((a, 0), (b, 1)):
        run = row["oma"]
        run["candidates"][index].update(usable=False, reasons=["no_matching_fdd_peak"])
        run["clusters"] = analysis.cluster_modes(run["candidates"])
        (group,) = analysis.cluster_shapes(run)
        assert group["basis"].shape == (2, 2)
    del b["oma"]["clusters"]  # Exercise grouping from candidates as well.
    case = dict(b, seed=1, id="1_b1_target_1", case="b1_target_1")
    (match,) = analysis.compare(a, case)["matches"]
    assert match["mac"] == pytest.approx(1)
    assert match["healthy_candidates"] == match["case_candidates"] == [1, 2]
    assert match["delta_fn_hz"] == pytest.approx(-0.0005)
    (diff,) = analysis.setting_differences(a["oma"], b["oma"])
    assert diff["difference_hz"] == pytest.approx(-0.0005)
    (spread,) = analysis.healthy_spread([a, b])
    assert [m["candidates"] for m in spread["members"]] == [[1, 2], [1, 2]]
    assert spread["mean_fn_hz"] == pytest.approx(1.08475)


def test_unequal_counts_keep_cluster_pair_without_shifts():
    healthy = cluster_record(1, [1.084, 1.086])
    case = cluster_record(1, [1.083], rotated=True, case="b1_target_1")
    pair = analysis.compare(healthy, case)
    assert pair["status"] == "partial"
    (match,) = pair["matches"]
    assert match["reason"] == "pole_count_mismatch"
    for key in ("delta_fn_hz", "delta_sum_fn_hz", "delta_fn_percent"):
        assert match[key] is None
    report = analysis.markdown(
        {"records": [], "outputs": "oma", "pairs": [pair], "healthy_spread": [],
         "seed_selection": analysis.select_seeds({})}
    )
    assert "2／1 | — | — | — | 7P、8P | 极点数不同" in report


def test_spread_uses_one_cluster_mean_per_seed_and_marks_missing_seeds():
    from scipy.stats import chi2

    a = cluster_record(1, [1.084, 1.086])
    b = cluster_record(2, [1.09, 1.084], rotated=True)
    c = cluster_record(3, [1.086, 1.086])
    (partial,) = analysis.healthy_spread([a, b, {"seed": 3}])
    assert partial["n"] == 2 and partial["missing_seeds"] == [3]
    assert partial["status"] == "insufficient_seeds"
    assert partial["sd_hz"] == pytest.approx(np.std([1.085, 1.087], ddof=1))
    assert partial["near_orders"] == [7, 8]
    assert partial["c_95"] == pytest.approx(
        partial["c"] / np.sqrt(chi2.ppf([0.975, 0.025], 1))
    )
    (full,) = analysis.healthy_spread([a, b, c])
    assert full["n"] == 3 and full["status"] == "estimated"
    assert full["c_95"] == pytest.approx(
        full["c"] * np.sqrt(2 / chi2.ppf([0.975, 0.025], 2))
    )
    (single,) = analysis.healthy_spread([a, {"seed": 2}, {"seed": 3}])
    assert single["c"] is single["c_95"] is single["sd_hz"] is None
    assert single["status"] == "insufficient_seeds"
