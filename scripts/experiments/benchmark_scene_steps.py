"""Time complete SceneRuntime steps, including FAST.Farm control and native telemetry."""

import argparse
import csv
import json
import os
import time
from pathlib import Path

import numpy as np

from wfrl.mpi_runtime import configure_local_mpi


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--wind-box', type=Path, required=True)
    parser.add_argument('--fastfarm', type=Path, required=True)
    parser.add_argument('--steps', type=int, default=200)
    args = parser.parse_args()
    if args.steps < 1:
        parser.error('steps must be positive')
    root, bts, exe = (
        args.output.resolve(),
        args.wind_box.resolve(strict=True),
        args.fastfarm.resolve(strict=True),
    )
    root.mkdir(parents=True, exist_ok=False)
    configure_local_mpi()
    os.environ['WFCRL_FASTFARM_EXECUTABLE'] = str(exe)
    from wfrl import fastfarm_driver, paths
    from wfrl.scene.schema import from_dict
    from wfrl.scene.runtime import SceneRuntime
    from wfrl.inflow import file_sha256

    os.chdir(root)
    paths.RUNS = str(root / 'records')
    scene = from_dict(
        dict(
            name='compact24',
            backend='fastfarm',
            dt=3,
            controls=['yaw'],
            layout=[dict(id=f'T{i+1}', x=504.0 * i, y=0.0) for i in range(3)],
            inflow=dict(turbulence=str(bts)),
            physics=dict(blade_torsion=True, blade_torsion_fidelity='compact24'),
        )
    )
    # reset returns the first control observation within the scene step budget.
    runtime = SceneRuntime(scene, max_steps=args.steps + 1)
    started = time.time_ns()
    try:
        runtime.reset()
        reset_s = (time.time_ns() - started) / 1e9
        farmer = Path(runtime.driver.env.mdp.interface._simul_file).resolve()
        with (root / 'steps.csv').open('x', newline='', encoding='utf-8') as stream:
            writer = csv.writer(stream)
            writer.writerow(
                [
                    'step',
                    'monotonic_s',
                    'wall_s',
                    'solver_clock_s',
                    'T2_yaw_deg',
                    'T1_tip_twist_deg',
                    'T2_tip_twist_deg',
                    'T3_tip_twist_deg',
                ]
            )
            for step in range(1, args.steps + 1):
                delta = np.zeros(3)
                if 60 < step <= 63:
                    delta[1] = 0.9
                elif 130 < step <= 133:
                    delta[1] = -0.9
                boundary, wall = time.perf_counter_ns(), time.time_ns()
                runtime.step(delta)
                elapsed_wall, elapsed = (time.time_ns() - wall) / 1e9, (
                    time.perf_counter_ns() - boundary
                ) / 1e9
                m = runtime.last_measure
                writer.writerow(
                    [
                        step,
                        elapsed,
                        elapsed_wall,
                        m['solver_clock']['value'],
                        m['yaw_measured'][1],
                        *m['tip_torsion_1'],
                    ]
                )
                stream.flush()
                if runtime.done and step < args.steps:
                    raise RuntimeError(f'Scene stopped after {step} requested steps')
        result = dict(
            steps=args.steps,
            reset_wall_s=reset_s,
            process_wall_s=(time.time_ns() - started) / 1e9,
            farm=str(farmer.relative_to(root)),
            solver_sha256=file_sha256(exe),
            wind_sha256=file_sha256(bts),
            physics_identity=runtime.driver.physics_record['identity'],
            end=runtime.done,
            interval_s=scene.dt,
            timing_scope='complete SceneRuntime.step, two host clocks',
        )
    finally:
        runtime.close(purge=False, strict=True)
    (root / 'result.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
