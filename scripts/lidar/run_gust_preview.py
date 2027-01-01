"""Prepare/run deterministic prescribed-inflow gust preview (visual inspection only)."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.lidar.run_physics import prepare, replace, resolve_executable


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--name', default='down-gust-v2-14ms')
    p.add_argument('--mean-wind', type=float, default=14.0)
    p.add_argument('--ti', type=float, default=.18)
    p.add_argument('--gust-increment', type=float, default=5.0)
    p.add_argument('--duration', type=float, default=40.0)
    p.add_argument('--run', action='store_true')
    a = p.parse_args()
    if not (a.mean_wind > 0 and 0 < a.ti < 1 and 0 < a.gust_increment <= 6):
        p.error('invalid wind parameters')
    if not math.isfinite(a.duration) or a.duration < 36:
        p.error('--duration must be at least 36 seconds')
    run = prepare(a.name, a.mean_wind, duration=a.duration, fps=80)
    farm = run / 'FarmInputs'
    peak = a.mean_wind + a.gust_increment
    knots = [(0, a.mean_wind), (18, a.mean_wind), (20, peak), (24, peak),
             (28, a.mean_wind), (30, peak), (34, peak), (36, a.mean_wind)]
    if a.duration > 36:
        knots.append((a.duration, a.mean_wind))
    rows = []
    for i in range(round(a.duration * 10) + 1):
        t = i / 10
        j = next((j for j in range(len(knots) - 1) if knots[j][0] <= t <= knots[j+1][0]),
                 len(knots) - 2)
        x0, u = knots[j]
        x1, v = knots[j+1]
        gust = u + (v-u) * (.5 - .5 * math.cos(math.pi * (t-x0) / (x1-x0)))
        turb = a.mean_wind * a.ti * (math.sin(2*math.pi*t/5.7)
                                     + .55*math.sin(2*math.pi*t/2.9+.8)) / math.sqrt(1+.55**2)
        rows.append(f'{t:.3f} {max(.1, gust+turb):.8f} 0 0 0 0.2 0 0')
    (farm / 'gust.wnd').write_text('! Time Speed Direction Vertical HShear PowerShear VShear Gust\n'
                                   + '\n'.join(rows) + '\n', encoding='utf-8')
    replace(farm / 'InflowWind.dat', {'WindType': 2, 'Filename_Uni': '"gust.wnd"'})
    replace(farm / 'Case.fstf', {'DT_Low': .5})
    speeds = [float(r.split()[1]) for r in rows]
    cfg = json.loads((run / 'run_config.json').read_text(encoding='utf-8'))
    cfg['wind_profile'] = {
        'kind': 'deterministic_prescribed_surrogate', 'mean_wind_mps': a.mean_wind,
        'target_ti': a.ti, 'gust_increment_mps': a.gust_increment, 'gust_peak_target_mps': peak,
        'gust_duration_s': [4, 4], 'knots_s_mps': knots, 'transition': 'half cosine sampled at 0.1 s',
        'shear_exponent': .2, 'realized_speed_range_mps': [min(speeds), max(speeds)],
        'purpose': 'single-turbine Down-view flexibility preview',
        'evidence_boundary': 'prescribed deterministic inflow; not stochastic turbulence, field data, controller training, or MAPPO validation',
    }
    cfg['inputs'] = [{'path': str(x.relative_to(run)), 'sha256': hashlib.sha256(x.read_bytes()).hexdigest()}
                     for x in sorted(run.rglob('*')) if x.is_file() and x.name != 'run_config.json']
    (run / 'run_config.json').write_text(json.dumps(cfg, indent=2), encoding='utf-8')
    status = dict(status='FAILED', exit_code=None)
    try:
        exe = resolve_executable()
        status.update(executable=str(exe), sha256=hashlib.sha256(exe.read_bytes()).hexdigest())
        if a.run:
            with (run / 'solver.log').open('w', encoding='utf-8') as log:
                result = subprocess.run([str(exe), 'Case.fstf'], cwd=farm,
                                        env={**os.environ, 'OMP_NUM_THREADS': '2'},
                                        stdout=log, stderr=subprocess.STDOUT)
            status['exit_code'] = result.returncode
            if result.returncode:
                raise SystemExit(result.returncode)
            status['status'] = 'COMPLETE'
        else:
            status.update(status='PREPARED_ONLY',
                          note='FAST.Farm execution skipped; deterministic preview input only')
    except Exception as exc:
        status['error'] = str(exc)
        raise
    finally:
        (run / 'exit_status.json').write_text(json.dumps(status, indent=2), encoding='utf-8')
    print(run, flush=True)


if __name__ == '__main__':
    main()
