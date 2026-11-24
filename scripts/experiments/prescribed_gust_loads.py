"""Compare generating-turbine loads under a prescribed uniform gust and a halved integration step."""

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path

import numpy as np

from wfcrl.simul_utils import create_ff_case, FASTInputFile
from wfrl.inflow import file_sha256
from wfrl.solver_outputs import prepare_case
from scripts.experiments.audit_fastfarm_physics import prepare_diagnostics
from scripts.experiments.compare_fastfarm_offshore import native_table


def run(root, exe, controller, gust, scale):
    root.mkdir()
    farm = Path(
        create_ff_case(
            dict(
                num_turbines=1,
                xcoords=[0.0],
                ycoords=[0.0],
                max_iter=40,
                dt=3,
                speed=8.0,
                wind_time_series=None,
            ),
            str(root),
        )
    )
    prepare_case(farm, {'tower_flex': True})
    prepare_diagnostics(farm, step_scale=scale, output_dt=0.025)
    p = farm.with_name('FFTest_WT1.fst')
    fst = FASTInputFile(str(p))
    fst['TMax'] = 120.0
    fst.write(str(p))
    servo_path = p.parent / fst['ServoFile'].strip('"')
    servo = FASTInputFile(str(servo_path))
    dll = servo_path.parent / servo['DLL_FileName'].strip('"')
    shutil.copy2(controller, dll)
    wind_path = p.parent / fst['InflowFile'].strip('"')
    wind = FASTInputFile(str(wind_path))
    wind['WindType'], wind['Filename_Uni'] = 2, '"prescribed.wnd"'
    wind['OutList'] = ['', 'Wind1VelX', 'Wind1VelY', 'Wind1VelZ']
    wind.write(str(wind_path))
    t = np.arange(4801) * 0.025
    pulse = np.where((t >= 60.0) & (t <= 80.0), 6.0 * (1.0 - np.cos(2.0 * np.pi * (t - 60.0) / 20.0)), 0.0)
    u = 8.0 + pulse if gust else np.full_like(t, 8.0)
    data = np.zeros((len(t), 8))
    data[:, 0], data[:, 1] = t, u
    np.savetxt(
        p.parent / 'prescribed.wnd',
        data,
        fmt='%.9g',
        header='time horizontal_speed direction vertical_speed horizontal_shear vertical_power_law linear_vertical_shear gust',
        comments='!',
    )
    log = root / 'openfast.log'
    with log.open('xb') as stream:
        subprocess.run(
            [str(exe), p.name],
            cwd=p.parent,
            stdout=stream,
            stderr=subprocess.STDOUT,
            env={**os.environ, 'OMP_NUM_THREADS': '1'},
            timeout=300,
            check=True,
        )
    if 'OpenFAST terminated normally.' not in log.read_text(encoding='utf-8', errors='replace'):
        raise ValueError('Missing native normal termination')
    out = p.with_suffix('.out')
    names, units, values = native_table(out, 120.0)
    if len(values) != len(t) or not np.allclose(values[:, 0], t, atol=1.0e-7, rtol=0.0):
        raise ValueError('Native output time grid is incomplete')
    measured = values[:, names.index('Wind1VelX')]
    error = float(np.max(np.abs(measured - u)))
    if error > 0.003:
        raise ValueError(f'Native hub wind differs from the prescribed history by {error:g} m/s')
    channels = dict(
        TwrBsMyt='kN-m',
        TwrBsMxt='kN-m',
        RootMyc1='kN-m',
        RootMyc2='kN-m',
        RootMyc3='kN-m',
        RotSpeed='rpm',
        GenPwr='kW',
        TTDspFA='m',
    )
    peaks = {}
    for channel, unit in channels.items():
        index = names.index(channel)
        if units[index] != unit:
            raise ValueError(f'Unexpected {channel} unit {units[index]}')
        mask = np.flatnonzero((t >= 60.0) & (t <= 110.0))
        peak = mask[np.argmax(np.abs(values[mask, index]))]
        peaks[channel] = dict(value=float(values[peak, index]), time_s=float(t[peak]), unit=unit)
    return dict(
        samples=len(t),
        native_dt_s=fst['DT'],
        output_dt_s=0.025,
        native_peak_wind_mps=float(measured.max()),
        native_wind_max_error_mps=error,
        peaks=peaks,
        output_sha256=file_sha256(out),
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ('output', 'openfast', 'controller'):
        p.add_argument('--' + name, type=Path, required=True)
    args = p.parse_args()
    root, exe, controller = (
        args.output.resolve(),
        args.openfast.resolve(strict=True),
        args.controller.resolve(strict=True),
    )
    root.mkdir(parents=True, exist_ok=False)
    result = dict(
        seconds=120.0,
        event_s=[60.0, 80.0],
        peak_window_s=[60.0, 110.0],
        reference_controller_sha256=file_sha256(controller),
        solver_sha256=file_sha256(exe),
        numerical_peak_limit_percent=1.0,
        cases={},
    )
    for name, gust, scale in [('steady', False, 1.0), ('gust', True, 1.0), ('gust_half_step', True, 0.5)]:
        result['cases'][name] = run(root / name, exe, controller, gust, scale)
    peaks = [result['cases'][name]['peaks'] for name in ('gust', 'gust_half_step')]
    result['peak_difference_percent'] = {
        key: 100.0 * abs(peaks[0][key]['value'] - val['value']) / max(1.0e-12, abs(val['value']))
        for key, val in peaks[1].items()
    }
    (root / 'results.json').write_text(
        json.dumps(result, indent=2, allow_nan=False) + '\n', encoding='utf-8'
    )


if __name__ == '__main__':
    main()
