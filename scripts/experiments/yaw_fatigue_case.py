"""Run a yaw-only three-turbine case and retain native commands, feedback and model identity."""

import argparse
import csv
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import numpy as np

from wfrl.inflow import file_sha256
from scripts.experiments.audit_fastfarm_physics import prepare_diagnostics
from scripts.experiments.compare_fastfarm_physics import owned_solver_processes, wait_for_normal_termination
from wfrl.mpi_runtime import configure_local_mpi


def yaw_commands(yaw, steps, schedule, rate_deg_s=None):
    command = np.asarray(yaw, dtype=float)
    if command.ndim != 1 or not len(command) or not np.isfinite(command).all():
        raise ValueError('Expected one finite yaw target per turbine')
    changes = {}
    for item in schedule:
        start, targets = item['start_s'], np.asarray(item['yaw_deg'], dtype=float)
        if (type(start) is not int or start < 0 or start >= steps * 3 or start % 3
                or (changes and start <= max(changes)) or targets.shape != command.shape
                or not np.isfinite(targets).all()):
            raise ValueError('Invalid yaw schedule boundary or targets')
        changes[start] = targets
    if schedule and 0 not in changes:
        raise ValueError('The yaw schedule must specify its initial command')
    if rate_deg_s is not None and (not np.isfinite(rate_deg_s) or rate_deg_s <= 0):
        raise ValueError('yaw rate must be finite and positive')
    target = command
    for step in range(steps):
        target = changes.get(step * 3, target)
        command = (target if rate_deg_s is None else
                   command + np.clip(target - command, -3 * rate_deg_s, 3 * rate_deg_s))
        yield command


def run_worker(farm, executable, yaw, steps, timeout, schedule=(), rate_deg_s=None):
    configure_local_mpi()
    from wfcrl import environments  # registers the native simulator
    from wfcrl.interface import FastFarmInterface

    interface = FastFarmInterface(len(yaw), str(farm), max_iter=steps,
                                 fast_farm_executable=str(executable), default_avg_window=1)
    interface.set_wind_request_context(dict(wind_speed=None, wind_direction=None),
                                       record_dir=farm.parent / 'wind_conditions')
    start = time.monotonic()
    clock_start = time.time_ns()
    interface.init()
    processes = owned_solver_processes(farm, executable)
    with (farm.parent / 'yaw_control.csv').open('x', newline='', encoding='utf-8') as stream:
        writer = csv.writer(stream)
        names = [f'T{i+1}' for i in range(len(yaw))]
        writer.writerow(['exchange'] + [f'{n}_command_deg' for n in names] +
                        [f'{n}_feedback_deg' for n in names] + ['control_step_wall_s', 'control_step_realtime_clock_s'])
        for step, command in enumerate(yaw_commands(yaw, steps, schedule, rate_deg_s), start=1):
            clock_boundary = time.time_ns()
            exchanged_at = time.monotonic()
            interface.update_command(yaw=command)
            elapsed = time.monotonic() - exchanged_at
            clock_elapsed = (time.time_ns() - clock_boundary) / 1.e9
            writer.writerow([step, *command, *np.degrees(interface.get_measure('yaw')), elapsed, clock_elapsed])
            stream.flush()
    wait_for_normal_termination(farm.with_suffix('.solver.log'), timeout)
    for process in processes:
        process.wait(timeout=timeout)
    receipt = dict(wall_seconds=time.monotonic() - start, realtime_clock_seconds=(time.time_ns()-clock_start)/1.e9,
                   solver_pids=[p.pid for p in processes],
                   exchanges=steps, yaw_targets_deg=yaw, external_pitch=False, external_torque=False,
                   normal_termination=True, solver_processes_exited=True)
    if schedule:
        receipt['yaw_schedule'] = schedule
        receipt['command_rate_limit_deg_s'] = rate_deg_s
        del receipt['yaw_targets_deg']
    (farm.parent / 'completion.json').write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf-8')


def run(args):
    from wfcrl.simul_utils import FASTInputFile, create_ff_case
    from wfrl.solver_outputs import prepare_case
    from wfcrl.fastfarm_physics import configure_physics, write_physics_record

    protocol = args.protocol.resolve(strict=True)
    spec = json.loads(protocol.read_text(encoding='utf-8'))
    study = spec['yaw_fatigue']
    candidate = study.get('research_beamdyn_preset')
    if candidate is not None and (candidate not in ('span24', 'span24_500', 'span24_520') or not study['physics'].get('blade_torsion')
                                  or study['physics'].get('blade_torsion_fidelity') != 'fast'):
        raise ValueError('the 24-section research candidates require the verified fast base deck')
    case = args.output.resolve()
    bts = args.wind_box.resolve(strict=True)
    executable = args.fastfarm.resolve(strict=True)
    x, y = zip(*study['layout_m'])
    duration = study['solver_end_s']
    if type(duration) is not int or duration < 3 or duration % 3:
        raise ValueError('solver_end_s must be a positive multiple of three seconds')
    steps = duration // 3
    schedule = study['yaw_schedule'] if args.control == 'scheduled' else []
    rate_deg_s = study.get('command_rate_limit_deg_s') if schedule else None
    if args.control == 'scheduled':
        if not schedule:
            raise ValueError('scheduled control requires at least one target')
        yaw = schedule[0]['yaw_deg']
    else:
        yaw = study['yaw_targets_deg'][0 if args.control == 'baseline' else 1]
    if len(yaw) != len(x):
        raise ValueError('yaw target count must match the number of turbines')
    next(yaw_commands(yaw, steps, schedule, rate_deg_s))
    if args.threads < 1 or not np.isfinite(args.timeout) or args.timeout <= 0:
        raise ValueError('threads and timeout must be positive')
    case.mkdir(parents=True, exist_ok=False)
    os.chdir(case)
    physics = study['physics']
    farm = Path(create_ff_case(dict(num_turbines=len(x), xcoords=list(x), ycoords=list(y), dt=3,
                max_iter=steps, speed=spec['inflow']['wind_speed_m_s'], wind_time_series=str(bts),
                physics=physics), str(case))).resolve()
    prepare_case(str(farm), physics)
    prepare_diagnostics(farm, output_dt=study['output_dt_s'])
    for turbine in FASTInputFile(str(farm))['WindTurbines']:
        primary = farm.parent / str(turbine[3]).strip('"')
        ed_path = primary.parent / str(FASTInputFile(str(primary))['EDFile']).strip('"')
        ed = FASTInputFile(str(ed_path))
        names = {name.strip('"').upper() for line in ed['OutList'] for name in line.replace(',', ' ').split()}
        if 'NACYAW' not in names:
            ed['OutList'] = list(ed['OutList']) + ['NacYaw']
            ed.write(str(ed_path))
    physics_record = configure_physics(str(farm), physics)
    write_physics_record(str(farm), physics_record)
    if candidate:
        from scripts.experiments.benchmark_beamdyn import CANDIDATES, apply_candidate
        record = farm.with_suffix('.physics.json')
        original_record = farm.with_name('Case.baseline-physics.json')
        record.rename(original_record)
        geometry = apply_candidate(farm, CANDIDATES[candidate])
        beam = FASTInputFile(str(geometry))
        sections = geometry.parent / beam['BldFile'].strip('"')
        research = dict(schema='research-beamdyn-span.v1', preset=candidate, solver_dt_s=CANDIDATES[candidate]['DT'],
                        baseline_record=original_record.name,
                        baseline_sha256=file_sha256(original_record), geometry=str(geometry.relative_to(case)),
                        sections=str(sections.relative_to(case)), gauges=list(map(int, beam['OutNd'])))
        record.write_text(json.dumps(research, indent=2) + '\n', encoding='utf-8')
    inputs = {str(p.relative_to(case)): file_sha256(p) for p in sorted(case.rglob('*'))
              if p.suffix.lower() in {'.fstf', '.fst', '.dat', '.dll', '.dylib', '.bts', '.so'} and p.is_file()}
    receipt = dict(protocol_sha256=file_sha256(protocol), wind_sha256=file_sha256(bts), solver_sha256=file_sha256(executable),
                   generated_inputs_sha256=inputs, omp_threads=args.threads,
                   native_physics_sha256=file_sha256(farm.with_suffix('.physics.json')),
                   output_dt_s=study['output_dt_s'])
    (case / 'inputs.json').write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf-8')
    command = [sys.executable, str(Path(__file__).resolve()), 'worker', str(farm), str(executable),
               str(steps), str(args.timeout), json.dumps(schedule), json.dumps(rate_deg_s), *map(str, yaw)]
    with farm.with_suffix('.solver.log').open('xb') as stream:
        proc = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT,
                                env={**os.environ, 'OMP_NUM_THREADS': str(args.threads)},
                                start_new_session=True)
        try:
            code = proc.wait(timeout=args.timeout)
        except BaseException:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
            raise
        if code:
            raise RuntimeError(f'Solver worker exited {code}. See {farm.with_suffix(".solver.log")}')


if __name__ == '__main__':
    if sys.argv[1:2] == ['worker']:
        run_worker(Path(sys.argv[2]), Path(sys.argv[3]), list(map(float, sys.argv[8:])),
                   int(sys.argv[4]), float(sys.argv[5]), json.loads(sys.argv[6]), json.loads(sys.argv[7]))
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument('--protocol', type=Path, required=True)
        parser.add_argument('--output', type=Path, required=True)
        parser.add_argument('--wind-box', type=Path, required=True)
        parser.add_argument('--fastfarm', type=Path, required=True)
        parser.add_argument('--control', choices=('baseline', 't2', 'scheduled'), required=True)
        parser.add_argument('--threads', type=int, default=3)
        parser.add_argument('--timeout', type=float, default=7200.)
        run(parser.parse_args())
