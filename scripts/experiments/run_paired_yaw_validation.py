"""Run the matched FAST.Farm cases in separate native working directories."""

import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys

from wfrl.mpi_runtime import configure_local_mpi


CASES = ('yaw_base', 'yaw_t2', 'ua_half', 'ua_off', 'ua_official', 'ua_polar')


def launch(name, args, spec, bts):
    root = args.raw.resolve()
    repo = Path(__file__).resolve().parents[2]
    exe = args.fastfarm.resolve(strict=True)
    working = root / ('work_' + name)
    working.mkdir()
    env = {**os.environ, 'OMP_NUM_THREADS': '1', 'OPENBLAS_NUM_THREADS': '1',
           'PYTHONDONTWRITEBYTECODE': '1', 'MPLCONFIGDIR': str(working / 'mpl'),
           'PYTHONPATH': os.pathsep.join(str(p) for p in (repo / 'wfcrl-env', repo / 'blender_frontend', repo))}
    configure_local_mpi(env)
    if name.startswith('yaw_'):
        command = [sys.executable, '-m', 'scripts.experiments.yaw_fatigue_case', '--protocol',
                   str(args.protocol.resolve()), '--output', str(root / name), '--wind-box', str(bts),
                   '--fastfarm', str(exe), '--control', 'baseline' if name == 'yaw_base' else 't2']
    else:
        variant = {'ua_off': 'off', 'ua_official': 'official', 'ua_polar': 'polar_consistent',
                   'ua_half': 'polar_consistent'}[name]
        command = [sys.executable, '-c',
                   'import sys; from pathlib import Path; from scripts.experiments.compare_dynamic_stall '
                   'import run_group; run_group(Path(sys.argv[1]), [sys.argv[2]], int(sys.argv[6]), '
                   'float(sys.argv[7]), Path(sys.argv[3]), 3600., wind_box=Path(sys.argv[4]), '
                   'step_scale=float(sys.argv[5]))', str(root / name), variant, str(exe), str(bts),
                   '.5' if name == 'ua_half' else '1', str(spec['single_turbine']['window_s_inclusive'][1]),
                   str(spec['inflow']['wind_speed_m_s'])]
    print('Starting', name, flush=True)
    with (root / (name + '.log')).open('xb') as log:
        result = subprocess.run(command, cwd=working, env=env, stdout=log, stderr=subprocess.STDOUT)
    print('Finished', name, 'exit', result.returncode, flush=True)
    return result.returncode


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--raw', required=True, type=Path)
    parser.add_argument('--fastfarm', required=True, type=Path)
    parser.add_argument('--protocol', type=Path, default=Path(__file__).with_name('yaw_fatigue_ua_s73.json'))
    parser.add_argument('--cases', nargs='+', choices=CASES, default=CASES)
    parser.add_argument('--workers', type=int, default=4)
    args = parser.parse_args()
    if args.workers < 1 or len(set(args.cases)) != len(args.cases):
        parser.error('Provide a positive worker count and unique case names')
    spec = json.loads(args.protocol.read_text(encoding='utf-8'))
    manifest_dir = args.raw.resolve() / 'inflow'
    boxes = json.loads((manifest_dir / 'manifest.json').read_text(encoding='utf-8'))['boxes']
    wanted = spec['inflow']
    boxes = [b for b in boxes if b['seed'] == wanted['seed'] and
             b['wind_speed_mps'] == wanted['wind_speed_m_s'] and b['target_hub_ti_percent'] == wanted['ti_percent']]
    if len(boxes) != 1:
        parser.error('The protocol requires one matching wind file')
    bts = (manifest_dir / boxes[0]['file']).resolve(strict=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        jobs = [pool.submit(launch, name, args, spec, bts) for name in args.cases]
        exit_codes = [job.result() for job in jobs]
    sys.exit(int(any(exit_codes)))
