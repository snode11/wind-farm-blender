"""从原生算例包估计每个通道的刚度差分与常数零偏、时间偏移的重叠。"""

import argparse
import io
import json
from pathlib import Path
import subprocess

import numpy as np


CHANNEL_UNITS = {
    "B1N049_TDxr": "(m)",
    "B1N025_TDxr": "(m)",
    "B1N025_MyL": "(N-m)",
    "B1RootMyr": "(N-m)",
}


def read_native(archive, case):
    member = f"./runs/{case}/Case.T1.out"
    result = subprocess.run(["tar", "-xOf", str(archive), member], check=True, capture_output=True)
    with io.TextIOWrapper(io.BytesIO(result.stdout), encoding="utf-8") as stream:
        for line in stream:
            names = line.split()
            if names[:1] == ["Time"]:
                break
        else:
            raise ValueError(f"{member}: missing time-series header")
        units = next(stream).split()
        indices = []
        for channel, expected in {"Time": "(s)", **CHANNEL_UNITS}.items():
            if names.count(channel) != 1 or units[names.index(channel)] != expected:
                raise ValueError(f"{member}: unexpected channel or unit for {channel}")
            indices.append(names.index(channel))
        data = np.loadtxt(stream, usecols=indices)
    np.testing.assert_allclose(data[:, 0], np.arange(481) / 40, rtol=0, atol=1e-8)
    if not np.all(np.isfinite(data)):
        raise ValueError(f"{member}: non-finite native output")
    return data[data[:, 0] <= 10.0]


def rms(values):
    return float(np.sqrt(np.mean(values**2)))


def evaluate(archive):
    nominal = read_native(archive, "base")
    positive = read_native(archive, "plus1")
    negative = read_native(archive, "minus1")
    np.testing.assert_array_equal(nominal[:, 0], positive[:, 0])
    np.testing.assert_array_equal(nominal[:, 0], negative[:, 0])
    times = nominal[:, 0]
    step_span = times[2:] - times[:-2]
    central_time_derivative = (nominal[2:, 1:] - nominal[:-2, 1:]) / step_span[:, None]
    signal = (positive[1:-1, 1:] - negative[1:-1, 1:]) / 2

    channels = {}
    for index, (name, unit) in enumerate(CHANNEL_UNITS.items()):
        response = signal[:, index]
        velocity = central_time_derivative[:, index]
        design = np.column_stack((np.ones_like(velocity), velocity))
        coefficients, _, rank, _ = np.linalg.lstsq(design, response, rcond=None)
        if rank != 2 or rms(response) == 0.0:
            raise ValueError(f"{name}: offset and lag are dependent, or the signal is zero")
        residual = response - design @ coefficients
        channels[name] = {
            "native_unit": unit,
            "signal_rms": rms(response),
            "rms_after_constant_offset_only": rms(response - response.mean()),
            "rms_after_offset_and_time_shift": rms(residual),
            "remaining_rms_fraction": rms(residual) / rms(response),
            "equivalent_offset": float(coefficients[0]),
            "equivalent_time_shift_s": float(coefficients[1]),
        }
    tip = tuple(CHANNEL_UNITS).index("B1N049_TDxr")
    middle = tuple(CHANNEL_UNITS).index("B1N025_TDxr")
    span_response = signal[:, tip] - signal[:, middle]
    span_velocity = central_time_derivative[:, tip] - central_time_derivative[:, middle]
    lag, _, rank, _ = np.linalg.lstsq(span_velocity[:, None], span_response, rcond=None)
    if rank != 1 or rms(span_response) == 0.0:
        raise ValueError("the two-point difference has no timing derivative or no response")
    span_residual = span_response - lag[0] * span_velocity
    return {
        "sample_count": len(times) - 2,
        "first_last_s": [float(times[1]), float(times[-2])],
        "model": "Per channel, fit (plus1 - minus1)/2 = offset + time_shift_s * d(base)/dt by unweighted least squares. Both nuisance terms are unconstrained.",
        "channels": channels,
        "tip_minus_middle_shared_offset_and_clock": {
            "model": "An additive offset common to the two root-x displacements cancels in their difference. Fit one unrestricted time shift with no further intercept.",
            "signal_rms_m": rms(span_response),
            "rms_after_time_shift_m": rms(span_residual),
            "remaining_rms_fraction": rms(span_residual) / rms(span_response),
            "equivalent_time_shift_s": float(lag[0]),
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, nargs="?", default=Path(__file__).with_name("native-pairs.tar.zst"))
    print(json.dumps(evaluate(parser.parse_args().archive), indent=2, allow_nan=False))

