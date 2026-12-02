"""Recompute blade-reference and model-error projections from archived NREL 5 MW trajectories."""

import argparse
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
from zipfile import ZipFile

import numpy as np


BLADE_OUTPUTS = ("N049_TDxr", "N025_TDxr", "N049_TDyr", "N025_MyL")
PEERS = ("B2", "B3", "mean23")
TARGETS = ("B1N049_TDxr", "B1N025_MyL")
TEST_VARIANTS = {"plus1_5": 0.015, "plus1": 0.01, "minus1": -0.01}


def align_by_azimuth(azimuth_deg, values, blade_offset_deg):
    """Sample the peer at theta(t) - offset on the same unwrapped forward clock."""
    angle = np.asarray(azimuth_deg, dtype=float)
    values = np.asarray(values, dtype=float)
    if (angle.ndim != 1 or len(angle) < 2 or values.shape[0] != len(angle)
            or not np.isfinite(angle).all() or np.any(np.diff(angle) <= 0)):
        raise ValueError("alignment requires a strictly increasing unwrapped azimuth")
    query = angle - blade_offset_deg
    left = np.clip(np.searchsorted(angle, query, side="right") - 1, 0, len(angle) - 2)
    weight = (query - angle[left]) / (angle[left + 1] - angle[left])
    weight = weight.reshape((-1,) + (1,) * (values.ndim - 1))
    aligned = values[left] + weight * (values[left + 1] - values[left])
    aligned[(query < angle[0]) | (query > angle[-1])] = np.nan
    return aligned


def project_out(values, directions):
    """Remove the span of the orthonormal row vectors from the last axis."""
    values, directions = np.asarray(values), np.asarray(directions)
    if directions.ndim != 2 or values.shape[-1] != directions.shape[1]:
        raise ValueError("values and nuisance directions must share a feature dimension")
    if len(directions) == values.shape[-1]:
        return np.zeros_like(values)
    return values - (values @ directions.T) @ directions


def principal_directions(whitened_rows):
    centered = whitened_rows - whitened_rows.mean(axis=0)
    _, singular, axes = np.linalg.svd(centered, full_matrices=False)
    if singular[0] == 0:
        raise ValueError("training residuals have no variation")
    rank = np.count_nonzero(singular > singular[0] * max(centered.shape) * np.finfo(float).eps)
    energy = singular**2
    return axes[:rank], energy[:rank] / energy.sum()


def rms(values, axis=None):
    return np.sqrt(np.mean(np.square(values), axis=axis))


def integrate_speed(time, degrees_per_s, start_deg):
    steps = np.diff(time) * (degrees_per_s[1:] + degrees_per_s[:-1]) / 2
    return start_deg + np.r_[0.0, np.cumsum(steps)]


def setup_value(bundle, member, field):
    for line in bundle.read(member).decode().splitlines():
        words = line.split()
        if len(words) >= 2 and words[1] == field:
            return float(words[0])
    raise ValueError(f"{member}: missing {field}")


@dataclass
class Sample:
    time: np.ndarray
    native: np.ndarray
    drivers: np.ndarray
    driver_file: Path
    azimuth: np.ndarray
    clock_source: str


class InversionDidNotConverge(RuntimeError):
    pass


class WorldModel:
    def __init__(self, binary, model, work, config):
        self.binary, self.path, self.work = binary, model, work
        with model.open(encoding="utf-8") as stream:
            if stream.readline().strip() != "FASTFARM_MODAL_2":
                raise ValueError("unsupported world model")
            _, n_inputs, n_outputs = map(int, stream.readline().split())
            self.dt, *self.bounds = map(float, stream.readline().split())
            self.inputs = [stream.readline().split()[0] for _ in range(n_inputs)]
            heads = [stream.readline().split() for _ in range(n_outputs)]
        self.outputs = [name for name, _ in heads]
        self.scales = np.array([float(scale) for _, scale in heads])
        self.units = [out["unit"] for out in config["outputs"]]
        if (self.inputs != [item["name"] for item in config["inputs"]]
                or self.outputs != [item["name"] for item in config["outputs"]]
                or self.dt != config["dt"] or self.bounds != config["stiffness_range"]
                or np.any(self.scales <= 0)):
            raise ValueError("calibration and frozen model headers disagree")
        self.blades = np.array([[self.outputs.index(f"B{i}{name}") for name in BLADE_OUTPUTS]
                                for i in (1, 2, 3)])
        self.targets = [self.outputs.index(name) for name in TARGETS]

    def run(self, mode, h, sample, *extra):
        result = self.work / "model-output.tsv"
        env = {**os.environ, "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1",
               "VECLIB_MAXIMUM_THREADS": "1"}
        args = [self.binary, "--world-model", mode, self.path, str(h),
                sample.driver_file, result, *extra]
        proc = subprocess.run(args, cwd=self.work, env=env, capture_output=True, text=True, encoding="utf-8")
        if proc.returncode or not result.is_file():
            if mode in ("infer", "infer-delta") and "stiffness inversion did not converge" in proc.stderr:
                raise InversionDidNotConverge(f"{mode} did not converge for {sample.driver_file.name}")
            raise RuntimeError(f"{mode} failed for {sample.driver_file.name} at {h}: "
                               f"{proc.stdout}\n{proc.stderr}")
        try:
            return np.loadtxt(result, skiprows=1, ndmin=2)
        finally:
            result.unlink()

    def rollout(self, sample, h):
        table = self.run("rollout", h, sample)
        np.testing.assert_allclose(table[:, 0], sample.time, atol=1e-9, rtol=0)
        return np.split(table[:, 1:], 2, axis=1)

    def inverse(self, sample, mode, channels, observed, mask):
        path = self.work / "observations.tsv"
        np.savetxt(path, np.column_stack((sample.time, np.where(mask[:, None], observed, np.nan))),
                   header="Time " + " ".join(channels), comments="", fmt="%.17g")
        h, _, _, _, count, bound = self.run(mode, 0.0, sample, path)[0]
        if count != mask.sum() * len(channels) or bool(bound) != (h in self.bounds):
            raise ValueError("unexpected finite observation count or bound flag from FAST.Farm")
        return h


def read_sample(bundle, model, root, clock):
    raw = bundle.read(f"{root}/native.out").splitlines()
    names, units = [line.decode().split() for line in raw[:2]]
    y = np.loadtxt(raw[2:], ndmin=2)
    indices = [names.index(n) for n in model.outputs]
    if names[0] != "Time" or units[0] != "(s)" or [units[i] for i in indices] != model.units:
        raise ValueError(f"{root}: native time, outputs or units differ")
    payload = bundle.read(f"{root}/drivers.tsv")
    driver = model.work / (root.replace("/", "-") + ".tsv")
    driver.write_bytes(payload)
    table = io.BytesIO(payload)
    if table.readline().decode().split() != ["Time", *model.inputs]:
        raise ValueError(f"{root}: driver header differs")
    u = np.loadtxt(table, ndmin=2)
    t = y[:, 0]
    np.testing.assert_array_equal(u[:, 0], t)
    np.testing.assert_allclose(t, np.arange(round(12 / model.dt) + 1) * model.dt,
                               atol=1e-8, rtol=0)
    if not np.isfinite(y).all() or not np.isfinite(u).all():
        raise ValueError(f"{root}: nonfinite native channel or driver")
    if "Azimuth" in names and units[names.index("Azimuth")] == "(deg)":
        angle = np.rad2deg(np.unwrap(np.deg2rad(y[:, names.index("Azimuth")])))
        source = "Azimuth"
    elif "RotSpeed" in names and units[names.index("RotSpeed")] == "(rpm)":
        angle = integrate_speed(t, y[:, names.index("RotSpeed")] * 6, clock["start_deg"])
        source = "RotSpeed"
    else:
        power, torque = y[:, names.index("GenPwr")], u[:, model.inputs.index("GenTq_kNm") + 1]
        if np.any(power <= 0) or np.any(torque <= 0):
            raise ValueError(f"{root}: power/torque clock requires positive generation")
        omega = power / (clock["efficiency"] * torque * clock["gear_ratio"])
        angle = integrate_speed(t, np.rad2deg(omega), clock["start_deg"])
        source = "GenPwr/GenTq"
    return Sample(t, y[:, indices], u[:, 1:], driver, angle, source)


def support(time, mask):
    valid = time[mask]
    if len(valid) < 3 or np.any(np.diff(np.flatnonzero(mask)) != 1):
        raise ValueError("a contiguous overlap with at least three samples is required")
    return {"n": len(valid), "first_s": valid[0], "last_s": valid[-1]}


def blade_differences(values, angle, blade_indices):
    b1, b2, b3 = (values[:, indices] for indices in blade_indices)
    diff2 = b1 - align_by_azimuth(angle, b2, 120.0)
    diff3 = b1 - align_by_azimuth(angle, b3, -120.0)
    return {"B2": diff2, "B3": diff3, "mean23": (diff2 + diff3) / 2}


def healthy_comparison(samples, predicted, model):
    healthy = samples["healthy"]
    native = blade_differences(healthy.native, healthy.azimuth, model.blades)
    simulated = blade_differences(predicted, healthy.azimuth, model.blades)
    common = np.isfinite(native["mean23"][:, 0])
    time = healthy.time[common]
    y1 = healthy.native[:, model.blades[0]]
    velocity = (y1[common][2:] - y1[common][:-2]) / (time[2:] - time[:-2])[:, None]
    series = {f"raw_{p}": native[p] for p in PEERS}
    series.update({f"corrected_{p}": native[p] - simulated[p] for p in PEERS})
    series["absolute_model_error"] = y1 - predicted[:, model.blades[0]]
    for tag, sample in samples.items():
        if tag != "healthy":
            series[tag] = sample.native[:, model.blades[0]] - y1
    size = "1" if "plus1" in samples else "2"
    series["half_plus_minus"] = (series["plus" + size] - series["minus" + size]) / 2
    fit = [np.column_stack((np.ones(len(velocity)), v)) for v in velocity.T]
    metrics = {}
    for name, values in series.items():
        overlap = values[common]
        interior = overlap[1:-1]
        residuals = []
        for design, signal in zip(fit, interior.T):
            coef, _, rank, _ = np.linalg.lstsq(design, signal, rcond=None)
            if rank != 2:
                raise ValueError("offset and timing derivative are not independent")
            residuals.append(signal - design @ coef)
        metrics[name] = {"rms": rms(overlap, 0), "interior_rms": rms(interior, 0),
                         "offset_lag_rms": rms(np.array(residuals), 1)}
    wind_indices = [model.inputs.index(f"WindB{b}_mps") for b in (1, 2, 3)]
    wind = healthy.drivers[:, wind_indices]
    wind_diffs = blade_differences(wind, healthy.azimuth, [[0], [1], [2]])
    correlations = {}
    for p in PEERS:
        wind1 = wind[common, 0]
        peer_wind = wind1 - wind_diffs[p][common, 0]
        error1 = series["absolute_model_error"][common]
        peer_error = error1 - series[f"corrected_{p}"][common]
        correlations[p] = {"sector_wind_r": np.corrcoef(wind1, peer_wind)[0, 1],
                           "model_error_r": [np.corrcoef(x, y)[0, 1]
                                             for x, y in zip(error1.T, peer_error.T)]}
    return {"overlap": support(healthy.time, common),
            "interior": {"n": len(time) - 2, "first_s": time[1], "last_s": time[-2]},
            "series": metrics, "aligned_pearson": correlations}


def estimate_record(h, truth, bounds):
    return [100 * h, 100 * (h - truth), "lower" if h == bounds[0] else
            "upper" if h == bounds[1] else "interior"]


def blade_inversion(sample, healthy, prediction, truth, model):
    raw = blade_differences(sample.native, sample.azimuth, model.blades)
    predicted, _ = prediction
    simulated = blade_differences(predicted, sample.azimuth, model.blades)
    mask = np.isfinite(raw["mean23"][:, 0])
    absolute = sample.native[:, model.targets]
    paired = absolute - healthy.native[:, model.targets]
    observations = {"absolute": ("infer", absolute), "paired": ("infer-delta", paired)}
    local = [list(model.blades[0]).index(i) for i in model.targets]
    for p in PEERS:
        observations[f"raw_{p}"] = ("infer-delta", raw[p][:, local])
        observations[f"corrected_{p}"] = ("infer-delta", (raw[p] - simulated[p])[:, local])
    numerical_checks = []

    @lru_cache(maxsize=16)
    def forward(h):
        return prediction if h == 0 else model.rollout(sample, h)

    def fit(name, valid, window):
        mode, y = observations[name]
        try:
            h = model.inverse(sample, mode, TARGETS, y, valid)
        except InversionDidNotConverge:
            numerical_checks.append(f"{window}/{name}")

            def objective(h):
                pred, slope = forward(h)
                if mode == "infer-delta":
                    pred = pred - predicted
                error = (pred[:, model.targets] - y)[valid] / model.scales[model.targets]
                slope = slope[valid][:, model.targets] / model.scales[model.targets]
                return normal_equation(error, slope)

            try:
                h = bounded_gauss_newton(objective, model.bounds)
            except InversionDidNotConverge:
                return [None, None, "not_converged"]
            if h is None:
                return [None, None, "unobservable"]
            left = max(model.bounds[0], h - 1e-6)
            right = min(model.bounds[1], h + 1e-6)
            if (left < h and objective(left)[1] > 0) or (right > h and objective(right)[1] < 0):
                raise ValueError("recomputed estimate fails the neighboring gradient check")
        return estimate_record(h, truth, model.bounds)

    matched = {name: fit(name, mask, "matched") for name in observations}
    standard = {name: fit(name, sample.time <= 10, "standard") for name in ("absolute", "paired")}
    return {"true_h_pct": 100 * truth, "overlap": support(sample.time, mask),
            "matched": matched, "standard_0_10_s": standard,
            "cli_nonconvergence_recomputed": numerical_checks}


def normal_equation(error, slope):
    return np.mean(error**2), np.mean(error * slope), np.mean(slope**2)


def bounded_gauss_newton(objective, bounds):
    """Bounded scalar GN with a gradient bracket to safeguard the proposed steps."""
    h = 0.0
    lower, upper = bounds
    for _ in range(80):
        loss, gradient, curvature = objective(h)
        if not np.isfinite([loss, gradient, curvature]).all():
            raise ValueError("nonfinite projected normal equation")
        if curvature <= 1e-20:
            return None
        proposal = np.clip(h - gradient / curvature, *bounds)
        tol = 1e-9 * (1 + abs(h))
        if abs(proposal - h) <= tol:
            return h
        if gradient > 0:
            upper = h
        else:
            lower = h
        if upper - lower <= tol:
            return h
        hits_bound = proposal == lower == bounds[0] or proposal == upper == bounds[1]
        if lower < proposal < upper or hits_bound:
            h = proposal
        else:
            h = (lower + upper) / 2
    raise InversionDidNotConverge("projected Gauss-Newton did not converge")


def fit_subspaces(residuals):
    # Each training case contributes the same number of synchronous startup samples.
    cases, times, channels = residuals.shape
    matrices = {"channel": residuals.reshape(cases * times, channels),
                "trajectory": residuals.reshape(cases, times * channels)}
    axes, details = {}, {}
    for name, matrix in matrices.items():
        axes[name], explained = principal_directions(matrix)
        details[name] = {"training_matrix_shape": list(matrix.shape), "rank": len(explained),
                         "centered_variance_fraction": explained}
    return axes, details


def projected_inversion(sample, truth, model, axes, base_prediction):
    mask = sample.time <= 10

    @lru_cache(maxsize=32)
    def whitened(h):
        y, j = base_prediction if h == 0 else model.rollout(sample, h)
        return (y[mask] - sample.native[mask]) / model.scales, j[mask] / model.scales

    try:
        direct = model.inverse(sample, "infer", model.outputs, sample.native, mask)
    except InversionDidNotConverge:
        direct = None
    _, j0 = whitened(0.0)
    norm = np.linalg.norm(j0)
    if norm == 0:
        raise ValueError("unprojected stiffness sensitivity is zero")
    record = {"true_h_pct": 100 * truth, "unprojected_norm_D_0_01": 0.01 * norm,
              "compiled_infer_h_pct": None if direct is None else 100 * direct}
    for scope, directions in axes.items():
        rows = []
        for k in range(len(directions) + 1):
            basis = directions[:k]

            def project(matrix):
                return project_out(matrix if scope == "channel" else matrix.ravel(), basis)

            def objective(h):
                error, slope = whitened(h)
                error, slope = project(error), project(slope)
                return normal_equation(error, slope)

            fraction = np.linalg.norm(project(j0)) / norm
            try:
                h = bounded_gauss_newton(objective, model.bounds)
                if k == 0 and direct is not None:
                    np.testing.assert_allclose(h, direct, rtol=0, atol=2e-8)
                result = ([None, None, "unobservable"] if h is None else
                          estimate_record(h, truth, model.bounds))
            except InversionDidNotConverge:
                if k == 0:
                    raise
                result = [None, None, "not_converged"]
            rows.append([*result, fraction])
        record[scope] = rows
    return record


def alignment_windows(sample, clock):
    time, az = sample.time, sample.azimuth
    nominal = clock["start_deg"] + 6 * clock["driver_rpm"] * (time - time[0])
    result = {"clock": sample.clock_source, "n_input": len(time),
              "nominal_minus_reconstructed_rms_deg": rms(nominal - az)}
    peer_times = []
    for name, offset in (("B2", 120.0), ("B3", -120.0)):
        matched = align_by_azimuth(az, time, offset)
        valid = np.isfinite(matched)
        lag = (matched - time)[valid]
        result[name] = {**support(time, valid), "peer_minus_target_s": [lag.min(), lag.max()]}
        peer_times.append(matched)
    result["common"] = support(time, np.isfinite(peer_times).all(axis=0))
    return result


def check_native_clock(archive, samples, sources, clock):
    checks = {}
    for tag, member, digest_key in (("healthy", "base", "s73_+0.000"),
                                    ("plus2", "plus2", "s73_+0.020"),
                                    ("minus2", "minus2", "s73_-0.020")):
        payload = subprocess.check_output(["tar", "-xOf", str(archive),
                                           f"./runs/{member}/Case.T1.out"])
        digest = hashlib.sha256(payload).hexdigest()
        if digest != sources["train"][digest_key]:
            raise ValueError(f"s73/{tag}: raw file does not match sources.json")
        stream = io.BytesIO(payload)
        names = next(line.decode().split() for line in stream if line.split()[:1] == [b"Time"])
        units = next(stream).decode().split()
        indices = [names.index(name) for name in ("Time", "Azimuth", "RotSpeed")]
        if [units[i] for i in indices] != ["(s)", "(deg)", "(rpm)"]:
            raise ValueError("unexpected clock units in full native output")
        t, angle, rpm = np.loadtxt(stream, usecols=indices).T
        truth = np.rad2deg(np.unwrap(np.deg2rad(angle)))
        sample = samples[tag]
        np.testing.assert_array_equal(sample.time, t)
        angles = {"reconstructed": sample.azimuth,
                  "prescribed": clock["start_deg"] + 6 * clock["driver_rpm"] * (t - t[0])}
        row = {"source_sha256": digest, "n": len(t), "rot_speed_rpm": [rpm.min(), rpm.max()]}
        for name, estimate in angles.items():
            error = estimate - truth
            stat = {"rms_deg": rms(error), "max_abs_deg": np.max(np.abs(error))}
            for peer, offset in (("B2", 120.0), ("B3", -120.0)):
                diff = align_by_azimuth(estimate, t, offset) - align_by_azimuth(truth, t, offset)
                valid = diff[np.isfinite(diff)]
                stat[peer] = {"n": len(valid), "match_rms_ms": 1000 * rms(valid),
                              "match_max_abs_ms": 1000 * np.max(np.abs(valid))}
            row[name] = stat
        checks[tag] = row
    return checks


def compute(data, binary, model_path, archive):
    with ZipFile(data) as bundle, tempfile.TemporaryDirectory(prefix="blade-field-reference-") as tmp:
        config = json.loads(bundle.read("calibration.json"))
        sources = json.loads(bundle.read("sources.json"))
        model = WorldModel(binary, model_path, Path(tmp), config)
        inputs = "fixed/case/FarmInputs/NRELOffshrBsline5MW_Onshore_"
        ed, servo = inputs + "ElastoDyn_8mps.dat", inputs + "ServoDyn_WT1.dat"
        clock = {"efficiency": setup_value(bundle, servo, "GenEff") / 100,
                 "gear_ratio": setup_value(bundle, ed, "GBRatio"),
                 "start_deg": setup_value(bundle, ed, "Azimuth"),
                 "driver_rpm": setup_value(bundle, ed, "RotSpeed")}
        variants = {}
        for case in config["cases"]:
            root, tag, _ = case["native"].rsplit("/", 2)
            if not root.startswith("train/") or Path(root).name != case["group"]:
                raise ValueError("expected an explicitly training-only calibration manifest")
            variants.setdefault(root, {})[tag] = case["stiffness"]
        train_roots = sorted(variants)
        test_roots = ["test/s91", "test/s137"]
        for root in test_roots:
            variants[root] = {"healthy": 0.0, **TEST_VARIANTS}
        identity = {"reference_zip_sha256": hashlib.sha256(data.read_bytes()).hexdigest(),
                    "model_sha256": hashlib.sha256(model_path.read_bytes()).hexdigest()}
        angles = {"inputs": identity, "clock_parameters": clock, "cases": {}}
        headers = set()
        for root, tags in variants.items():
            for tag in tags:
                with ZipFile.open(bundle, f"{root}/{tag}/native.out") as stream:
                    headers.add(tuple(stream.readline().decode("utf-8").split()))
        angles["native_headers"] = sorted(headers)
        angles["driver_header"] = ["Time", *model.inputs]
        blade = {"record_fields": ["estimated_h_pct", "signed_error_pp", "bound"],
                 "channels": TARGETS, "cases": {}}
        metrics = {"channels": [model.outputs[i] for i in model.blades[0]],
                   "units": [model.units[i] for i in model.blades[0]], "groups": {}}
        training_healthy = {}
        training_residuals = []
        for root in train_roots:
            healthy = read_sample(bundle, model, f"{root}/healthy", clock)
            base, _ = model.rollout(healthy, 0.0)
            training_healthy[root] = healthy, base
            training_residuals.append(((healthy.native - base) / model.scales)[healthy.time <= 10])
        axes, pca = fit_subspaces(np.stack(training_residuals))
        subspace = {"fit_groups": train_roots, "window_s": [0.0, 10.0],
                    "samples_per_case": len(training_residuals[0]), "channels": model.outputs,
                    "scales": model.scales, "basis": pca,
                    "row_fields_by_k": [*blade["record_fields"], "retained_norm_fraction"],
                    "cases": {}}
        for root in train_roots + test_roots:
            if root in training_healthy:
                healthy, base = training_healthy[root]
            else:
                healthy = read_sample(bundle, model, f"{root}/healthy", clock)
                base, _ = model.rollout(healthy, 0.0)
            samples = {"healthy": healthy, **{
                tag: read_sample(bundle, model, f"{root}/{tag}", clock)
                for tag in variants[root] if tag != "healthy"}}
            metrics["groups"][root] = healthy_comparison(samples, base, model)
            if root == "train/s73" and archive is not None:
                angles["s73_native_check"] = check_native_clock(archive, samples, sources, clock)
            for tag, sample in samples.items():
                key = f"{root}/{tag}"
                angles["cases"][key] = alignment_windows(sample, clock)
                if tag == "healthy":
                    continue
                prediction = model.rollout(sample, 0.0)
                truth = variants[root][tag]
                blade["cases"][key] = blade_inversion(sample, healthy, prediction, truth, model)
                if root in test_roots:
                    subspace["cases"][key] = projected_inversion(
                        sample, truth, model, axes, prediction)
    return {"azimuth": angles, "healthy-residuals": metrics, "blade-inversion": blade,
            "subspace": subspace}


def json_value(value):
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    raise TypeError(f"cannot encode {type(value)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True, help="reference-data.zip")
    parser.add_argument("--fastfarm", type=Path, required=True, help="compiled FAST.Farm executable")
    parser.add_argument("--model", type=Path, help="blade1.wm (default: next to the ZIP)")
    parser.add_argument("--native-pairs", type=Path, help="s73 native-pairs.tar.zst for phase errors")
    parser.add_argument("--output-dir", type=Path, help="write named summaries (default: JSON on stdout)")
    args = parser.parse_args()
    results = compute(args.data.resolve(strict=True), args.fastfarm.resolve(strict=True),
                      (args.model or args.data.with_name("blade1.wm")).resolve(strict=True),
                      args.native_pairs)
    def encode(value):
        return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False, default=json_value)
    if args.output_dir is None:
        print(encode(results))
    else:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        for name, value in results.items():
            (args.output_dir / f"{name}.json").write_text(encode(value) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
