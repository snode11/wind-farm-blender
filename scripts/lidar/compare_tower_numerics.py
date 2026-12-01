"""Compare same-time three-turbine numerical refinements; never certify model accuracy."""
import argparse
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re

import numpy as np

from scripts.lidar._atomic_output import write_text
from scripts.lidar.validate_farm_run import (
    TURBINES, digest, input_value, interval_mask, native_output, output_frequency, positive_number,
    turbine_inputs, verify_control,
)


@dataclass
class TowerRun:
    probe: Path
    case: Path
    dt: float
    nodes: int
    fixed_settings: dict
    fixed_inputs: dict
    input_hashes: dict
    outputs: dict
    output_file_ids: set
    channels: dict
    commands: np.ndarray


def normalized_input(path, key):
    """Hash the complete deck apart from the one verified parameter's value."""
    pattern = re.compile(r'^[ \t]*\S+[ \t]+' + key + r'(?=\s|$)', re.M)
    text, matches = pattern.subn('<verified> ' + key, path.read_text(encoding='utf-8'))
    if matches != 1:
        raise ValueError(f'Expected exactly one {key} in {path}')
    return hashlib.sha256(text.encode()).hexdigest()


def referenced_inputs(roots):
    """Follow active farm and NREL model references, including aerodynamic profile tables."""
    files = set()
    pending = list(roots)
    field = re.compile(r'^\s*@?(?:"([^"]+)"|(\S+))(?:\s+(\S+))?')
    while pending:
        path = Path(os.path.abspath(pending.pop()))
        if path in files:
            continue
        files.add(path)
        if path.suffix.lower() not in ('.fst', '.fstf', '.dat'):
            continue
        rows = [(m[1] or m[2], m[3]) for line in path.read_text(encoding='utf-8').splitlines()
                if (m := field.match(line))]
        fields = {k: v for v, k in rows if k}
        links = {'TwrFile', 'BldFile', 'NumCoords'}
        links.update(f'{key}({i})' for key in ('BldFile', 'ADBlFile') for i in (1, 2, 3))
        if fields.get('UseSC', '').lower() == 'true':
            links.add('SC_FileName')
        if fields.get('CompAero') in ('1', '2'):
            links.add('AeroFile')
        if fields.get('CompInflow') == '1':
            links.add('InflowFile')
        if fields.get('WindType') == '3':
            links.add('FileName_BTS')
        if fields.get('CompElast') == '2':
            links.update(f'BDBldFile({i})' for i in (1, 2, 3))
        for i, (value, key) in enumerate(rows):
            if key == 'AFNames':
                count = int(fields['NumAFfiles'])
                pending.extend(path.parent / v for v, _ in rows[i:i + count])
            elif key in links and Path(value).suffix:
                pending.append(path.parent / value)
    return files


def read_run(probe):
    probe = Path(probe).resolve()
    report = json.loads(probe.read_bytes())
    verify_control(report, 60.)
    if report.get('tower') != 'flexible':
        raise ValueError('Expected a completed flexible-tower probe')
    settings = report.get('numerical_settings') or {}
    dt = positive_number(settings.get('solver_dt_s'), 'solver_dt_s')
    nodes = settings.get('tower_nodes')
    if type(nodes) is not int or nodes not in (20, 40):
        raise ValueError('Expected 20 or 40 tower_nodes')
    controller_dt = positive_number(settings.get('controller_dt_s'), 'controller_dt_s')
    case = Path(report['case_dir']).resolve()
    farm = case / 'FarmInputs'
    farm_deck = farm / 'Case.fstf'
    fsts = turbine_inputs(farm)
    declared = report.get('input_hashes') or {}
    if not all(str(p.relative_to(farm)) in declared for p in fsts.values()):
        raise ValueError('Probe lacks the active FAST inputs and their hashes')
    fixed_settings = {k: v for k, v in settings.items() if k not in ('solver_dt_s', 'tower_nodes')}
    for key in ('wind_sha256', 'controller_sha256', 'control_period_s', 'limits', 'blade_model', 'wind_mps'):
        fixed_settings[key] = report.get(key)
    fixed_settings['policy_sha256'] = report['policy'].get('sha256')
    if not re.fullmatch('[0-9a-f]{64}', str(fixed_settings['policy_sha256'])):
        raise ValueError('Missing policy identity in numerical inputs')
    for key, field in (('farm_dt_low_s', 'DT_Low'), ('farm_dt_high_s', 'DT_High')):
        if not math.isclose(float(input_value(farm_deck, field)), positive_number(settings.get(key), key),
                            rel_tol=1e-12):
            raise ValueError('Raw farm inputs disagree with ' + key)

    inflow = farm / input_value(farm_deck, 'InflowFile')
    wind = inflow.parent / input_value(inflow, 'FileName_BTS')
    if digest(wind) != fixed_settings['wind_sha256']:
        raise ValueError('Wind inputs disagree with the probe hash')
    files = {farm_deck, inflow, wind}
    normalized = {}
    for fst in fsts.values():
        if not math.isclose(float(input_value(fst, 'DT')), dt, rel_tol=1e-12):
            raise ValueError(f'Raw solver DT disagrees with solver_dt_s in {fst}')
        if not math.isclose(output_frequency(report, fst), 40., rel_tol=1e-12):
            raise ValueError('Numerical comparison requires a 40 Hz output grid')
        ed = fst.parent / input_value(fst, 'EDFile')
        if int(input_value(ed, 'TwrNodes')) != nodes:
            raise ValueError(f'Raw TwrNodes disagrees with tower_nodes in {ed}')
        for key in ('TwFADOF1', 'TwFADOF2', 'TwSSDOF1', 'TwSSDOF2'):
            if input_value(ed, key).lower() != 'true':
                raise ValueError(f'Flexible-tower input disables {key}: {ed}')
        servo = fst.parent / input_value(fst, 'ServoFile')
        dll = servo.parent / input_value(servo, 'DLL_FileName')
        if digest(dll) != fixed_settings['controller_sha256']:
            raise ValueError('Controller inputs disagree with the probe hash')
        period = input_value(servo, 'DLL_DT')
        if period.lower() == 'default':
            period = input_value(servo, 'DT')
        actual_period = dt if period.lower() == 'default' else float(period)
        if not math.isclose(actual_period, controller_dt, rel_tol=1e-12):
            raise ValueError(f'Controller period disagrees with the raw inputs: {servo}')
        files.update((fst, ed, servo, dll))
        normalized.update({fst: 'DT', ed: 'TwrNodes', servo: 'DLL_DT'})

    files = referenced_inputs(files)
    normalized = {Path(os.path.abspath(p)): key for p, key in normalized.items()}
    expected = {}
    for directory, inventory in ((farm, declared), (case / '5MW_Baseline', report.get('blade_input_hashes', {}))):
        for name, sha in inventory.items():
            if Path(name).is_absolute() or '..' in Path(name).parts:
                raise ValueError('Invalid recorded input name: ' + name)
            path = directory / name
            expected[path] = sha
    input_hashes = {}
    fixed_inputs = {}
    for path in sorted(files):
        name = path.relative_to(case).as_posix()
        raw_hash = digest(path)
        if path in expected and raw_hash != expected[path]:
            raise ValueError(f'Raw inputs disagree with recorded hash: {path}')
        input_hashes[name] = raw_hash
        fixed_inputs[name] = normalized_input(path, normalized[path]) if path in normalized else raw_hash

    outputs = {}
    output_ids = set()
    channels = {}
    for tid in TURBINES:
        path = farm / f'Case.{tid}.out'
        source, sha, file_id = native_output(path)
        if file_id in output_ids:
            raise ValueError(f'Reused turbine output file: {path}')
        output_ids.add(file_id)
        saved = report.get('source_outputs')
        if saved is not None and sha != saved.get(tid):
            raise ValueError(f'Raw turbine output disagrees with the recorded hash: {path}')
        keep = interval_mask(source['Time'], 117., 60., 40.)
        if not all(np.isfinite(x).all() for x in source.values()):
            raise ValueError(f'Nonfinite solver output: {path}')
        channels[tid] = {key: values[keep] for key, values in source.items()}
        outputs[tid] = dict(path=str(path), sha256=sha)
    commands = np.asarray([row['bounded_delta_deg'] for row in report['records']])
    return TowerRun(probe, case, dt, nodes, fixed_settings, fixed_inputs, input_hashes,
                    outputs, output_ids, channels, commands)


def verify_distinct_runs(runs):
    first = runs[0]
    if len({run.case for run in runs}) != len(runs):
        raise ValueError('Numerical roles require distinct run directories')
    owned_files = set()
    output_sets = set()
    for run in runs:
        hashes = tuple(run.outputs[tid]['sha256'] for tid in TURBINES)
        if owned_files.intersection(run.output_file_ids) or hashes in output_sets:
            raise ValueError(f'Reused raw output files for {run.probe}')
        owned_files.update(run.output_file_ids)
        output_sets.add(hashes)
    for run in runs[1:]:
        if run.fixed_settings != first.fixed_settings or run.fixed_inputs != first.fixed_inputs:
            raise ValueError(f'Different fixed numerical inputs: {run.probe}')
        if run.commands.shape != first.commands.shape:
            raise ValueError('Different control trace lengths')


def verify_refinement(first, second, ratio, nodes):
    if first.nodes != 20 or second.nodes != nodes or not math.isclose(second.dt, first.dt / ratio, rel_tol=1e-12):
        raise ValueError(f'Incorrect refinement roles for {first.probe} and {second.probe}: '
                         f'expected DT/{ratio} and {nodes} tower nodes')


def compare_runs(first, second):
    """Compare two independent runs on a supported temporal or tower refinement."""
    if Path(first).resolve() == Path(second).resolve():
        raise ValueError('Numerical roles require distinct probes')
    a, b = read_run(first), read_run(second)
    verify_distinct_runs((a, b))
    if b.nodes == 40:
        verify_refinement(a, b, 1, 40)
    elif not any(math.isclose(b.dt, a.dt / ratio, rel_tol=1e-12) for ratio in (2, 4)) or a.nodes != 20:
        raise ValueError('Expected a DT/2 or DT/4 refinement with 20 tower nodes')
    return compare_channels(a, b)


def metrics(a, b):
    a, b = np.asarray(a), np.asarray(b)
    if a.shape != b.shape or not np.isfinite(a).all() or not np.isfinite(b).all():
        raise ValueError('Invalid comparison arrays')
    d = b - a
    return dict(rms_difference=float(np.sqrt(np.mean(d*d))),
                max_absolute_difference=float(np.max(np.abs(d))),
                baseline_mean=float(a.mean()), refined_mean=float(b.mean()),
                baseline_min=float(a.min()), refined_min=float(b.min()),
                baseline_max=float(a.max()), refined_max=float(b.max()),
                baseline_std=float(a.std()), refined_std=float(b.std()))


def compare_channels(first, second):
    rows = []
    sources = []
    for tid in TURBINES:
        a, b = first.channels[tid], second.channels[tid]
        sources.extend((first.outputs[tid], second.outputs[tid]))
        names = ['YawBrTDxt', 'YawBrTDyt', 'YawBrTDzt', 'YawBrRDxt', 'YawBrRDyt', 'YawBrRDzt',
                 'TTDspFA', 'TTDspSS', 'RotSpeed', 'GenPwr', 'YawPzn', 'Azimuth']
        names += [f'{prefix}{blade}' for prefix in ('OoPDefl', 'IPDefl', 'BlPitch') for blade in (1, 2, 3)]
        values = {name: metrics(a[name], b[name]) for name in names}
        xyz = np.column_stack([b[k]-a[k] for k in ('YawBrTDxt', 'YawBrTDyt', 'YawBrTDzt')])
        norm = np.linalg.norm(xyz, axis=1)
        tower_rms, tower_max = float(np.sqrt(np.mean(norm**2))), float(norm.max())
        blades = [values[f'{p}{i}'] for p in ('OoPDefl', 'IPDefl') for i in (1, 2, 3)]
        blade_rms = max(x['rms_difference'] for x in blades)
        blade_max = max(x['max_absolute_difference'] for x in blades)
        mean_power_relative = abs(float(b['GenPwr'].mean()-a['GenPwr'].mean())) / max(abs(float(a['GenPwr'].mean())), 1e-12)
        checks = dict(tower_rms=tower_rms <= .01, tower_max=tower_max <= .03,
                      blade_rms=blade_rms <= .02, blade_max=blade_max <= .05,
                      rpm_rms=values['RotSpeed']['rms_difference'] <= .05,
                      power_mean=mean_power_relative <= .02)
        rows.append(dict(turbine=tid, channels=values, tower_vector_rms_m=tower_rms,
                         tower_vector_max_m=tower_max, blade_component_rms_max_m=blade_rms,
                         blade_component_abs_max_m=blade_max, power_mean_relative_difference=mean_power_relative,
                         checks=checks, passed=all(checks.values())))
    return dict(first_probe=str(first.probe), second_probe=str(second.probe), sources=sources, turbines=rows,
                max_policy_command_difference_deg=float(np.max(np.abs(second.commands - first.commands))),
                passed=all(row['passed'] for row in rows))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('baseline', type=Path); p.add_argument('half', type=Path)
    p.add_argument('quarter', type=Path); p.add_argument('tower40', type=Path)
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args()
    paths = [a.baseline, a.half, a.quarter, a.tower40]
    if len({path.resolve() for path in paths}) != 4:
        raise ValueError('Numerical roles require four distinct probes')
    roles = {key: read_run(path) for key, path in zip(('baseline', 'half', 'quarter', 'tower40'), paths)}
    base, half, quarter, tower40 = roles.values()
    verify_distinct_runs((base, half, quarter, tower40))
    verify_refinement(base, half, 2, 20)
    verify_refinement(base, quarter, 4, 20)
    verify_refinement(base, tower40, 1, 40)
    comparisons = dict(base_half=compare_channels(base, half), half_quarter=compare_channels(half, quarter),
                       base_quarter=compare_channels(base, quarter), tower_20_40=compare_channels(base, tower40))
    identities = {name: dict(probe=str(run.probe), case_dir=str(run.case), solver_dt_s=run.dt,
                             tower_nodes=run.nodes, input_hashes=run.input_hashes, outputs=run.outputs)
                  for name, run in roles.items()}
    trends = []
    for coarse, fine in zip(comparisons['base_half']['turbines'], comparisons['half_quarter']['turbines']):
        trends.append(dict(turbine=coarse['turbine'],
            tower_rms_nonincreasing=fine['tower_vector_rms_m'] <= coarse['tower_vector_rms_m'],
            blade_rms_nonincreasing=fine['blade_component_rms_max_m'] <= coarse['blade_component_rms_max_m']))
    result = dict(schema='wfrl.tower-numerical-sensitivity.v1', segment_s=[117,177], samples_per_turbine=2401,
                  roles=identities, comparisons=comparisons, refinement_trends=trends,
                  scope='OpenFAST integration time and ElastoDyn tower modal integration quadrature only; no global convergence certificate',
                  numerical_screen_passed=all(c['passed'] for c in comparisons.values()) and
                     all(t['tower_rms_nonincreasing'] and t['blade_rms_nonincreasing'] for t in trends))
    write_text(a.output, json.dumps(result, indent=2, allow_nan=False)+'\n')
    print(json.dumps({k: v for k, v in result.items() if k not in ('comparisons', 'roles')}, indent=2))


if __name__ == '__main__':
    main()
