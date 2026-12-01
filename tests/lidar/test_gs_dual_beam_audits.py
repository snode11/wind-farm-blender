"""Host contracts for the single-turbine source and its dual-beam audits."""
import json
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace

import pytest

from scripts.lidar import audit_dual_beam_accuracy as accuracy
from scripts.lidar import compare_dual_beam_methods as methods
from scripts.lidar import compare_dual_beam_time_refinement as temporal
from scripts.lidar import export_dual_beam_validation_source as exporter
from scripts.lidar import postprocess_dual_beam as postprocess
from scripts.lidar import verify_dual_beam_source_provenance as provenance
from test_dual_beam_accuracy_audit import echo
from test_dual_beam_validation_source import compressed_entry, synthetic_run, write_surface
from wfrl.lidar.dual_beam import reconstruct
from wfrl.lidar.dual_beam_replay import DualBeamReader, precompute, resolve_package
from wfrl.lidar.replay import ReplayReader


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def declare_run(run, fps):
    config = read(run/'run-config.json')
    template = run/'probe-config.json'
    fst = run/'FarmInputs/FFTest_WT1.fst'
    dt = 1 / (4 * fps)
    fst.write_text(f'{dt} DT\n{1/fps} DT_Out\n{fps} VTK_fps\n2 CompElast\n')
    inputs = [fst, *sorted((run/'5MW_Baseline').glob('*.dat')),
              run/'FarmInputs/NRELOffshrBsline5MW_Onshore_ElastoDyn_8mps.dat']
    config.update(schema='wfrl.dual-beam-validation-run.v1', fps=fps, dt_s=dt,
                  template_config_sha256=exporter.digest(template),
                  template_input_hashes={'probe-config.json': exporter.digest(template)},
                  solver_sha256='a'*64, inputs=[dict(path=str(p.relative_to(run)),
                      sha256=exporter.digest(p), bytes=p.stat().st_size) for p in inputs])
    exporter.save_json(run/'run-config.json', config)
    if fps == 40:
        path = run/'FarmInputs/FFTest_WT1.out'
        lines = path.read_text().splitlines()
        path.write_text('\n'.join(lines[:3]+lines[3::2])+'\n')


def postprocess_package(source, calibration, folder, method, monkeypatch):
    monkeypatch.setattr(sys, 'argv', ['postprocess', '--source', str(source),
        '--calibration', str(calibration), '--output', str(folder), '--method', method])
    postprocess.main()


@pytest.mark.parametrize('different', ['angles_deg', 'reference_definition', None])
def test_temporal_comparison_requires_same_beam_calibration(synthetic_run, monkeypatch, different):
    fine, reference, _ = synthetic_run
    root = fine.parent
    coarse = root/'coarse'
    shutil.copytree(fine, coarse)
    arguments = []
    for label, run, fps in [('coarse', coarse, 40), ('fine', fine, 80)]:
        declare_run(run, fps)
        source = root/(label+'-source')
        exporter.export(run, reference, source)
        config = read(exporter.ROOT/'configs/lidar/dual-beam-diagnostic.json')
        if label == 'fine' and different == 'angles_deg':
            config['angles_deg'] = [10., 12., 14.]
        calibration = root/(label+'-calibration.json')
        exporter.save_json(calibration, config)
        folders = []
        for method in ('hub-axis.v1', 'hub-tls.v1'):
            folder = root/(label+'-'+method)
            postprocess_package(source, calibration, folder, method, monkeypatch)
            if label == 'fine' and different == 'reference_definition':
                manifest = read(folder/'manifest.json')
                manifest['reference_definition'] = 'different tip reference'
                exporter.save_json(folder/'manifest.json', manifest)
            folders.append(folder)
        compared = root/(label+'-comparison')
        methods.main(['--baseline', str(folders[0]), '--candidate', str(folders[1]),
                      '--output', str(compared)])
        arguments.extend(['--'+label+'-run', str(run),
                          '--'+label+'-comparison', str(compared/'comparison.json')])
    output = root/'temporal'
    arguments.extend(['--output', str(output)])
    if different:
        with pytest.raises(ValueError, match=different):
            temporal.main(arguments)
        assert not output.exists()
    else:
        temporal.main(arguments)
        assert len(read(output/'comparison.json')['matched_coarse_samples']) == 3


def add_tower_channels(run, units, values):
    output = run/'FarmInputs/FFTest_WT1.out'
    lines = output.read_text().splitlines()
    names = ['YawBrTDxt', 'YawBrTDyt', 'YawBrTDzt'][:len(units)]
    lines[1] += ' '+' '.join(names)
    lines[2] += ' '+' '.join(units)
    lines[3:] = [line+' '+' '.join(map(str, values)) for line in lines[3:]]
    output.write_text('\n'.join(lines)+'\n')


def test_tower_top_channels_convert_declared_units(synthetic_run):
    run, reference, source = synthetic_run
    add_tower_channels(run, ['(mm)', '(m)', '(mm)'], [1, 0, 0])
    exporter.export(run, reference, source)
    report = read(source/'interface-audit.json')
    assert report['max_nacelle_channel_error_m'] == pytest.approx(.001)
    assert report['nacelle_channel_samples'] == 5
    assert report['status'] == 'PASSED_ORIGINAL_INTERFACE_TOLERANCES'


def test_tower_top_one_millimetre_does_not_match_one_metre_of_motion(synthetic_run):
    run, reference, source = synthetic_run
    inventory = read(run/'compressed-surfaces.json')
    for entry in inventory['surfaces']:
        path = run/entry['path']
        kind = path.name.split('.')[1]
        points, triangles = exporter.read_surface(reference/f'FarmInputs/vtk/FFTest_WT1.{kind}.0.vtp')
        write_surface(path, points + [1., 0., 0.], triangles)
        entry.update(compressed_entry(run, path))
        path.unlink()
    exporter.save_json(run/'compressed-surfaces.json', inventory)
    add_tower_channels(run, ['(mm)']*3, [1, 0, 0])
    with pytest.raises(ValueError, match=r'nacelle=0\.99'):
        exporter.export(run, reference, source)
    assert not source.exists()


@pytest.mark.parametrize('units', [[], ['(m)', '(m)']])
def test_missing_tower_top_channels_are_unverified(synthetic_run, units):
    run, reference, source = synthetic_run
    if units:
        add_tower_channels(run, units, [0]*len(units))
    exporter.export(run, reference, source)
    report = read(source/'interface-audit.json')
    assert report['max_nacelle_channel_error_m'] is None
    assert report['nacelle_channel_samples'] == 0
    assert report['missing_nacelle_channels'] == ['YawBrTDxt', 'YawBrTDyt', 'YawBrTDzt'][len(units):]
    assert report['status'] != 'PASSED_ORIGINAL_INTERFACE_TOLERANCES'


def test_unrecognized_tower_top_unit_refuses_export(synthetic_run):
    run, reference, source = synthetic_run
    add_tower_channels(run, ['(deg)', '(m)', '(m)'], [0, 0, 0])
    with pytest.raises(ValueError, match='[Uu]nit.*YawBrTDxt|YawBrTDxt.*unit'):
        exporter.export(run, reference, source)
    assert not source.exists()


@pytest.mark.parametrize('damage', [None, 'compressed bytes', 'solver input', 'output',
                                    'missing surface', 'surface inventory'])
def test_single_turbine_provenance_uses_exported_run(synthetic_run, damage):
    run, reference, source = synthetic_run
    declare_run(run, 80)
    exporter.export(run, reference, source, start=.0125, end=.05)
    surfaces = read(source/'source-surfaces.json')['surfaces']
    if damage == 'missing surface':
        (run/surfaces[0]['compressed_path']).unlink()
    elif damage == 'surface inventory':
        data = read(source/'source-surfaces.json')
        data['surfaces'].pop()
        exporter.save_json(source/'source-surfaces.json', data)
        manifest = read(source/'manifest.json')
        manifest['files']['source-surfaces.json'] = exporter.digest(source/'source-surfaces.json')
        exporter.save_json(source/'manifest.json', manifest)
    elif damage:
        path = {'compressed bytes': run/surfaces[0]['compressed_path'],
                'solver input': run/'FarmInputs/FFTest_WT1.fst',
                'output': run/'FarmInputs/FFTest_WT1.out'}[damage]
        with path.open('ab') as stream:
            stream.write(b' ')
    report = provenance.verify_provenance(source, run.parent)
    if damage and damage != 'missing surface':
        assert report['status'] == 'FAILED_INTEGRITY'
        label = {'compressed bytes': '.vtp', 'solver input': 'FFTest_WT1.fst',
                 'output': 'FFTest_WT1.out', 'surface inventory': 'surface'}[damage]
        assert any(label.lower() in reason.lower() for reason in report['failures'])
        return
    assert report['passed'], report['failures']
    assert report['status'] == ('SAME_RUN_VERIFIED_WITH_EVIDENCE_GAPS' if damage else 'SAME_RUN_VERIFIED')
    assert report['saved_samples_checked'] == 4
    assert report['numeric_checks']['T1']['telemetry_max_differences'] == {}
    assert report['raw_surface_hashes']['counts']['relative_loaded_matched'] == len(surfaces)-int(bool(damage))
    assert report['raw_surface_hashes']['counts']['absolute_reference_matched'] == 5


def test_interface_only_provenance_is_explicitly_unsupported(synthetic_run):
    run, reference, source = synthetic_run
    exporter.export(run, reference, source)
    manifest = read(source/'manifest.json')
    manifest['interface_only'] = True
    manifest['files'].pop('source-run.json')
    exporter.save_json(source/'manifest.json', manifest)
    report = provenance.verify_provenance(source, run.parent)
    assert report['status'] == 'UNSUPPORTED_SOURCE'
    assert not report['passed']


def test_provenance_distinguishes_an_unknown_runner_schema(synthetic_run):
    run, reference, source = synthetic_run
    declare_run(run, 80)
    config = read(run/'run-config.json')
    config['schema'] = 'different-run.v1'
    exporter.save_json(run/'run-config.json', config)
    exporter.export(run, reference, source)
    report = provenance.verify_provenance(source, run.parent)
    assert report['status'] == 'UNSUPPORTED_SOURCE'
    assert not report['passed']


def test_single_turbine_provenance_follows_relocated_source_pointers(synthetic_run):
    run, reference, source = synthetic_run
    declare_run(run, 80)
    exporter.export(run, reference, source)
    moved = run.parent/'moved'
    moved.mkdir()
    for path in (run, reference, source, run.parent/'protocol-declaration.json'):
        path.rename(moved/path.name)
    report = provenance.verify_provenance(moved/source.name, run.parent)
    assert report['status'] == 'SAME_RUN_VERIFIED', report['failures']
    assert report['numeric_checks']['T1']['saved_samples_checked'] == 5
    assert all(Path(row['resolved_path']).is_relative_to(moved)
               for row in report['portable_copy_inventory'])


def test_single_turbine_provenance_uses_verified_ascii_frame_indices(synthetic_run):
    run, reference, source = synthetic_run
    declare_run(run, 80)
    output = run/'FarmInputs/FFTest_WT1.out'
    output.write_text(output.read_text().replace('0.0125 ', '0.01248 '))
    exporter.export(run, reference, source, start=.0125)
    report = provenance.verify_provenance(source, run.parent)
    assert report['status'] == 'SAME_RUN_VERIFIED', report['failures']
    numeric = report['numeric_checks']['T1']
    assert numeric['original_segment_sample_indices'] == [1, 4]
    assert numeric['max_ascii_time_error_s'] == pytest.approx(.00002)


def run_accuracy(source, package, out, monkeypatch):
    calibration = exporter.ROOT/'configs/lidar/dual-beam-diagnostic.json'
    postprocess_package(source, calibration, package, 'hub-axis.v1', monkeypatch)
    monkeypatch.setattr(sys, 'argv', ['accuracy', '--package', str(package), '--output', str(out)])


def test_accuracy_uses_real_source_fps_for_decimation(synthetic_run, monkeypatch):
    run, reference, source = synthetic_run
    exporter.export(run, reference, source)
    out = run.parent/'audit'
    run_accuracy(source, run.parent/'pair', out, monkeypatch)
    accuracy.main()
    report = read(out/'audit.json')
    sampling = report['turbines']['T1']['sampling']
    assert sampling['source_interval_s'] == 1/80
    assert '80 Hz' in report['sensor_chain'] and '40 Hz' not in sampling['scope']
    assert report['source_fps'] == sampling['source_fps'] == 80
    assert {entry['fps'] for entry in sampling['decimation']} == {20., 40.}
    assert all('maximum_extra_delay_relative_to_source_s' in entry and
               'maximum_extra_delay_relative_to_40hz_s' not in entry for entry in sampling['decimation'])


@pytest.mark.parametrize('with_scored_pair', [False, True])
def test_accuracy_keeps_unscorable_valid_pairs_and_endpoints(synthetic_run, monkeypatch, with_scored_pair):
    run, reference, source = synthetic_run
    manifest = exporter.export(run, reference, source)
    package, out = run.parent/'pair', run.parent/'audit'
    run_accuracy(source, package, out, monkeypatch)
    _, overlay = resolve_package(package)
    turbine = overlay['results']['T1']
    for index in range(1+int(with_scored_pair)):
        row = turbine['samples'][index]
        t = row['time_s']
        obs = row['observations']
        for name, point in [('S2', [-8., 0., 70.]), ('S3', [-7., 0., 40.])]:
            obs[name] = {**echo(point), 'time_s': t}
        pair = reconstruct(obs['S2'], obs['S3'], [-8., 0., 90.], 63., lambda p: abs(p[0])-1., time_s=t)
        assert pair['valid']
        row['reconstruction'] = pair
        row['evaluation'] = (dict(tip_reference_m=[-9., 0., 101.], clearance_reference_m=None,
            clearance_error_m=None, reason='no_tower_section_at_reference_height') if index == 0 else
            dict(tip_reference_m=[-9., 0., 27.], clearance_reference_m=8.,
                 clearance_error_m=pair['clearance_estimate']-8., reason='valid'))
    turbine['cumulative'], turbine['events'] = precompute(turbine['samples'], overlay['config'])
    payload = read(source/'data.json')['T1']
    DualBeamReader(ReplayReader(SimpleNamespace(manifest=manifest, **payload)), overlay, 'T1')
    exporter.save_json(package/'results.json', overlay['results'])
    package_manifest = read(package/'manifest.json')
    package_manifest['files']['results.json'] = exporter.digest(package/'results.json')
    exporter.save_json(package/'manifest.json', package_manifest)
    accuracy.main()
    result = read(out/'audit.json')
    local = result['turbines']['T1']['accuracy']
    for stats in (local, result['pooled_accuracy']):
        assert stats['valid_pairs'] == 1+int(with_scored_pair)
        assert stats['error_samples'] == int(with_scored_pair)
        assert stats['unscored_reasons'] == {'no_tower_section_at_reference_height': 1}
        assert stats['scoring_status'] == ('PARTIALLY_SCORED' if with_scored_pair else 'UNSCORABLE')
    assert all(probe['error_m'] is None for probe in local['fixed_pair_sensor_sensitivity'][0]['probes'])
    assert len(local['worst_samples']) == int(with_scored_pair)
