import hashlib
import json
import os
import sys

import numpy as np
import pytest

from scripts.lidar import audit_tower_run, compare_tower_numerics, validate_farm_run


TURBINES = ('T1', 'T2', 'T3')
CHANNELS = ('YawBrTDxt', 'YawBrTDyt', 'YawBrTDzt', 'YawBrRDxt', 'YawBrRDyt',
            'YawBrRDzt', 'TTDspFA', 'TTDspSS', 'RotSpeed', 'GenPwr', 'YawPzn', 'Azimuth',
            *(f'{p}{i}' for p in ('OoPDefl', 'IPDefl', 'BlPitch') for i in (1, 2, 3)))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, data):
    path.write_text(json.dumps(data), encoding='utf-8')


def channels_text(times, changes=None):
    values = {key: 1. for key in CHANNELS}
    values.update(RotSpeed=9., GenPwr=1000., BlPitch1=0., BlPitch2=0., BlPitch3=0.)
    values.update(changes or {})
    return ('Time ' + ' '.join(values) + '\n' + ' '.join(['(-)'] * (len(values) + 1)) + '\n'
            + ''.join(f'{t:.8f} ' + ' '.join(map(str, values.values())) + '\n' for t in times))


def make_run(root, name, *, dt=.00625, nodes=20, fps=40, steps=20, body=None):
    case = root / name
    farm = case / 'FarmInputs'
    farm.mkdir(parents=True)
    raw = body if body is not None else channels_text(np.arange(60 * fps + 1) / fps + 117.)
    (farm / 'Case.fstf').write_text(
        '3 NumTurbines\n3 DT_Low\n0.05 DT_High\n"InflowWind.dat" InflowFile\n'
        'WT_X WT_Y WT_Z WT_FASTInFile\n(m) (m) (m) (-)\n'
        + ''.join(f'{504*i} 0 0 "FFTest_WT{i+1}.fst"\n' for i in range(3)))
    (farm / 'InflowWind.dat').write_text('"replay-wind.bts" FileName_BTS\n')
    (farm / 'replay-wind.bts').write_bytes(b'wind')
    (farm / 'DISCON.dll').write_bytes(b'controller')
    (farm / 'ElastoDyn.dat').write_text(f'{nodes} TwrNodes\n' + ''.join(
        f'True {key}\n' for key in ('TwFADOF1', 'TwFADOF2', 'TwSSDOF1', 'TwSSDOF2')))
    (farm / 'ServoDyn.dat').write_text('"DISCON.dll" DLL_FileName\n0.00625 DLL_DT\n')
    for i, tid in enumerate(TURBINES, 1):
        (farm / f'FFTest_WT{i}.fst').write_text(
            f'{dt} DT\n{1/fps} DT_Out\n"ElastoDyn.dat" EDFile\n"ServoDyn.dat" ServoFile\n180 TMax\n')
        (farm / f'Case.{tid}.out').write_text(f'{name} {tid}\n' + raw)
    row = dict(normalized_obs=[[0., 0., 0.] for _ in TURBINES], policy_delta_deg=[0.] * 3,
               bounded_delta_deg=[0.] * 3, previous_yaw_deg=[0.] * 3, returned_yaw_deg=[0.] * 3,
               measured_yaw_deg=[.1, 0., -.1], power_mw=[1.] * 3)
    report = dict(
        status='CONTROL_PROBE_COMPLETE', case_dir=str(case), tower='flexible', output_fps=fps,
        numerical_settings=dict(solver_dt_s=dt, tower_nodes=nodes, controller_dt_s=.00625,
                                surfaces=False, aerodynamic_nodes=19, farm_dt_low_s=3., farm_dt_high_s=.05),
        control_period_s=3., policy=dict(sha256='a'*64, obs_keys=['yaw', 'wind_speed', 'wind_direction']),
        controller_sha256=digest(farm / 'DISCON.dll'), wind_sha256=digest(farm / 'replay-wind.bts'),
        input_hashes={f.name: digest(f) for f in farm.glob('*.fst')},
        records=[dict(step=i+1, **row) for i in range(steps)])
    save(case / 'probe.json', report)
    (case / 'solver.log').write_text('FAST.Farm terminated normally.\n')
    return case / 'probe.json'


def run_audit(probe, output=None, **options):
    output = output or probe.parent / 'audit.json'
    validate_farm_run.validate(probe, probe.parent / 'solver.log', output, **options)
    return json.loads(output.read_bytes())


@pytest.mark.parametrize('entry', ['farm', 'tower'])
@pytest.mark.parametrize('clock', ['tail', 'duplicate', 'reordered', 'off_grid'])
def test_interval_requires_every_source_time_in_order(tmp_path, clock, entry):
    times = np.arange(2401) / 40. + 117.
    if clock == 'tail':
        times = times[-2:]
    elif clock == 'duplicate':
        times[20] = times[19]
    elif clock == 'reordered':
        times[[19, 20]] = times[[20, 19]]
    else:
        times[19] += .001
    probe = make_run(tmp_path, 'src', body=channels_text(times))
    with pytest.raises(ValueError, match='interval|clock|time grid'):
        if entry == 'farm':
            run_audit(probe)
        else:
            audit_tower_run.audit(probe, probe.parent / 'solver.log', tmp_path / 'tower.json')


def test_farm_and_tower_use_source_output_frequency(tmp_path):
    probe = make_run(tmp_path, 'src', fps=20)
    audit = run_audit(probe)
    assert audit['physical_interval_audit']['status'] == 'PASSED'
    assert all(row['samples'] == 1201 for row in audit['physical_interval_audit']['checks'])
    output = tmp_path / 'tower.json'
    audit_tower_run.audit(probe, probe.parent / 'solver.log', output)
    assert [r['samples'] for r in json.loads(output.read_bytes())['tower_checks']] == [1201] * 3


def test_archived_fst_output_period_can_supply_the_source_clock(tmp_path):
    probe = make_run(tmp_path, 'src', fps=20)
    report = json.loads(probe.read_bytes())
    del report['output_fps']
    save(probe, report)
    (probe.parent / 'FarmInputs/Case.fstf').unlink()
    assert run_audit(probe)['physical_interval_audit']['status'] == 'PASSED'
    output = tmp_path / 'tower.json'
    audit_tower_run.audit(probe, probe.parent / 'solver.log', output)
    assert [r['samples'] for r in json.loads(output.read_bytes())['tower_checks']] == [1201] * 3


@pytest.mark.parametrize('blade', [2, 3])
def test_interval_checks_each_actual_blade_pitch(tmp_path, blade):
    probe = make_run(tmp_path, 'src')
    path = probe.parent / 'FarmInputs/Case.T2.out'
    path.write_text(channels_text(np.arange(2401)/40. + 117., {f'BlPitch{blade}': 95.}))
    with pytest.raises(ValueError, match='interval|pitch'):
        run_audit(probe)
    result = json.loads((probe.parent / 'audit.json').read_bytes())
    assert result['status'] == 'FAILED'
    row = result['physical_interval_audit']['checks'][1]
    assert not row['passed']
    assert row['pitch_deg_ranges'][f'BlPitch{blade}'] == [95., 95.]


def test_control_failure_survives_a_passing_physical_interval(tmp_path):
    probe = make_run(tmp_path, 'src')
    report = json.loads(probe.read_bytes())
    report.update(status='FAILED', error='policy observation unavailable', records=[],
                  physical_checks=[{'turbine_id': 'T1', 'passed': False}])
    save(probe, report)
    with pytest.raises(ValueError, match='control|probe'):
        run_audit(probe)
    result = json.loads((probe.parent / 'audit.json').read_bytes())
    assert json.loads(probe.read_bytes()) == report
    assert (result['status'], result['error'], result['records']) == ('FAILED', report['error'], [])
    assert result['physical_checks'] == report['physical_checks']
    assert result['physical_interval_audit']['status'] == 'PASSED'


@pytest.mark.parametrize('defect', ['short', 'gap', 'bad_command', 'missing_observation'])
def test_complete_status_needs_a_full_three_turbine_control_trace(tmp_path, defect):
    probe = make_run(tmp_path, 'src')
    report = json.loads(probe.read_bytes())
    if defect == 'short':
        report['records'].pop()
    elif defect == 'gap':
        report['records'][1]['step'] = 3
    elif defect == 'bad_command':
        report['records'][-1]['bounded_delta_deg'] = [0., None, 0.]
    else:
        del report['records'][5]['normalized_obs']
    save(probe, report)
    with pytest.raises(ValueError, match='control|probe'):
        run_audit(probe)
    result = json.loads((probe.parent / 'audit.json').read_bytes())
    assert result['status'] == 'FAILED'
    assert result['records'] == report['records']
    assert result['physical_interval_audit']['status'] == 'PASSED'
    with pytest.raises(ValueError, match='control|probe'):
        audit_tower_run.audit(probe, probe.parent / 'solver.log', tmp_path / 'tower.json')


def test_legacy_conversion_preserves_the_raw_control_trace(tmp_path):
    probe = make_run(tmp_path, 'src')
    report = json.loads(probe.read_bytes())
    result = run_audit(probe, legacy_yaw_radians=True)
    assert result['records'] == report['records']
    assert result['corrected_records'][0]['measured_yaw_deg'] == pytest.approx(
        np.degrees(report['records'][0]['measured_yaw_deg']))


@pytest.mark.parametrize('entry', ['farm', 'tower'])
def test_a_malformed_duplicate_native_row_cannot_disappear(tmp_path, entry):
    probe = make_run(tmp_path, 'src')
    output = probe.parent / 'FarmInputs/Case.T3.out'
    text = output.read_text()
    pos = text.index('117.02500000')
    output.write_text(text[:pos] + '117.0250 broken row\n' + text[pos:])
    with pytest.raises(ValueError, match='row|interval'):
        if entry == 'farm':
            run_audit(probe)
        else:
            audit_tower_run.audit(probe, probe.parent / 'solver.log', tmp_path / 'tower.json')


def numerical_roles(root):
    body = channels_text(np.arange(2401) / 40. + 117.)
    return [make_run(root, name, dt=dt, nodes=nodes, body=body) for name, dt, nodes in (
        ('baseline', .00625, 20), ('half', .003125, 20), ('quarter', .0015625, 20), ('tower40', .00625, 40))]


def compare_cli(monkeypatch, paths, output):
    monkeypatch.setattr(sys, 'argv', ['compare', *map(str, paths), '--output', str(output)])
    compare_tower_numerics.main()


def test_one_run_cannot_pass_the_four_role_screen(tmp_path, monkeypatch):
    probe = make_run(tmp_path, 'baseline')
    output = tmp_path / 'comparison.json'
    with pytest.raises(ValueError, match='distinct|reus|duplicate'):
        compare_cli(monkeypatch, [probe] * 4, output)
    assert not output.exists()


@pytest.mark.parametrize('defect', ['report_alias', 'swapped', 'wrong_dt', 'wrong_nodes',
                                    'third_turbine_dt', 'unrelated_input', 'stale_hash',
                                    'different_wind', 'copied_outputs'])
def test_role_identity_verified_before_differencing(tmp_path, monkeypatch, defect):
    paths = numerical_roles(tmp_path)
    target = paths[-1]
    farm = target.parent / 'FarmInputs'
    report = json.loads(target.read_bytes())
    if defect == 'report_alias':
        report['case_dir'] = str(paths[0].parent)
    elif defect == 'swapped':
        paths[1], paths[2] = paths[2], paths[1]
    elif defect == 'wrong_dt':
        report['numerical_settings']['solver_dt_s'] /= 2
        for fst in farm.glob('*.fst'):
            fst.write_text(fst.read_text().replace('0.00625 DT', '0.003125 DT'))
            report['input_hashes'][fst.name] = digest(fst)
    elif defect == 'wrong_nodes':
        ed = farm / 'ElastoDyn.dat'
        ed.write_text(ed.read_text().replace('40 TwrNodes', '20 TwrNodes'))
    elif defect in ('unrelated_input', 'third_turbine_dt', 'stale_hash'):
        fst = farm / 'FFTest_WT3.fst'
        if defect == 'third_turbine_dt':
            fst.write_text(fst.read_text().replace('0.00625 DT', '0.003125 DT'))
        else:
            fst.write_text(fst.read_text().replace('180 TMax', '1000 TMax'))
        if defect != 'stale_hash':
            report['input_hashes'][fst.name] = digest(fst)
    elif defect == 'different_wind':
        (farm / 'replay-wind.bts').write_bytes(b'a different wind field')
    else:
        for tid in TURBINES:
            (farm / f'Case.{tid}.out').write_bytes(
                (paths[0].parent / 'FarmInputs' / f'Case.{tid}.out').read_bytes())
    save(target, report)
    monkeypatch.setattr(compare_tower_numerics, 'metrics', lambda *_: pytest.fail('invalid roles reached differencing'))
    output = tmp_path / 'comparison.json'
    with pytest.raises(ValueError):
        compare_cli(monkeypatch, paths, output)
    assert not output.exists()


def test_four_distinct_consistent_roles_can_compare(tmp_path, monkeypatch):
    paths = numerical_roles(tmp_path)
    output = tmp_path / 'comparison.json'
    compare_cli(monkeypatch, paths, output)
    result = json.loads(output.read_bytes())
    assert result['numerical_screen_passed'] is True
    assert [result['roles'][key]['tower_nodes'] for key in ('baseline', 'half', 'quarter', 'tower40')] == [20, 20, 20, 40]
    assert result['roles']['quarter']['solver_dt_s'] == .0015625


@pytest.mark.parametrize('case', ['one_equal_output', 'unreferenced_file'])
def test_independent_runs_can_share_a_value_or_have_unused_files(tmp_path, monkeypatch, case):
    paths = numerical_roles(tmp_path)
    if case == 'one_equal_output':
        name = 'FarmInputs/Case.T2.out'
        (paths[-1].parent / name).write_bytes((paths[0].parent / name).read_bytes())
    else:
        unused = paths[-1].parent / '5MW_Baseline/unreferenced.dat'
        unused.parent.mkdir()
        unused.write_text('outside every input deck')
    output = tmp_path / 'result.json'
    compare_cli(monkeypatch, paths, output)
    assert json.loads(output.read_bytes())['numerical_screen_passed'] is True


@pytest.mark.parametrize('link', [os.link, os.symlink])
def test_one_shared_output_file_is_not_an_independent_run(tmp_path, monkeypatch, link):
    paths = numerical_roles(tmp_path)
    name = 'FarmInputs/Case.T2.out'
    (paths[-1].parent / name).unlink()
    link(paths[0].parent / name, paths[-1].parent / name)
    with pytest.raises(ValueError, match='[Rr]eus|independent'):
        compare_cli(monkeypatch, paths, tmp_path / 'result.json')


def test_referenced_tower_properties_must_match_before_differencing(tmp_path, monkeypatch):
    paths = numerical_roles(tmp_path)
    for probe in paths:
        farm = probe.parent / 'FarmInputs'
        (farm / 'tower properties.dat').write_text('2 density' if probe == paths[-1] else '1 density')
        ed = farm / 'ElastoDyn.dat'
        ed.write_text(ed.read_text() + '"tower properties.dat" TwrFile\n')
    monkeypatch.setattr(compare_tower_numerics, 'metrics', lambda *_: pytest.fail('different tower input compared'))
    with pytest.raises(ValueError, match='inputs'):
        compare_cli(monkeypatch, paths, tmp_path / 'result.json')
