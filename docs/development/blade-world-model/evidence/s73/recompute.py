"""Recalculate the 0–10 s finite-difference checks from the native FAST.Farm records at both integration steps."""
import argparse
import json
from pathlib import Path

import numpy as np

CHANNELS = {
    'B1N049_TDxr': '(m)', 'B1N049_TDyr': '(m)', 'B1N049_TDzr': '(m)',
    'B1N025_TDxr': '(m)', 'B1N025_MxL': '(N-m)', 'B1N025_MyL': '(N-m)',
    'B1RootMyr': '(N-m)', 'GenPwr': '(kW)', 'GenTq': '(kN-m)',
    'RotSpeed': '(rpm)', 'BlPitch1': '(deg)', 'BlPitch2': '(deg)', 'BlPitch3': '(deg)',
}
CASES = ('base', 'repeat', 'minus1', 'plus1', 'minus2', 'plus2')

def read_output(filename):
    with filename.open(encoding='utf-8') as stream:
        names = next(line.split() for line in stream if line.split()[:1] == ['Time'])
        units = dict(zip(names, next(stream).split(), strict=True))
        if len(units) != len(names):
            raise ValueError('Duplicate output channel')
        for ch, expected in {'Time': '(s)', 'RootMyc1':'INVALID', **CHANNELS}.items():
            if units.get(ch) != expected:
                raise ValueError(f'{filename}: {ch} {(units.get(ch), expected)}')
        data = np.loadtxt(stream, usecols=[names.index(k) for k in ('Time', *CHANNELS)])
    np.testing.assert_allclose(data[:, 0], np.arange(481)/40., rtol=0, atol=1e-8)
    if not np.isfinite(data).all():
        raise ValueError('Non-finite selected native channel')
    return dict(zip(CHANNELS, data[data[:, 0] <= 10, 1:].T, strict=True))

def evaluate(root):
    traces = {name: read_output(root/'runs'/name/'Case.T1.out') for name in CASES}
    refined = {name: read_output(root/'runs'/('refined_'+name)/'Case.T1.out') for name in ('minus1','plus1','minus2','plus2')}
    measurements = {}
    for channel, unit in CHANNELS.items():
        def slope_at(tag, h):
            return (traces['plus'+tag][channel] - traces['minus'+tag][channel])/(2*h)
        slope1 = slope_at('1', .01)
        slope2 = slope_at('2', .02)
        fine1 = (refined['plus1'][channel]-refined['minus1'][channel])/.02
        fine2 = (refined['plus2'][channel]-refined['minus2'][channel])/.04
        fn1 = np.linalg.norm(fine1)
        fn2 = np.linalg.norm(fine2)
        norm1 = np.linalg.norm(slope1)
        norm2 = np.linalg.norm(slope2)
        measurements[channel] = {
            'native_unit': unit.strip('()'),
            'relative_l2_dt_change_on_one_percent_over_fine': float(np.linalg.norm(slope1-fine1)/fn1) if fn1 else None,
            'relative_l2_dt_change_on_two_percent_over_fine': float(np.linalg.norm(slope2-fine2)/fn2) if fn2 else None,
            'fine_param_step_relative_l2_over_two_percent': float(np.linalg.norm(fine1-fine2)/fn2) if fn2 else None,
            'fine_one_percent_half_difference_rms':float(np.sqrt(np.mean((.01*fine1)**2))),
            'cosine_coarse_vs_fine_one_percent':float(slope1@fine1/(norm1*fn1)) if fn1 and norm1 else None,
            'one_percent_half_difference_rms': float(np.sqrt(np.mean((.01*slope1)**2))),
            'relative_l2_difference_over_two_percent_slope': float(np.linalg.norm(slope1-slope2)/norm2) if norm2 else None,
            'cosine_between_slopes': float(slope1@slope2/(norm1*norm2)) if norm1 and norm2 else None,
            'base_repeat_max_abs_difference': float(np.abs(traces['repeat'][channel]-traces['base'][channel]).max()),
            'plus_minus_one_percent_max_abs_difference': float(np.abs(traces['plus1'][channel]-traces['minus1'][channel]).max()),
            'all_runs_range': [float(min(v[channel].min() for v in (*traces.values(), *refined.values()))), float(max(v[channel].max() for v in (*traces.values(), *refined.values())))],
        }
    return {
        'case': 'NREL 5 MW straight blade, one generating turbine, FAST.Farm v3.5.3-dirty with BeamDyn reference',
        'wind': {'nominal_m_s': 8, 'nominal_TI_percent': 8, 'seed': 73},
        'perturbation': 'Scale the entire B1 sectional stiffness matrix by 1+delta at property stations within [0.35,0.55] of the radius from the blade root. All mass tables and damping input coefficients are fixed.',
        'nominal_initialization': 'Common prescribed startup inputs, coupled closed-loop forward runs from t=0, no restored interior window.',
        'completed_reference_runs':6, 'completed_dt_refined_runs':4, 'rejected_input_configurations_before_trajectory':2,
        'integration_dt_s':[.00125,.000625], 'controller_DLL_interval_s':.00125, 'farm_command_interval_s':3, 'output_dt_s':.025,
        'native_run_seconds': 12, 'native_samples_per_run':481,
        'analysis_window_seconds': [0,10], 'analysis_samples_per_run':401,
        'relative_difference_definition':'norm(D0.01-D0.02,2)/norm(D0.02,2)',
        'signal_definition':'RMS((y_plus0.01 - y_minus0.01)/2) on the native time grid',
        'invalid_native_channels_checked':['RootMyc1'],
        'measurements': measurements,
    }

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('packet', type=Path, nargs='?', default=Path(__file__).resolve().parent)
    result = evaluate(parser.parse_args().packet)
    print(json.dumps(result, indent=2, allow_nan=False))
