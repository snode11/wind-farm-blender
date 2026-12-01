"""Re-evaluate the fixed rays over +/-15 degrees on saved moving-tower geometry."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import sys

import numpy as np

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.lidar._atomic_output import updated_files
from scripts.lidar.audit_prebend_baseline import metrics
from scripts.lidar.export_prebend_probe import probe_first_return
from wfrl.lidar.moving_tower import horizontal_clearance, tip_surface_clearance
from wfrl.lidar.physics import Calibration, read_surface, simplified_estimate, tip_reference


CENTROID = 'Tip section centroid to same-global-height horizontal section of solver triangulated moving tower; not whole-blade minimum'
CONTOUR = 'Terminal contour surface minimum to same-global-height moving tower section; not whole-blade minimum'


def _uses_contour(manifest):
    schema = manifest.get('schema')
    if schema == 'wfrl.farm-flex-review.v2':
        module, definition = 'ElastoDyn', CENTROID
    elif schema == 'wfrl.farm-flex-review.v3':
        module, definition = 'BeamDyn', CONTOUR
    else:
        raise ValueError(f'Unsupported moving-tower package schema: {schema}')
    if (manifest.get('structural_module', 'ElastoDyn') != module
            or manifest.get('clearance_definition') != definition):
        raise ValueError(f'{schema} requires {module} and clearance_definition: {definition}')
    return definition == CONTOUR


def _references(package, manifest, tid, offset, contour):
    if contour:
        name = 'reference-surfaces.npz'
        if name not in manifest['files']:
            raise ValueError(f'{tid}: v3 requires manifest-bound {name}')
        with np.load(package / name, allow_pickle=False) as refs:
            blades = [(blade, refs['triangles']) for blade in refs['blades']]
            return blades, refs['tower'], refs['tower_triangles']
    farm = Path(json.loads((package / 'source-run.json').read_bytes())['case_dir']) / 'FarmInputs'
    hashes = json.loads((package / 'source-surfaces.json').read_bytes())

    def reference(kind):
        key = f'vtk/Case.{tid}.{kind}Surface.00000.vtp'
        path = farm / key
        if hashlib.sha256(path.read_bytes()).hexdigest() != hashes[key]:
            raise ValueError(f'Source surface mismatch: {key}')
        points, triangles = read_surface(path)
        return points - offset, triangles

    tower, triangles = reference('Tower')
    return [reference(f'Blade{b}') for b in (1, 2, 3)], tower, triangles


def _match_source(tid, row, original):
    label = f"{tid} at {row['time_s']} s blade {row['blade_id']}"

    def check_number(key, actual, saved):
        if actual is None or saved is None:
            match = actual is saved
        else:
            # Farm exports bound the blade and support section fits to 2 mm.
            match = math.isclose(actual, saved, rel_tol=0, abs_tol=.002)
        if not match:
            raise ValueError(f'{label}: source {key}={saved} differs from reconstructed {actual}')

    if original['expected'] != row['expected'] or original['passage_id'] != row['passage_id']:
        raise ValueError(f'{label}: source expectation or passage differs')
    if 'angle_deg' in original and not math.isclose(original['angle_deg'], row['angle_deg'],
                                                    abs_tol=.001, rel_tol=0):
        raise ValueError(f'{label}: source angle differs from geometry')
    check_number('truth_m', row['truth_m'], original['truth_m'])
    if 'center_truth_m' in original:
        check_number('center_truth_m', row['center_truth_m'], original['center_truth_m'])
    for name, beam in row['beams'].items():
        saved = original['beams'][name]
        if saved['valid'] != beam['valid']:
            raise ValueError(f'{label}: source {name} validity differs')
        for key in ('slant_range_m', 'estimate_m', 'error_m'):
            check_number(f'{name}.{key}', beam[key], saved[key])


def audit(package, output):
    package, output = Path(package), Path(output)
    manifest = json.loads((package / 'manifest.json').read_bytes())
    for name, digest in manifest['files'].items():
        if hashlib.sha256((package / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f'Package hash mismatch: {name}')
    contour = _uses_contour(manifest)
    narrow_deg = manifest.get('measurement_window_deg', 3.)
    if not 0 < narrow_deg <= 15.:
        raise ValueError('Source measurement window must lie inside the 15 degree audit window')
    data = json.loads((package / 'data.json').read_bytes())
    with np.load(package / 'geometry.npz', allow_pickle=False) as geometry:
        times, transforms, poses = geometry['times'], geometry['transforms'], geometry['poses']
    with np.load(package / 'tower-motion.npz', allow_pickle=False) as support:
        if not np.array_equal(support['times'], times):
            raise ValueError('Moving-tower and blade geometry times differ')
        towers, nacelles, heights = support['transforms'], support['nacelle'], support['heights']
    calibration = Calibration()
    result, all_rows = {}, {}
    for k, tid in enumerate(manifest['turbine_ids']):
        offset = np.array(manifest['layout_m'][k])
        refs, twref, twtri = _references(package, manifest, tid, offset, contour)
        rings = np.array([np.flatnonzero(twref[:, 2] == h) for h in heights])
        motion = data[tid]['motion']
        if not np.array_equal([r['time_s'] for r in motion], times):
            raise ValueError(f'{tid}: source motion and geometry times differ')
        source_angles = [[r['yaw_deg'], r['azimuth_deg']] for r in motion]
        if not np.allclose(source_angles, poses[:, k, :2], atol=.001, rtol=0):
            raise ValueError(f'{tid}: source motion and geometry angles differ')
        recorded = {}
        for original in data[tid]['measurements']:
            key = (original['time_s'], original['blade_id'])
            if key in recorded:
                raise ValueError(f'{tid}: duplicate source measurement at {key}')
            recorded[key] = original
        rows, old = [], []
        for i, (t, pose) in enumerate(zip(times, motion)):
            azimuth = pose['azimuth_deg']
            angles = (azimuth + np.arange(3)*120) % 360 - 180
            chosen = np.flatnonzero(np.abs(angles) <= 15)
            if not len(chosen):
                continue
            surfaces = []
            for b, (ref, tri) in enumerate(refs):
                tr = transforms[i, k, b]
                pts = np.einsum('sij,snj->sni', tr[..., :3], ref.reshape(19,-1,3)) + tr[..., 3][:, None]
                surfaces.append((pts.reshape(-1,3), tri))
            tr = towers[i, k]
            tw = twref.copy()
            tw[rings] = np.einsum('sij,snj->sni', tr[..., :3], twref[rings]) + tr[..., 3][:, None]
            n = nacelles[i, k]
            nr = n[:, :3]
            origin = nr @ calibration.origin_m + n[:, 3]
            for b in chosen:
                tip = tip_reference(surfaces[b][0], 19)
                center_truth, wall = horizontal_clearance(tip, tw, twtri)
                truth = center_truth
                if contour:
                    truth, tip, wall = tip_surface_clearance(surfaces[b][0], tw, twtri)
                row = dict(time_s=float(t), blade_id=int(b+1), angle_deg=float(angles[b]), expected=True,
                           passage_id=f'b{b+1}-p{round((azimuth+b*120-180)/360)}',
                           truth_m=truth, center_truth_m=center_truth, truth_tip_point_m=(tip+offset).tolist(),
                           truth_wall_point_m=(wall+offset).tolist(), yaw_deg=pose['yaw_deg'],
                           tower_top_displacement_m=float(np.linalg.norm(nr@[0,0,87.6]+n[:,3]-[0,0,87.6])), beams={})
                for j, local_direction in enumerate(calibration.directions()):
                    distance, point, reason = probe_first_return(origin, nr @ local_direction, b+1, surfaces,
                                                                 tw, twtri, calibration)
                    valid = reason == 'valid'
                    estimate = simplified_estimate(distance, valid, calibration.angles_deg[j],
                                                   calibration.y_lidar_m, calibration.r_tip_m)
                    row['beams'][f'B{j+1}'] = dict(valid=valid, reason=reason, slant_range_m=distance,
                        estimate_m=estimate, error_m=estimate-truth if valid else None,
                        hit_point_m=(point+offset).tolist() if point is not None else None)
                if abs(angles[b]) <= narrow_deg:
                    key = (float(t), int(b+1))
                    if key not in recorded:
                        raise ValueError(f'{tid}: missing source measurement at {key}')
                    original = recorded.pop(key)
                    _match_source(tid, row, original)
                    row.update(original)
                    old.append(row)
                rows.append(row)
        if recorded:
            raise ValueError(f'{tid}: source measurement outside the reconstructed narrow window: {next(iter(recorded))}')
        old_hits = {r['passage_id'] for r in old if r['beams']['B2']['valid']}
        wide_hits = {r['passage_id'] for r in rows if r['beams']['B2']['valid']}
        lows = [min((r for r in rows if r['passage_id'] == p), key=lambda r:r['truth_m'])
                for p in sorted({r['passage_id'] for r in rows})]
        result[tid] = dict(old_window=metrics(old), extended_window=metrics(rows),
            extra_passages_with_hit=sorted(wide_hits-old_hits),
            by_blade={str(b):metrics([r for r in rows if r['blade_id']==b]) for b in (1,2,3)},
            lowest_truth_frames=[dict(time_s=r['time_s'], blade_id=r['blade_id'], truth_m=r['truth_m'],
                angle_deg=r['angle_deg'], in_old_window=abs(r['angle_deg'])<=narrow_deg,
                B2_valid=r['beams']['B2']['valid']) for r in lows])
        all_rows[tid] = rows
        print(tid, result[tid]['old_window'], result[tid]['extended_window'], flush=True)
    with updated_files(output) as staged:
        (staged/'window-summary.json').write_text(json.dumps(result,indent=2,allow_nan=False), encoding='utf-8')
        (staged/'window-rows.json').write_text(json.dumps(all_rows,separators=(',',':'),allow_nan=False), encoding='utf-8')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('package', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    audit(args.package, args.output)
