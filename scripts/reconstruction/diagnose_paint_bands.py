"""T1Down paint geometry diagnostics at fixed a03 states. No state fitting."""
import csv
from dataclasses import dataclass
import json
from pathlib import Path
import sys

import cv2
import numpy as np
from scipy.optimize import minimize_scalar

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'blade_recon'))
sys.path.insert(0, str(ROOT / 'blender_frontend/wfrl_blender'))
from atomic_json import write_json
from camera import Camera
from model import Rotor, STATE_NAMES, TurbineConfig
from paint_bands import extract_paint_bands, NOMINAL_M, UNKNOWN, PaintBands

SOURCE = ROOT / 'outputs/mappo-two-camera-13state-20261225-a03'
OUT = ROOT / 'outputs/paint-bands-20261227-a01'
OVERLAYS = (6, 8, 23, 349)
PARAMS = ('psi_deg', 'pitch_deg', 'flap_m', 'edge_m', 'flap2_m')


@dataclass
class Sample:
    frame: int
    blade: int
    cam: Camera
    state: np.ndarray
    edges: PaintBands
    mask_path: Path
    rgb_path: Path

    def project(self, rotor, state):
        v, _ = rotor.blade(*state)
        return self.cam.to_cam(v) @ self.cam.K.T


def read_image(path, mode):
    im = cv2.imread(str(path), mode)
    if im is None:
        raise ValueError(f'unreadable image {path}')
    return im


def observations():
    root = SOURCE / 'input'
    bundle = json.loads((root / 'input_bundle.json').read_text(encoding='utf-8'))
    recon = json.loads((SOURCE / 'reconstruction/recon.json').read_text(encoding='utf-8'))
    if (bundle['turbine'] != recon['turbine'] or recon['state_names'] != STATE_NAMES
            or bundle['extrinsic_from_frame'] != 'model' or bundle['color_order'] != 'RGB'
            or bundle['pixel_coordinates'] != 'original_image_pixel_centers' or bundle.get('annotations')):
        raise ValueError('unexpected a03 input contract')
    rotor = Rotor(TurbineConfig.from_dict(bundle['turbine']))
    samples, counts = [], []
    for i, (frame, row) in enumerate(zip(bundle['frames'], recon['frames'], strict=True)):
        if frame['frame'] != i or row['frame'] != i or abs(frame['t']-row['t']) > 1e-9:
            raise ValueError('frame/time mismatch')
        c, = [c for c in frame['cameras'] if c['name'] == 'T1Down']
        cam = Camera(c['name'], c['W'], c['H'], c['K'], c['T_cv_from_model'])
        rgb, mask = root / c['rgb'], root / c['mask']
        if rgb != root / f'T1Down/{i:06}.png' or mask != root / f'masks/T1Down/{i:06}.png':
            raise ValueError('unexpected T1Down image path')
        image = read_image(rgb, cv2.IMREAD_COLOR)
        if image.shape[:2] != (cam.H, cam.W):
            raise ValueError('calibration size mismatch')
        e = extract_paint_bands(image[:, :, ::-1], read_image(mask, cv2.IMREAD_GRAYSCALE))
        counts.append([int((e.boundary == k).sum()) for k in (UNKNOWN, 1, 2, 3, 4, 5, 6)])
        if not len(e.point):
            continue
        state = np.asarray(row['state'], float)
        uv, _ = cam.project(rotor.tips(state))
        # A tip association selects the blade only. It never labels a stripe.
        candidates = np.flatnonzero(np.linalg.norm(uv-np.median(e.point, axis=0), axis=1) < 100)
        if len(candidates) != 1:
            raise ValueError(f'nonunique projected tip at frame {i}')
        b = int(candidates[0])
        local = state[[0, 1+b, 4+b, 7+b, 10+b]]
        local[0] += 120*b
        samples.append(Sample(i, b, cam, local, e, mask, rgb))
    return rotor, samples, np.array(counts)


def xy(p):
    return p[..., :2] / p[..., 2:]


def section(vertices, radii, distance):
    """Homogeneous points on ring edges and triangle diagonals in face order."""
    radius = radii[-1] - distance
    j = np.clip(np.searchsorted(radii, radius)-1, 0, len(radii)-2)
    t = (radius-radii[j]) / (radii[j+1]-radii[j])
    a, d = vertices[..., j, :, :], vertices[..., j+1, :, :]
    c = np.roll(d, -1, axis=-2)
    return np.stack([(1-t)*a+t*d, (1-t)*a+t*c], axis=-2).reshape(*a.shape[:-2], -1, 3)


def curve(vertices, radii, distance):
    p = section(vertices, radii, distance)
    # A front triangle has negative projected winding in the CV frame.
    uv = xy(p)
    tangent = np.roll(uv, -1, axis=-2)-uv
    ds = xy(section(vertices, radii, distance+1e-5))-uv
    front = tangent[..., 0]*ds[..., 1] - tangent[..., 1]*ds[..., 0] > 0
    return uv, tangent, front


def correspond(vertices, radii, distance, index, points):
    """Nearest front segment, clamped foot and signed curve-normal residual."""
    uv, t, front = curve(vertices, radii, distance)
    norm2 = (t*t).sum(-1)
    delta = points[:, None] - uv[index]
    u = np.clip((delta*t[index]).sum(-1) / np.maximum(norm2[index], 1e-15), 0, 1)
    rem = delta - u[..., None]*t[index]
    score = np.where((front & (norm2 > 1e-12))[index], (rem*rem).sum(-1), np.inf)
    if not np.isfinite(score.min(1)).all():
        raise ValueError('no front-facing section segment')
    seg = score.argmin(1)
    key = np.arange(len(points)), seg
    unit = t[index, seg] / np.sqrt(norm2[index, seg, None])
    normal = np.column_stack((-unit[:, 1], unit[:, 0]))
    return (rem[key]*normal).sum(1), seg, u[key], normal


def stats(values):
    return dict(mean=float(np.mean(values)), rms=float(np.sqrt(np.mean(values**2))),
                median_abs=float(np.median(abs(values))), p95_abs=float(np.percentile(abs(values), 95)))


def fit_bands(rotor, samples, vertices):
    radii = rotor.tpl.r
    results, bindings = [], [[] for _ in samples]
    for k, nominal in enumerate(NOMINAL_M, 1):
        ids = [np.flatnonzero(s.edges.boundary == k) for s in samples]
        used = [i for i, ix in enumerate(ids) if len(ix)]
        if not used:
            results.append(dict(boundary=k, nominal_m=nominal, frames=0, pairs=0, fitted_m=None))
            continue
        by_frame = {(samples[i].frame, samples[i].blade) for i in used}
        pairs = sum((f+1, b) in by_frame for f, b in by_frame)
        points = np.concatenate([s.edges.point[ix] for s, ix in zip(samples, ids)])
        index = np.repeat(np.arange(len(samples)), list(map(len, ids)))

        def match(d):
            return correspond(vertices, radii, d, index, points)

        def objective(d):
            return np.mean(np.hypot(1., match(d)[0]) - 1.)

        # Common physical coordinate across all blades and frames. A coarse
        # search guards against local minima at changes of the closest face.
        grid = np.linspace(0, 6, 31)
        best = int(np.argmin([objective(d) for d in grid]))
        lo, hi = grid[max(0, best-1)], grid[min(len(grid)-1, best+1)]
        fit = minimize_scalar(objective, bounds=(lo, hi), method='bounded')
        if not fit.success:
            raise RuntimeError(f'failed span fit for boundary {k}')
        d = float(min((fit.x, lo, hi, nominal), key=objective))
        raw = match(nominal)[0]
        residual, seg, u, normal = match(d)
        results.append(dict(boundary=k, nominal_m=nominal, frames=len(used), pairs=pairs,
                            points=len(points), fitted_m=d, offset_m=d-nominal,
                            nominal_px=stats(raw), corrected_px=stats(residual),
                            single_frame=len(used) == 1))
        for i in used:
            m = index == i
            bindings[i].append((k, ids[i], d, raw[m], residual[m], seg[m], u[m], normal[m]))
    return results, bindings


def contour_rows(s, faces, p, dp):
    """Mask-supported projected front-mesh perimeter, sampled about once per pixel."""
    v = p.reshape(-1, 3)
    tri = v[faces]
    front = (tri[..., 2] > .05).all(1) & (np.linalg.det(tri) < 0)
    f = faces[front]
    edges = np.stack((f, np.roll(f, -1, axis=1)), axis=-1).reshape(-1, 2)
    _, ix, n = np.unique(np.sort(edges, axis=1), axis=0, return_index=True, return_counts=True)
    a, b = edges[ix[n == 1]].T
    uv = xy(v)
    box = np.array([s.cam.W-1, s.cam.H-1])
    ok = ((np.minimum(uv[a], uv[b]) <= box) & (np.maximum(uv[a], uv[b]) >= 0)).all(1)
    a, b = a[ok], b[ok]
    t = uv[b]-uv[a]
    length = np.linalg.norm(t, axis=1)
    n = np.rint(length).astype(int)
    ix = np.repeat(np.arange(len(a)), n)
    u = ((np.arange(len(ix)) - (np.cumsum(n)-n)[ix] + .5) / n[ix])[:, None]
    normal = np.column_stack((-t[ix, 1], t[ix, 0])) / length[ix, None]
    q = uv[a[ix]] + u*t[ix]
    inner, outer = np.rint(q-3*normal).astype(int), np.rint(q+3*normal).astype(int)
    keep = np.flatnonzero(((q >= 4) & (q <= box-4)).all(1))
    mask = read_image(s.mask_path, cv2.IMREAD_GRAYSCALE)
    keep = keep[(mask[tuple(inner[keep, ::-1].T)] > 0) & (mask[tuple(outer[keep, ::-1].T)] == 0)]
    vel = velocity(v, dp.reshape(len(PARAMS), -1, 3))
    dv = (1-u)*vel[:, a[ix]] + u*vel[:, b[ix]]
    return (dv[:, keep]*normal[keep]).sum(-1).T


def velocity(p, dp):
    """Differential of perspective division for homogeneous image coordinates."""
    return (dp[..., :2] - xy(p)*dp[..., 2:]) / p[..., 2:]


def band_rows(radii, p, dp, binding):
    k, ids, d, raw, residual, j, u, normal = binding
    q = section(p, radii, d)
    h = 1e-5
    span = (section(p, radii, d+h)-q)/h
    vel = velocity(q, np.concatenate([section(dp, radii, d), span[None]]))
    dv = (1-u[:, None])*vel[:, j] + u[:, None]*vel[:, (j+1) % len(q)]
    return (dv*normal).sum(-1).T


def profiled(j):
    """Information left after projecting out all other columns, including azimuth."""
    return np.array([np.sum((j[:, k] - other @ np.linalg.lstsq(other, j[:, k], rcond=1e-9)[0])**2)
                     for k in range(1, 5) for other in [np.delete(j, k, axis=1)]])


def information(rotor, samples, vertices, bindings):
    faces = rotor.tpl.faces()
    rows = []
    for s, p, obs in zip(samples, vertices, bindings):
        if not obs:
            continue
        steps = np.array([1e-4, 1e-4, 1e-5, 1e-5, 1e-5])
        dp = np.stack([(s.project(rotor, s.state+delta)-s.project(rotor, s.state-delta))/(2*h)
                       for delta, h in zip(np.diag(steps), steps)])
        contour = contour_rows(s, faces, p, dp)
        blocks = [band_rows(rotor.tpl.r, p, dp, x) for x in obs]
        paint = np.vstack(blocks)[:, :5]
        combined = np.vstack([contour, paint])
        # Freeing one span per frame and boundary gives a conservative comparison.
        loose = np.pad(combined, ((0, 0), (0, len(obs))))
        start = len(contour)
        for j, block in enumerate(blocks):
            loose[start:start+len(block), 5+j] = block[:, 5]
            start += len(block)
        row = dict(frame=s.frame, blade=s.blade, contour_samples=len(contour), paint_samples=len(paint))
        for name, mat in [('contour', contour), ('paint', paint), ('combined', combined), ('free_span', loose)]:
            for param, diag, info in zip(PARAMS[1:], (mat[:, 1:5]**2).sum(0), profiled(mat)):
                row[f'{name}_{param}_diag'] = float(diag)
                row[f'{name}_{param}_profiled'] = float(info)
        rows.append(row)
    with (OUT / 'information.csv').open('w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    sums = {k: sum(r[k] for r in rows) for k in list(rows[0])[2:]}
    gains = {}
    for param in PARAMS[1:]:
        baseline = sums[f'contour_{param}_profiled']
        gains[param] = {kind: sums[f'{kind}_{param}_profiled']/baseline if baseline else None
                        for kind in ('combined', 'free_span')}
    return dict(frames=len(rows), sums=sums, profiled_ratio_to_contour=gains)


def overlay(s, p, radii, results):
    """Magnified crop with the nearest-pixel sampling grid centred on integer xy."""
    image = read_image(s.rgb_path, cv2.IMREAD_COLOR)
    x, y = np.rint(np.median(s.edges.point, axis=0)).astype(int)
    x0, y0 = np.clip([x-65, y-39], 0, [s.cam.W-130, s.cam.H-78])
    scale = 9
    crop = cv2.resize(image[y0:y0+78, x0:x0+130], None, fx=scale, fy=scale,
                      interpolation=cv2.INTER_NEAREST)
    canvas = cv2.copyMakeBorder(crop, 78, 0, 0, 0, cv2.BORDER_CONSTANT, value=(28, 26, 24))

    def screen(q):
        return np.rint((q-[x0, y0]+.5)*scale - .5 + [0, 78]).astype(np.int32)

    def title(text, at, color):
        cv2.putText(canvas, text, at, cv2.FONT_HERSHEY_SIMPLEX, .64, color, 1, cv2.LINE_AA)

    cyan, yellow, green, magenta = (255, 220, 50), (0, 215, 255), (80, 255, 85), (220, 80, 255)
    title(f'T1Down  /  frame {s.frame:03}  /  blade {s.blade} (0-based)  /  crop ({x0}, {y0})  /  9x',
          (18, 28), (245, 245, 245))
    for i, (text, color) in enumerate([('Nominal 1-6', cyan), ('Shared fit 2-6', yellow),
                                        ('Observed + normal', green), ('Unknown ID', magenta)]):
        title(text, (18+275*i, 61), color)
    for row in results:
        for field, color in [('nominal_m', cyan), ('fitted_m', yellow)]:
            if field == 'fitted_m' and (row['fitted_m'] is None or row['single_frame']):
                continue
            uv, t, front = curve(p, radii, row[field])
            for a, b in zip(uv[front], (uv+t)[front]):
                cv2.line(canvas, screen(a), screen(b), color, 1, cv2.LINE_AA)
            if field == 'nominal_m':
                left = min(screen(uv[front]), key=lambda q: q[0])
                title(str(row['boundary']), tuple(left+[-18, 5]), color)
    for i, (q, n, k) in enumerate(zip(s.edges.point, s.edges.normal, s.edges.boundary)):
        color = green if k != UNKNOWN else magenta
        cv2.circle(canvas, screen(q), 2, color, -1, cv2.LINE_AA)
        if i % 5 == 0:
            cv2.line(canvas, screen(q), screen(q+n), color, 1, cv2.LINE_AA)
    if not cv2.imwrite(str(OUT / f'overlay_{s.frame:06}.png'), canvas):
        raise OSError('overlay write failed')


def save_points(samples, bindings):
    common = []
    with (OUT / 'points.csv').open('w', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow(['frame', 'blade', 'boundary', 'x', 'y', 'nx', 'ny', 'nominal_px', 'corrected_px'])
        for s, obs in zip(samples, bindings):
            distances = np.full((len(s.edges.point), 2), None, object)
            medians = []
            for k, ix, d, raw, residual, *_ in obs:
                distances[ix, 0], distances[ix, 1] = raw, residual
                if k > 1:
                    medians.append(np.median(residual))
            if len(medians) == 5:
                common.append(medians)
            for k, q, n, r in zip(s.edges.boundary, s.edges.point, s.edges.normal, distances):
                writer.writerow([s.frame, s.blade, k, *q, *n, *r])
    common = np.array(common)
    return dict(frames=len(common), boundaries=[2, 3, 4, 5, 6],
                same_sign_frames=int(((common > 0).all(1) | (common < 0).all(1)).sum()),
                median_residual_correlations=np.corrcoef(common.T).tolist())


def main():
    cv2.setNumThreads(1)
    rotor, samples, counts = observations()
    vertices = np.stack([s.project(rotor, s.state) for s in samples])
    results, bindings = fit_bands(rotor, samples, vertices)
    OUT.mkdir(parents=True, exist_ok=True)
    with (OUT / 'frames.csv').open('w', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow(['frame', 'blade', 'unknown', 'b1', 'b2', 'b3', 'b4', 'b5', 'b6'])
        blades = {s.frame: s.blade for s in samples}
        for i, row in enumerate(counts):
            writer.writerow([i, blades.get(i, ''), *row])
    for i in OVERLAYS:
        j, = [j for j, s in enumerate(samples) if s.frame == i]
        overlay(samples[j], vertices[j], rotor.tpl.r, results)
    result = dict(
        source=str(SOURCE.relative_to(ROOT)), camera='T1Down', frames=len(counts),
        unknown_frames=int((counts[:, 0] > 0).sum()), unknown_points=int(counts[:, 0].sum()),
        boundaries=results, coherence=save_points(samples, bindings),
        information=information(rotor, samples, vertices, bindings),
        method=[
            'Only input/input_bundle.json, declared T1Down RGB and masks, and reconstruction/recon.json.',
            'Pixel centres, x right, y down. Point normals point into red. Unknown ID -1 never enters fits.',
            'Valid = at least one labelled point. Pairs require adjacent frame IDs and identical blade (0-based).',
            'Blade association requires one projected tip within 100 px of the point median. No pose-based ID assignment.',
            'Distances in metres from the outermost undeformed a03 template radius towards root.',
            'Front-facing triangle intersections, nearest finite segment, observed minus projected along inward curve normal in px.',
            'One independent span per boundary across all frames and blades, soft L1 at 1 px, search 0..6 m. Reproject for corrected residuals.',
            'Fits use the same data as the residuals. They combine geometry, state and image effects. No ordering prior.',
            'Information sums matched-frame squared normal Jacobians at a03, unit pixel variance, no priors. One paint sample per supported column per edge.',
            'Contour = front mesh perimeter sampled about every pixel with mask support at +/-3 px. Both use frozen local correspondences.',
            'diag holds other states fixed. profiled projects out azimuth and the other three local states separately per frame.',
            'combined treats fitted spans as fixed. free_span also projects out one independent span per observed boundary per frame.',
            'Information units are inverse degree squared for pitch and inverse metre squared for modes. Correlated samples can overstate gains.',
        ])
    result['order_conflicts'] = [
        [a['boundary'], b['boundary']] for a, b in zip(results, results[1:])
        if None not in (a['fitted_m'], b['fitted_m']) and a['fitted_m'] >= b['fitted_m']]
    result['interpretation_a03'] = {
        'conclusion': '需先确认真实边界位置',
        'basis': [
            '局部图像信息量显示色带有补充轮廓的潜力。拟合位置视为已知时，信息量偏乐观。',
            '单帧边界无法验证跨帧稳定性。独立拟合的顺序冲突见 order_conflicts，不能当作物理标定。',
            '扣除全程固定展向偏差后，多条边界仍存在同向残差。仅凭 a03 无法分离网格上色、外形与状态误差。',
        ],
    }
    write_json(OUT / 'summary.json', result)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
