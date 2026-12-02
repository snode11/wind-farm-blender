"""OpenFAST parked-rotor pole tracking, displacement decomposition and blade permutations."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
import json
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter
from zipfile import ZipFile

import numpy as np
from numpy.polynomial.legendre import legval
from scipy.linalg import eig, orth, subspace_angles

if __package__:
    from . import modal_convergence as single
else:
    import modal_convergence as single


FST = "FarmInputs/FFTest_WT1.fst"
ED = "FarmInputs/NRELOffshrBsline5MW_Onshore_ElastoDyn_8mps.dat"
BASE = Path("5MW_Baseline")
PREFIX = re.compile(r"BD_(\d+) finite element node (\d+) .*?"
                    r"(translational|rotational) displacement in ([XYZ]), (m|rad)$")
ED_KEYS = {"DOF_TFA1": "tower_FA", "DOF_TSS1": "tower_SS", "DOF_DrTr": "drivetrain"}
SIGN = ("minus", "plus")
TIP_RADIUS = 63.0


@dataclass
class Spectrum:
    poles: np.ndarray
    values: np.ndarray
    keys: tuple
    azimuth: float

    @property
    def hz(self):
        return self.poles.imag / (2*np.pi)

    def band(self, limit=4.):
        mask = self.hz < limit
        return Spectrum(self.poles[mask], self.values[:, mask], self.keys, self.azimuth)


def read_lin(path):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if "Rotor Speed:" in line and float(line.split(":")[1].split()[0]) != 0:
                raise ValueError("expected parked rotor")
            if "Azimuth:" in line:
                azimuth = float(line.split(":")[1].split()[0])
            if "Number of continuous states:" in line:
                n = int(line.split(":")[1])
            if line.startswith("Order of continuous states:"):
                break
        keys, indices = [], []
        for line in stream:
            if line.startswith("Order of continuous state derivatives:"):
                break
            row = re.match(r"\s*(\d+)\s+\S+\s+[TF]\s+\d+\s+(.+)", line)
            if row is None or "derivative" in row[2].lower():
                continue
            label = row[2].strip()
            bd = PREFIX.fullmatch(label)
            if bd:
                kind = "t" if bd[3] == "translational" else "r"
                key = (int(bd[1]), int(bd[2]), f"{kind}{'XYZ'.index(bd[4])}")
            else:
                index = re.search(r"internal DOF index = (\w+)\)", label)
                if not index or index[1] not in ED_KEYS:
                    raise ValueError(f"unknown structural displacement: {label}")
                key = (0, 0, ED_KEYS[index[1]])
            indices.append(int(row[1])-1)
            keys.append(key)
        if len(set(keys)) != len(keys) or len(keys)*2 != n:
            raise ValueError(f"expected displacement and velocity for each state: {n}, {len(keys)}")
        for line in stream:
            if line.startswith("A:"):
                break
        if line.split()[1:] != [str(n), "x", str(n)]:
            raise ValueError(f"invalid A header: {line}")
        matrix = np.empty((n, n))
        for i in range(n):
            matrix[i] = np.fromstring(next(stream), sep=" ")
    poles, vectors = eig(matrix, overwrite_a=True, check_finite=False)
    # A numerically split real pole can acquire a conjugate part near 1e-11 /s.
    imag_floor = np.maximum(1e-10, 1e-11*abs(poles.real))
    indices_f = np.flatnonzero((poles.imag > imag_floor) & (poles.imag < 2*np.pi*16))
    indices_f = indices_f[np.argsort(poles[indices_f].imag)]
    return Spectrum(poles[indices_f], vectors[np.ix_(indices, indices_f)], tuple(keys), azimuth)


def nodal_weights(mesh, edges):
    p = mesh.order
    x = single.gll(p)
    poly = legval(x, np.r_[np.zeros(p), 1.])
    weights = np.zeros(p*mesh.members+1)
    for i, length in enumerate(np.diff(edges)):
        weights[i*p:(i+1)*p+1] += length/(p*(p+1)*poly**2)
    return weights


def metric(keys, mesh, edges):
    weights = nodal_weights(mesh, edges)
    return np.array([np.sqrt(weights[node-1]) if b else TIP_RADIUS if k == "drivetrain" else 1.
                     for b, node, k in keys])


def subspace_pair(f0, v0, f1, v1, gap=.001, threshold=.9):
    """Global complex MAC, subspace projection assignment, then within-space shape labels."""
    mac = single.mac_matrix(v0, v1)
    cols, scores = single.matching(mac)
    links = [{i} for i in range(len(f0))]
    def merge(i, j):
        merged = links[i] | links[j]
        for k in merged:
            links[k] = merged
    for i in range(len(f0)):
        for j in range(i):
            if abs(f0[i]-f0[j]) < gap or abs(f1[cols[i]]-f1[cols[j]]) < gap:
                merge(i, j)
    for i in np.argsort(scores):
        if scores[i] < threshold and len(links[i]) == 1 and len(f0) > 1:
            # Resolve isolated weak MAC among the adjacent spectral branches.
            order = np.argsort(f0)
            pos = list(order).index(i)
            adjacent = order[max(0, pos-1):pos+2]
            adjacent = adjacent[adjacent != i]
            competition = np.maximum(mac[i, cols[adjacent]], mac[adjacent, cols[i]])
            merge(i, int(adjacent[np.argmax(competition)]))
    groups = [sorted(g) for i, g in enumerate(links) if i == min(g) and len(g) > 1]
    weights = mac.copy()
    normed = v1/np.linalg.norm(v1, axis=0)
    for group in groups:
        basis = orth(v0[:, group])
        weights[group] = np.sum(abs(basis.conj().T @ normed)**2, axis=0)
    cols, _ = single.matching(weights)
    clusters = []
    for group in groups:
        inds = np.array(group)
        candidates = cols[inds].copy()
        basis = orth(v0[:, inds])
        # Project into the reference subspace before assigning individual shape labels.
        projected = single.mac_matrix(basis.conj().T @ v0[:, inds],
                                      basis.conj().T @ v1[:, candidates])
        within, pmac = single.matching(projected)
        cols[inds] = candidates[within]
        angles = np.rad2deg(subspace_angles(v0[:, inds], v1[:, candidates]))
        shifts = 1000*(f1[cols[inds]]-f0[inds])
        clusters.append(dict(indices=inds, matched_indices=cols[inds].copy(), projected_mac=pmac,
                             angles_deg=np.sort(angles), branch_mHz=shifts, sum_mHz=sum(shifts),
                             ranked_mHz=1000*(np.sort(f1[candidates])-np.sort(f0[inds]))))
    return cols, mac[np.arange(len(cols)), cols], clusters


def paired(a, b, mesh, edges):
    if a.keys != b.keys:
        raise ValueError("different displacement coordinates")
    w = metric(a.keys, mesh, edges)[:, None]
    indices, mac, clusters = subspace_pair(a.hz, w*a.values, b.hz, w*b.values)
    return dict(indices=indices, mac=mac, clusters=clusters, healthy_Hz=a.hz,
                healthy_real_per_s=a.poles.real, hz=b.hz[indices],
                real_per_s=b.poles[indices].real,
                shift_mHz=1000*(b.hz[indices]-a.hz))


def mbc(blades, azimuth=0.):
    """Orthonormal three-blade transform; blade axis is the first array dimension."""
    angles = azimuth + 2*np.pi*np.arange(3)/3
    matrix = np.stack((np.ones(3)/np.sqrt(3), np.sqrt(2/3)*np.cos(angles),
                       np.sqrt(2/3)*np.sin(angles)))
    return np.tensordot(matrix, blades, axes=1)


def components(spectrum, index, mesh, edges):
    vector = spectrum.values[:, index]
    weights = metric(spectrum.keys, mesh, edges)
    nodal = np.zeros((3, mesh.members*mesh.order+1, 6), complex)
    totals = {}
    for key, value in zip(spectrum.keys, weights*vector):
        b, node, dof = key
        if b:
            j = (0 if dof.startswith("t") else 3) + int(dof[1])
            nodal[b-1, node-1, j] = value
        else:
            totals[dof] = abs(value)**2
    for i, blade in enumerate(nodal):
        totals[f"B{i+1}"] = np.sum(abs(blade)**2)
    norm = sum(totals.values())
    mbc_power = np.sum(abs(mbc(nodal, spectrum.azimuth))**2, axis=1)
    tip = np.array([vector[spectrum.keys.index((b, mesh.members*mesh.order+1, "t1"))]
                    for b in (1, 2, 3)])
    phases = np.angle(tip/tip[0], deg=True)
    return dict(group_pct={key: 100*v/norm for key, v in totals.items()},
                tip_edge_phase_from_B1_deg=phases,
                mbc_xyz_rot_pct=100*mbc_power/norm, hz=spectrum.hz[index])


@dataclass(frozen=True)
class Case:
    blade: int = 1
    angle: int = 0
    lock: str = "free"
    sign: str = "healthy"
    repeat: bool = False

    @property
    def name(self):
        ending = "repeat" if self.repeat else self.sign
        return f"a{self.angle}-b{self.blade}-{self.lock}-{ending}"


def rotor_cases(reference=False):
    base = [Case(), Case(sign="minus"), Case(sign="plus")]
    if reference:
        return base
    cases = [*base, Case(repeat=True)]
    for b in (2, 3):
        cases.extend(Case(blade=b, sign=s) for s in SIGN)
    for angle in (120, 240):
        cases.extend(Case(angle=angle, sign=s) for s in ("healthy", *SIGN))
    for lock in ("drivetrain", "tower"):
        cases.extend(Case(lock=lock, sign=s) for s in ("healthy", *SIGN))
    return cases


def baseline_inputs(src, recovery):
    root = src/"inputs/rotor"
    names = [FST, ED, *[str(BASE/s) for s in ("B1_geometry.dat", "B1_material.dat",
             single.PRIMARY, single.PROPERTIES, "NRELOffshrBsline5MW_Blade.dat",
             "NRELOffshrBsline5MW_Onshore_ElastoDyn_Tower.dat")]]
    for name in names:
        path = root/name
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            content = subprocess.check_output(["tar", "-xOf", str(recovery), "./baseline-inputs/"+name])
            path.write_bytes(content)
    return root


def parked_fields(text, values):
    for label, value in values.items():
        token = re.search(r"^\s*(\S+)[ \t]+"+re.escape(label)+r"\s", text, re.M)
        if not token or token[1].casefold() != str(value).casefold():
            text = single.field(text, label, value)
    return text


def run_case(case, mesh, src, base, raw, solver, timeout=None):
    with TemporaryDirectory(prefix="parked-of-") as tmp:
        root = Path(tmp)
        shutil.copytree(base, root, dirs_exist_ok=True)
        fst, ed = root/FST, root/ED
        fst_text = parked_fields(fst.read_text(encoding="utf-8"), dict(
            TMax=.0025, DT=.00125, CompElast=2, CompInflow=0, CompAero=0, CompServo=0,
            CompHydro=0, CompSub=0, CompMooring=0, CompIce=0, Gravity=0, DT_Out=.00125,
            Linearize="True", CalcSteady="False", NLinTimes=1, LinTimes=.00125, LinInputs=0,
            LinOutputs=0, OutFmt='"ES22.14E3"'))
        for b in (1, 2, 3):
            material = f"B{b}_material.dat"
            geometry = f"B{b}_geometry.dat"
            template = (base/BASE/"B1_geometry.dat").read_text(encoding="utf-8")
            if mesh != single.Mesh(1, 5, 1):
                template = mesh.geometry(template)
            geo = single.field(template, "BldFile", f'"{material}"')
            (root/BASE/geometry).write_text(geo, encoding="utf-8")
            variant = "target-"+case.sign if b == case.blade and case.sign in SIGN else "healthy"
            (root/BASE/material).write_bytes((src/f"inputs/single/material-{variant}.dat").read_bytes())
            fst_text = single.field(fst_text, f"BDBldFile({b})", f'"../{BASE}/{geometry}"')
        fst.write_text(fst_text, encoding="utf-8")
        ed_text = parked_fields(ed.read_text(encoding="utf-8"), {
            "Azimuth": case.angle, "RotSpeed": 0, "GenDOF": False, "YawDOF": False,
            "DrTrDOF": case.lock != "drivetrain", "TwFADOF1": case.lock != "tower",
            "TwSSDOF1": case.lock != "tower", "TwFADOF2": False, "TwSSDOF2": False,
            **{f"BlPitch({b})": 0 for b in (1, 2, 3)}})
        ed.write_text(ed_text, encoding="utf-8")
        if raw:
            # Overlay on the common archived deck, preserving exact per-case input bytes.
            for file in root.rglob("*"):
                if file.is_file():
                    rel = file.relative_to(root)
                    original = base/rel
                    if not original.exists() or file.read_bytes() != original.read_bytes():
                        dst = raw/"inputs/rotor-cases"/mesh.name/case.name/rel
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(file, dst)
        secs, log = single.native_run(solver, fst.name, fst.parent, timeout)
        lin = fst.with_suffix(".1.lin")
        spec = read_lin(lin)
        if abs(np.angle(np.exp(1j*(spec.azimuth-np.deg2rad(case.angle))))) > 1e-4:
            raise ValueError("unexpected native azimuth")
        if raw:
            dest = raw/"rotor"/mesh.name/(case.name+".lin")
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(lin, dest)
        return spec, secs, re.search(r"OpenFAST-v\S+", log)[0]


def check_archive(src, results):
    old = json.loads((src/"parked_rotor_check.json").read_text(encoding="utf-8"))["data"]
    reference = read_lin(src/"rotor/healthy.lin").band()
    translated = np.array([b > 0 and k[0] == "t" for b, _, k in reference.keys])
    if translated.sum() != 45:
        raise ValueError("archived translation MAC requires 45 entries")
    errors = {}
    for case in rotor_cases(True):
        name = "target-"+case.sign if case.sign in SIGN else "healthy"
        archived = read_lin(src/f"rotor/{name}.lin").band()
        native = results[case.name].band()
        np.testing.assert_allclose(archived.poles, native.poles, rtol=1e-6, atol=1e-9)
        errors[name+"_max_abs_pole_per_s"] = np.max(abs(native.poles-archived.poles))
        if case.sign not in SIGN:
            continue
        ids, scores = single.matching(single.mac_matrix(reference.values[translated], native.values[translated]))
        delta = 1000*(native.hz[ids]-reference.hz)
        rows = old[name]
        ii = [row["index"] for row in rows]
        np.testing.assert_array_equal(ids[ii], [row["pair_index"] for row in rows])
        np.testing.assert_allclose(scores[ii], [row["mac"] for row in rows], rtol=1e-6)
        np.testing.assert_allclose(reference.hz[ii], [row["hz"] for row in rows], rtol=1e-6)
        np.testing.assert_allclose(delta[ii], [row["delta_mHz"] for row in rows], rtol=1e-6, atol=1e-8)
        errors[name+"_json_max_abs_mHz"] = np.max(abs(delta[ii]-[row["delta_mHz"] for row in rows]))
    return errors


def align_azimuth(reference, candidate, offset, mesh, edges):
    # At alpha + 120 degrees, blade 1 occupies the previous blade 2 position.
    lookup = {key: i for i, key in enumerate(candidate.keys)}
    indices = [lookup[((b-1-offset) % 3+1 if b else 0, n, k)] for b, n, k in reference.keys]
    permuted = Spectrum(candidate.poles, candidate.values[indices], reference.keys, candidate.azimuth)
    pairs = paired(reference, permuted, mesh, edges)
    ids = pairs["indices"]
    return Spectrum(candidate.poles[ids], candidate.values[:, ids], candidate.keys, candidate.azimuth), pairs


def locked_counterpart(base, candidate, mesh, edges, index):
    keys = candidate.keys
    rows = [base.keys.index(key) for key in keys]
    w = metric(keys, mesh, edges)[:, None]
    mac = single.mac_matrix(w*base.values[rows, index:index+1], w*candidate.values)[0]
    ids = np.argsort(mac)[::-1][:3]
    return int(ids[0]), [dict(hz=candidate.hz[i], common_mac=mac[i]) for i in ids]


def summarize(specs, mesh, edges, reference=False):
    healthy = specs[Case().name].band()
    result = dict(healthy_Hz=healthy.hz, real_per_s=healthy.poles.real,
                  displacement_states=len(healthy.keys), pairs={}, symmetry={}, azimuth_healthy={})
    operating = {(0, "free"): healthy}
    if not reference:
        for angle in (120, 240):
            h, pair = align_azimuth(healthy, specs[Case(angle=angle).name].band(), angle//120, mesh, edges)
            operating[angle, "free"] = h
            result["azimuth_healthy"][str(angle)] = pair
        for lock in ("tower", "drivetrain"):
            operating[0, lock] = specs[Case(lock=lock).name].band()
        result["repeat_mHz"] = paired(healthy, specs[Case(repeat=True).name].band(), mesh, edges)["shift_mHz"]
    for case in rotor_cases(reference):
        if case.sign in SIGN:
            h = operating[case.angle, case.lock]
            result["pairs"][case.name] = paired(h, specs[case.name].band(), mesh, edges)
            if case.sign == "plus":
                key = case.name.rsplit("-", 1)[0]
                minus, plus = (result["pairs"][f"{key}-{s}"]["shift_mHz"] for s in SIGN)
                result["symmetry"][key] = dict(half_sum_mHz=(plus+minus)/2,
                                               centered_mHz_per_percent=(plus-minus)/2)
    if reference:
        return result
    index = int(np.argmin(abs(healthy.hz-2.754)))
    result["components"] = components(healthy, index, mesh, edges)
    lock_report = {}
    for lock in ("tower", "drivetrain"):
        h = specs[Case(lock=lock).name]
        i, candidates = locked_counterpart(healthy, h, mesh, edges, index)
        row = dict(candidates=candidates, components=components(h, i, mesh, edges))
        for s in SIGN:
            limit = 4 if h.hz[i] < 4 else 16
            pair = paired(h.band(limit), specs[Case(lock=lock, sign=s).name].band(limit), mesh, edges)
            row[s+"_mHz"] = pair["shift_mHz"][i]
            for candidate in candidates:
                j = int(np.argmin(abs(h.hz-candidate["hz"])))
                if h.hz[j] < limit:
                    candidate[s+"_mHz"] = pair["shift_mHz"][j]
        lock_report[lock] = row
    result["locks"] = lock_report
    result["rotations"] = {}
    for s in SIGN:
        select = lambda b, angle: result["pairs"][Case(blade=b, angle=angle, sign=s).name]["shift_mHz"]
        raw = select(1, 0)
        result["rotations"][s] = {}
        for b, angle in ((2, 120), (3, 240)):
            result["rotations"][s][f"B{b}_minus_B1_mHz"] = select(b, 0)-raw
            result["rotations"][s][f"B1_at_{angle}_minus_B{b}_mHz"] = select(1, angle)-select(b, 0)
    return result


def cross_grid(base, fine, coarse_mesh, fine_mesh, edges):
    """Interpolate all six rotating blade displacements to common physical positions."""
    def sample(spec, mesh, bounds):
        channels = []
        for key in ("tower_FA", "tower_SS", "drivetrain"):
            v = spec.values[spec.keys.index((0, 0, key))]
            channels.append(TIP_RADIUS*v if key == "drivetrain" else v)
        for b in (1, 2, 3):
            for dof in ("t0", "t1", "t2", "r0", "r1", "r2"):
                rows = [spec.keys.index((b, i, dof)) for i in range(2, mesh.members*mesh.order+2)]
                vals = np.vstack((np.zeros(len(spec.hz)), spec.values[rows]))
                interp = np.zeros((len(single.SAMPLE), len(spec.hz)), complex)
                for i, (a, end) in enumerate(zip(bounds, bounds[1:])):
                    mask = (single.SAMPLE >= a) & (single.SAMPLE <= end)
                    x = 2*(single.SAMPLE[mask]-a)/(end-a)-1
                    vand = np.polynomial.legendre.legvander(x, mesh.order)
                    nodes = np.polynomial.legendre.legvander(single.gll(mesh.order), mesh.order)
                    interp[mask] = vand @ np.linalg.solve(nodes, vals[i*mesh.order:(i+1)*mesh.order+1])
                interp[[0, -1]] /= np.sqrt(2)
                channels.extend(interp/np.sqrt(len(single.SAMPLE)-1))
        return np.array(channels)
    a, b = base.band(), fine.band()
    ids, mac, clusters = subspace_pair(a.hz, sample(a, coarse_mesh, [0, 1]), b.hz, sample(b, fine_mesh, edges))
    return dict(indices=ids, mac=mac, clusters=clusters)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=single.ARCHIVE)
    parser.add_argument("--solver", type=Path, default=single.BIN/"openfast")
    parser.add_argument("--recovery", type=Path, default=Path("/Users/eason/.codex/recovery")/
                        "风电叶片项目_原稿与恢复索引_20261125/基线复算材料/native-pairs.tar.zst")
    parser.add_argument("--raw", type=Path, help="export native .lin files and case input overlays")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--reference", type=Path, help="single.json with a converged reference mesh")
    parser.add_argument("--jobs", type=int, choices=range(1, 9), default=2)
    args = parser.parse_args()
    fine = args.reference is not None
    output = args.output or single.EVIDENCE/("rotor-reference.json" if fine else "rotor.json")
    mesh = single.Mesh(1, 5, 1)
    with TemporaryDirectory(prefix="parked-rotor-source-") as tmp:
        src = Path(tmp)
        with ZipFile(args.archive) as z:
            for name in z.namelist():
                if name.startswith(("inputs/", "rotor/")) or name == "parked_rotor_check.json":
                    z.extract(name, src)
        base = baseline_inputs(src, args.recovery)
        if fine:
            data = json.loads(args.reference.read_text(encoding="utf-8"))
            rec = data["convergence"]["recommended"]
            if not rec:
                raise ValueError("single-blade comparison did not establish a converged reference")
            mesh = single.Mesh(**data["grids"][rec]["mesh"])
        edges = single.geometry_spans((src/"inputs/single/5/beam.dat").read_text(encoding="utf-8"))[mesh.keypoints()]
        if args.raw:
            shutil.copytree(base, args.raw/"inputs/rotor", dirs_exist_ok=True)
        cases = rotor_cases(fine)
        spectra = {}
        version = subprocess.check_output([str(args.solver), "-v"], cwd=src, text=True, encoding="utf-8")
        header = dict(mesh=single.asdict(mesh), solver=str(args.solver.resolve()),
                      solver_banner=re.search(r"OpenFAST-v\S+", version)[0], runtime=single.runtime(), seconds={},
                      material_sha256={name: single.sha256((src/f"inputs/single/material-{name}.dat").read_bytes()).hexdigest()
                                       for name in ("healthy", "target-minus", "target-plus")})
        def execute(case):
            return run_case(case, mesh, src, base, args.raw, args.solver, timeout=900 if fine else None)
        def record(case, item):
            spec, elapsed, banner = item
            spectra[case.name] = spec
            header["seconds"][case.name] = elapsed
            header["solver_banner"] = banner
            print(mesh.name, case.name, round(elapsed, 3), "s", flush=True)
        if fine:
            started = perf_counter()
            try:
                record(cases[0], execute(cases[0]))
            except subprocess.TimeoutExpired:
                header["seconds"][cases[0].name] = perf_counter() - started
                single.write_json(output, dict(**header, healthy_timeout_s=900))
                return
            except single.NativeError as exc:
                header["seconds"][cases[0].name] = exc.seconds
                single.write_json(output, dict(**header, healthy_native_error=str(exc)))
                return
            if header["seconds"][cases[0].name] >= 900:
                single.write_json(output, header)
                return
            pending = cases[1:]
        else:
            for case in cases[:3]:
                record(case, execute(case))
            header["archive_reproduction"] = check_archive(src, spectra)
            pending = cases[3:]
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            for case, item in zip(pending, pool.map(execute, pending)):
                record(case, item)
        result = summarize(spectra, mesh, edges, fine)
        if fine:
            result["cross_grid"] = cross_grid(read_lin(src/"rotor/healthy.lin"), spectra[Case().name],
                                              single.Mesh(1, 5, 1), mesh, edges)
        single.write_json(output, dict(**header, **result))


if __name__ == "__main__":
    main()
