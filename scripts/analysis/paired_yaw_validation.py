"""Summarize matched native turbine outputs from the yaw and dynamic-stall validation protocol."""

import argparse
from collections import Counter
import csv
import json
from pathlib import Path
import re

import numpy as np
from openfast_toolbox.tools.fatigue import rainflow_astm

import sys as _sys
_ROOT = str(Path(__file__).resolve().parents[2])
if _ROOT not in _sys.path:  # direct path runs need the repository root for scripts.*
    _sys.path.insert(0, _ROOT)

from wfrl.inflow import file_sha256
from scripts.analysis.blade_del import (damage_equivalent_load, rainflow_four_point, read_beamdyn,
                                       validate_clock, window_slice)
from scripts.experiments.audit_fastfarm_physics import statistics
from scripts.experiments.compare_dynamic_stall import CHANNELS as UA_CHANNELS, convergence


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def write_rows(path, rows):
    with path.open('w', newline='', encoding='utf-8') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def validate_yaw_controls(path, exchanges, targets):
    commands = [f'T{i}_command_deg' for i in range(1, len(targets) + 1)]
    feedback = [f'T{i}_feedback_deg' for i in range(1, len(targets) + 1)]
    required = {'exchange', *commands, *feedback}
    timing = {'control_step_wall_s', 'control_step_realtime_clock_s'}
    with path.open(newline='', encoding='utf-8') as stream:
        reader = csv.reader(stream, strict=True)
        header = next(reader, [])
        fields = set(header)
        if len(fields) != len(header) or not required <= fields or fields - required - timing:
            raise ValueError(f'Invalid yaw control columns in {path}: {header}')
        count = 0
        for count, row in enumerate(reader, 1):
            try:
                values = dict(zip(header, map(float, row), strict=True))
            except ValueError as exc:
                raise ValueError(f'Invalid yaw control row {count} in {path}') from exc
            if (not all(np.isfinite(v) for v in values.values()) or values['exchange'] != count
                    or any(values[col] != target for col, target in zip(commands, targets, strict=True))
                    or ('control_step_wall_s' in values and values['control_step_wall_s'] <= 0)):
                raise ValueError(f'Invalid yaw control values at exchange {count} in {path}')
        if count != exchanges:
            raise ValueError(f'Expected {exchanges} yaw exchanges in {path}, found {count}')


def native_columns(path, expected_units, end_s, *, dt=.025):
    with path.open(encoding='utf-8') as stream:
        names = next(line.split() for line in stream if line.split()[:1] == ['Time'])
        units = next(stream).split()
        unit_map = dict(zip(names, units, strict=True))
        if len(unit_map) != len(names):
            raise ValueError(f'Duplicate native channel in {path}')
        expected = {'Time': '(s)', **expected_units}
        for channel, unit in expected.items():
            if unit_map.get(channel) != unit:
                raise ValueError(f'{path}: {channel} requires {unit}, found {unit_map.get(channel)}')
        matrix = np.loadtxt(stream, usecols=[names.index(name) for name in expected], ndmin=2)
    if not np.isfinite(matrix).all():
        raise ValueError(f'Nonfinite required channel in {path}')
    time = matrix[:, 0]
    if dt == .025:
        time = validate_clock(time)
    if not np.isfinite(dt) or dt <= 0:
        raise ValueError('Expected a finite positive output interval')
    ticks = np.arange(round(end_s / dt) + 1) * dt
    if time.shape != ticks.shape or not np.allclose(time, ticks, rtol=0, atol=1e-8):
        raise ValueError(f'Expected complete native history, 0 through {end_s} s in {path}')
    return time, dict(zip(expected, matrix.T, strict=True))


def check_run(farm_dir, seconds, required_hash):
    from wfcrl.simul_utils import FASTInputFile
    ff = FASTInputFile(str(farm_dir / 'Case.fstf'))
    if float(ff['TMax']) != seconds:
        raise ValueError(f'Unexpected TMax in {farm_dir}')
    inflow_path = farm_dir / str(ff['InflowFile']).strip('"')
    inflow = FASTInputFile(str(inflow_path))
    bts = (inflow_path.parent / str(inflow['FileName_BTS']).strip('"')).resolve()
    if int(inflow['WindType']) != 3 or file_sha256(bts) != required_hash:
        raise ValueError(f'Inflow mismatch in {farm_dir}')
    log = (farm_dir / 'Case.solver.log').read_text(encoding='utf-8')
    if log.count('FAST.Farm terminated normally.') != 1 or re.search(r'FATAL ERROR|Aborting FAST', log, re.I):
        raise ValueError(f'Incomplete solver log in {farm_dir}')
    wake = re.findall(r'center of wake plane #\s*\d+ for turbine #\s*(\d+)', log, re.I)
    boundaries = re.findall(r'has passed the\s+((?:upper|lower)-most [XYZ])\s+boundary', log, re.I)
    downstream_limit = float(ff['X0_Low']) + (int(ff['NX_Low']) - 1) * float(ff['dX_Low'])
    return dict(local_bts=str(bts.relative_to(farm_dir.parent)), wind_sha256=required_hash,
                native_log_sha256=file_sha256(farm_dir / 'Case.solver.log'), normal_termination_count=1,
                x_max_low_grid_m=downstream_limit,
                bladed_dll_same_time_warnings=log.count('option was designed for an explicit-loose coupling'),
                wake_plane_notices_by_source_turbine=dict(Counter(wake)),
                wake_boundary_labels_printed=dict(Counter(boundaries)),
                other_warning_lines=sorted({ln.strip() for ln in log.splitlines()
                                           if re.search(r'warning|cutout|exceed', ln, re.I)
                                           and 'polar has constant data' not in ln.lower()}))


def delta(current, base):
    return 100 * (current - base) / base if base != 0 else None


def independent_del(values, duration, exponents):
    cycles = rainflow_four_point(values)
    ranges, means = rainflow_astm(values)
    own = Counter()
    for cycle in cycles:
        own[(cycle.range, cycle.mean)] += int(2 * cycle.count)
    reference = Counter(zip(ranges, means, strict=True))
    if own != reference:
        raise ValueError('The two ASTM half-cycle spectra disagree')
    results = {}
    for m in exponents:
        value = damage_equivalent_load(cycles, duration, m)
        external = float((.5 * np.sum(ranges ** m) / duration) ** (1 / m))
        error = abs(value - external) / external if external else abs(value)
        if error > 1e-10:
            raise ValueError(f'Independent DEL mismatch for m={m}: {error}')
        results[m] = (value, external, error)
    return results, sum(reference.values()) / 2


def paired_yaw(raw, out, spec, wind_hash, protocol_sha):
    plan = spec['yaw_fatigue']
    start, end = plan['window_s_inclusive']
    exponents = plan['del']['exponents']
    dirs = ('yaw_base', 'yaw_t2')
    receipts = [read_json(raw / name / 'inputs.json') for name in dirs]
    inputs = receipts[0]['generated_inputs_sha256']
    if inputs != receipts[1]['generated_inputs_sha256']:
        raise ValueError('Three-turbine inputs differ between baseline and yaw case')
    if any(r['protocol_sha256'] != protocol_sha or r['wind_sha256'] != wind_hash or
           r['solver_sha256'] != receipts[0]['solver_sha256'] for r in receipts):
        raise ValueError('Three-turbine receipt mismatch')
    geometry_files = sorted((raw / dirs[0] / '5MW_Baseline' / 'Airfoils').glob('*_coords.txt'))
    for p in geometry_files:
        rel = p.relative_to(raw / dirs[0])
        if file_sha256(p) != file_sha256(raw / dirs[1] / rel):
            raise ValueError(f'Unmatched airfoil coordinates {rel}')
    cases, power, spectra, paired_power, paired_del = {}, {}, {}, [], []
    max_error = 0.
    for name, targets in zip(dirs, plan['yaw_targets_deg'], strict=True):
        farm = raw / name / 'FarmInputs'
        result = check_run(farm, plan['solver_end_s'], wind_hash)
        if any(file_sha256(raw / name / rel) != expected for rel, expected in inputs.items()):
            raise ValueError(f'An input no longer matches the solver-start receipt for {name}')
        physical = read_json(farm / 'Case.physics.json')['turbines']
        if len(physical) != len(targets) or any(t['actual']['CompElast'] != 2 or
                t['checks']['beamdyn']['fidelity'] != 'reference' for t in physical):
            raise ValueError(f'Unexpected blade model for {name}')
        completion = read_json(farm / 'completion.json')
        if not (completion['normal_termination'] and completion['solver_processes_exited'] and
                completion['exchanges'] == plan['solver_end_s'] // 3 and completion['yaw_targets_deg'] == targets):
            raise ValueError(f'Incomplete controls for {name}')
        validate_yaw_controls(farm / 'yaw_control.csv', completion['exchanges'], targets)
        result.update(completion=completion, turbines=[])
        cases[name] = result
        for i, target in enumerate(targets, 1):
            path = farm / f'Case.T{i}.out'
            clock, moments, source = read_beamdyn(path)
            time, columns = native_columns(path, {'GenPwr': '(kW)', 'NacYaw': '(deg)'}, plan['solver_end_s'])
            if not np.array_equal(clock, time):
                raise ValueError('BeamDyn and generator clocks differ')
            window = window_slice(time, start, end)
            nac = columns['NacYaw'][window]
            error = np.abs((nac - target + 180.) % 360. - 180.)
            metric = dict(turbine=i, target_deg=target, mean_native_yaw_deg=float(nac.mean()),
                          mean_abs_yaw_error_deg=float(error.mean()), max_abs_yaw_error_deg=float(error.max()),
                          yaw_pass=bool(error.mean() <= plan['mean_absolute_native_yaw_error_limit_deg']),
                          mean_power_kW=float(columns['GenPwr'][window].mean()), retained_samples=len(nac),
                          native_path=str(path.relative_to(raw)), native_sha256=source['sha256'],
                          excluded_invalid_channels=source['excluded_invalid_channels'])
            result['turbines'].append(metric)
            power[name, i] = metric['mean_power_kW']
            for channel, values in moments.items():
                results, weighted_cycles = independent_del(values[window], end - start, exponents)
                for m, (own, ref, relerr) in results.items():
                    spectra[name, i, channel, m] = (own, ref, weighted_cycles, relerr)
                    max_error = max(max_error, relerr)
    for i in range(1, len(plan['layout_m']) + 1):
        a, b = (power[name, i] for name in dirs)
        paired_power.append(dict(turbine=f'T{i}', baseline_kW=a, yaw_kW=b, difference_kW=b-a,
                                 difference_percent=delta(b, a)))
    a, b = (sum(row[key] for row in paired_power) for key in ('baseline_kW','yaw_kW'))
    paired_power.append(dict(turbine='farm', baseline_kW=a, yaw_kW=b, difference_kW=b-a,
                             difference_percent=delta(b, a)))
    for (name, i, channel, m), refcase in spectra.items():
        if name != dirs[0]:
            continue
        yawcase = spectra[dirs[1], i, channel, m]
        base, yaw = refcase[0], yawcase[0]
        paired_del.append(dict(turbine=f'T{i}', blade=int(channel[1]), component=channel[2:], m=m,
            baseline_kNm=base / 1000, yaw_kNm=yaw / 1000, difference_kNm=(yaw-base)/1000,
            difference_percent=delta(yaw, base), weighted_cycles_baseline=refcase[2],
            weighted_cycles_yaw=yawcase[2], toolbox_baseline_kNm=refcase[1]/1000, toolbox_yaw_kNm=yawcase[1]/1000))
    primary = {(row['turbine'], row['blade'], row['component']): row for row in paired_del
               if row['m'] == plan['del']['primary_exponent']}
    joint = []
    for unit in paired_power[:-1]:
        for blade in (1, 2, 3):
            row = dict(turbine=unit['turbine'], blade=blade, mean_baseline_kW=unit['baseline_kW'],
                       mean_yaw_kW=unit['yaw_kW'], power_change_percent=unit['difference_percent'])
            for component in ('RootMxr', 'RootMyr'):
                load = primary[unit['turbine'], blade, component]
                for key in ('baseline_kNm', 'yaw_kNm', 'difference_percent'):
                    row[f'{component}_{key}'] = load[key]
            joint.append(row)
    write_rows(out / 'turbine_blades.csv', joint)
    write_rows(out / 'power.csv', paired_power)
    write_rows(out / 'blade_del.csv', paired_del)
    write_json(out / 'fatigue.json', dict(cases=cases, matched_scientific_inputs=len(inputs),
               matched_airfoil_coordinate_files=len(geometry_files), sha256_by_input=inputs,
               matched_range_mean_spectra=len(spectra)//len(exponents), matched_del=len(spectra),
               max_independent_del_relative_difference=max_error,
               power=paired_power, window_s=[start, end], equivalent_cycles=end-start,
               yaw_tracking_pass=all(t['yaw_pass'] for c in cases.values() for t in c['turbines'])))


def ua_study(raw, out, spec, wind_hash):
    plan = spec['single_turbine']
    start, end = plan['window_s_inclusive']
    variants = {'ua_off':'off', 'ua_official':'official', 'ua_polar':'polar_consistent',
                'ua_half':'polar_consistent'}
    rows, cases, metrics = [], {}, {}
    for case_name, variant in variants.items():
        root = raw / case_name
        study = read_json(root / 'comparison.json')
        run = study['results'][0]
        audit = read_json(root / 'audit.json')['cases'][0]
        if (run['status'] != 'completed' or run['variant'] != variant or not audit['all_channels_finite']
                or study['wind_box_sha256'] != wind_hash or audit['log_checks']['normal_termination_count'] != 1):
            raise ValueError(f'Invalid upstream audit in {case_name}')
        farm = root / variant / 'FarmInputs'
        checks = check_run(farm, end, wind_hash)
        physics = run['physics']
        ua_enabled = physics['requested']['dynamic_stall']
        parameters = physics['requested'].get('dynamic_stall_parameters', 'official')
        actual = physics['turbines'][0]['actual']
        if (ua_enabled != (variant != 'off') or actual['AFAeroMod'] != (2 if ua_enabled else 1)
                or (ua_enabled and (parameters != variant or actual['UAMod'] != 3))):
            raise ValueError(f'Unexpected aerodynamic input in {case_name}')
        source = farm / 'Case.T1.out'
        units = {k:'(kW)' if k == 'GenPwr' else '(kN-m)' for k in UA_CHANNELS}
        time, columns = native_columns(source, units, end)
        window = window_slice(time, start, end)
        if len(time[window]) != audit['samples']:
            raise ValueError(f'Statistics window mismatch in {case_name}')
        for channel in UA_CHANNELS:
            measured = statistics(time[window], columns[channel][window], m=10 if channel.startswith('Root') else 4)
            for key, value in measured.items():
                if not np.isclose(value, audit['metrics'][channel][key], rtol=1e-12, atol=1e-12):
                    raise ValueError(f'Saved metrics mismatch for {case_name}/{channel}/{key}')
        metrics[case_name] = audit['metrics']
        from wfcrl.simul_utils import FASTInputFile
        primary = FASTInputFile(str(farm / 'FFTest_WT1.fst'))
        aero = FASTInputFile(str((farm / str(primary['AeroFile']).strip('"')).resolve()))
        dt = float(primary['DT'])
        raw_aero = str(aero['DTAero']).strip('"').lower()
        aero_dt = dt if raw_aero == 'default' else float(raw_aero)
        target_dt = plan['structural_aero_dt_s'][1 if case_name == 'ua_half' else 0]
        if dt != target_dt or aero_dt != target_dt or float(primary['DT_Out']) != plan['output_dt_s']:
            raise ValueError(f'Step-size mismatch in {case_name}')
        coupling = float(FASTInputFile(str(farm / 'Case.fstf'))['DT_Low'])
        if coupling != plan['coupling_s']:
            raise ValueError(f'Unexpected communication step in {case_name}')
        checks.update(native_path=str(source.relative_to(raw)), native_sha256=file_sha256(source),
                      solver_sha256=study['solver_sha256'], metrics={k:audit['metrics'][k] for k in UA_CHANNELS},
                      samples=audit['samples'], structural_dt_s=dt, aero_dt_s=aero_dt, coupling_s=coupling,
                      log_checks=audit['log_checks'], completion=run['completion'],
                      du40_nodes=[n for n in audit['nodes'] if 'DU40' in n['airfoil']])
        cases[case_name] = checks
    if len({case['solver_sha256'] for case in cases.values()}) != 1:
        raise ValueError('Single-turbine cases use different solvers')
    nominal = raw / 'ua_polar' / 'polar_consistent'
    fine = raw / 'ua_half' / 'polar_consistent'
    suffixes = {'.bts', '.dat', '.txt', '.dll', '.so', '.dylib', '.fst', '.fstf'}
    half_inputs = [{p.relative_to(root): file_sha256(p) for p in root.rglob('*') if p.suffix.lower() in suffixes}
                   for root in (nominal, fine)]
    if half_inputs[0].keys() != half_inputs[1].keys():
        raise ValueError('Different input inventory in A3')
    changes = {}
    for path, digest in half_inputs[0].items():
        if digest == half_inputs[1][path]:
            continue
        before = (nominal / path).read_text(encoding='utf-8').splitlines()
        after = (fine / path).read_text(encoding='utf-8').splitlines()
        edits = [(a.split(), b.split()) for a, b in zip(before, after, strict=True) if a != b]
        if len(edits) != 1 or edits[0][0][1:] != edits[0][1][1:]:
            raise ValueError(f'A3 changed more than one input value in {path}')
        a, b = edits[0]
        changes[str(path)] = dict(parameter=a[1], nominal=a[0], half=b[0])
    if sorted(change['parameter'] for change in changes.values()) != ['DT', 'DTAero']:
        raise ValueError('A3 inputs differ beyond the structural and aerodynamic step')
    for name, variant in variants.items():
        p = metrics[name]['GenPwr']['mean']
        m = metrics[name]['RootMyc1']['mean']
        dp = delta(p, metrics['ua_off']['GenPwr']['mean'])
        dm = delta(m, metrics['ua_off']['RootMyc1']['mean'])
        rows.append(dict(case=name, variant=variant, dt_s=cases[name]['structural_dt_s'],
                    mean_GenPwr_kW=p, power_vs_nominal_off_percent=dp, mean_RootMyc1_kNm=m,
                    root_vs_nominal_off_percent=dm,
                    A4_power=('pass' if abs(dp)<=3 else 'fail') if name in ('ua_official','ua_polar') else 'reference' if name=='ua_off' else 'A3 only'))
    comparisons = []
    for channel in UA_CHANNELS:
        current, reference = metrics['ua_half'][channel], metrics['ua_polar'][channel]
        for metric, item in convergence(current, reference).items():
            comparisons.append(dict(channel=channel, metric=metric, unit=reference['unit'],
                               nominal=reference[metric], half_step=current[metric], **item))
    write_rows(out / 'ua_means.csv', rows)
    write_rows(out / 'ua_convergence.csv', comparisons)
    write_json(out / 'ua.json', dict(cases=cases, a4=rows, a3=comparisons, window_s=[start, end],
              a3_input_count=len(half_inputs[0]), a3_changed_inputs=changes,
              a3_original_pass_count=sum(row['original_relative_pass'] for row in comparisons),
              a3_protocol_pass_count=sum(row['suggested_pass'] for row in comparisons)))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--raw', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--protocol', type=Path, required=True)
    parser.add_argument('--scope', choices=('yaw','ua','all'), default='all')
    args = parser.parse_args()
    data = args.raw.resolve(strict=True)
    dest = args.output.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    protocol = read_json(args.protocol)
    manifest = read_json(data / 'inflow' / 'manifest.json')['boxes']
    if len(manifest) != 1 or manifest[0]['seed'] != protocol['inflow']['seed']:
        raise ValueError('Unexpected turbulence seed or source count')
    wind_hash = file_sha256(data / 'inflow' / manifest[0]['file'])
    if wind_hash != manifest[0]['sha256']:
        raise ValueError('Turbulence source hash does not match its generation manifest')
    if args.scope in ('ua','all'):
        ua_study(data, dest, protocol, wind_hash)
    if args.scope in ('yaw','all'):
        paired_yaw(data, dest, protocol, wind_hash, file_sha256(args.protocol))
