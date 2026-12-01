"""Host checks of fixed-ray prebend export, replay and audit contracts."""
import hashlib
import importlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from scripts.lidar import audit_measurement_window, audit_prebend_package, export_prebend_probe
from scripts.lidar import package_prebend_probe, validate_tower_package
from test_dual_beam_validation_source import synthetic_run, write_surface
from wfrl.lidar.physics import Calibration
from wfrl_blender.farm_flex import read_package


ROOT = Path(__file__).resolve().parents[2]
SAVED = ROOT / 'results/prebend-20260918'
CONTOUR = 'Terminal contour surface minimum to same-global-height moving tower section; not whole-blade minimum'
CENTROID = 'Tip section centroid to same-global-height horizontal section of solver triangulated moving tower; not whole-blade minimum'
IDENTITY = np.column_stack((np.eye(3), np.zeros(3)))
BUDGET = dict(E95_m=1., Emax_m=2., Vmin_sample_fraction=.1, Vmin_passage_fraction=.5)


def write_json(path, value):
    path.write_text(json.dumps(value), encoding='utf-8')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_probe_export_records_first_return_reason(synthetic_run):
    run, reference, output = synthetic_run
    for path in (reference / 'FarmInputs/vtk').glob('*.vtp'):
        for frame in range(3):
            target = path.name.replace('.0.vtp', f'.{frame:05d}.vtp')
            shutil.copyfile(path, run / 'FarmInputs/vtk' / target)
    scalar_file = run / 'FarmInputs/FFTest_WT1.out'
    lines = scalar_file.read_text().splitlines()
    records = []
    for line in lines[3::2]:
        fields = line.split()
        fields[2] = '60'
        records.append(' '.join(fields))
    scalar_file.write_text('\n'.join(lines[:3] + records) + '\n')
    export_prebend_probe.export(run, reference, output)
    rows = json.loads((output / 'measurements.json').read_bytes())
    assert len(rows) == 3
    for row in rows:
        for beam in row['beams'].values():
            assert beam['valid'] is False and beam['hit_point_m'][2] == pytest.approx(0.)
            assert beam['reason'] == 'ground'
            assert beam['estimate_m'] is None and beam['error_m'] is None


@pytest.mark.parametrize('target, other, wall, upward, reason', [
    (3., None, None, False, 'valid'), (None, 3., None, False, 'other_blade'),
    (None, None, 4., False, 'tower'), (None, None, None, False, 'ground'),
    (8., None, None, False, 'out_of_range'), (None, None, None, True, 'no_return')])
def test_probe_first_return_distinguishes_invalid_causes(target, other, wall, upward, reason):
    def surface(z):
        points = np.array([[-1., -1., 0.], [1., -1., 0.], [0., 1., 0.]])
        return points + ([20., 0., 0.] if z is None else [0., 0., z]), np.array([[0, 1, 2]])
    blades = [surface(target), surface(other), surface(None)]
    distance, point, actual_reason = export_prebend_probe.probe_first_return(
        np.array([0., 0., 10.]), np.array([0., 0., 1. if upward else -1.]),
        1, blades, *surface(wall), Calibration())
    assert actual_reason == reason
    assert (distance is None) == (reason == 'no_return')
    assert (point is None) == (reason == 'no_return')


def test_saved_legacy_probe_packages_for_official_reader(tmp_path):
    source = SAVED / 'C-interface-rays'
    original = json.loads((source / 'measurements.json').read_bytes())
    invalid = {(r['time_s'], r['blade_id'], key): beam for r in original if abs(r['angle_deg']) <= 3
               for key, beam in r['beams'].items() if not beam['valid']}
    assert invalid and all('reason' not in beam and abs(beam['hit_point_m'][2]) < 1e-8
                           for beam in invalid.values())
    output = tmp_path / 'package'
    package_prebend_probe.package(source, output)
    manifest, times, _, _, readers = read_package(output)
    assert manifest['turbine_ids'] == ['T1'] and times.size == 241 and set(readers) == {'T1'}
    data = json.loads((output / 'data.json').read_bytes())['T1']['measurements']
    actual = {(r['time_s'], r['blade_id'], key): beam['reason'] for r in data
              for key, beam in r['beams'].items() if not beam['valid']}
    assert actual == dict.fromkeys(invalid, 'ground')


@pytest.mark.parametrize('damage,match', [
    ('contradictory_hit', r'1\.075.*B1'), ('unsupported_reference', 'BeamDyn reference')])
def test_prebend_packager_rejects_unreconciled_or_unreadable_output(tmp_path, damage, match):
    source = tmp_path / 'probe'
    shutil.copytree(SAVED / 'C-interface-rays', source)
    manifest = json.loads((source / 'manifest.json').read_bytes())
    rows = json.loads((source / 'measurements.json').read_bytes())
    if damage == 'contradictory_hit':
        row = next(r for r in rows if r['time_s'] == 1.075)
        row['beams']['B1']['hit_point_m'][2] = 10.
        rows = [row]
    else:
        manifest['reference_curve'][0][0] = 10.
        rows = []
    write_json(source / 'measurements.json', rows)
    manifest['files']['measurements.json'] = digest(source / 'measurements.json')
    write_json(source / 'manifest.json', manifest)
    output = tmp_path / 'package'
    with pytest.raises(ValueError, match=match):
        package_prebend_probe.package(source, output)
    assert not output.exists()


def test_tower_validation_uses_beamdyn_root_and_unloaded_tip(tmp_path):
    package = tmp_path / 'package'
    shutil.copytree(SAVED / 'short-replay-surface', package)
    data = json.loads((package / 'data.json').read_bytes())
    for row in data['T1']['measurements']:
        for beam in row['beams'].values():
            if not beam['valid']:
                assert abs(beam['hit_point_m'][2]) < 1e-8
                beam['reason'] = 'ground'
    write_json(package / 'data.json', data)
    manifest = json.loads((package / 'manifest.json').read_bytes())
    manifest['files']['data.json'] = digest(package / 'data.json')
    write_json(package / 'manifest.json', manifest)
    _, times, _, _, _ = read_package(package)
    output = tmp_path / 'tower.json'
    validate_tower_package.validate(package, output)
    result = json.loads(output.read_bytes())
    assert result['saved_tips'] == len(times) * 3
    assert len(result['max_error_m']) == 3 and max(result['max_error_m']) <= .0002


def window_source(folder, version):
    """Two saved poses of a terminal contour centred on the B2 ray."""
    package = folder / 'source'
    package.mkdir()
    farm = folder / 'case/FarmInputs'
    cal = Calibration()
    direction = cal.directions()[1]
    distance = (27. - cal.origin_m[2]) / direction[2]
    centre = np.asarray(cal.origin_m) + direction * distance
    ring = centre + np.array([[-1., -.5, 0.], [1., -.5, 0.], [1., .5, 0.], [-1., .5, 0.]])
    sections = np.array([ring + [0., 0., z] for z in np.linspace(45., 0., 19)])
    blades = np.array([(sections + [0., y, 0.]).reshape(-1, 3) for y in (0., 20., -20.)])
    tri = np.array([[72, 73, 74], [72, 74, 75]])
    square = np.array([[-1., -1., 0.], [1., -1., 0.], [1., 1., 0.], [-1., 1., 0.]])
    tower = np.concatenate((square, square + [0., 0., 87.6]))
    tower_tri = np.array([[0,1,5],[0,5,4],[1,2,6],[1,6,5],[2,3,7],[2,7,6],[3,0,4],[3,4,7]])
    offset = [504., 0., 0.]
    source_hashes = {}
    surfaces = [(f'Blade{n}', points, tri) for n, points in enumerate(blades, 1)]
    for label, points, faces in [*surfaces, ('Tower', tower, tower_tri)]:
        key = f'vtk/Case.T1.{label}Surface.00000.vtp'
        write_surface(farm / key, points + offset, faces)
        source_hashes[key] = digest(farm / key)
    times = np.array([0., .025])
    poses = np.zeros((2, 1, 6))
    poses[:, 0, 1] = [180., 190.]
    np.savez(package / 'geometry.npz', times=times, poses=poses,
             transforms=np.broadcast_to(IDENTITY, (2, 1, 3, 19, 3, 4)))
    np.savez(package / 'tower-motion.npz', times=times, heights=[0., 87.6],
             transforms=np.broadcast_to(IDENTITY, (2, 1, 2, 3, 4)),
             nacelle=np.broadcast_to(IDENTITY, (2, 1, 3, 4)))
    if version == 3:
        np.savez(package / 'reference-surfaces.npz', blades=blades, triangles=tri,
                 tower=tower, tower_triangles=tower_tri)
    write_json(package / 'source-run.json', {'case_dir': str(farm.parent)})
    write_json(package / 'source-surfaces.json', source_hashes)
    center_truth = abs(centre[0]) - 1.
    truth = center_truth - 1. if version == 3 else center_truth
    estimate = distance * -direction[0] + cal.y_lidar_m - cal.r_tip_m
    beams = {}
    for j, ray in enumerate(cal.directions(), 1):
        valid = j == 2
        slant = distance if valid else -cal.origin_m[2] / ray[2]
        beams[f'B{j}'] = dict(valid=valid, slant_range_m=slant, estimate_m=estimate if valid else None,
                             error_m=estimate-truth if valid else None, reason='valid' if valid else 'ground',
                             hit_point_m=(np.asarray(offset)+cal.origin_m+ray*slant).tolist())
    row = dict(time_s=0., blade_id=1, expected=True, passage_id='b1-p0', truth_m=truth,
               center_truth_m=center_truth, beams=beams)
    motion = [dict(time_s=float(t), azimuth_deg=pose[0, 1], yaw_deg=0.) for t, pose in zip(times, poses)]
    write_json(package / 'data.json', {'T1': {'measurements': [row], 'motion': motion}})
    files = {p.name: digest(p) for p in package.iterdir()}
    write_json(package / 'manifest.json', dict(schema=f'wfrl.farm-flex-review.v{version}',
        tower_model='elastodyn-flexible', structural_module='BeamDyn' if version == 3 else 'ElastoDyn',
        clearance_definition=CONTOUR if version == 3 else CENTROID, measurement_window_deg=3,
        turbine_ids=['T1'], layout_m=[offset], files=files))
    return package, row


@pytest.mark.parametrize('version', [2, 3])
def test_window_uses_source_terminal_clearance_and_preserves_common_samples(tmp_path, version):
    package, row = window_source(tmp_path, version)
    output = tmp_path / 'audit'
    summary = audit_measurement_window.audit(package, output)['T1']
    rows = json.loads((output / 'window-rows.json').read_bytes())['T1']
    assert [r['time_s'] for r in rows] == [0., .025]
    for result in rows:
        assert result['truth_m'] == pytest.approx(row['truth_m'], abs=1e-9)
        assert result['center_truth_m'] == pytest.approx(row['center_truth_m'], abs=1e-9)
        assert result['beams']['B2']['error_m'] == pytest.approx(row['beams']['B2']['error_m'], abs=1e-9)
    assert summary['old_window']['expected'] == 1 and summary['extended_window']['expected'] == 2
    assert summary['extended_window']['mae_m'] == pytest.approx(abs(row['beams']['B2']['error_m']), abs=1e-9)


def test_v3_window_uses_portable_unloaded_reference(tmp_path):
    package, row = window_source(tmp_path, 3)
    shutil.rmtree(tmp_path / 'case')
    result = audit_measurement_window.audit(package, tmp_path / 'audit')
    assert result['T1']['extended_window']['mae_m'] == pytest.approx(abs(row['beams']['B2']['error_m']))


def test_window_rejects_mismatched_clearance_definition(tmp_path):
    package, _ = window_source(tmp_path, 3)
    manifest = json.loads((package / 'manifest.json').read_bytes())
    manifest['clearance_definition'] = CENTROID
    write_json(package / 'manifest.json', manifest)
    with pytest.raises(ValueError, match='clearance_definition'):
        audit_measurement_window.audit(package, tmp_path / 'audit')


@pytest.mark.parametrize('damage', ['wrong_truth', 'missing_record', 'duplicate', 'wrong_beam'])
def test_window_rejects_different_common_samples(tmp_path, damage):
    package, _ = window_source(tmp_path, 3)
    payload = json.loads((package / 'data.json').read_bytes())
    rows = payload['T1']['measurements']
    if damage == 'wrong_truth':
        rows[0]['truth_m'] += .25
    elif damage == 'missing_record':
        rows.clear()
    elif damage == 'duplicate':
        rows.append(rows[0])
    else:
        rows[0]['beams']['B2']['estimate_m'] += .25
    write_json(package / 'data.json', payload)
    manifest = json.loads((package / 'manifest.json').read_bytes())
    manifest['files']['data.json'] = digest(package / 'data.json')
    write_json(package / 'manifest.json', manifest)
    with pytest.raises(ValueError, match='T1'):
        audit_measurement_window.audit(package, tmp_path / 'audit')
    assert not (tmp_path / 'audit/window-summary.json').exists()


def audit_entry(name, monkeypatch):
    if name == 'prebend':
        return audit_prebend_package
    class EmptyTree:
        @staticmethod
        def FromPolygons(*args, **kwargs):
            return EmptyTree()

        def ray_cast(self, origin, direction, distance):
            return None, None, None, None
    monkeypatch.setitem(sys.modules, 'mathutils', SimpleNamespace(Vector=np.array))
    monkeypatch.setitem(sys.modules, 'mathutils.bvhtree', SimpleNamespace(BVHTree=EmptyTree))
    return importlib.import_module('scripts.lidar.audit_scan_candidate')


@pytest.mark.parametrize('entry', ['prebend', 'scan'])
def test_prebend_audit_missing_budget_points_to_explicit_input(tmp_path, monkeypatch, entry):
    package, _ = window_source(tmp_path, 3)
    output = tmp_path / 'audit'
    with pytest.raises(ValueError, match='--budget'):
        audit_entry(entry, monkeypatch).audit(package, output)
    assert not output.exists()


@pytest.mark.parametrize('entry', ['prebend', 'scan'])
@pytest.mark.parametrize('selection', ['explicit', 'package_manifest', 'unbound', 'bad_values'])
def test_prebend_audits_consume_identifiable_budget(tmp_path, monkeypatch, entry, selection):
    package, _ = window_source(tmp_path, 3)
    module = audit_entry(entry, monkeypatch)
    output = tmp_path / 'audit'
    path = tmp_path / 'limits.json' if selection in ('explicit', 'bad_values') else package / 'measurement-acceptance.json'
    budget = dict(BUDGET)
    if selection == 'bad_values':
        budget['Vmin_sample_fraction'] = 2.
    write_json(path, budget if selection in ('explicit', 'bad_values') else {'budget': budget})
    if selection == 'package_manifest':
        manifest = json.loads((package / 'manifest.json').read_bytes())
        manifest['files'][path.name] = digest(path)
        write_json(package / 'manifest.json', manifest)
    args = [str(package), str(output)]
    if selection in ('explicit', 'bad_values'):
        args += ['--budget', str(path)]
    if selection in ('unbound', 'bad_values'):
        with pytest.raises(ValueError, match='--budget' if selection == 'unbound' else 'Vmin_sample_fraction'):
            module.main(args)
        assert not output.exists()
        return
    module.main(args)
    result = json.loads((output / 'provenance.json').read_bytes())
    assert result['budget'] == budget
    assert result['budget_source']['sha256'] == digest(path)
    assert Path(result['budget_source']['path']) == path.resolve()
    assert result['budget_source']['selection'] == selection
    if entry == 'prebend':
        assert json.loads((output / 'summary.json').read_bytes())['T1']['passes_error']
    else:
        assert result['status'] == 'FAILED'


def test_window_direct_script_help_with_clean_pythonpath():
    env = dict(os.environ)
    env.pop('PYTHONPATH', None)
    result = subprocess.run([sys.executable, '-B', 'scripts/lidar/audit_measurement_window.py', '--help'],
                            cwd=ROOT, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert 'package' in result.stdout and 'output' in result.stdout
