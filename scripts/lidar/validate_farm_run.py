"""Audit native outputs on the displayed interval and retain the original control evidence."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex

import numpy as np

from scripts.lidar._atomic_output import write_text


TURBINES = ('T1', 'T2', 'T3')
COMPLETE = 'CONTROL_PROBE_COMPLETE'
# One 8 deg/s actuator step at the fixed 0.00625 s controller period.
PITCH_TOLERANCE = 8 * .00625


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def input_field(text, key, path):
    pattern = re.compile(r'^[ \t]*("[^"\r\n]+"|\S+)[ \t]+' + re.escape(key) + r'(?=\s|$)', re.M)
    values = pattern.findall(text)
    if len(values) != 1:
        raise ValueError(f'{path}: expected exactly one {key}')
    return values[0].strip('"')


def input_value(path, key):
    return input_field(path.read_text(encoding='utf-8'), key, path)


def native_output(path):
    """Read and hash the same source bytes. Malformed rows cannot be skipped."""
    with path.open('rb') as stream:
        stat = os.fstat(stream.fileno())
        raw = stream.read()
    lines = raw.splitlines()
    headers = [i for i, line in enumerate(lines) if line.lstrip().startswith(b'Time')
               and line.split(maxsplit=1)[0] == b'Time']
    if len(headers) != 1 or headers[0] + 1 >= len(lines):
        raise ValueError(f'Missing or ambiguous channel header in {path}')
    header = headers[0]
    names = lines[header].decode('latin-1').split()
    if len(names) != len(set(names)) or len(names) != len(lines[header + 1].split()):
        raise ValueError(f'Invalid channel header in {path}')
    rows = (line.replace(b'D', b'E').replace(b'd', b'e') for line in lines[header + 2:] if line.strip())
    try:
        values = np.loadtxt(rows, ndmin=2, comments=None)
    except ValueError as exc:
        raise ValueError(f'Malformed native output row in {path}') from exc
    if values.shape[0] == 0 or values.shape[1] != len(names):
        raise ValueError(f'Missing or malformed native output rows in {path}')
    return dict(zip(names, values.T)), hashlib.sha256(raw).hexdigest(), (stat.st_dev, stat.st_ino)


def turbine_inputs(farm):
    """Resolve the active FAST input for each turbine in FAST.Farm table order."""
    path = farm / 'Case.fstf'
    text = path.read_text(encoding='utf-8')
    if int(input_field(text, 'NumTurbines', path)) != len(TURBINES):
        raise ValueError('Expected three turbines in the raw farm input')
    lines = [line for line in text.splitlines() if line.strip()]
    headers = [i for i, line in enumerate(lines) if line.split()[0] == 'WT_X' and 'WT_FASTInFile' in line.split()]
    if len(headers) != 1:
        raise ValueError(f'{path}: missing or ambiguous turbine input table')
    index = headers[0]
    column = lines[index].split().index('WT_FASTInFile')
    rows = [shlex.split(line) for line in lines[index + 2:index + 2 + len(TURBINES)]]
    if len(rows) != len(TURBINES) or any(len(row) <= column for row in rows):
        raise ValueError(f'{path}: incomplete turbine input table')
    return {tid: farm / row[column] for tid, row in zip(TURBINES, rows)}


def interval_inputs(farm):
    if (farm / 'Case.fstf').is_file():
        return turbine_inputs(farm)
    return {tid: path for i, tid in enumerate(TURBINES, 1)
            if (path := farm / f'FFTest_WT{i}.fst').is_file()}


def positive_number(value, label):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value <= 0):
        raise ValueError('Invalid ' + label)
    return value


def output_frequency(report, fst):
    declared = report.get('output_fps')
    if declared is not None:
        positive_number(declared, 'source output frequency')
    if fst is not None:
        value = input_value(fst, 'DT_Out')
        if value.lower() == 'default':
            value = input_value(fst, 'DT')
        fps = 1 / positive_number(float(value), 'raw output period')
        if declared is not None and not math.isclose(declared, fps, rel_tol=1e-12):
            raise ValueError(f'Source output frequency disagrees with {fst}')
        return fps
    return positive_number(declared, 'source output frequency')


def interval_mask(times, start, duration, fps):
    times = np.asarray(times, dtype=float)
    positive_number(duration, 'interval duration')
    if not math.isfinite(start) or times.ndim != 1 or not np.isfinite(times).all() or np.any(np.diff(times) <= 0):
        raise ValueError('Invalid or unordered source interval clock')
    end = start + duration
    tolerance = min(1e-8, .25 / fps)
    intervals = round(duration * fps)
    keep = (times >= start - tolerance) & (times <= end + tolerance)
    selected = times[keep]
    if (abs(duration - intervals / fps) > tolerance or selected.size != intervals + 1
            or not np.allclose(selected, start + np.arange(selected.size) / fps, rtol=0, atol=tolerance)):
        raise ValueError('Incomplete or off-grid source interval')
    return keep


def verify_control(report, duration):
    if report.get('status') != COMPLETE or report.get('error'):
        raise ValueError(f"Source control probe {report.get('status')}: {report.get('error') or 'no completion'}")
    period = positive_number(report.get('control_period_s'), 'control period')
    records = report.get('records')
    if not isinstance(records, list) or not records or len(records) * period < duration - 1e-8:
        raise ValueError('Incomplete control records for the interval')
    policy = report.get('policy') or {}
    obs_keys = policy.get('obs_keys')
    if not isinstance(obs_keys, list) or not obs_keys:
        raise ValueError('Missing control observation contract')
    obs_shape = (len(TURBINES), len(obs_keys) + int(bool(policy.get('obs_duty'))))
    for step, row in enumerate(records, 1):
        if not isinstance(row, dict) or type(row.get('step')) is not int or row['step'] != step:
            raise ValueError(f'Missing or unordered control step {step}')
        for key in ('normalized_obs', 'policy_delta_deg', 'bounded_delta_deg', 'previous_yaw_deg', 'returned_yaw_deg'):
            values = np.asarray(row.get(key))
            shape = obs_shape if key == 'normalized_obs' else (len(TURBINES),)
            if values.dtype.kind not in 'fiu' or values.shape != shape or not np.isfinite(values).all():
                raise ValueError(f'Invalid control {key} at step {step}')


def physical_check(columns, selected, tid):
    required = ('RotSpeed', 'YawPzn', 'BlPitch1', 'BlPitch2', 'BlPitch3')
    missing = set(required) - columns.keys()
    if missing:
        raise ValueError('Missing physical interval channels: ' + ', '.join(sorted(missing)))

    def bounds(key):
        values = columns[key][selected]
        if not np.isfinite(values).all():
            return None
        return [float(values.min()), float(values.max())]

    rpm = bounds('RotSpeed')
    pitches = {key: bounds(key) for key in required[2:]}
    finite = all(np.isfinite(v).all() for v in columns.values())
    pitch_range = None
    if all(p is not None for p in pitches.values()):
        pitch_range = [min(p[0] for p in pitches.values()), max(p[1] for p in pitches.values())]
    passed = (finite and rpm[0] > 0 and rpm[1] <= 12.2
              and pitch_range[0] >= -PITCH_TOLERANCE and pitch_range[1] <= 90. + PITCH_TOLERANCE)
    return dict(turbine_id=tid, samples=int(selected.sum()), rpm_range=rpm, pitch_deg_range=pitch_range,
                pitch_deg_ranges=pitches, yaw_deg_range=bounds('YawPzn'),
                pitch_tolerance_deg=PITCH_TOLERANCE, finite=finite, passed=bool(passed))


def validate(probe, solver_log, output, start=117., duration=60., legacy_yaw_radians=False):
    probe, solver_log, output = map(Path, (probe, solver_log, output))
    if output.exists():
        raise FileExistsError(output)
    if 'FAST.Farm terminated normally.' not in solver_log.read_text(errors='replace', encoding='utf-8'):
        raise ValueError('Solver did not finish')
    report = json.loads(probe.read_bytes())
    farm = Path(report['case_dir']) / 'FarmInputs'
    inputs = interval_inputs(farm)
    report.update(original_probe_sha256=digest(probe), original_probe_status=report['status'],
                  solver_log_sha256=digest(solver_log), segment=dict(start_s=start, end_s=start + duration))
    checks = []
    report['source_outputs'] = {}
    for tid in TURBINES:
        path = farm / f'Case.{tid}.out'
        try:
            columns, report['source_outputs'][tid], _ = native_output(path)
            fps = output_frequency(report, inputs.get(tid))
            selected = interval_mask(columns['Time'], start, duration, fps)
            check = physical_check(columns, selected, tid)
            check['output_fps'] = fps
        except ValueError as exc:
            check = dict(turbine_id=tid, passed=False, finite=None, error=str(exc))
        checks.append(check)

    physical_passed = all(c['passed'] for c in checks)
    report['physical_interval_audit'] = dict(status='PASSED' if physical_passed else 'FAILED', checks=checks)
    report.setdefault('physical_checks', checks)
    errors = [] if physical_passed else ['Physical interval validation failed']
    try:
        verify_control(report, duration)
    except ValueError as exc:
        errors.append(str(exc))
        report['control_audit_error'] = str(exc)
    if errors and report['status'] == COMPLETE:
        report['status'] = 'FAILED'

    if legacy_yaw_radians:
        corrected = []
        for row in report.get('records') or ():
            if not isinstance(row, dict):
                continue
            raw = row.get('measured_yaw_deg')
            degrees = None if raw is None else [None if x is None else math.degrees(x) for x in raw]
            corrected.append(dict(row, measured_yaw_rad=raw, measured_yaw_deg=degrees))
        report['corrected_records'] = corrected
        report['trace_unit_correction'] = 'corrected_records converts recorded MPI yaw from radians to degrees'
    write_text(output, json.dumps(report, indent=2, allow_nan=False), exclusive=True)
    if errors:
        raise ValueError('. '.join(errors))
    print(json.dumps(checks), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('probe')
    parser.add_argument('solver_log')
    parser.add_argument('output')
    parser.add_argument('--legacy-yaw-radians', action='store_true')
    args = parser.parse_args()
    validate(args.probe, args.solver_log, args.output, legacy_yaw_radians=args.legacy_yaw_radians)
