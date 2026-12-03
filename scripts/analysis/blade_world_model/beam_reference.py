"""Independent six-DOF Timoshenko reference for the straight, pretwisted NREL 5 MW blade."""
import argparse
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import zipfile

if __name__ == "__main__":
    for key in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
        os.environ[key] = "1"

import numpy as np
import scipy
from numpy.polynomial import Polynomial
from scipy import linalg, sparse
from scipy.optimize import linear_sum_assignment
from scipy.sparse import linalg as sla

REPO = Path(__file__).resolve().parents[3]
ARCHIVE = REPO.parent / "openfast/风电叶片健康项目申报/模态核验数据/停机模态复算.zip"
EVIDENCE = REPO / "docs/development/blade-world-model/evidence/beam-reference"
ZONES = {"inner": (.15, .35), "target": (.35, .55), "outer": (.55, .75)}
TANGENT = np.array([0., 0., 1.])
AXIAL = np.array([0., 0., 1., 0., 0., 0.])


def skew(v):
    x, y, z = v
    return np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])


def transpose(a):
    return a.swapaxes(-2, -1)


@dataclass
class Blade:
    keypoints: np.ndarray  # xr, yr, zr [m], initial twist [deg]
    stations: np.ndarray   # normalized arc length
    stiffness: np.ndarray
    mass: np.ndarray

    @classmethod
    def read(cls, primary, material):
        geo = primary.read_text(encoding="utf-8").splitlines()
        count = int(next(s.split()[0] for s in geo if " kp_total " in s))
        start = next(i for i, s in enumerate(geo) if s.lstrip().startswith("kp_xr")) + 2
        points = np.loadtxt(geo[start:start + count])
        rows = material.read_text(encoding="utf-8").splitlines()
        n = int(next(s.split()[0] for s in rows if " station_total " in s))
        start = next(i for i, s in enumerate(rows) if "DISTRIBUTED PROPERTIES" in s) + 1
        data = [np.fromstring(s.split("!")[0].replace("D", "E"), sep=" ")
                for s in rows[start:] if s.split("!")[0].strip()]
        if len(data) != 13 * n or any(len(v) != (1 if i % 13 == 0 else 6) for i, v in enumerate(data)):
            raise ValueError("incomplete 6 x 6 material station table")
        tables = np.concatenate(data).reshape(n, 73)
        return cls(points, tables[:, 0], tables[:, 1:37].reshape(-1, 6, 6),
                   tables[:, 37:].reshape(-1, 6, 6))

    def validate(self):
        if (not np.allclose(self.keypoints[:, :2], 0) or self.keypoints[0, 2] != 0
                or not np.all(np.diff(self.keypoints[:, 2]) > 0)):
            raise ValueError("straight, radial, root-origin reference axis required")
        if not (self.stations[0] == 0 and self.stations[-1] == 1 and np.all(np.diff(self.stations) > 0)):
            raise ValueError("material stations must increase from zero to one")
        for table in (self.stiffness, self.mass):
            if not np.allclose(table, transpose(table)) or np.min(np.linalg.eigvalsh(table)) <= 0:
                raise ValueError("section matrices must be symmetric positive definite")
        m = self.mass
        if (not np.allclose(m[:, :3, :3], m[:, 0, 0, None, None] * np.eye(3))
                or not np.allclose(m[:, 3:, :3], -transpose(m[:, 3:, :3]))):
            raise ValueError("section mass must have rigid cross-section spatial-inertia form")

    def twist(self, s):
        # Endpoint-constrained least squares in the one-member BeamDyn geometry.
        t = self.keypoints[:, 2] / self.keypoints[-1, 2]
        angle = self.keypoints[:, 3]
        line = Polynomial([angle[0], angle[-1] - angle[0]])
        degree = min(6, len(t) - 1)
        if degree < 2:
            return -np.deg2rad(line(s))
        envelope = Polynomial([0., 1., -1.])
        basis = np.polynomial.legendre.legvander(2 * t - 1, degree - 2)
        coef = np.linalg.lstsq(envelope(t)[:, None] * basis, angle - line(t), rcond=None)[0]
        return -np.deg2rad(line(s) + envelope(s) * np.polynomial.legendre.legval(2 * s - 1, coef))


def sectional_metric(m, weight):
    """Integral of B(rho)^T W B(rho) over section mass, B=[I, -skew(rho)]."""
    identity = np.eye(3)
    j = m[:, 3:, 3:]
    second = .5 * np.trace(j, axis1=1, axis2=2)[:, None, None] * identity - j
    basis = np.array([skew(e) for e in identity])
    metric = np.empty_like(m)
    metric[:, :3, :3] = m[:, 0, 0, None, None] * weight
    metric[:, :3, 3:] = weight @ m[:, :3, 3:]
    metric[:, 3:, :3] = m[:, 3:, :3] @ weight
    metric[:, 3:, 3:] = np.einsum("iab,ac,jcd,ndb->nij", basis, weight, basis, second, optimize=True)
    return metric, second


class BeamMesh:
    """Two-node element with linear rotation and shear-compatible transverse displacement."""

    def __init__(self, blade, subdivisions, hub_radius=1.5, cone_deg=-2.5):
        blade.validate()
        if subdivisions < 1:
            raise ValueError("at least one element per material interval is required")
        points = np.concatenate([np.linspace(a, b, subdivisions, endpoint=False)
                                 for a, b in zip(blade.stations[:-1], blade.stations[1:])] + [[1.]])
        self.nodes = points * blade.keypoints[-1, 2]
        ell = np.diff(self.nodes)
        self.ne = len(ell)
        self.lengths = ell
        self.ndof = 6 * self.ne
        xi, w = np.polynomial.legendre.leggauss(4)
        xi, w = (xi + 1) / 2, w / 2
        self.gauss = xi
        self.w = (ell[:, None] * w).ravel()
        z = (self.nodes[:-1, None] + ell[:, None] * xi).ravel()
        s = z / self.nodes[-1]
        ix = np.repeat(np.arange(len(blade.stations) - 1), subdivisions * len(xi))
        ratio = ((s - blade.stations[ix]) / np.diff(blade.stations)[ix])[:, None, None]
        angle = blade.twist(s)
        rot = np.zeros((len(s), 3, 3))
        rot[:, 0, 0] = rot[:, 1, 1] = np.cos(angle)
        rot[:, 1, 0] = np.sin(angle)
        rot[:, 0, 1] = -np.sin(angle)
        rot[:, 2, 2] = 1
        rotation = np.zeros((len(s), 6, 6))
        rotation[:, :3, :3] = rotation[:, 3:, 3:] = rot

        def section(table):
            interp = table[ix] * (1 - ratio) + table[ix + 1] * ratio
            return rotation @ interp @ transpose(rotation)

        self.c = section(blade.stiffness)
        self.cz = {z: section(blade.stiffness * ((a <= blade.stations)
                        & (blade.stations <= b))[:, None, None]) for z, (a, b) in ZONES.items()}
        m = section(blade.mass)
        identity = np.eye(3)
        cross = skew(TANGENT)
        b = np.zeros((len(s), 6, 12))
        shape = np.zeros_like(b)
        du = np.zeros((len(s), 3, 12))
        h = np.repeat(ell, len(xi))[:, None, None]
        x = np.tile(xi, self.ne)[:, None, None]
        for node, sign, n in [(0, -1, 1 - x), (6, 1, x)]:
            tr, rr = slice(node, node + 3), slice(node + 3, node + 6)
            b[:, :3, tr] = b[:, 3:, rr] = du[:, :, tr] = sign * identity / h
            b[:, :3, rr] = .5 * cross
            shape[:, :3, tr] = shape[:, 3:, rr] = n * identity
            shape[:, :3, rr] = -sign * .5 * h * (x*x - x) * cross
            du[:, :, rr] = -sign * (x - .5) * cross
        self.geo_q = transpose(du[:, :2]) @ du[:, :2]
        self.k = self.integrate(transpose(b) @ self.c @ b)
        self.kz = {zone: self.integrate(transpose(b) @ c @ b) for zone, c in self.cz.items()}
        self.m = self.integrate(transpose(shape) @ m @ shape)
        cone = np.deg2rad(cone_deg)
        axis = np.array([np.cos(cone), 0., np.sin(cone)])
        perp = identity - np.outer(axis, axis)
        gyroscopic, _ = sectional_metric(m, skew(axis))
        self.g_unit = 2 * self.integrate(transpose(shape) @ gyroscopic @ shape)
        spin, second = sectional_metric(m, perp)
        first = m[:, [5, 3, 4], [1, 2, 0]]
        acc = perp @ TANGENT
        lever = acc[None, :, None] * first[:, None, :]
        lever = .5 * (lever + transpose(lever)) - (first @ acc)[:, None, None] * identity
        rot_second = perp @ second
        spin[:, 3:, 3:] += ((hub_radius + z)[:, None, None] * lever
                             + .5 * (rot_second + transpose(rot_second))
                             - np.trace(rot_second, axis1=1, axis2=2)[:, None, None] * identity)
        self.spin_unit = -self.integrate(transpose(shape) @ spin @ shape)
        self.lever_q = -transpose(shape[:, 3:]) @ lever @ shape[:, 3:]
        self.load_increment = m[:, 0, 0] * (TANGENT @ acc)
        self.body_load = self.load_increment * (hub_radius + z) + first @ acc
        x = x.ravel()
        self.ax_shape = np.stack((1 - x, x), axis=1)
        self.ax_grad = np.tile([-1., 1.], (len(z), 1)) / h[:, 0, 0, None]
        # Exact integral of the interpolating Gauss polynomial from each point to the tip of its element.
        lagrange = [Polynomial.fromroots(np.delete(xi, i)) for i in range(len(xi))]
        primitive = [(poly / poly(xi[i])).integ() for i, poly in enumerate(lagrange)]
        self.tail_weights = np.array([poly(1.) - poly(xi) for poly in primitive]).T

    def displacement_at(self, positions, modes):
        """Interpolate physical translations, including the element rotation contribution."""
        i = np.clip(np.searchsorted(self.nodes, positions, side="right") - 1, 0, self.ne - 1)
        length = self.lengths[i, None, None]
        x = (positions - self.nodes[i])[:, None, None] / length
        free = modes.vectors.reshape(self.ne, 6, -1)
        nodes = np.concatenate([np.zeros_like(free[:1]), free])
        u = (1 - x) * nodes[i, :3] + x * nodes[i + 1, :3]
        return u + .5 * length * (x*x - x) * (skew(TANGENT) @ (nodes[i, 3:] - nodes[i + 1, 3:]))

    def integrate(self, integrand, nd=6):
        moments = np.sum((self.w[:, None, None] * integrand).reshape(
            self.ne, -1, 2 * nd, 2 * nd), axis=1)
        ids = nd * np.arange(self.ne)[:, None] + np.arange(2 * nd)
        mesh_dof = nd * (self.ne + 1)
        row = np.broadcast_to(ids[:, :, None], moments.shape)
        col = np.broadcast_to(ids[:, None, :], moments.shape)
        assembled = sparse.coo_matrix((moments.ravel(), (row.ravel(), col.ravel())),
                                      shape=(mesh_dof, mesh_dof)).tocsc()
        return assembled[nd:, nd:]

    def tail(self, density):
        q = density.reshape(self.ne, -1)
        totals = (self.w * density).reshape(self.ne, -1).sum(axis=1)
        beyond = np.r_[np.cumsum(totals[::-1])[::-1][1:], 0.]
        return (beyond[:, None] + self.lengths[:, None] * (q @ self.tail_weights.T)).ravel()

    def equilibrium(self, omega, zone, change, derivatives):
        """Axial equilibrium including radial extension in the centrifugal body force."""
        c = self.c + change * self.cz[zone]
        compliance = np.linalg.solve(c, np.broadcast_to(AXIAL[:, None], (len(c), 6, 1)))[:, :, 0]
        ea = 1 / (compliance @ AXIAL)
        grad = self.ax_grad[:, :, None] * self.ax_grad[:, None, :]
        interp = self.ax_shape[:, :, None] * self.ax_shape[:, None, :]
        axial = self.integrate(ea[:, None, None] * grad -
                               (omega**2 * self.load_increment)[:, None, None] * interp, 1)
        forces = (self.w * omega**2 * self.body_load)[:, None] * self.ax_shape
        local = forces.reshape(self.ne, -1, 2).sum(axis=1)
        f = local[:, 1].copy()
        f[:-1] += local[1:, 0]
        lu = sla.splu(axial)
        u = np.r_[0., lu.solve(f)]

        def at_gauss(nodal):
            endpoints = np.repeat(np.stack((nodal[:-1], nodal[1:]), axis=1), len(self.gauss), axis=0)
            return np.sum(self.ax_shape * endpoints, axis=1)

        u_q = at_gauss(u)
        force = self.tail(omega**2 * (self.body_load + self.load_increment * u_q))
        tangent = self.integrate(force[:, None, None] * self.geo_q +
                                 (omega**2 * u_q)[:, None, None] * self.lever_q)
        diff = {}
        for name in derivatives:
            dea = ea**2 * np.einsum("ni,nij,nj->n", compliance, self.cz[name], compliance)
            dk = self.integrate(dea[:, None, None] * grad, 1)
            du_q = at_gauss(np.r_[0., lu.solve(-(dk @ u[1:]))])
            dforce = self.tail(omega**2 * self.load_increment * du_q)
            diff[name] = self.integrate(dforce[:, None, None] * self.geo_q +
                                        (omega**2 * du_q)[:, None, None] * self.lever_q)
        root_force = np.sum(self.w * omega**2 * (self.body_load + self.load_increment * u_q))
        return tangent, diff, dict(root_axial_N=float(root_force), tip_extension_m=float(u[-1]))

    def tangent(self, rpm, zone="target", change=0., derivatives=()):
        omega = rpm * np.pi / 30
        k = self.k + change * self.kz[zone]
        g = omega * self.g_unit
        if omega == 0:
            return k, g, {}, dict(root_axial_N=0., tip_extension_m=0.)
        geometric, diff, state = self.equilibrium(omega, zone, change, derivatives)
        return k + geometric + omega**2 * self.spin_unit, g, diff, state


@dataclass
class Spectrum:
    poles: np.ndarray
    vectors: np.ndarray

    @property
    def hz(self):
        return abs(self.poles) / (2 * np.pi)


def natural_modes(k, m, count=4):
    n = k.shape[0]
    if not 1 <= count <= n:
        raise ValueError("mode count must be in [1, number of free DOFs]")
    if count == n:
        vals, vec = linalg.eigh(sparse.csc_matrix(k).toarray(), sparse.csc_matrix(m).toarray())
    else:
        v0 = np.random.default_rng(42).normal(size=n)
        vals, vec = sla.eigsh(k, k=count, M=m, sigma=0, v0=v0, tol=2e-12)
    if np.any(vals <= 0):
        raise ValueError("nonpositive elastic frequency")
    order = np.argsort(vals)
    return Spectrum(1j * np.sqrt(vals[order]), vec[:, order])


def quadratic_modes(k, m, g, count=4, both=False):
    """Shift-invert real companion pencil; LU of K, without modal truncation."""
    k, m, g = (sparse.csc_matrix(a) for a in (k, m, g))
    n = k.shape[0]
    if not 1 <= count <= n:
        raise ValueError("mode count must be in [1, number of free DOFs]")
    if g.nnz == 0 or not np.any(g.data):
        spec = natural_modes(k, m, count)
        if both:
            return Spectrum(np.r_[spec.poles, spec.poles.conj()], np.c_[spec.vectors, spec.vectors])
        return spec
    if count == n:
        a = np.block([[np.zeros((n, n)), np.eye(n)], [-k.toarray(), -g.toarray()]])
        poles, vectors = linalg.eig(a, linalg.block_diag(np.eye(n), m.toarray()))
    else:
        lu = sla.splu(k)
        scale = 10.  # velocity state divided by this angular frequency (rad/s)

        def inverse(v):
            return np.r_[lu.solve(-(g @ v[:n] + scale * (m @ v[n:]))), v[:n] / scale]

        op = sla.LinearOperator((2*n, 2*n), matvec=inverse, dtype=float)
        v0 = np.random.default_rng(42).normal(size=2 * n)
        mu, vectors = sla.eigs(op, k=2 * count, which="LM", v0=v0, tol=2e-12)
        poles = 1 / mu
    indices = np.arange(len(poles)) if both else np.flatnonzero(poles.imag > 0)
    if not both and len(indices) != count:
        raise ValueError("expected stable oscillatory pole pairs")
    indices = indices[np.argsort(abs(poles[indices]))]
    vec = vectors[:n, indices]
    norm = np.sqrt(np.sum(vec.conj() * (m @ vec), axis=0).real)
    return Spectrum(poles[indices], vec / norm)


def sensitivity(spec, m, g, dk):
    """e = 2 d log |lambda| / dh for a simple conservative gyroscopic pole."""
    v, lam = spec.vectors, spec.poles
    num = np.sum(v.conj() * (dk @ v), axis=0)
    den = np.sum(v.conj() * (2 * (m @ v) * lam + g @ v), axis=0)
    return 2 * (-num / (lam * den)).real


def paired(base, perturbed, m):
    mac = abs(base.vectors.conj().T @ (m @ perturbed.vectors))**2
    rows, cols = linear_sum_assignment(-mac)
    if np.min(mac[rows, cols]) < .9:
        raise ValueError("ambiguous single-blade MAC")
    return perturbed.hz[cols], mac[rows, cols]


def two_sided(mesh, rpm, zone, amplitude, base):
    pairs = []
    for h in (-amplitude, amplitude):
        kh, gh, _, _ = mesh.tangent(rpm, zone, h)
        pairs.append(paired(base, quadratic_modes(kh, mesh.m, gh), mesh.m))
    return pairs


def evaluate(mesh, rpm):
    k, g, dk, state = mesh.tangent(rpm, derivatives=ZONES)
    base = quadratic_modes(k, mesh.m, g)
    nongyro = natural_modes(k, mesh.m) if rpm else base
    kz_only = {z: sensitivity(base, mesh.m, g, mesh.kz[z]) for z in ZONES}
    kv, mv, gv = k @ base.vectors, mesh.m @ base.vectors, g @ base.vectors
    lam = base.poles
    norm = lambda x: np.linalg.norm(x, axis=0)
    residual = norm(kv + lam * gv + lam**2 * mv) / (norm(kv) + abs(lam)*norm(gv) + abs(lam)**2*norm(mv))
    report = dict(rpm=rpm, healthy_Hz=base.hz.tolist(), no_gyro_Hz=nongyro.hz.tolist(),
                  gyro_delta_mHz=(1000 * (base.hz - nongyro.hz)).tolist(),
                  equilibrium=state, relative_QEP_residual=residual.tolist(), zones={})
    for z in ZONES:
        e = kz_only[z] + sensitivity(base, mesh.m, g, dk[z]) if rpm else kz_only[z]
        (fm, mac_m), (fp, mac_p) = two_sided(mesh, rpm, z, .01, base)
        fd = 2 * (fp - fm) / (.02 * base.hz)
        report["zones"][z] = dict(e=e.tolist(), e_FD=fd.tolist(),
                                  derivative_error_pct=(100 * abs(e - fd) / abs(fd)).tolist(),
                                  prestress_e=(e - kz_only[z]).tolist(),
                                  minus_mHz=(1000 * (fm - base.hz)).tolist(),
                                  plus_mHz=(1000 * (fp - base.hz)).tolist(),
                                  min_MAC=np.minimum(mac_m, mac_p).tolist())
    return report


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def archive_reference(root, order, mesh):
    folder = root / "single" / str(order)
    hashes = {}

    def load(case):
        path = folder / (case + ".sum.yaml")
        hashes[str(path.relative_to(root))] = digest(path)
        lines = path.read_text(encoding="utf-8").splitlines()
        matrices = []
        for key in ("K_BD", "M_BD"):
            pos = next(i for i, row in enumerate(lines) if row.startswith(key + ":"))
            rows = []
            for row in lines[pos + 1:]:
                if not row.lstrip().startswith("- ["):
                    break
                rows.append(np.fromstring(row.split("[")[1].split("]")[0], sep=","))
            matrix = np.stack(rows)[6:, 6:]
            if matrix.shape != (6 * order, 6 * order) or not np.allclose(matrix, matrix.T):
                raise ValueError(f"invalid fixed-root {key} in {path}")
            matrices.append(matrix)
        k, m = matrices
        vals, vec = linalg.eigh(k, m)
        return k, m, Spectrum(1j * np.sqrt(vals[:4]), vec[:, :4])

    _, m, healthy = load("healthy")
    gll = np.r_[np.polynomial.legendre.Legendre.basis(order).deriv().roots(), 1.]
    points = (1 + gll) * mesh.nodes[-1] / 2
    u = mesh.displacement_at(points, natural_modes(mesh.k, mesh.m)).reshape(-1, 4)
    v = healthy.vectors.reshape(order, 6, 4)[:, :3].reshape(-1, 4)
    cross_mac = abs((u / np.linalg.norm(u, axis=0)).T @ (v / np.linalg.norm(v, axis=0)))**2
    if not np.array_equal(linear_sum_assignment(-cross_mac)[1], np.arange(4)):
        raise ValueError("parked cross-model mode ranks differ")
    report = {}
    for z in ZONES:
        km, mm, minus = load(z + "-minus")
        kp, mp, plus = load(z + "-plus")
        if not np.array_equal(m, mm) or not np.array_equal(m, mp):
            raise ValueError("damage changed the archived mass matrix")
        fm, mmac = paired(healthy, minus, m)
        fp, pmac = paired(healthy, plus, m)
        e = np.diag(healthy.vectors.T @ ((kp - km) / .02) @ healthy.vectors) / abs(healthy.poles)**2
        report[z] = dict(e=e.tolist(), e_FD=(2 * (fp - fm) / (.02 * healthy.hz)).tolist(),
                         minus_mHz=(1000 * (fm - healthy.hz)).tolist(),
                         min_MAC=np.minimum(mmac, pmac).tolist())
    return dict(source="archived fixed-root K_BD and M_BD", order=order, input_sha256=hashes,
                healthy_Hz=healthy.hz.tolist(), cross_model_translation_MAC=cross_mac.tolist(), zones=report)


def compare_parked(model, native):
    f, ref = np.array(model["healthy_Hz"]), np.array(native["healthy_Hz"])
    freq_error = 100 * abs(f - ref) / ref
    result = dict(healthy_error_pct=freq_error.tolist(), frequency_pass=(freq_error < 1).tolist(), zones={})
    for zone in ZONES:
        a, b = model["zones"][zone], native["zones"][zone]
        shift = np.array(b["minus_mHz"])
        err = abs(a["minus_mHz"] - shift)
        pct = 100 * err / abs(shift)
        diff = np.array(a["derivative_error_pct"])
        result["zones"][zone] = dict(shift_error_mHz=err.tolist(), shift_error_pct=pct.tolist(),
                                     shift_pass=(pct < 10).tolist(), derivative_pass=(diff < 1).tolist(),
                                     e_error_pct=(100 * abs(np.array(a["e"]) - b["e"]) / abs(np.array(b["e"]))).tolist())
    return result


def convergence_curve(previous, current):
    result = {}
    for a, b in zip(previous, current):
        row = {}
        for key in ("healthy_Hz", "e", "minus_mHz"):
            def values(record):
                return np.array(record[key] if key == "healthy_Hz" else [record["zones"][z][key] for z in ZONES])
            coarse, fine = values(a), values(b)
            row[key] = float(np.max(100 * abs(coarse - fine) / abs(fine)))
        result[str(b["rpm"])] = row
    return result


def run_reference(args):
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="blade-beam-reference-") as tmp:
        root = Path(tmp)
        with zipfile.ZipFile(args.archive) as archive:
            for name in archive.namelist():
                if name.startswith(("inputs/", "single/")):
                    archive.extract(name, root)
        src = root / "inputs/single"
        geometry = src / "11/beam.dat"
        material = src / "material-healthy.dat"
        ed = root / "inputs/rotor/FarmInputs/NRELOffshrBsline5MW_Onshore_ElastoDyn_8mps.dat"
        ed_text = ed.read_text(encoding="utf-8")
        radius = float(re.search(r'^\s*(\S+)\s+HubRad\s', ed_text, re.M)[1])
        cone = float(re.search(r'^\s*(\S+)\s+PreCone\(1\)\s', ed_text, re.M)[1])
        blade = Blade.read(geometry, material)
        hashes = {str(p.relative_to(root)): digest(p) for p in (geometry, material, ed)}
        damage_stations = {}
        for z, (lo, hi) in ZONES.items():
            mask = (lo <= blade.stations) & (blade.stations <= hi)
            damage_stations[z] = blade.stations[mask].tolist()
            for kind, h in [("minus", -.01), ("plus", .01)]:
                path = src / f"material-{z}-{kind}.dat"
                native = Blade.read(geometry, path)
                hashes[str(path.relative_to(root))] = digest(path)
                np.testing.assert_array_equal(native.mass, blade.mass)
                np.testing.assert_array_equal(native.stations, blade.stations)
                np.testing.assert_allclose(native.stiffness, blade.stiffness * (1 + h * mask[:, None, None]),
                                           rtol=2e-15, atol=0)
        history, previous, consecutive = [], None, 0
        for sub in args.subdivisions:
            tic = time.perf_counter()
            mesh = BeamMesh(blade, sub, radius, cone)
            cases = [evaluate(mesh, rpm) for rpm in args.rpms]
            changes = convergence_curve(previous, cases) if previous is not None else {}
            summary = []
            for case in cases:
                summary.append(dict(rpm=case["rpm"], healthy_Hz=case["healthy_Hz"],
                                    zones={z: {k: case["zones"][z][k] for k in ("e", "minus_mHz")} for z in ZONES}))
            history.append(dict(subdivisions=sub, elements=mesh.ne, free_dof=mesh.ndof,
                                wall_seconds=time.perf_counter()-tic, values=summary, max_change_pct=changes))
            achieved = bool(changes) and max(max(v.values()) for v in changes.values()) < .1
            consecutive = consecutive + 1 if achieved else 0
            previous = cases
            if consecutive == 2:
                break
        for case in cases:
            rpm = case["rpm"]
            k, g, _, _ = mesh.tangent(rpm)
            base = quadratic_modes(k, mesh.m, g)
            for z, values in case["zones"].items():
                (fm, _), (fp, _) = two_sided(mesh, rpm, z, .001, base)
                fd = (fp - fm) / (.001 * base.hz)
                values["e_FD_0p1pct"] = fd.tolist()
                values["small_step_error_pct"] = (100 * abs(values["e"] - fd) / abs(fd)).tolist()
        parked = next(c for c in cases if c["rpm"] == 0)
        tic = time.perf_counter()
        references = {}
        if (root / "single" / str(args.native_order)).is_dir():
            references[f"archive-p{args.native_order}"] = archive_reference(root, args.native_order, mesh)
        if args.convergence_json.exists():
            fn = json.loads(args.convergence_json.read_text(encoding="utf-8"))
            recommended = fn.get("convergence", {}).get("recommended")
            grids = fn.get("grids", {})
            selected = [key for key, grid in grids.items() if grid["mesh"]["order"] == args.native_order
                        and grid["mesh"]["members"] == 1] if not references else []
            for key in dict.fromkeys([*selected, args.native_grid or recommended, recommended]):
                if not key:
                    continue
                grid = grids[key]
                references[key] = dict(source=str(args.convergence_json), sha256=digest(args.convergence_json),
                    recommended=key == recommended, mesh=grid["mesh"], healthy_Hz=grid["healthy_Hz"],
                    solver=fn["solver"], version=grid["solver_banner"], native_wall_seconds=grid["seconds"],
                    zones={z: {"e": v["e"], "e_FD": v["e_fd"], "minus_mHz": v["shift_mHz"]}
                           for z, v in grid["zones"].items()})
        elif args.native_grid:
            raise ValueError("requested grid needs the external native convergence evidence")
        if not any(r.get("order", r.get("mesh", {}).get("order")) == args.native_order for r in references.values()):
            raise ValueError("requested native order unavailable in archive or supplied convergence evidence")
        for ref in references.values():
            ref["comparison"] = compare_parked(parked, ref)
        native_comparison_seconds = time.perf_counter() - tic
    return dict(solver=sys.executable, implementation=str(Path(__file__).resolve()),
                implementation_sha256=digest(Path(__file__)),
                python=sys.version.split()[0], numpy=np.__version__, scipy=scipy.__version__,
                archive=str(args.archive), archive_sha256=digest(args.archive), input_sha256=hashes,
                native_archive_solver="/opt/anaconda3/envs/wfrl-mac/bin/beamdyn_driver",
                native_archive_version="BeamDyn v3.5.3 (archive description)", hub_radius_m=radius,
                cone_deg=cone, keypoints=len(blade.keypoints), material_stations=len(blade.stations),
                blade_length_m=mesh.nodes[-1], selected_stations=damage_stations, modes=["flap1","edge1","flap2","edge2"],
                convergence_pass=achieved, consecutive_converged_refinements=consecutive,
                convergence=history, results=cases, native_zero=references,
                native_comparison_seconds=native_comparison_seconds, wall_seconds=time.perf_counter()-started)


def plot_convergence(history, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import font_manager

    families = {font.name for font in font_manager.fontManager.ttflist}
    chinese = ["PingFang HK", "PingFang SC", "Heiti TC", "Noto Sans CJK SC", "Microsoft YaHei"]
    with plt.rc_context({"font.family": [f for f in chinese if f in families] + ["DejaVu Sans"]}):
        fig, ax = plt.subplots(figsize=(7.2, 3.6), layout="constrained")
        rows = [v for v in history if v["max_change_pct"]]
        elements = [v["elements"] for v in rows]
        for key, label, color, style in [
            ("healthy_Hz", "健康频率", "#205b8c", "o-"),
            ("e", "区段灵敏度", "#a04b18", "s--"),
            ("minus_mHz", "软化 1% 频移", "#09746b", "^:"),
        ]:
            values = [max(v[key] for v in row["max_change_pct"].values()) for row in rows]
            ax.plot(elements, values, style, color=color, label=label, mfc="white", lw=1.8)
        ax.axhline(.1, lw=1.1, ls="-.", color="#555555", label="0.1% 门槛")
        ax.set_xscale("log", base=2)
        ax.set_yscale("log")
        ax.set_xticks(elements, [str(e) for e in elements])
        ax.set(xlabel="加密后的单元数", ylabel="相邻网格最大相对变化（%）")
        ax.grid(axis="y", which="major", alpha=.25)
        ax.spines[["top", "right"]].set_visible(False)
        ax.legend(frameon=False, ncol=2)
        path.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(path, dpi=180)
        plt.close(fig)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--archive", type=Path, default=ARCHIVE)
    p.add_argument("--native-order", type=int, default=11)
    p.add_argument("--convergence-json", type=Path, default=EVIDENCE.parent / "modal-convergence/single.json")
    p.add_argument("--native-grid", help="additional grid key in the native convergence evidence")
    p.add_argument("--subdivisions", nargs="+", type=int, default=[1, 2, 4, 8, 16, 32])
    p.add_argument("--rpms", nargs="+", type=float, default=[0., 6.9, 9., 12.1])
    p.add_argument("--output", type=Path, default=EVIDENCE / "beam.json")
    p.add_argument("--plot", type=Path, help="save the h-refinement curve as a figure")
    args = p.parse_args()
    if 0 not in args.rpms or min(args.rpms) < 0 or not np.all(np.isfinite(args.rpms)):
        p.error("include the parked reference and finite, nonnegative speeds")
    if args.subdivisions[0] < 1 or any(np.diff(args.subdivisions) <= 0):
        p.error("subdivisions must increase")
    output = run_reference(args)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, indent=1, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    if args.plot:
        with tempfile.TemporaryDirectory(prefix="beam-figure-") as cfg:
            os.environ.setdefault("MPLCONFIGDIR", cfg)
            plot_convergence(output["convergence"], args.plot)
    print(f"{args.output}: {output['convergence'][-1]['elements']} elements, convergence={output['convergence_pass']}")


if __name__ == "__main__":
    main()
