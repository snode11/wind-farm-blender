#!/usr/bin/env python3
"""Run an exported OpenFAST operating batch on a Linux or macOS host."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import shutil
import struct
import subprocess
import sys
import tempfile
import time


MANIFEST = "case_manifest.json"
CHECKSUM = "case_manifest.sha256"
RUNNER = "run_bundle.py"
FST = Path("FarmInputs/FFTest_WT1.fst")
OUTB = FST.with_suffix(".outb")
DLL = Path("5MW_Baseline/DISCON.dll")
SCOPES = ("oma", "full")
NORMAL = "OpenFAST terminated normally"
SELECTED_SEED_COUNT = 3


def file_hash(path):
    with path.open("rb") as f:
        h = hashlib.sha256()
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
        return h.hexdigest()


def check_hash(path, expected):
    if file_hash(path) != expected:
        raise ValueError(f"SHA-256 mismatch: {path}")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, obj, *, compact=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", dir=path.parent, delete=False, encoding="utf-8"
    ) as f:
        try:
            json.dump(
                obj,
                f,
                ensure_ascii=False,
                allow_nan=False,
                indent=None if compact else 2,
                separators=(",", ":") if compact else None,
            )
            f.write("\n")
        except BaseException:
            Path(f.name).unlink(missing_ok=True)
            raise
    os.replace(f.name, path)


def controller_header(path):
    """Return the object format and the CPU slices identified by its binary header."""
    mach = {
        7: "x86",
        0x1000007: "x86_64",
        12: "arm",
        0x100000C: "arm64",
        18: "ppc",
        0x1000012: "ppc64",
    }
    thin = {
        b"\xfe\xed\xfa\xce": ">",
        b"\xfe\xed\xfa\xcf": ">",
        b"\xce\xfa\xed\xfe": "<",
        b"\xcf\xfa\xed\xfe": "<",
    }
    fat = {
        b"\xca\xfe\xba\xbe": (">", 20),
        b"\xbe\xba\xfe\xca": ("<", 20),
        b"\xca\xfe\xba\xbf": (">", 32),
        b"\xbf\xba\xfe\xca": ("<", 32),
    }
    with path.open("rb") as f:
        h = f.read(64)
        magic = h[:4]
        if magic in thin and len(h) >= 16:
            (cpu,) = struct.unpack_from(thin[magic] + "I", h, 4)
            return "Mach-O", [mach.get(cpu, f"Mach CPU {cpu:#x}")]
        if magic in fat and len(h) >= 8:
            endian, size = fat[magic]
            (count,) = struct.unpack_from(endian + "I", h, 4)
            if 1 <= count <= 64:
                f.seek(8)
                entries = f.read(count * size)
                if len(entries) == count * size:
                    cpus = [
                        struct.unpack_from(endian + "I", entries, i * size)[0]
                        for i in range(count)
                    ]
                    return "Mach-O", [
                        mach.get(cpu, f"Mach CPU {cpu:#x}") for cpu in cpus
                    ]
        if magic == b"\x7fELF" and len(h) >= 20 and h[4] in (1, 2) and h[5] in (1, 2):
            (cpu,) = struct.unpack_from(("<" if h[5] == 1 else ">") + "H", h, 18)
            machines = {
                (3, 1): "x86",
                (62, 2): "x86_64",
                (40, 1): "arm",
                (183, 2): "arm64",
                (21, 2): "ppc64le" if h[5] == 1 else "ppc64",
                (22, 2): "s390x",
                (243, 2): "riscv64",
                (258, 2): "loongarch64",
            }
            cpu_name = machines.get((cpu, h[4]), f"ELF machine {cpu}, {h[4]*32}-bit")
            return "ELF", [cpu_name]
        if h[:2] == b"MZ" and len(h) >= 64:
            f.seek(struct.unpack_from("<I", h, 60)[0])
            pe = f.read(6)
            if pe[:4] == b"PE\0\0" and len(pe) == 6:
                (cpu,) = struct.unpack_from("<H", pe, 4)
                machines = {
                    0x14C: "x86",
                    0x8664: "x86_64",
                    0x1C4: "arm",
                    0xAA64: "arm64",
                }
                return "PE", [machines.get(cpu, f"PE machine {cpu:#x}")]
    raise ValueError(
        f"unrecognized or truncated controller header: {path} (expected Mach-O, ELF or PE)"
    )


def check_controller(path):
    fmt, cpus = controller_header(path)
    system, host = platform.system(), platform.machine().lower()
    cpu = {
        "aarch64": "arm64",
        "amd64": "x86_64",
        "i386": "x86",
        "i686": "x86",
        "armv7l": "arm",
        "armv6l": "arm",
    }.get(host, host)
    expected = {"Linux": "ELF", "Darwin": "Mach-O", "Windows": "PE"}.get(system)
    if fmt != expected or cpu not in cpus:
        raise ValueError(
            f"controller is {fmt} {', '.join(cpus)}; {system} {host} requires {expected} {cpu}"
        )
    if fmt == "ELF":
        with path.open("rb") as f:
            ident = f.read(6)
        if ident[5] != (1 if sys.byteorder == "little" else 2):
            raise ValueError(
                f"controller ELF byte order conflicts with {system} {host}"
            )
    return {"format": fmt, "architectures": cpus}


def read_outb_header(f):
    def unpack(fmt):
        size = struct.calcsize("<" + fmt)
        buf = f.read(size)
        if len(buf) != size:
            raise ValueError("truncated OpenFAST binary header")
        return struct.unpack("<" + fmt, buf)

    kind, width, nc, nt, t0, dt = unpack("hhii2d")
    if kind != 4 or not (0 < width <= 256 and 0 < nc <= 100000 and nt > 0 and dt > 0):
        raise ValueError("expected packed OpenFAST output (ID 4) with fixed timestamps")
    scale, offset = unpack(f"{nc}f"), unpack(f"{nc}f")
    if not all(math.isfinite(x) and x != 0 for x in scale) or not all(
        map(math.isfinite, offset)
    ):
        raise ValueError("invalid packed channel scaling")
    (length,) = unpack("i")
    if not 0 <= length <= 1024 * 1024:
        raise ValueError("invalid OpenFAST description length")
    f.seek(length, 1)

    def strings():
        data = f.read(width * (nc + 1))
        if len(data) != width * (nc + 1):
            raise ValueError("truncated channel names or units")
        return [
            data[i : i + width].decode("ascii").strip()
            for i in range(0, len(data), width)
        ]

    names, units = strings(), strings()
    if names[0] != "Time" or len(set(n.replace("_", "") for n in names)) != nc + 1:
        raise ValueError("ambiguous native channel headers")
    return names, units, scale, offset, nt, t0, dt, f.tell()


def output_summary(path, spec, config):
    with path.open("rb") as f:
        names, units, _, _, nt, start, dt, header = read_outb_header(f)
    nc, size = len(names) - 1, path.stat().st_size
    fs, duration = config["sample_hz"], config["duration_s"]
    end = start + (nt - 1) * dt
    if nc != spec["channels_excluding_time"] or size != header + 2 * nc * nt:
        raise ValueError(f"incomplete output or wrong channel count: {path}")
    if (
        nt != duration * fs + 1
        or not math.isclose(start, 0, abs_tol=1e-7)
        or not math.isclose(dt, 1 / fs, rel_tol=1e-6)
        or not math.isclose(end, duration, abs_tol=2e-4)
    ):
        raise ValueError(
            f"wrong output timestamps: first={start}, dt={dt}, last={end}, samples={nt}"
        )
    if "channels" in spec and set(names[1:]) != set(spec["channels"]):
        raise ValueError(f"wrong OMA channels: {names[1:]}")
    if units[0] != "(s)":
        raise ValueError("Time must be in seconds")
    return {
        "sha256": file_hash(path),
        "bytes": size,
        "channels_excluding_time": nc,
        "samples": nt,
        "first_s": start,
        "last_s": end,
        "dt_s": dt,
        "header_bytes": header,
    }


def load_manifest(root):
    fields = (root / CHECKSUM).read_text(encoding="ascii").split()
    if len(fields) != 2 or fields[1] != MANIFEST:
        raise ValueError(f"invalid checksum file: {root / CHECKSUM}")
    expected = fields[0]
    check_hash(root / MANIFEST, expected)
    manifest = read_json(root / MANIFEST)
    if manifest.get("format") != "openfast-operating-bundle-v1":
        raise ValueError("unsupported operating bundle manifest")
    return manifest, expected


def deck_files(manifest, rec, scope):
    overrides = (
        rec["alternate_sha256"] if scope != manifest["configuration"]["outputs"] else {}
    )
    for name, digest in rec["input_sha256"].items():
        if name in overrides:
            yield name, Path("alternate") / overrides[name], overrides[name]
        else:
            yield name, Path("cases") / rec["id"] / name, digest


def verify_bundle(bundle, manifest):
    check_hash(bundle / RUNNER, manifest["runner_sha256"])
    for name, digest in manifest["wind_inputs"].items():
        check_hash(bundle / name, digest)
    for rec in manifest["records"]:
        for name, digest in rec["input_sha256"].items():
            check_hash(bundle / "cases" / rec["id"] / name, digest)
    for digest in {
        v for r in manifest["records"] for v in r["alternate_sha256"].values()
    }:
        check_hash(bundle / "alternate" / digest, digest)


def measured(binary, inp, marker):
    env = os.environ.copy()
    for var in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
        "MKL_NUM_THREADS",
        "BLIS_NUM_THREADS",
    ):
        env[var] = "1"
    env["OMP_DYNAMIC"] = "FALSE"
    log = inp.with_suffix(".log")
    start = time.monotonic()
    with log.open("wb") as f:
        proc = subprocess.Popen(
            [str(binary), inp.name],
            cwd=inp.parent,
            env=env,
            stdout=f,
            stderr=subprocess.STDOUT,
        )
        try:
            _, status, use = os.wait4(proc.pid, 0)
            proc.returncode = os.waitstatus_to_exitcode(status)
        except BaseException:
            proc.kill()
            proc.wait()
            raise
    wall = time.monotonic() - start
    with log.open("rb") as f:
        normal = any(marker.encode() in line for line in f)
    return {
        "wall_s": wall,
        "cpu_s": use.ru_utime + use.ru_stime,
        "exit_code": proc.returncode,
        "normal_termination": normal,
    }


def quarantine(path, root):
    target = Path(tempfile.mkdtemp(prefix=path.stem + "-", dir=root))
    path.rename(target / path.name)


def wind_receipt(root, name, input_digest, turbsim_digest, *, require_box=True):
    inp = root / name
    rec = read_json(inp.with_suffix(".json"))
    if (
        rec["input_sha256"] != input_digest
        or rec["turbsim_sha256"] != turbsim_digest
        or rec["exit_code"] != 0
        or not rec["normal_termination"]
    ):
        raise ValueError(f"wind receipt mismatch: {name}")
    check_hash(inp, input_digest)
    box = inp.with_suffix(".bts")
    if require_box or box.exists():
        check_hash(box, rec["bts_sha256"])
    return rec


def generate_wind(bundle, root, name, manifest, binary, binary_digest):
    inp = root / name
    inp.parent.mkdir(exist_ok=True)
    if any(inp.parent.glob(inp.stem + ".*")):
        archived = Path(
            tempfile.mkdtemp(prefix=inp.stem + "-", dir=root / "incomplete")
        )
        for p in inp.parent.glob(inp.stem + ".*"):
            p.rename(archived / p.name)
    shutil.copyfile(bundle / name, inp)
    rec = measured(binary, inp, "Processing complete.")
    rec.update(input_sha256=manifest["wind_inputs"][name], turbsim_sha256=binary_digest)
    box = inp.with_suffix(".bts")
    if (
        rec["exit_code"]
        or not rec["normal_termination"]
        or not box.is_file()
        or not box.stat().st_size
    ):
        save(inp.with_suffix(".json"), rec)
        raise ValueError(f"TurbSim failed: {inp.with_suffix('.log')}")
    rec.update(bts_sha256=file_hash(box), bts_bytes=box.stat().st_size)
    save(inp.with_suffix(".json"), rec)
    return rec


def validate_record(root, manifest, rec, run, wind_hash):
    target = root / "cases" / rec["id"]
    saved = read_json(target / "record.json")
    scope = run["outputs"]
    if (
        saved["status"] != "complete"
        or saved["exit_code"] != 0
        or not saved["normal_termination"]
        or saved["id"] != rec["id"]
        or saved["run"] != run
        or saved["wind_bts_sha256"] != wind_hash
    ):
        raise ValueError("record identity or normal termination mismatch")
    for name, _, digest in deck_files(manifest, rec, scope):
        check_hash(target / name, digest)
    check_hash(target / DLL, run["controller_sha256"])
    out = output_summary(
        target / OUTB, manifest["output_profiles"][scope], manifest["configuration"]
    )
    if out != saved["output"]:
        raise ValueError("record output digest or timestamp summary mismatch")
    return saved


def execute_record(bundle, root, manifest, rec, run, wind, binary, controller):
    target = root / "cases" / rec["id"]
    if target.exists():
        quarantine(target, root / "incomplete")
    target.mkdir(parents=True)
    info = {
        "id": rec["id"],
        "case": rec["case"],
        "seed": rec["seed"],
        "run": run,
        "wind_bts_sha256": wind["bts_sha256"],
        "status": "failed",
        "output": None,
        "wall_s": None,
        "cpu_s": None,
        "exit_code": None,
        "normal_termination": False,
    }
    try:
        for name, source, _ in deck_files(manifest, rec, run["outputs"]):
            dst = target / name
            dst.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(bundle / source, dst)
        shutil.copyfile(controller, target / DLL)
        info.update(measured(binary, target / FST, NORMAL))
        if info["exit_code"] or not info["normal_termination"]:
            raise ValueError(
                f"OpenFAST did not terminate normally: {(target / FST).with_suffix('.log')}"
            )
        info["output"] = output_summary(
            target / OUTB,
            manifest["output_profiles"][run["outputs"]],
            manifest["configuration"],
        )
        info["status"] = "complete"
    except Exception as e:
        info["error"] = str(e)
    save(target / "record.json", info)
    print(f"{rec['id']} {info['status']}", flush=True)
    return info


def executable(name):
    path = shutil.which(str(name))
    if path is None:
        raise ValueError(f"executable not found: {name}")
    return Path(path).resolve()


def check_perturbed_seeds(purpose, seeds):
    if purpose == "operating" and len(set(seeds)) > SELECTED_SEED_COUNT:
        raise ValueError(
            "perturbed cases may use at most three seeds. Run --case healthy first, "
            "then use --seed with the three selected seeds"
        )


def run_batch(args, bundle, root, manifest, digest, records, scope, controller):
    check_perturbed_seeds(
        manifest["configuration"]["purpose"],
        (r["seed"] for r in records if r["case"] != "healthy"),
    )
    openfast, turbsim = executable(args.openfast), executable(args.turbsim)
    run = {
        "case_manifest_sha256": digest,
        "outputs": scope,
        "controller_sha256": file_hash(controller),
        "openfast_sha256": file_hash(openfast),
        "turbsim_sha256": file_hash(turbsim),
    }
    if (root / "run.json").exists():
        if read_json(root / "run.json") != run:
            raise ValueError(
                "results belong to a different bundle, output scope or native binaries"
            )
        _, saved_digest = load_manifest(root)
        if saved_digest != digest:
            raise ValueError("results manifest differs from the bundle")
    else:
        if any(p.name not in (".lock", MANIFEST, CHECKSUM) for p in root.iterdir()):
            raise ValueError("use a new results directory or resume an operating batch")
        for name in (MANIFEST, CHECKSUM):
            shutil.copyfile(bundle / name, root / name)
        save(root / "run.json", run)
    (root / "incomplete").mkdir(exist_ok=True)
    winds, pending = {}, []
    wind_names = sorted({r["wind_input"] for r in records})
    for name in wind_names:
        try:
            winds[name] = wind_receipt(
                root, name, manifest["wind_inputs"][name], run["turbsim_sha256"]
            )
        except (OSError, ValueError, KeyError, TypeError):
            pass
    for rec in records:
        wind = winds.get(rec["wind_input"])
        if wind:
            try:
                validate_record(root, manifest, rec, run, wind["bts_sha256"])
            except (OSError, ValueError, KeyError, TypeError):
                pass
            else:
                print(f"{rec['id']} skipped", flush=True)
                continue
        pending.append(rec)
    needed_winds = [n for n in wind_names if n not in winds]
    needed = sum(
        r["output_profiles"][scope]["estimated_outb_bytes"]
        + r["input_bytes_upper"]
        + controller.stat().st_size
        + 65536
        for r in pending
    )
    needed += len(needed_winds) * manifest["estimated_wind_bytes"]
    free = shutil.disk_usage(root).free
    if free < needed:
        raise ValueError(
            f"insufficient disk space: need {needed} bytes for pending work, have {free}"
        )
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:

        def wind_job(name):
            return generate_wind(
                bundle, root, name, manifest, turbsim, run["turbsim_sha256"]
            )

        winds.update(zip(needed_winds, pool.map(wind_job, needed_winds)))

        def record_job(rec):
            return execute_record(
                bundle,
                root,
                manifest,
                rec,
                run,
                winds[rec["wind_input"]],
                openfast,
                controller,
            )

        finished = list(pool.map(record_job, pending))
    errors = [r["error"] for r in finished if r["status"] != "complete"]
    if errors:
        raise ValueError("\n".join(errors))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--results", type=Path, help="result directory (default: results inside bundle)"
    )
    parser.add_argument("--outputs", choices=SCOPES, help="default: exported scope")
    parser.add_argument(
        "--controller", type=Path, help="native Bladed DISCON shared library"
    )
    parser.add_argument("--openfast", default="openfast")
    parser.add_argument("--turbsim", default="turbsim")
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--case", nargs="+", help="case names from the manifest")
    parser.add_argument(
        "--seed", nargs="+", type=int, help="wind seeds from the manifest"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="verify inputs and print selection without running solvers",
    )
    args = parser.parse_args(argv)
    bundle = Path(__file__).resolve().parent
    cpus = os.cpu_count() or 1
    if not 1 <= args.jobs <= cpus:
        parser.error(f"--jobs must be in 1..{cpus} (logical CPUs)")
    try:
        controller = args.controller.resolve(strict=True) if args.controller else None
        if controller:
            check_controller(controller)
        elif not args.dry_run:
            parser.error("--controller is required for native execution")
        manifest, digest = load_manifest(bundle)
        verify_bundle(bundle, manifest)
        cfg = manifest["configuration"]
        scope = args.outputs or cfg["outputs"]
        for key in ("case", "seed"):
            selection = getattr(args, key)
            if selection and set(selection) - {r[key] for r in manifest["records"]}:
                parser.error(f"unknown --{key} for this bundle")
        records = [
            r
            for r in manifest["records"]
            if (not args.seed or r["seed"] in args.seed)
            and (not args.case or r["case"] in args.case)
        ]
        if args.dry_run:
            print(
                json.dumps(
                    {
                        "records": [r["id"] for r in records],
                        "outputs": scope,
                        "duration_s": cfg["duration_s"],
                        "purpose": cfg["purpose"],
                        "estimated_outb_bytes": sum(
                            r["output_profiles"][scope]["estimated_outb_bytes"]
                            for r in records
                        ),
                        "logical_cpus": cpus,
                    }
                )
            )
            return
        import fcntl

        root = (args.results or bundle / "results").resolve()
        if root == bundle or any(
            p in root.parents or p == root
            for p in (bundle / "cases", bundle / "wind", bundle / "alternate")
        ):
            parser.error("choose a results directory separate from the exported inputs")
        root.mkdir(parents=True, exist_ok=True)
        with (root / ".lock").open("a", encoding="utf-8") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                parser.error("another batch is writing these results")
            run_batch(args, bundle, root, manifest, digest, records, scope, controller)
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")


if __name__ == "__main__":
    main()
