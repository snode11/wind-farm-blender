"""Native parked BeamDyn matrices, fixed-root modes and piecewise curvature integrals."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from zipfile import ZipFile

import numpy as np
import scipy
from numpy.polynomial.legendre import Legendre
from scipy.linalg import eigh
from scipy.optimize import linear_sum_assignment
from scipy.special import roots_jacobi, roots_legendre


PROJECT = Path("/Users/eason/Desktop/wfcrl")
DATA = PROJECT / "openfast/风电叶片健康项目申报/模态核验数据"
ARCHIVE = DATA / "停机模态复算.zip"
MATERIAL_PY = PROJECT / "openfast/glue-codes/fast-farm/world_model/material_case.py"
BIN = Path("/opt/anaconda3/envs/wfrl-mac/bin")
EVIDENCE = Path("docs/development/blade-world-model/evidence/modal-convergence")
PRIMARY = "NRELOffshrBsline5MW_BeamDyn.dat"
PROPERTIES = "NRELOffshrBsline5MW_BeamDyn_Blade.dat"
ZONES = {"inner": (.15, .35), "target": (.35, .55), "outer": (.55, .75)}
CASES = ["healthy", *(f"{z}-{sign}" for z in ZONES for sign in ("minus", "plus"))]
AXES = (0, 1, 0, 1)
SAMPLE = np.linspace(0, 1, 241)


def as_json(value):
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    raise TypeError(type(value))


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False,
                               default=as_json) + "\n", encoding="utf-8")


def runtime():
    return dict(platform=platform.platform(), machine=platform.machine(),
                python=platform.python_version(), numpy=np.__version__, scipy=scipy.__version__,
                native_omp_threads=1)


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    old = sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode = True
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = old
    return module


def checked_materials(source, material_py):
    data = source / "inputs/single"
    original = source / "inputs/rotor/5MW_Baseline" / PROPERTIES
    material = load_module("material_case", material_py).material
    report = {"source_sha256": sha256(original.read_bytes()).hexdigest(), "files": {},
              "selected_stations": {}}
    for name in CASES:
        zone, _, sign = name.partition("-")
        interval = ZONES.get(zone, ZONES["target"])
        lines = original.read_text(encoding="utf-8").splitlines(keepends=True)
        stations = material(lines, *interval, {"minus": -.01, "plus": .01, "": 0}[sign])
        payload = (data / f"material-{name}.dat").read_bytes()
        if "".join(lines).encode() != payload:
            raise ValueError(f"{name}: material() and archived material differ")
        report["files"][name] = sha256(payload).hexdigest()
        if sign:
            report["selected_stations"][zone] = stations
    return report


def field(text, label, value):
    pattern = r'^(\s*)\S+([ \t]+' + re.escape(label) + r'\s)'
    text, count = re.subn(pattern, lambda m: m[1] + str(value) + m[2], text, flags=re.M)
    if count != 1:
        raise ValueError(f"{label}: {count} input fields")
    return text


@dataclass(frozen=True)
class Mesh:
    members: int
    order: int
    refine: int
    quadrature: str = "trap"

    @property
    def name(self):
        rule = f"t{self.refine}" if self.quadrature == "trap" else "g"
        return f"m{self.members}-p{self.order}-{rule}"

    def keypoints(self):
        if self.members < 1 or 48 % self.members or 48 // self.members < 2:
            raise ValueError("members must split 48 intervals with at least three keypoints each")
        return np.arange(0, 49, 48 // self.members)

    def geometry(self, template):
        text = field(template, "member_total", self.members)
        text = field(text, "order_elem", self.order)
        text = field(text, "refine", self.refine)
        text = field(text, "quadrature", 2 if self.quadrature == "trap" else 1)
        text = field(text, "NNodeOuts", 0)
        members = "\n".join(f"{i+1}, {n+1}   kp_per_member" for i, n in
                            enumerate(np.diff(self.keypoints())))
        return re.sub(r"^.*\bkp_per_member\b.*$", members, text, count=1, flags=re.M)


def geometry_spans(template):
    lines = template.splitlines()
    i = next(i for i, line in enumerate(lines) if line.startswith("kp_xr")) + 2
    xyz = np.array([list(map(float, row.split()[:3])) for row in lines[i:i+49]])
    if np.any(xyz[:, :2]) or not np.all(np.diff(xyz[:, 2]) > 0):
        raise ValueError("curvature and node mapping require a straight increasing reference axis")
    return xyz[:, 2] / xyz[-1, 2]


def integration(mesh, spans, stations):
    edges = spans[mesh.keypoints()]
    if mesh.quadrature == "gauss":
        xi = roots_legendre(mesh.order + 1)[0]
        qp = np.concatenate([(l+r + (r-l)*xi)/2 for l, r in zip(edges, edges[1:])])
    else:
        qp = np.r_[np.concatenate([np.linspace(l, r, mesh.refine, endpoint=False)
                                   for l, r in zip(stations, stations[1:])]), stations[-1]]
    counts = np.histogram(qp, bins=stations)[0]
    exact = np.min(abs(stations[:, None] - qp), axis=1) < 1e-12
    spacing = np.max(np.diff(edges)) * np.max(np.diff(gll(mesh.order))) / 2
    return dict(boundaries=edges, keypoints_1based=mesh.keypoints()+1, max_node_spacing=spacing,
                quadrature_points=len(qp), occupied_material_intervals=int(sum(counts > 0)),
                coincident_stations=int(sum(exact)))


def covering_orders(members, spans, stations):
    orders = []
    for order in range(5, 201, 2):
        mesh = Mesh(members, order, 1, "gauss")
        if integration(mesh, spans, stations)["occupied_material_intervals"] == 48:
            orders.append(order)
            if len(orders) == 2:
                return orders
    raise ValueError("no fully sampled Gauss mesh in search range")


def multielement_meshes(spans, stations):
    grids = [Mesh(m, p, 1, "gauss") for m in (2, 3, 4)
             for p in covering_orders(m, spans, stations)]
    # The four-member reference also resolves the longest unsampled FE node interval.
    spacing = min(integration(g, spans, stations)["max_node_spacing"] for g in grids)
    last = grids[-1]
    while integration(last, spans, stations)["max_node_spacing"] > spacing or (
            integration(last, spans, stations)["occupied_material_intervals"] < 48):
        last = Mesh(4, last.order+2, 1, "gauss")
    if last != grids[-1]:
        grids.append(last)
    return grids


def native_run(executable, argument, cwd, timeout=None):
    start = perf_counter()
    env = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
               VECLIB_MAXIMUM_THREADS="1")
    result = subprocess.run([str(executable), argument], cwd=cwd, capture_output=True,
                            text=True, encoding="utf-8", errors="replace", env=env, timeout=timeout)
    elapsed = perf_counter() - start
    log = result.stdout + result.stderr
    if result.returncode or "FATAL ERROR" in log:
        raise NativeError(log, elapsed)
    return elapsed, log


class NativeError(RuntimeError):
    def __init__(self, log, seconds):
        super().__init__(log)
        self.seconds = seconds


def parse_summary(text):
    lines = iter(text.splitlines())
    arrays = {}
    for line in lines:
        key = line.partition(":")[0]
        if key not in {"K_BD", "M_BD"}:
            continue
        n = int(re.search(r"#\s*(\d+)\s*x", line)[1])
        arr = np.empty((n, n))
        for i in range(n):
            row = next(lines)
            arr[i] = np.fromstring(row[row.index("[")+1:row.index("]")], sep=",")
        if np.linalg.norm(arr-arr.T) > 1e-11 * np.linalg.norm(arr):
            raise ValueError(f"asymmetric {key}")
        arrays[key] = arr
    return arrays["K_BD"], arrays["M_BD"]


def gll(order):
    return np.r_[-1., roots_jacobi(order-1, 1, 1)[0], 1.]


def shape_samples(vectors, edges, order):
    """Translations at a common set of span positions for cross-grid mode pairing."""
    modes = vectors.shape[1]
    nodes = np.vstack((np.zeros((6, modes)), vectors)).reshape(-1, 6, modes)
    values = np.empty((len(SAMPLE), 3, modes))
    xi = gll(order)
    for j, (left, right) in enumerate(zip(edges, edges[1:])):
        mask = (SAMPLE >= left) & ((SAMPLE <= right) if j == len(edges)-2 else (SAMPLE < right))
        element = nodes[j*order:(j+1)*order+1, :3].reshape(order+1, -1)
        fit = np.polynomial.legendre.legfit(xi, element, order)
        positions = 2*(SAMPLE[mask]-left)/(right-left)-1
        values[mask] = (np.polynomial.legendre.legvander(positions, order) @ fit).reshape(-1, 3, modes)
    return values


def curvature_fractions(nodes, edges, order, axis_indices=AXES, intervals=tuple(ZONES.values())):
    """Integral of |d²u/ds²|² on a straight blade with C0 spectral elements."""
    result = np.zeros((len(axis_indices), len(intervals)))
    totals = np.zeros(len(axis_indices))
    xi = gll(order)
    for j, (left, right) in enumerate(zip(edges, edges[1:])):
        jacobian = (right-left)/2
        for mode, axis in enumerate(axis_indices):
            values = nodes[j*order:(j+1)*order+1, axis, mode]
            shape = Legendre.fit(xi, values, order, domain=[-1, 1])
            d2 = shape.deriv(2)
            primitive = (d2*d2).integ()
            totals[mode] += (primitive(1) - primitive(-1)) / jacobian**3
            for z, (start, end) in enumerate(intervals):
                a, b = max(start, left), min(end, right)
                if b > a:
                    result[mode, z] += (primitive((b-left)/jacobian-1)
                                        - primitive((a-left)/jacobian-1)) / jacobian**3
    if np.any(totals <= 0):
        raise ValueError("zero total curvature")
    return result / totals[:, None]


def mac_matrix(reference, candidate, metric=None):
    a, b = np.asarray(reference), np.asarray(candidate)
    wa, wb = (a, b) if metric is None else (metric @ a, metric @ b)
    aa = (a.conj()*wa).sum(axis=0).real
    bb = (b.conj()*wb).sum(axis=0).real
    return abs(a.conj().T @ wb)**2 / (aa[:, None]*bb)


def matching(mac):
    rows, cols = linear_sum_assignment(-mac)
    if not np.array_equal(rows, np.arange(len(mac))):
        raise ValueError("missing reference modes")
    return cols, mac[rows, cols]


def zone_sensitivity(vectors, values, softer, stiffer):
    derivative = (stiffer-softer)/.02
    return np.sum(vectors*(derivative @ vectors), axis=0)/values


def cosine(target, other):
    return float(np.dot(target, other)/(np.linalg.norm(target)*np.linalg.norm(other)))


def modes(k, m, legacy):
    if legacy:
        lam, v = eigh(k, m)
        return lam[:8], v[:, :8]
    # Largest eigenvalues of M v = (1/lambda) K v resolve the lowest frequencies.
    inv, v = eigh(m, k, subset_by_index=(len(k)-8, len(k)-1))
    return 1/inv[::-1], v[:, ::-1]/np.sqrt(inv[::-1])


def analyze_mesh(arrays, mesh, edges, reference=None):
    mass = arrays["M_BD"][6:, 6:]
    k = {name: arrays[name][6:, 6:] for name in CASES}
    legacy = mesh.members == 1 and mesh.order in (5, 7, 9, 11)
    lam, vec = modes(k["healthy"], mass, legacy)
    samples = shape_samples(vec, edges, mesh.order).reshape(-1, 8)
    ids, cross = (np.arange(4), np.ones(4)) if reference is None else matching(mac_matrix(reference, samples))
    lam, vec = lam[ids], vec[:, ids]
    f0 = np.sqrt(lam)/(2*np.pi)
    shapes = samples[:, ids].reshape(-1, 3, 4)
    direction = np.sum(shapes**2, axis=0)
    direction /= np.sum(direction, axis=0)
    if tuple(np.argmax(direction, axis=0)) != AXES:
        raise ValueError("tracked mode bending directions disagree with the reference")
    rows = {}
    fractions = {}
    for zone in ZONES:
        freq, mac = {}, {}
        for sign in ("minus", "plus"):
            name = f"{zone}-{sign}"
            eigenvalues, vectors = modes(k[name], mass, legacy)
            indices, mac[sign] = matching(mac_matrix(vec, vectors, mass))
            freq[sign] = np.sqrt(eigenvalues[indices])/(2*np.pi)
            if name == "target-minus":
                for key, basis, index in (("healthy", vec, ids), (name, vectors[:, indices], indices)):
                    if legacy:
                        # Match the archived curvature solver's four-vector LAPACK call.
                        _, basis = eigh(k[key], mass, subset_by_index=(0, 3))
                        basis = basis[:, index]
                    nodes = np.vstack((np.zeros((6, 4)), basis)).reshape(-1, 6, 4)
                    fractions[key] = curvature_fractions(nodes, edges, mesh.order)
        rows[zone] = dict(e=zone_sensitivity(vec, lam, k[zone+"-minus"], k[zone+"-plus"]),
                          e_fd=2*(freq["plus"]-freq["minus"])/(.02*f0),
                          shift_mHz=1000*(freq["minus"]-f0), mac=mac)
    cos = {f"cos{n}": [cosine(rows["target"]["e"][:n], rows[z]["e"][:n])
                        for z in ("inner", "outer")] for n in (2, 4)}
    beta = 100*(fractions["target-minus"]/fractions["healthy"]-1)
    return dict(healthy_Hz=f0, zones=rows, **cos, q_healthy=fractions["healthy"],
                beta_change_pct=beta, mode_ranks=ids+1, cross_mesh_mac=cross,
                translation_xyz_fraction=direction.T), samples[:, ids]


def collect(pairs):
    k0, m = pairs["healthy"]
    arrays = {"M_BD": m, "healthy": k0}
    for name in CASES[1:]:
        stiffness, mass = pairs[name]
        if not np.array_equal(m, mass):
            raise ValueError(f"{name}: mass matrix changed")
        arrays[name] = stiffness
    return arrays


def archive_gate(source, archive, curvature_script, spans):
    reference = None
    mesh_rows = json.loads((source/"mesh_sensitivity.json").read_text(encoding="utf-8"))
    base = json.loads((source/"parked_modal_check.json").read_text(encoding="utf-8"))
    curvature = load_module("archived_curvature", curvature_script)
    errors = {}
    def compare(name, value, target):
        value, target = np.asarray(value), np.asarray(target)
        np.testing.assert_allclose(value, target, rtol=1e-6, atol=1e-12, err_msg=name)
        errors[name] = float(np.max(abs(value-target)/np.maximum(abs(target), 1e-12)))
    with ZipFile(archive) as z:
        for old in mesh_rows:
            p = old["order"]
            mesh = Mesh(1, p, old["refine"])
            arrays = collect({c: parse_summary((source/f"single/{p}/{c}.sum.yaml").read_text(encoding="utf-8"))
                              for c in CASES})
            row, samples = analyze_mesh(arrays, mesh, spans[[0, -1]], reference)
            if reference is None:
                reference = samples
            for key in ("healthy_Hz", "cos2", "cos4"):
                compare(f"p{p}.{key}", row[key], old[key])
            for key, oldkey in (("shift_mHz", "target_shift_mHz"), ("e", "e")):
                compare(f"p{p}.{key}", row["zones"]["target"][key], old[oldkey])
            f0 = curvature.curvature_fractions(z, p, "healthy")
            fm = curvature.curvature_fractions(z, p, "target-minus")
            compare(f"p{p}.beta", row["beta_change_pct"], 100*(fm/f0-1))
            if p == 5:
                for zone, case in base["cases"].items():
                    for key, oldkey in (("e", "e"), ("e_fd", "finite_difference_e"), ("shift_mHz", "shift_mHz")):
                        compare(f"p5.{zone}.{key}", row["zones"][zone][key], case[oldkey])
    return reference, errors


def run_mesh(mesh, source, solver, jobs, raw, ref, spans, stations):
    single = source/"inputs/single"
    old = single/str(mesh.order)/"beam.dat"
    if mesh.members == 1 and mesh.quadrature == "trap" and mesh.refine == (mesh.order-3)//2 and old.exists():
        beam = old.read_text(encoding="utf-8")
    else:
        beam = mesh.geometry((single/"11/beam.dat").read_text(encoding="utf-8"))
    grid = integration(mesh, spans, stations)
    if raw:
        deck = raw/"inputs/single"/mesh.name/"beam.dat"
        deck.parent.mkdir(parents=True, exist_ok=True)
        deck.write_text(beam, encoding="utf-8")
    def run(case):
        with TemporaryDirectory(prefix="parked-bd-") as tmp:
            path = Path(tmp)
            (path/PRIMARY).write_text(beam, encoding="utf-8")
            (path/PROPERTIES).write_bytes((single/f"material-{case}.dat").read_bytes())
            (path/"case.dvr").write_bytes((single/"case.dvr").read_bytes())
            secs, log = native_run(solver, "case.dvr", path)
            summary, = path.glob("*.sum.yaml")
            data = summary.read_text(encoding="utf-8")
            sizes = [int(n) for n in re.findall(r"^Init_QP_E\d+:\s*#\s*(\d+)", data, re.M)]
            if len(sizes) != mesh.members or sum(sizes) != grid["quadrature_points"]:
                raise ValueError(f"unexpected native quadrature dimensions {sizes}")
            return parse_summary(data), secs, log
    # A rejected mesh needs only one healthy initialization.
    healthy = run("healthy")
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        results = dict(zip(CASES, [healthy, *pool.map(run, CASES[1:])]))
    arrays = collect({c: result[0] for c, result in results.items()})
    row, _ = analyze_mesh(arrays, mesh, grid["boundaries"], ref)
    if raw:
        (raw/"single").mkdir(parents=True, exist_ok=True)
        np.savez_compressed(raw/f"single/{mesh.name}.npz", **arrays)
    log = healthy[2]
    version = re.search(r"(?im)^\s*(.*?v3\.5\.3[^\n]*)", log)
    return dict(mesh=asdict(mesh), **grid, **row, seconds={c: v[1] for c, v in results.items()},
                solver_banner=version[1].strip() if version else log.split("Compile Info")[0].strip())


def compare_grids(a, b):
    """Relative changes use the finer / independent reference b in the denominator."""
    za, zb = a["zones"]["target"], b["zones"]["target"]
    pct = {key: 100*abs(np.asarray(za[key])/zb[key]-1) for key in ("e", "e_fd", "shift_mHz")}
    dbeta = abs(np.asarray(a["beta_change_pct"])[:, 1]-np.asarray(b["beta_change_pct"])[:, 1])
    passing = (pct["e"] < 1) & (pct["e_fd"] < 1) & (pct["shift_mHz"] < 1)
    passing[:2] &= dbeta[:2] < .05
    return dict(relative_pct=pct, beta_abs_pp=dbeta, passed=passing)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=ARCHIVE)
    parser.add_argument("--curvature-script", type=Path, default=DATA/"曲率指标复算.py")
    parser.add_argument("--material-script", type=Path, default=MATERIAL_PY)
    parser.add_argument("--solver", type=Path, default=BIN/"beamdyn_driver")
    parser.add_argument("--output", type=Path, default=EVIDENCE/"single.json")
    parser.add_argument("--raw", type=Path, help="export full native K/M matrices and input decks")
    parser.add_argument("--jobs", type=int, default=3, choices=range(1, 9))
    args = parser.parse_args()
    with TemporaryDirectory(prefix="parked-modal-source-") as tmp:
        src = Path(tmp)
        with ZipFile(args.archive) as z:
            z.extractall(src)
        materials = checked_materials(src, args.material_script)
        spans = geometry_spans((src/"inputs/single/5/beam.dat").read_text(encoding="utf-8"))
        lines = (src/"inputs/single/material-healthy.dat").read_text(encoding="utf-8").split("DISTRIBUTED PROPERTIES")[1]
        stations = np.array([float(line) for line in lines.splitlines() if re.fullmatch(r"\s*[\d.]+\s*", line)])
        if len(stations) != 49:
            raise ValueError("expected 49 material stations")
        ref, errors = archive_gate(src, args.archive, args.curvature_script, spans)
        result = dict(solver=str(args.solver.resolve()), runtime=runtime(), material=materials, archive_relative_errors=errors,
                      grids={}, rejected={})
        if args.raw:
            import shutil
            shutil.copytree(src/"inputs/single", args.raw/"inputs/single", dirs_exist_ok=True)
        def compute(mesh):
            try:
                data = run_mesh(mesh, src, args.solver, args.jobs, args.raw, ref, spans, stations)
            except NativeError as exc:
                print(mesh.name, str(exc)[-1000:], flush=True)
                result["rejected"][mesh.name] = dict(mesh=asdict(mesh), seconds=exc.seconds, error=str(exc))
                write_json(args.output, result)
                return None
            result["grids"][mesh.name] = data
            print(mesh.name, "target e", data["zones"]["target"]["e"],
                  "beta", data["beta_change_pct"][:2, 1], flush=True)
            write_json(args.output, result)
            return data
        old_meshes = json.loads((src/"mesh_sensitivity.json").read_text(encoding="utf-8"))
        p_rows = []
        for old in old_meshes:
            mesh = Mesh(1, old["order"], old["refine"])
            data = compute(mesh)
            if data is None:
                raise RuntimeError(f"archived mesh rejected: {mesh}")
            # Verify all seven fresh native K/M results against their archived counterparts.
            arrays = collect({c: parse_summary((src/f"single/{mesh.order}/{c}.sum.yaml").read_text(encoding="utf-8"))
                              for c in CASES})
            archived, _ = analyze_mesh(arrays, mesh, [0, 1], ref)
            for key in ("healthy_Hz", "cos2", "cos4", "beta_change_pct"):
                np.testing.assert_allclose(data[key], archived[key], rtol=1e-6, atol=1e-12)
            for zone in ZONES:
                for key in ("e", "e_fd", "shift_mHz"):
                    np.testing.assert_allclose(data["zones"][zone][key], archived["zones"][zone][key],
                                               rtol=1e-6, atol=1e-12)
            p_rows.append(data)
        for p in (13, 15):
            data = compute(Mesh(1, p, (p-3)//2))
            if data is not None:
                p_rows.append(data)
        compute(Mesh(2, 5, 2))
        multi = []
        for mesh in multielement_meshes(spans, stations):
            data = compute(mesh)
            if data is not None:
                multi.append(data)
        if not multi:
            raise RuntimeError("all Gauss grids rejected")
        finest = min(multi, key=lambda row: row["max_node_spacing"])
        p = 15
        while True:
            between = compare_grids(p_rows[-2], p_rows[-1])
            across = compare_grids(p_rows[-1], finest)
            if np.all(between["passed"]) and np.all(across["passed"]):
                break
            p += 2
            data = compute(Mesh(1, p, (p-3)//2))
            if data is None:
                break
            p_rows.append(data)
        result["convergence"] = dict(p_pair=[Mesh(**r["mesh"]).name for r in p_rows[-2:]],
                                     multi=Mesh(**finest["mesh"]).name, p_to_p=between, p_to_multi=across,
                                     recommended=(Mesh(**p_rows[-1]["mesh"]).name if
                                                  all(between["passed"]) and all(across["passed"]) else None))
        write_json(args.output, result)


if __name__ == "__main__":
    main()
