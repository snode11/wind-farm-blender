"""由成对扰动复算同一名义状态附近两个有界区段的响应。"""
import argparse
import json
from pathlib import Path

import numpy as np


UNITS = {"B1N049_TDxr": "(m)", "B1N025_TDxr": "(m)", "B1N025_MyL": "(N-m)", "B1RootMyr": "(N-m)",
         "BlPitch1": "(deg)", "BlPitch2": "(deg)", "BlPitch3": "(deg)", "GenTq": "(kN-m)"}


def read_output(path):
    with path.open(encoding="utf-8") as stream:
        names = next(line.split() for line in stream if line.split()[:1] == ["Time"])
        units = next(stream).split()
        for name, unit in {"Time": "(s)", **UNITS}.items():
            if names.count(name) != 1 or units[names.index(name)] != unit:
                raise ValueError(f"{path}: {name} or its unit differs")
        data = np.loadtxt(stream)
    np.testing.assert_allclose(data[:, 0], np.arange(481) / 40, rtol=0, atol=1e-8)
    if not np.isfinite(data).all():
        raise ValueError(f"{path}: nonfinite native output")
    return names, data


def rms(values):
    return float(np.sqrt(np.mean(values**2)))


def residual(target, *columns):
    design = np.column_stack(columns)
    norms = np.linalg.norm(design, axis=0)
    if np.any(norms == 0):
        raise ValueError("empty nuisance direction")
    design = design / norms
    fit, _, rank, _ = np.linalg.lstsq(design, target, rcond=None)
    if rank != design.shape[1]:
        raise ValueError("dependent nuisance directions")
    return target - design @ fit


def evaluate(reference_dir, split_dir):
    paths = {name: reference_dir / "runs" / name / "Case.T1.out" for name in ("base", "plus1", "minus1")}
    splits = ("reference", "inner_minus", "inner_plus", "outer_minus", "outer_plus")
    for name in splits:
        case = split_dir / name
        output_dir = case / "FarmInputs" if (case / "FarmInputs").is_dir() else case
        paths[name] = output_dir / "Case.T1.out"
    loaded = {name: read_output(path) for name, path in paths.items()}
    common_names, previous = loaded["base"]
    for names, data in loaded.values():
        if names != common_names:
            raise ValueError("solver output channel ordering changed")
        np.testing.assert_array_equal(data[:, 0], previous[:, 0])
    np.testing.assert_array_equal(previous, loaded["reference"][1])

    def channel(case, channel_name):
        values = loaded[case][1][:401]
        if channel_name == "tip_minus_middle":
            return values[:, common_names.index("B1N049_TDxr")] - values[:, common_names.index("B1N025_TDxr")]
        return values[:, common_names.index(channel_name)]

    def half_difference(positive, negative, name):
        return (channel(positive, name) - channel(negative, name)) / 2

    analysis = {}
    signals = ("B1N049_TDxr", "B1N025_TDxr", "B1N025_MyL", "B1RootMyr", "tip_minus_middle")
    for name in signals:
        left = half_difference("inner_plus", "inner_minus", name)
        right = half_difference("outer_plus", "outer_minus", name)
        all_zone = half_difference("plus1", "minus1", name)
        same = left + right
        delta = left - right
        nominal = channel("reference", name)
        v = (nominal[2:] - nominal[:-2]) / (previous[2:401, 0] - previous[:399, 0])
        common_dir, contrast_dir = same[1:-1], delta[1:-1]
        if name == "tip_minus_middle":
            corrected = residual(contrast_dir, common_dir, v)
            nuisance = "common zone direction, one time lag. Common spatial offset cancels."
        else:
            corrected = residual(contrast_dir, common_dir, np.ones_like(v), v)
            nuisance = "common zone direction, unconstrained constant offset and one time lag."
        analysis[name] = {
            "unit": UNITS.get(name, "(m)"),
            "whole_zone_signal_rms_401": rms(all_zone),
            "inner_rms_401": rms(left), "outer_rms_401": rms(right),
            "superposition_mismatch_fraction_401": rms(same-all_zone)/rms(all_zone),
            "cosine_between_zone_responses_401": float((left @ right)/(np.linalg.norm(left)*np.linalg.norm(right))),
            "contrast_rms_399": rms(contrast_dir),
            "contrast_after_common_mode_399": rms(residual(contrast_dir, common_dir)),
            "contrast_after_nuisance_399": rms(corrected),
            "nuisance": nuisance,
        }
    positions = ("B1N049_TDxr", "B1N025_TDxr")
    inner = np.column_stack([half_difference("inner_plus", "inner_minus", name)[1:-1] for name in positions])
    outer = np.column_stack([half_difference("outer_plus", "outer_minus", name)[1:-1] for name in positions])
    x0 = np.column_stack([channel("reference", name) for name in positions])
    velocity = (x0[2:] - x0[:-2]) / (previous[2:401, 0] - previous[:399, 0])[:, None]
    common = (inner + outer).ravel()
    contrast = (inner - outer).ravel()
    tip_selector = np.tile([1., 0.], len(velocity))
    middle_selector = 1. - tip_selector
    v = velocity.ravel()
    joint = {
        "channels": positions, "equal_units": "(m)", "aggregation": "equal weight per coordinate and time",
        "contrast_after_common_stiffness_only_rms_m": rms(residual(contrast, common)),
        "with_one_shared_position_offset_and_one_shared_time_lag_rms_m": rms(residual(contrast, common, np.ones_like(v), v)),
        "with_two_offsets_and_one_shared_time_lag_rms_m": rms(residual(contrast, common, tip_selector, middle_selector, v)),
        "with_two_offsets_and_two_time_lags_rms_m": rms(residual(contrast, common, tip_selector, middle_selector, tip_selector*v, middle_selector*v)),
    }
    return {
        "definition": "Half the native output difference under +/-1% stiffness at selected material stations. Contrast = inner minus outer. Sum = inner plus outer. Norm over time for each scalar observation.",
        "superposition_window": {"seconds": [0., 10.], "samples": 401},
        "nuisance_projection_window": {"seconds": [0.025, 9.975], "samples": 399},
        "repeat_comparison": {"samples": previous.shape[0], "columns_including_time": previous.shape[1],
                              "max_abs_numeric_difference": float(np.max(abs(previous-loaded["reference"][1])))},
        "pitch_max_abs_deg_over_0_to_10_s": max(float(np.max(np.abs(channel(case, f"BlPitch{blade}"))))
                                                for case in splits for blade in (1, 2, 3)),
        "max_pairwise_gen_torque_difference_kNm": {
            zone: float(np.max(np.abs(channel(f"{zone}_plus", "GenTq") - channel(f"{zone}_minus", "GenTq"))))
            for zone in ("inner", "outer")},
        "channels": analysis,
        "joint_root_x_positions_399": joint,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference_dir", type=Path, help="已解压的 native-pairs.tar.zst")
    parser.add_argument("split_dir", type=Path, nargs="?", default=Path(__file__).resolve().parent,
                        help="已解压的 split-zones.tar.zst")
    args = parser.parse_args()
    print(json.dumps(evaluate(args.reference_dir, args.split_dir), allow_nan=False, indent=2))

