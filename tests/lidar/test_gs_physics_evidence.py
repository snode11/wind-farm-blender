"""Saved FAST.Farm ASCII clocks and VTP surfaces for physics evidence checks."""
import hashlib
import json
import sys

import numpy as np
import pytest

from scripts.lidar import process_physics, publish_physics, validate_physics
from wfrl.lidar.replay import ReplayPackage
from wfrl.lidar.sampling import compare_grids


SPATIAL = 'span_only_19_to_37'
TEMPORAL = 'integration_and_output_timestep_halved'


def write_surface(path, x, y, sections):
    # A vertical strip crosses the B2 ray only on blade 1.
    heights = np.linspace(70, 15, sections)
    points = ' '.join(f'{x} {edge} {z}' for z in heights for edge in (y-2, y+2))
    quads = ' '.join(f'{i} {i+1} {i+3} {i+2}' for i in range(0, 2*(sections-1), 2))
    offsets = ' '.join(str(4*i) for i in range(1, sections))
    path.write_text(
        f'<VTKFile type="PolyData"><PolyData><Piece NumberOfPoints="{2*sections}" '
        f'NumberOfPolys="{sections-1}"><Points><DataArray>{points}</DataArray></Points>'
        f'<Polys><DataArray Name="connectivity">{quads}</DataArray>'
        f'<DataArray Name="offsets">{offsets}</DataArray></Polys>'
        '</Piece></PolyData></VTKFile>', encoding='utf-8')


def make_run(folder, name, fps=80, dt=.00625, refined=False, duration=.025):
    run = folder / name
    vtk = run / 'FarmInputs/vtk'
    vtk.mkdir(parents=True)
    cfg = dict(name=name, fps=fps, dt_s=dt, span_refined=refined, duration_s=duration,
               startup_discard_s=0, wind_mps=8., controller='prescribed 9 rpm', tower='rigid',
               blade_dofs=['FlapDOF1', 'FlapDOF2', 'EdgeDOF'])
    fst = run / 'FarmInputs/FFTest_WT1.fst'
    fst.write_text(f'{dt} DT - integration step (s)\n{1/fps} DT_Out - output step (s)\n'
                   f'{fps} VTK_fps - surface rate (Hz)\n', encoding='utf-8')
    cfg['inputs'] = [{'path': 'FarmInputs/FFTest_WT1.fst',
                      'sha256': hashlib.sha256(fst.read_bytes()).hexdigest()}]
    (run / 'run_config.json').write_text(json.dumps(cfg), encoding='utf-8')
    (run / 'solver.log').write_text('FAST.Farm terminated normally.', encoding='utf-8')
    (run / 'exit_status.json').write_text('{"exit_code": 0}', encoding='utf-8')
    lines = ['Time\tAzimuth\tRotSpeed\tYawPzn\tBlPitch1', '(s)\t(deg)\t(rpm)\t(deg)\t(deg)']
    for index in range(round(duration * fps)+1):
        t = index / fps
        lines.append(f'{t:.4f}\t{180 + 54*t}\t9\t0\t0')
        for blade in (1, 2, 3):
            write_surface(vtk / f'Case.T1.Blade{blade}Surface.{index:05}.vtp',
                          -10 - 12*t, 15*(blade-1), 37 if refined else 19)
    (run / 'FarmInputs/Case.T1.out').write_text('\n'.join(lines)+'\n', encoding='utf-8')
    return run


def build_evidence(tmp_path, monkeypatch):
    raw = tmp_path / 'results/lidar/raw'
    base = make_run(raw, 'baseline')
    space = make_run(raw, 'spatial', refined=True)
    fine = make_run(raw, 'temporal', 160, .003125, True)
    for run in (base, space, fine):
        process_physics.process(run, evaluation_only=run != base)
    evidence_path = tmp_path / 'evidence.json'
    monkeypatch.setattr(sys, 'argv', ['validate_physics', *map(str, (base, space, fine, evidence_path))])
    validate_physics.main()
    monkeypatch.setattr(publish_physics, 'ROOT', tmp_path)
    return base, space, fine, evidence_path


@pytest.mark.parametrize('replacement', ['00002', '0', 'unindexed'])
def test_surface_identities_required_before_certification(tmp_path, replacement):
    run = make_run(tmp_path, 'missing', fps=1, dt=.5, duration=1)
    vtk = run / 'FarmInputs/vtk'
    for blade in (1, 2, 3):
        (vtk / f'Case.T1.Blade{blade}Surface.00001.vtp').rename(
            vtk / f'Case.T1.Blade{blade}Surface.{replacement}.vtp')
    with pytest.raises(ValueError, match='(?i)frame|surface'):
        process_physics.process(run)
    assert not (run / 'processed.json').exists()
    assert not (run / 'surface_hashes.json').exists()


def test_numeric_frame_order_follows_the_ascii_clock(tmp_path):
    run = make_run(tmp_path, 'mixed-padding')
    for p in (run / 'FarmInputs/vtk').glob('*.00001.vtp'):
        p.rename(p.with_name(p.name.replace('.00001.', '.1.')))
    result = process_physics.process(run)
    assert result['collision_certificates'] == 9 and result['collision_excluded'] is True
    for row in result['measurements']:
        assert row['truth_tip_point_m'][0] == pytest.approx(-10-12*row['time_s'])


def test_missing_ascii_tail_and_surfaces_cannot_certify_the_window(tmp_path):
    run = make_run(tmp_path, 'truncated')
    output = run / 'FarmInputs/Case.T1.out'
    output.write_text('\n'.join(output.read_text().splitlines()[:-1])+'\n')
    for path in (run / 'FarmInputs/vtk').glob('*.00002.vtp'):
        path.unlink()
    with pytest.raises(ValueError, match='(?i)clock|frame|grid'):
        process_physics.process(run)
    assert not (run / 'processed.json').exists()


@pytest.mark.parametrize('side,damage', [('base', 'frame'), ('fine', 'frame'), ('fine', 'clock')])
def test_comparison_requires_complete_source_indices_and_clocks(tmp_path, side, damage):
    base = make_run(tmp_path, 'space', refined=True)
    fine = make_run(tmp_path, 'time', 160, .003125, True)
    process_physics.process(base, evaluation_only=True)
    source = base if side == 'base' else fine
    if damage == 'frame':
        p = source / 'FarmInputs/vtk/Case.T1.Blade3Surface.00001.vtp'
        p.rename(p.with_name(p.name.replace('00001', '00011')))
    else:
        p = source / 'FarmInputs/Case.T1.out'
        lines = p.read_text().splitlines()
        lines[3] = '0.0000\t180.3\t9\t0\t0'
        p.write_text('\n'.join(lines)+'\n')
    with pytest.raises(ValueError, match='(?i)clock|frame|grid|surface'):
        validate_physics.compare(base, fine, TEMPORAL)


@pytest.mark.parametrize('fps,dt', [(120, 1/240), (160, .005625), (120, .003125)])
def test_pairing_rejects_inexact_twofold_refinement(tmp_path, fps, dt):
    base = make_run(tmp_path, 'space', refined=True)
    fine = make_run(tmp_path, 'time', fps, dt, True)
    process_physics.process(base, evaluation_only=True)
    with pytest.raises(ValueError, match='(?i)halv|twofold|double|twice'):
        validate_physics.compare(base, fine, TEMPORAL)


def test_pairing_rejects_a_measurement_between_coarse_frames(tmp_path):
    base = make_run(tmp_path, 'space', refined=True)
    fine = make_run(tmp_path, 'time', 160, .003125, True)
    process_physics.process(base, evaluation_only=True)
    p = base / 'processed.json'
    data = json.loads(p.read_text())
    data['measurements'][1]['time_s'] = 1/160
    p.write_text(json.dumps(data))
    with pytest.raises(ValueError, match='(?i)time|clock|grid'):
        validate_physics.compare(base, fine, TEMPORAL)


@pytest.mark.parametrize('field,coarse_value', [('DT', '.00625'), ('DT_Out', '.0125'), ('VTK_fps', '80')])
def test_pairing_rejects_unrefined_native_solver_settings(tmp_path, field, coarse_value):
    base = make_run(tmp_path, 'space', refined=True)
    fine = make_run(tmp_path, 'time', 160, .003125, True)
    process_physics.process(base, evaluation_only=True)
    fst = fine / 'FarmInputs/FFTest_WT1.fst'
    lines = fst.read_text().splitlines()
    for i, line in enumerate(lines):
        value, key, rest = line.split(maxsplit=2)
        if key == field:
            lines[i] = f'{coarse_value} {key} {rest}'
    fst.write_text('\n'.join(lines)+'\n')
    config = fine / 'run_config.json'
    recorded = json.loads(config.read_text())
    recorded['inputs'][0]['sha256'] = hashlib.sha256(fst.read_bytes()).hexdigest()
    config.write_text(json.dumps(recorded))
    with pytest.raises(ValueError, match=field):
        validate_physics.compare(base, fine, TEMPORAL)


def test_publish_checks_solver_input_digest_when_time_fields_still_match(tmp_path, monkeypatch):
    base, _, fine, path = build_evidence(tmp_path, monkeypatch)
    fst = fine / 'FarmInputs/FFTest_WT1.fst'
    with fst.open('a', encoding='utf-8') as stream:
        stream.write('different source file\n')
    package = tmp_path / 'wrong-input'
    with pytest.raises(ValueError, match='(?i)digest|hash|sha256'):
        publish_physics.publish(base.name, 'normal', path, package)
    assert not package.exists()


@pytest.mark.parametrize('field', ['dt', 'fps'])
def test_portable_reader_requires_twofold_time_refinement(tmp_path, monkeypatch, field):
    base, space, _, path = build_evidence(tmp_path, monkeypatch)
    package = tmp_path / 'replay'
    publish_physics.publish(base.name, 'normal', path, package)
    assert ReplayPackage.load(package).manifest['status'] == 'READY'
    manifest = package / 'manifest.json'
    recorded = json.loads(manifest.read_text())
    v = recorded['validation']['numerical_evidence']
    temporal = v['temporal']
    if field == 'dt':
        temporal['refined_dt_s'] = .9 * temporal['baseline_dt_s']
    else:
        temporal['refined_fps'] = 120
        fine = make_run(tmp_path, 'sampled-120', 120, 1/240, True)
        process_physics.process(fine, evaluation_only=True)
        sampling = compare_grids(json.loads((space/'processed.json').read_text()),
                                 json.loads((fine/'processed.json').read_text()), 80, 120)
        v['sampling'].update(sampling)
    manifest.write_text(json.dumps(recorded))
    with pytest.raises(ValueError, match='(?i)halv|twofold|double|twice'):
        ReplayPackage.load(package)


@pytest.mark.parametrize('section,field', [('spatial', 'truth'), ('temporal', 'truth'),
                                           ('spatial', 'slant'), ('temporal', 'slant')])
def test_publish_rejects_geometry_differences_from_another_case(tmp_path, monkeypatch, section, field):
    base, _, _, path = build_evidence(tmp_path, monkeypatch)
    v = json.loads(path.read_text())
    assert v[section]['max_truth_difference_m'] == pytest.approx(0, abs=1e-12)
    if field == 'truth':
        v[section].update(max_truth_difference_m=19., mean_truth_difference_m=19.)
        v['truth_numerical_error_m'] = 19.
    else:
        v[section]['max_paired_slant_difference_m'] = 19.
    path.write_text(json.dumps(v))
    package = tmp_path / 'mismatched'
    with pytest.raises(ValueError, match='(?i)source|geometry|difference'):
        publish_physics.publish(base.name, 'normal', path, package)
    assert not package.exists()


@pytest.mark.parametrize('role', ['base', 'space', 'fine'])
def test_publish_reads_actual_surface_geometry_of_each_run(tmp_path, monkeypatch, role):
    base, space, fine, path = build_evidence(tmp_path, monkeypatch)
    source = {'base': base, 'space': space, 'fine': fine}[role]
    p = source / 'FarmInputs/vtk/Case.T1.Blade1Surface.00000.vtp'
    write_surface(p, -12., 0., 19 if role == 'base' else 37)
    package = tmp_path / 'stale-geometry'
    with pytest.raises(ValueError, match='(?i)source|geometry|difference'):
        publish_physics.publish(base.name, 'normal', path, package)
    assert not package.exists()


@pytest.mark.parametrize('field,value', [('collision_certificates', 1), ('evaluation_only', True)])
def test_publish_requires_full_base_collision_checks(tmp_path, monkeypatch, field, value):
    base, _, _, path = build_evidence(tmp_path, monkeypatch)
    p = base / 'processed.json'
    data = json.loads(p.read_text())
    data[field] = value
    p.write_text(json.dumps(data))
    package = tmp_path / 'uncertified'
    with pytest.raises(ValueError, match='(?i)collision|certificate'):
        publish_physics.publish(base.name, 'normal', path, package)
    assert not package.exists()
