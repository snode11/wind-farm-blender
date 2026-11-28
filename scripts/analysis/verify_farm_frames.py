"""Verify ambient wind, wave phase, structural outputs and per-step timing from native histories."""

import argparse
import csv
import json
from pathlib import Path

import numpy as np

import sys as _sys
_ROOT = str(Path(__file__).resolve().parents[2])
if _ROOT not in _sys.path:  # direct path runs need the repository root for scripts.*
    _sys.path.insert(0, _ROOT)

from scripts.experiments.compare_fastfarm_offshore import native_table
from wfrl.inflow import file_sha256


def check_wind(case, log):
    receipt = json.loads((case / 'completion.json').read_text(encoding='utf-8'))
    if 'FAST.Farm terminated normally.' not in log.read_text(encoding='utf-8', errors='replace'):
        raise ValueError('Missing normal solver exit')
    steps = receipt['exchanges']
    records = list(map(json.loads, (case / 'feedback.jsonl').read_text(encoding='utf-8').splitlines()))
    if [r['exchange'] for r in records] != list(range(1, steps + 1)):
        raise ValueError('Incomplete MPI feedback history')
    cmds = [r['command'] for r in records if 'command' in r]
    if not cmds or any(c['effective_native_time_s'] <= 3 * c['after_exchange'] for c in cmds):
        raise ValueError('A future command with native feedback is required')
    source = case / 'FarmInputs' / 'Case.out'
    names, units, data = native_table(source, steps * 3)
    times = data[:, 0]
    if not np.array_equal(times, np.arange(steps + 1) * 3):
        raise ValueError('Incomplete ambient probe clock')
    record = json.loads(next((case / 'FarmInputs' / 'wind_conditions').glob('*.json')).read_text(encoding='utf-8'))
    prescribed = np.full(times.shape, record['live_wind']['initial_bearing_deg'])
    for command in cmds:
        prescribed[times >= command['effective_native_time_s']] = command['bearing_deg']
    probes = []
    for i in (1, 2, 3):
        indices = [names.index(f'W{i}VAmb{axis}') for axis in 'XY']
        if [units[k] for k in indices] != ['m/s', 'm/s']:
            raise ValueError('Unexpected ambient probe unit')
        x, y = data[:, indices].T
        bearing = (270.0 - np.degrees(np.arctan2(y, x))) % 360.0
        diff = np.abs((bearing - prescribed + 180.0) % 360.0 - 180.0)
        if diff.max() > 0.001 or np.any(np.hypot(x, y) < 1.0):
            raise ValueError(f'T{i} ambient bearing did not follow the active command')
        dis = data[:, names.index(f'W{i}VDisX')]
        path = case / 'FarmInputs' / f'Case.T{i}.out'
        _, _, turbine = native_table(path, steps * 3)
        if turbine[0, 0] != 0.0 or not np.allclose(
            np.diff(turbine[:, 0]), np.diff(turbine[:2, 0]), atol=1.0e-7, rtol=0.0
        ):
            raise ValueError(f'Incomplete T{i} turbine clock')
        probes.append(
            dict(
                turbine=i,
                maximum_bearing_error_deg=float(diff.max()),
                ambient_minus_disturbed_x_range_mps=[float((x - dis).min()), float((x - dis).max())],
                native_turbine_samples=len(turbine),
                native_output_sha256=file_sha256(path),
            )
        )
    return dict(
        seconds=steps * 3,
        exchanges=steps,
        process_id=receipt['native_pid'],
        commands=cmds,
        probes=probes,
        fixed_layout_m=[t['position_m'] for t in record['loaded_inputs']['turbines']],
        native_farm_sha256=file_sha256(source),
        native_farm_samples=len(times),
        normal_termination=True,
    )


def check_waves(aligned, rotated):
    runs = [json.loads((root / 'comparison.json').read_text(encoding='utf-8')) for root in (aligned, rotated)]
    fields = []
    details = []
    for root, run in zip((aligned, rotated), runs):
        (entry,) = run['results']
        physics = entry['physics']
        sea = physics['substructure']['requested']
        direction = physics['turbines'][0]['checks']['substructure']
        (farm,) = root.glob('*/FarmInputs')
        clock = None
        waves = []
        for i in (1, 2, 3):
            names, units, data = native_table(farm / f'Case.T{i}.out', run['seconds'])
            if units[names.index('Wave1Elev')] != 'm':
                raise ValueError('Wave elevation must be in metres')
            if clock is not None and not np.array_equal(clock, data[:, 0]):
                raise ValueError('Turbine clocks differ')
            clock = data[:, 0]
            waves.append(data[:, names.index('Wave1Elev')])
        fields.append(np.array(waves))
        details.append(
            dict(
                sea=sea,
                wave_solver_deg=direction['wave_solver_deg'],
                solver_positions=json.loads((farm / 'Case.direction.json').read_text(encoding='utf-8'))['transform'],
                physics_identity=physics['identity'],
                clocks_s=clock.tolist(),
                wave_std_m=np.std(waves, axis=1).tolist(),
                pairwise_wave_correlations=np.corrcoef(waves).tolist(),
            )
        )
    if (
        details[0]['sea'] != details[1]['sea']
        or details[0]['clocks_s'] != details[1]['clocks_s']
        or details[0]['solver_positions']['world_positions_m']
        != details[1]['solver_positions']['world_positions_m']
        or details[0]['wave_solver_deg'] == details[1]['wave_solver_deg']
    ):
        raise ValueError(
            'The two runs must have matching site, sea realization and native times in two wind frames'
        )
    maximum = np.max(np.abs(fields[1] - fields[0]), axis=1)
    if (
        np.any(maximum > 1.0e-4)
        or min(np.std(fields[0], axis=1)) < 0.01
        or np.max(np.abs(fields[0][0] - fields[0][1])) < 0.01
    ):
        raise ValueError('Spatial wave phase or its invariance under coordinate rotation is missing')
    return dict(
        site_wave_dir_deg=details[0]['sea']['direction_deg'],
        samples=len(details[0]['clocks_s']),
        max_same_turbine_difference_m=maximum.tolist(),
        tolerance_m=0.0001,
        models=details,
    )


def check_scene(case, log):
    from scripts.experiments.benchmark_beamdyn import summarize_metrics

    receipt = json.loads((case / 'result.json').read_text(encoding='utf-8'))
    with (case / 'steps.csv').open(newline='', encoding='utf-8') as stream:
        rows = list(csv.DictReader(stream))
    n = len(rows)
    if (
        n != receipt['steps']
        or not receipt['end']
        or [int(r['step']) for r in rows] != list(range(1, n + 1))
        or 'FAST.Farm terminated normally.' not in log.read_text(encoding='utf-8', errors='replace')
    ):
        raise ValueError('Incomplete product scene')
    clocks = np.array(
        [[float(row[name]) for name in ('monotonic_s', 'wall_s', 'solver_clock_s')] for row in rows]
    )
    torsion = np.array([[float(r[f'T{i}_tip_twist_deg']) for i in (1, 2, 3)] for r in rows])
    yaw = np.array([float(row['T2_yaw_deg']) for row in rows])
    if (
        not np.isfinite(clocks).all()
        or np.any(clocks[:, :2] <= 0.0)
        or not np.isfinite(torsion).all()
        or not np.isfinite(yaw).all()
        or not np.allclose(np.diff(clocks[:, 2]), receipt['interval_s'])
    ):
        raise ValueError('Invalid scene clocks or live tip torsion')
    elapsed = clocks[:, :2].max(axis=1)
    farm = case / receipt['farm']
    start = clocks[0, 2] - receipt['interval_s']
    stop = clocks[-1, 2]
    stats = [
        summarize_metrics(farm.with_name(f'Case.T{i}.out'), stop, discard=start, expected_dt=0.25)
        for i in (1, 2, 3)
    ]
    return dict(
        exchanges=n,
        native_start_s=start,
        native_end_s=stop,
        wall_budget_s=receipt['interval_s'],
        overrun_steps=(np.flatnonzero(elapsed > receipt['interval_s']) + 1).tolist(),
        maximum_step_s=float(elapsed.max()),
        mean_step_s=float(elapsed.mean()),
        reset_s=receipt['reset_wall_s'],
        finite_tip_channels=torsion.size,
        solver_sha256=receipt['solver_sha256'],
        wind_sha256=receipt['wind_sha256'],
        physics_identity=receipt['physics_identity'],
        physics_inputs_sha256=json.loads(farm.with_suffix('.physics.json').read_text(encoding='utf-8'))['inputs_sha256'],
        steps_sha256=file_sha256(case / 'steps.csv'),
        native_metrics=stats,
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='study', required=True)
    wind = sub.add_parser('wind')
    wind.add_argument('case', type=Path)
    wind.add_argument('log', type=Path)
    wave = sub.add_parser('waves')
    wave.add_argument('aligned', type=Path)
    wave.add_argument('rotated', type=Path)
    timing = sub.add_parser('timing')
    timing.add_argument('case', type=Path)
    timing.add_argument('log', type=Path)
    timing.add_argument('--reference', type=Path, help='measured stock scene timing JSON')
    args = parser.parse_args()
    if args.study == 'timing':
        result = check_scene(args.case, args.log)
        if args.reference:
            from scripts.experiments.benchmark_beamdyn import compare_metrics

            baseline = json.loads(args.reference.read_text(encoding='utf-8'))
            same_case = ('wind_sha256', 'physics_inputs_sha256', 'exchanges', 'native_start_s',
                         'native_end_s', 'wall_budget_s')
            if any(result[key] != baseline[key] for key in same_case):
                raise ValueError('Scene comparison requires matching wind, physics and native time windows')
            result['comparison_to_stock'] = compare_metrics(
                result['native_metrics'], baseline['native_metrics']
            )
    elif args.study == 'wind':
        result = check_wind(args.case, args.log)
    else:
        result = check_waves(args.aligned, args.rotated)
    print(json.dumps(result, indent=2, allow_nan=False))
