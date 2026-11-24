"""Run a continuous three-turbine episode with wind commands supplied between MPI exchanges."""

import argparse
import json
import math
import os
from pathlib import Path

import numpy as np

from scripts.experiments.compare_fastfarm_physics import owned_solver_processes
from wfrl.mpi_runtime import configure_local_mpi


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--fastfarm', type=Path, required=True)
    parser.add_argument('--seconds', type=int, default=150)
    parser.add_argument('--keep-wind-frames', action='store_true', help='retain all native VTK inputs for replay')
    parser.add_argument(
        '--stdin', action='store_true', help='enter a bearing or a blank line after each feedback sample'
    )
    args = parser.parse_args()
    steps, remainder = divmod(args.seconds, 3)
    if steps < 12 or remainder:
        parser.error('seconds must be a multiple of 3, at least 36')
    root, exe = args.output.resolve(), args.fastfarm.resolve(strict=True)
    root.mkdir(parents=True, exist_ok=False)
    os.chdir(root)
    configure_local_mpi()
    from wfcrl import environments  # register the native interface
    from wfcrl.interface import FastFarmInterface
    from wfcrl.simul_utils import FASTInputFile, create_ff_case
    from wfrl.solver_outputs import prepare_case

    farm = Path(
        create_ff_case(
            dict(
                num_turbines=3,
                xcoords=[0.0, 504.0, 1008.0],
                ycoords=[0.0] * 3,
                dt=3,
                max_iter=steps,
                speed=8.0,
                wind_time_series=None,
            ),
            str(root),
        )
    )
    prepare_case(farm)
    data = FASTInputFile(str(farm))
    data['NWindVel'] = 3
    data['WindVelX'], data['WindVelY'], data['WindVelZ'] = [0.0, 504.0, 1008.0], [0.0] * 3, [90.0] * 3
    data['OutList'] = list(data['OutList']) + [
        f'W{i}V{kind}{axis}' for i in (1, 2, 3) for kind in ('Amb', 'Dis') for axis in 'XYZ'
    ]
    data['OutFmt'] = '"ES16.8E3"'
    data.write(str(farm))
    itf = FastFarmInterface(
        3, str(farm), max_iter=steps, fast_farm_executable=str(exe), default_avg_window=1
    )
    itf.enable_live_wind(keep_frames=args.keep_wind_frames)
    itf.init()
    processes = owned_solver_processes(farm, exe)
    if len(processes) != 1:
        raise RuntimeError('Expected a single active native farm')
    with (root / 'feedback.jsonl').open('x', encoding='utf-8') as trace:
        for exchange in range(1, steps + 1):
            itf.update_command(yaw=np.zeros(3))
            power = itf.get_measure('power').tolist()
            sample = dict(
                exchange=exchange, hub_speed_mps=itf.get_measure('wind_speed').tolist(), power_w=power
            )
            bearing = None
            if args.stdin and exchange < steps - 2:
                print(json.dumps(sample), flush=True)
                try:
                    value = input().strip()
                except EOFError:
                    value = ''
                if value:
                    bearing = float(value)
            elif not args.stdin and exchange in (steps // 3, 2 * steps // 3):
                # The requested angle depends on the native feedback received at this exchange.
                delta = 10.0 + abs(math.fmod(power[1] / 1000.0, 7.0))
                bearing = 270.0 + (delta if exchange == steps // 3 else -delta)
            if bearing is not None:
                sample['command'] = itf.set_wind_direction(bearing)
            trace.write(json.dumps(sample, allow_nan=False) + '\n')
            trace.flush()
    for process in processes:
        process.wait(timeout=120)
    (root / 'completion.json').write_text(
        json.dumps(
            dict(
                native_pid=processes[0].pid,
                exchanges=steps,
                input_mode='stdin' if args.stdin else 'native_power_feedback',
                wind_record=itf.wind_record['record_path'],
            ),
            indent=2,
        )
        + '\n',
        encoding='utf-8',
    )


if __name__ == '__main__':
    main()
