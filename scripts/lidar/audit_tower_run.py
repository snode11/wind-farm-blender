"""Audit completed flexible-tower source channels without altering the raw probe."""
import argparse
import json
from pathlib import Path

import numpy as np

from scripts.lidar._atomic_output import write_text
from scripts.lidar.validate_farm_run import (
    PITCH_TOLERANCE, TURBINES, digest, input_value, interval_inputs, interval_mask,
    native_output, output_frequency, verify_control,
)


def audit(probe, log, output):
    probe, log, output = map(Path, (probe, log, output))
    if output.resolve() in (probe.resolve(), log.resolve()):
        raise ValueError('Audit output must be separate from the source probe and log')
    report = json.loads(probe.read_bytes())
    if report.get('tower') != 'flexible':
        raise ValueError('Expected a flexible tower run')
    verify_control(report, 60.)
    if 'FAST.Farm terminated normally.' not in log.read_text(encoding='utf-8'):
        raise ValueError('Solver did not terminate normally')
    farm = Path(report['case_dir']) / 'FarmInputs'
    inputs = interval_inputs(farm)
    structural_inputs = {fst.parent / input_value(fst, 'EDFile') for fst in inputs.values()}
    if not structural_inputs:
        structural_inputs = set(farm.glob('*ElastoDyn*.dat'))
    for path in structural_inputs:
        for key in ('TwFADOF1', 'TwFADOF2', 'TwSSDOF1', 'TwSSDOF2'):
            if input_value(path, key).lower() != 'true':
                raise ValueError('Tower mode disabled: ' + key)
    report['tower_checks'] = []
    report['source_outputs'] = {}
    for tid in TURBINES:
        path = farm / f'Case.{tid}.out'
        columns, report['source_outputs'][tid], _ = native_output(path)
        fps = output_frequency(report, inputs.get(tid))
        mask = interval_mask(columns['Time'], 117., 60., fps)
        if not all(np.isfinite(v).all() for v in columns.values()):
            raise ValueError('Nonfinite source output')
        displacement = np.column_stack([columns[k][mask] for k in ('YawBrTDxt', 'YawBrTDyt', 'YawBrTDzt')])
        maximum = float(np.linalg.norm(displacement, axis=1).max())
        if maximum < .001:
            raise ValueError('No measured tower motion')
        for b in (1, 2, 3):
            key = f'BlPitch{b}'
            if key not in columns:
                raise ValueError(f'Missing {tid} pitch channel: {key}')
            pitch = columns[key][mask]
            if pitch.min() < -PITCH_TOLERANCE or pitch.max() > 90. + PITCH_TOLERANCE:
                raise ValueError(f'Pitch validation failed for {tid} {key}')
        rpm = columns['RotSpeed'][mask]
        report['tower_checks'].append(dict(
            turbine_id=tid, samples=int(mask.sum()), output_fps=fps,
            displacement_min_m=displacement.min(0).tolist(), displacement_max_m=displacement.max(0).tolist(),
            tower_top_max_displacement_m=maximum, rpm_range=[float(rpm.min()), float(rpm.max())]))
    report['input_hashes'] = {str(f.relative_to(farm)): digest(f) for f in farm.iterdir()
                              if f.is_file() and f.suffix in ('.fst', '.fstf', '.dat', '.bts')}
    report.update(original_probe_sha256=digest(probe), solver_log_sha256=digest(log),
                  segment=dict(start_s=117., end_s=177.))
    write_text(output, json.dumps(report, indent=2, allow_nan=False) + '\n')
    print(json.dumps(report['tower_checks'], indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('probe')
    parser.add_argument('log')
    parser.add_argument('output')
    args = parser.parse_args()
    audit(args.probe, args.log, args.output)
