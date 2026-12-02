"""用冻结的叶片世界模型及存档原生轨迹复算位移和频率的观测预算。"""

import argparse
import hashlib
import io
import json
import math
import os
import subprocess
import tempfile
from pathlib import Path
from zipfile import ZipFile

import numpy as np
from scipy.interpolate import CubicHermiteSpline, CubicSpline
from scipy.linalg import orth
from scipy.optimize import least_squares
from scipy.signal import lfilter


TIP, MID = "B1N049_TDxr", "B1N025_TDxr"
TIP_Y, MOMENT = "B1N049_TDyr", "B1N025_MyL"
DIFF = "tip_minus_middle_x"
UNITS = {TIP: "(m)", MID: "(m)", TIP_Y: "(m)", MOMENT: "(N-m)"}
FPS = (25, 30, 60)
SIGMA_MM = (1, 2, 5, 10, 20, 50)
WINDOWS = (1, 10, 100, 1000)
TARGET_PCT = (1, 2, 5, 10)
WINDOW_S = 10
TAU_S = 0.20
MC_SEED = 20261130
CAMERAS = (
    ("tip", "single"),
    ("tip_and_middle", "shared"),
    ("difference", "shared"),
    ("tip_and_middle", "independent"),
    ("difference", "independent"),
    ("tip_and_middle", "separate_offsets_shared_clock"),
    ("difference", "separate_offsets_shared_clock"),
)
REPO = Path(__file__).resolve().parents[3]
RECOVERY = (Path.home() / ".codex/recovery" /
            "风电叶片项目_原稿与恢复索引_20261125/基线复算材料")


def rms(x):
    return float(np.sqrt(np.mean(np.square(x))))


def residual(x, nuisance):
    """减去干扰列空间中的最小二乘投影，也适用于秩亏设计。"""
    return x - nuisance @ np.linalg.lstsq(nuisance, x, rcond=None)[0]


def ar1_covariance(n, sigma, rho):
    """等间隔样本的平稳 AR(1) 协方差，sigma 是单帧边际标准差。"""
    if n < 1 or sigma <= 0 or abs(rho) >= 1:
        raise ValueError("expected n >= 1, sigma > 0 and |rho| < 1")
    i = np.arange(n)
    return sigma**2 * rho ** np.abs(i[:, None] - i)


def whiten_ar1(x, rho):
    """沿时间轴白化单位边际方差的平稳序列，保留首帧的边际似然。"""
    if abs(rho) >= 1:
        raise ValueError("expected |rho| < 1")
    x = np.asarray(x, dtype=float)
    if rho == 0:
        return x
    return np.concatenate((x[:1], (x[1:] - rho * x[:-1]) / np.sqrt(1 - rho**2)))


def linearized_sd(sensitivity, nuisance, sigma, rho=0.0):
    """GLS 参数标准差。数组按 (帧, 独立通道[, 干扰参数]) 排列。"""
    if sigma <= 0:
        raise ValueError("sigma must be positive")
    j = whiten_ar1(sensitivity, rho).ravel()
    b = whiten_ar1(nuisance, rho).reshape(j.size, nuisance.shape[-1])
    length = np.linalg.norm(residual(j, b))
    if length <= np.finfo(float).eps * max(b.shape) * np.linalg.norm(j):
        return math.inf
    return float(sigma / length)


def camera_values(points, combination):
    if combination == "tip":
        return points[:, :1]
    if combination == "difference":
        return points[:, :1] - points[:, 1:2]
    if combination == "tip_and_middle":
        return points
    raise ValueError(f"unknown measurement: {combination}")


def camera_nuisance(velocity, combination, geometry):
    """共同坐标平移与时钟、或各点独立平移与时钟的一阶设计。"""
    ones = np.ones_like(velocity[:, :1])
    v = camera_values(velocity, combination)
    if combination == "difference":
        if geometry == "shared":
            return v[:, :, None]
        if geometry == "separate_offsets_shared_clock":
            return np.stack((ones, v), axis=-1)
        return np.stack((ones, velocity[:, :1], -velocity[:, 1:2]), axis=-1)
    if combination == "tip" or geometry == "shared":
        return np.stack((np.ones_like(v), v), axis=-1)
    eye = np.eye(2)[None, :, :]
    offsets = ones[:, :, None] * eye
    if geometry == "separate_offsets_shared_clock":
        return np.concatenate((offsets, v[:, :, None]), axis=-1)
    return np.concatenate((offsets, v[:, :, None] * eye), axis=-1)


def native_trace(stream, channels):
    """原生轨迹以米和 N·m 存储。返回 401 点的毫米和 kN·m。"""
    header = next((parts for line in stream if (parts := line.split())[:1] == ["Time"]), None)
    if header is None:
        raise ValueError("missing native Time header")
    units = next(stream).split()
    if len(units) != len(header) or len(set(header)) != len(header):
        raise ValueError("invalid native header")
    columns = [header.index(name) for name in ("Time", *channels)]
    if [units[i] for i in columns] != ["(s)", *(UNITS[c] for c in channels)]:
        raise ValueError("unexpected native units")
    values = np.loadtxt(stream, usecols=columns, ndmin=2)
    win = values[values[:, 0] <= WINDOW_S]
    np.testing.assert_allclose(win[:, 0], np.arange(401) / 40, atol=1e-8, rtol=0)
    if not np.isfinite(win).all():
        raise ValueError("nonfinite native window")
    return {c: win[:, i] * (0.001 if c == MOMENT else 1000)
            for i, c in enumerate(channels, 1)}


def signal_metrics(positive, negative, reference, delta_pct):
    """每个百分点的原生差分。所有干扰投影在相同的 399 个内部点计算。"""
    signal = {c: (positive[c] - negative[c]) / delta_pct for c in reference}
    velocity = {c: (y[2:] - y[:-2]) / 0.05 for c, y in reference.items()}
    metrics, own_residuals = {}, {}
    for c, full in signal.items():
        s = full[1:-1]
        design = np.column_stack((np.ones_like(s), velocity[c]))
        coefficients = np.linalg.lstsq(design, s, rcond=None)[0]
        own_residuals[c] = s - design @ coefficients
        metrics[c] = dict(raw_401=rms(full), raw_399=rms(s),
                          own_offset=rms(s - s.mean()), own_offset_lag=rms(own_residuals[c]),
                          fitted_lag_s_per_pct=float(coefficients[1]))
    if MID not in signal:
        # 固定控制归档只有一个 x 坐标，时钟可由叶尖估计。
        moment = signal[MOMENT][1:-1] - metrics[TIP]["fitted_lag_s_per_pct"] * velocity[MOMENT]
        metrics[MOMENT]["own_offset_given_x_clock"] = rms(moment - moment.mean())
        return {**metrics, MID: None, TIP_Y: None, DIFF: None}
    s = np.column_stack((signal[TIP][1:-1], signal[MID][1:-1]))
    v = np.column_stack((velocity[TIP], velocity[MID]))
    b = camera_nuisance(v, "tip_and_middle", "shared").reshape(s.size, 2)
    joint_offset = s - s.mean()
    coefficients = np.linalg.lstsq(b, s.ravel(), rcond=None)[0]
    joint = (s.ravel() - b @ coefficients).reshape(s.shape)
    for i, c in enumerate((TIP, MID)):
        metrics[c].update(shared_offset_joint=rms(joint_offset[:, i]),
                          shared_offset_lag_joint=rms(joint[:, i]), joint_lag_s_per_pct=float(coefficients[1]))
    for c in (TIP_Y, MOMENT):
        aligned = signal[c][1:-1] - coefficients[1] * velocity[c]
        metrics[c]["own_offset_given_x_clock"] = rms(aligned - aligned.mean())
    full = signal[TIP] - signal[MID]
    d = full[1:-1]
    independent = camera_nuisance(v, "difference", "independent")[:, 0, :]
    shared = camera_nuisance(v, "difference", "shared")[:, 0, :]
    metrics[DIFF] = dict(raw_401=rms(full), raw_399=rms(d), own_offset=rms(d - d.mean()),
                         own_offset_lag=rms(residual(d, independent)), shared_offset=rms(d),
                         shared_offset_lag=rms(residual(d, shared)),
                         difference_after_two_separate_fits=rms(own_residuals[TIP] - own_residuals[MID]),
                         difference_after_joint_shared_fit=rms(joint[:, 0] - joint[:, 1]))
    return metrics


def native_signals(bundle, recovery, work):
    records = []

    def from_zip(name, channels=tuple(UNITS)):
        with ZipFile.open(bundle, name) as raw, io.TextIOWrapper(raw, encoding="utf-8") as stream:
            return native_trace(stream, channels)

    def add(group, tag, low, high, left, right, base, baseline="healthy", scope="whole"):
        records.append(dict(group=group, comparison=tag, control="fixed" if group == "fixed/s137"
                            else "closed_loop", span=scope, h_percent=[low, high],
                            lag_reference=baseline, channels=signal_metrics(right, left, base, high - low)))

    def centered_and_sides(group, traces, magnitudes, scope="whole"):
        for p in magnitudes:
            add(group, "central", -p, p, traces[-p], traces[p], traces[0], scope=scope)
        for p, y in traces.items():
            if p:
                add(group, "from_healthy", 0, p, traces[0], y, traces[0], scope=scope)

    calibration = json.loads(bundle.read("calibration.json"))
    grouped = {}
    for sample in calibration["cases"]:
        group = "train/" + sample["group"]
        grouped.setdefault(group, {})[100 * sample["stiffness"]] = from_zip(sample["native"])
    for group, traces in grouped.items():
        centered_and_sides(group, traces, (2,))
    test_cases = {0: "healthy", -1: "minus1", 1: "plus1", 1.5: "plus1_5"}
    for group in ("test/s91", "test/s137"):
        traces = {p: from_zip(f"{group}/{tag}/native.out") for p, tag in test_cases.items()}
        centered_and_sides(group, traces, (1,))

    fixed = "fixed/reference"
    soft = json.loads(bundle.read("fixed/softening.json"))
    tags = ("healthy", "fd-minus", "fd-plus", "unknown")
    fixed_levels = {tag: json.loads(bundle.read(f"{fixed}/{tag}.json"))["h"] for tag in tags}
    fixed_levels["softening"] = soft["true_h"]
    traces = {100 * h: from_zip(f"{fixed}/{tag}.out", (TIP, MOMENT))
              for tag, h in fixed_levels.items()}
    centered_and_sides("fixed/s137", traces, (1, 1.5))
    # 候选解回算只作为对应估计值的单侧割线，不计作独立试验。
    for tag in ("fd-candidate", "wm-candidate", "softening-estimate"):
        h = (soft["estimated_h"] if tag == "softening-estimate"
             else json.loads(bundle.read(f"{fixed}/{tag}.json"))["h"])
        add("fixed/s137", tag, 0, 100 * h, traces[0],
            from_zip(f"{fixed}/{tag}.out", (TIP, MOMENT)), traces[0])

    def extract_outputs(archive, members):
        dest = work / archive.split(".")[0]
        dest.mkdir()
        subprocess.run(["tar", "-xf", str(recovery / archive), "-C", str(dest),
                        *(f"./{m}/Case.T1.out" for m in members)], check=True)
        values = {}
        for m in members:
            with (dest / m / "Case.T1.out").open(encoding="utf-8") as stream:
                values[m] = native_trace(stream, tuple(UNITS))
        return values

    labels = {0: "base", 1: "plus1", -1: "minus1", 2: "plus2", -2: "minus2"}
    members = ["runs/" + tag for tag in labels.values()]
    members.extend("runs/refined_" + labels[p] for p in (1, -1, 2, -2))
    whole = extract_outputs("native-pairs.tar.zst", members)
    sources = json.loads(bundle.read("sources.json"))
    shared_source = {}
    for p in (-2, 0, 2):
        tag = labels[p]
        source = digest(work / "native-pairs" / "runs" / tag / "Case.T1.out")
        if source != sources["train"][f"s73_{p / 100:+.3f}"]:
            raise ValueError("s73 train and archive source identities differ")
        shared_source[tag] = source
    centered_and_sides("s73/nominal", {p: whole["runs/" + tag] for p, tag in labels.items()}, (1, 2))
    for p in (1, 2):
        lo, hi = (whole["runs/refined_" + labels[k]] for k in (-p, p))
        midpoint = {c: (lo[c] + hi[c]) / 2 for c in lo}
        add("s73/refined", "central", -p, p, lo, hi, midpoint, "symmetric_pair_mean")
    split = extract_outputs("split-zones.tar.zst",
                            ["reference", "inner_minus", "inner_plus", "outer_minus", "outer_plus"])
    for zone in ("inner", "outer"):
        traces = {0: split["reference"], -1: split[zone + "_minus"], 1: split[zone + "_plus"]}
        centered_and_sides("s73/" + zone, traces, (1,), scope=zone)
    return dict(
        units_per_percentage_point={c: "kN m" if c == MOMENT else "mm" for c in (*UNITS, DIFF)},
        raw_window_s=[0, 10], projection_window_s=[0.025, 9.975], native_fps=40,
        group_wind_sha256=sources["wind_sha256"], train_s73_same_native_source_sha256=shared_source,
        archived_solver_dt_s={"s73/nominal": 0.00125, "s73/refined": 0.000625},
        native_solver_sha256=sources["native_solver_sha256"],
        unavailable_fixed_native_channels=[MID, TIP_Y, DIFF],
        records=records,
    )


def model_header(model):
    with model.open(encoding="utf-8") as src:
        if next(src).strip() != "FASTFARM_MODAL_2":
            raise ValueError("unsupported model format")
        nm, nu, ny = map(int, next(src).split())
        dt, lo, hi = map(float, next(src).split())
        for _ in range(nu + ny):
            next(src)
        modes = [tuple(map(float, next(src).split())) for _ in range(nm)]
    return dt, (lo * 100, hi * 100), modes


def run_model(binary, model, driver, stiffness_pct, work, direction=None):
    """只调用降阶入口。灵敏度从 m/单位 h 换成 mm/个百分点。"""
    output = work / "trajectory.tsv"
    mode = "tangent" if direction else "rollout"
    cmd = [str(binary), "--world-model", mode, str(model),
           str(stiffness_pct / 100), str(driver), str(output)]
    if direction:
        cmd.extend(["1", str(direction)])
    subprocess.run(cmd, check=True, cwd=work, stdout=subprocess.DEVNULL)
    with output.open(encoding="utf-8") as src:
        names = next(src).split()
        cols = [names.index(c) for c in ("Time", TIP, MID, "d_" + TIP, "d_" + MID)]
        data = np.loadtxt(src, usecols=cols)
    output.unlink()
    window = data[data[:, 0] <= WINDOW_S + 1e-9]
    np.testing.assert_allclose(window[:, 0], np.arange(401) / 40, atol=1e-8, rtol=0)
    if not np.isfinite(window).all():
        raise ValueError("nonfinite model output")
    return window[:, 0], window[:, 1:3] * 1000, window[:, 3:5] * 10


def camera_sample(trajectory, fps):
    t, y, j = trajectory
    frames = np.arange(WINDOW_S * fps) / fps
    position = CubicSpline(t, y, axis=0, extrapolate=False)
    return position(frames), position(frames, 1), CubicSpline(t, j, axis=0, extrapolate=False)(frames)


def camera_rows(group, protocol, trajectory):
    records = []
    for fps in FPS:
        _, v, j = camera_sample(trajectory, fps)
        for noise, rho in (("white", 0.0), ("ar1", math.exp(-1 / (fps * TAU_S)))):
            for combo, geometry in CAMERAS:
                j_obs = camera_values(j, combo)
                design = camera_nuisance(v, combo, geometry)
                point_noise_factor = math.sqrt(2) if combo == "difference" else 1.0
                sd = linearized_sd(j_obs, design, point_noise_factor, rho)
                sd_grid = sd * np.asarray(SIGMA_MM)[:, None] / np.sqrt(WINDOWS)
                needs = (2 * sd * np.asarray(SIGMA_MM)[:, None] / np.asarray(TARGET_PCT)) ** 2
                records.append(dict(
                    group=group, protocol=protocol, fps=fps, noise=noise, rho=rho,
                    observation=combo, nuisance=geometry, sd_pct=sd_grid.round(9).tolist(),
                    two_sd_pct=(2 * sd_grid).round(9).tolist(),
                    max_sigma_mm_for_target_in_one_window=(np.asarray(TARGET_PCT) / (2 * sd)).round(6).tolist(),
                    windows_needed_for_target=np.maximum(1, np.ceil(needs)).astype(int).tolist(),
                ))
    return records


def native_camera_check(bundle, group, trajectory):
    """留出原生健康差分在冻结刚度列上的无噪声投影，估计值单位为百分点。"""
    fixed = group == "fixed/s137"
    channels = (TIP,) if fixed else (TIP, MID)
    tags = ({0: "healthy", -1: "fd-minus", 1: "fd-plus", 1.5: "unknown", -1.5: "softening"}
            if fixed else {0: "healthy", -1: "minus1", 1: "plus1", 1.5: "plus1_5"})
    fps = 30
    times = np.arange(WINDOW_S * fps) / fps
    traces = {}
    for p, tag in tags.items():
        name = f"fixed/reference/{tag}.out" if fixed else f"{group}/{tag}/native.out"
        with ZipFile.open(bundle, name) as raw, io.TextIOWrapper(raw, encoding="utf-8") as stream:
            trace = native_trace(stream, channels)
        traces[p] = CubicSpline(trajectory[0], np.column_stack([trace[c] for c in channels]))(times)
    _, v, j = camera_sample(trajectory, fps)
    results = []
    combinations = CAMERAS[:1] if fixed else CAMERAS
    for combo, geometry in combinations:
        design = camera_nuisance(v, combo, geometry)
        for noise, rho in (("white", 0.), ("ar1", math.exp(-1 / (fps * TAU_S)))):
            x = whiten_ar1(camera_values(j, combo), rho).ravel()
            b = whiten_ar1(design, rho).reshape(x.size, -1)
            x = residual(x, b)
            estimates = {}
            for p in tags:
                if p:
                    delta = whiten_ar1(camera_values(traces[p] - traces[0], combo), rho).ravel()
                    estimates[str(p)] = float(x @ delta / (x @ x))
            results.append(dict(group=group, fps=fps, noise_weight=noise, observation=combo,
                                nuisance=geometry, estimated_pct_by_true_pct=estimates))
    return results


def camera_budget(bundle, binary, model, work):
    cfg = json.loads(bundle.read("calibration.json"))
    train = sorted({c["group"] for c in cfg["cases"]})
    groups = ["train/" + name for name in train] + ["test/s91", "test/s137", "fixed/s137"]
    records, drivers, native_checks = [], {}, []
    for group in groups:
        fixed = group == "fixed/s137"
        driver = work / (group.replace("/", "-") + ".tsv")
        driver.write_bytes(bundle.read("fixed/drivers.tsv" if fixed else group + "/healthy/drivers.tsv"))
        drivers[group] = driver
        protocol = "fixed_rollout" if fixed else "replayed_controls_rollout"
        trajectory = run_model(binary, model, driver, 0, work)
        records.extend(camera_rows(group, protocol, trajectory))
        if not group.startswith("train/"):
            native_checks.extend(native_camera_check(bundle, group, trajectory))
        if fixed:
            continue
        # 成对的实际执行量只用于已知控制律的总导数对照。
        p = 2 if group.startswith("train/") else 1
        with driver.open(encoding="utf-8") as stream:
            names = stream.readline().split()
            healthy = np.loadtxt(stream)
        pair = []
        for sign in ("plus", "minus"):
            with ZipFile.open(bundle, f"{group}/{sign}{p}/drivers.tsv") as stream:
                if stream.readline().decode("utf-8").split() != names:
                    raise ValueError("driver header mismatch")
                values = np.loadtxt(stream)
            np.testing.assert_array_equal(healthy[:, 0], values[:, 0])
            pair.append(values)
        du = (pair[0][:, 1:] - pair[1][:, 1:]) / (2 * p / 100)
        direction = work / "direction.tsv"
        np.savetxt(direction, np.column_stack((healthy[:, 0], du)), header=" ".join(names),
                   fmt="%.17g", comments="")
        trajectory = run_model(binary, model, driver, 0, work, direction)
        records.extend(camera_rows(group, "closed_loop_tangent", trajectory))
    return dict(
        model_linearization_h=0, noise_unit="per-point marginal mm, exact healthy reference",
        times="k/fps, k=0,...,10*fps-1", window_seconds=WINDOW_S, ar1_tau_s=TAU_S,
        accumulation="independent equal-information windows, common stiffness, nuisance per window",
        point_noise="equal marginal variance and zero correlation across points",
        target_support={"1": "interior", "2": "model boundary", "5": "linear extrapolation",
                        "10": "linear extrapolation"},
        sigma_mm_axis=SIGMA_MM, independent_window_axis=WINDOWS, target_abs_pct_axis=TARGET_PCT,
        grid_axes={"sd_pct": ["sigma_mm", "independent_windows"],
                   "two_sd_pct": ["sigma_mm", "independent_windows"],
                   "windows_needed_for_target": ["sigma_mm", "target_abs_pct"]},
        noiseless_native_delta_check=native_checks, records=records,
    ), drivers


def monte_carlo(binary, model, driver, work, bounds):
    """用非线性 rollout 生成观测，以剖面最小二乘同时估计刚度及一阶干扰。"""
    # h 网格覆盖模型全域。独立的真值 rollout 不作插值节点。
    knots = np.linspace(*bounds, 5)
    models = {p: run_model(binary, model, driver, p, work) for p in knots}
    truths = {p: run_model(binary, model, driver, p, work) for p in (-0.75, 0.75)}
    rng = np.random.default_rng(MC_SEED)
    scenarios = (
        ("tip", "single", 25, "white", 5, 0.75),
        ("tip", "single", 30, "ar1", 2, -0.75),
        ("tip_and_middle", "shared", 30, "white", 10, -0.75),
        ("tip_and_middle", "shared", 30, "ar1", 10, 0.75),
        ("difference", "shared", 60, "ar1", 20, -0.75),
        ("difference", "independent", 30, "white", 5, 0.75),
        ("tip", "single", 30, "ar1", 50, 0.75),
    )
    draws = 512
    records = []
    for combo, geometry, fps, noise, sigma, h_true in scenarios:
        rho = 0 if noise == "white" else math.exp(-1 / (fps * TAU_S))
        base, v, j0 = camera_sample(models[0], fps)
        y_true, _, j_true = camera_sample(truths[h_true], fps)
        b = camera_nuisance(v, combo, geometry)
        # 单点有 +4 mm/+4 ms，独立几何下中段有 −2 mm/−3 ms。
        if combo == "difference":
            nuisance = [0.004] if geometry == "shared" else [6, 0.004, -0.003]
        else:
            nuisance = [4, 0.004]
        obs_mean = camera_values(y_true - base, combo) + b @ nuisance
        basis = orth(whiten_ar1(b, rho).reshape(obs_mean.size, -1))

        def project(x):
            flat = whiten_ar1(x, rho).ravel()
            return flat - basis @ (basis.T @ flat)

        values, slopes = [], []
        for p in knots:
            y, _, j = camera_sample(models[p], fps)
            values.append(project(camera_values(y - base, combo)))
            slopes.append(project(camera_values(j, combo)))
        curve = CubicHermiteSpline(knots, values, slopes, axis=0, extrapolate=False)
        noise_factor = math.sqrt(2) if combo == "difference" else 1.0
        sd = linearized_sd(camera_values(j_true, combo), b, sigma * noise_factor, rho)
        sd0 = linearized_sd(camera_values(j0, combo), b, sigma * noise_factor, rho)
        estimates = []
        for _ in range(draws):
            # 在两个点各自的坐标中生成平稳噪声，随后执行实际的观测算子。
            innovations = rng.standard_normal(size=v.shape) * sigma
            innovations[1:] *= math.sqrt(1 - rho**2)
            noise_xy = lfilter([1.], [1., -rho], innovations, axis=0)
            obs = project(obs_mean + camera_values(noise_xy, combo))
            fit = least_squares(lambda x: curve(x[0]) - obs, [0.0],
                                jac=lambda x: curve(x[0], 1)[:, None], bounds=bounds)
            if not fit.success:
                raise RuntimeError(fit.message)
            estimates.append(fit.x[0])
        h = np.asarray(estimates)
        empirical = float(h.std(ddof=1))
        records.append(dict(
            observation=combo, nuisance=geometry, fps=fps, noise=noise, sigma_mm=sigma,
            true_pct=h_true, predicted_sd_pct_at_truth=sd, predicted_sd_pct_at_zero=sd0,
            empirical_sd_pct=empirical, ratio_to_predicted=empirical / sd,
            bias_pct=float(h.mean() - h_true), within_two_sd=int(np.sum(abs(h - h_true) <= 2 * sd)),
            boundary_hits=int(np.count_nonzero(np.minimum(h - bounds[0], bounds[1] - h) < 1e-6)),
            projected_interpolation_rms_mm_whitened=rms(curve(h_true) - project(obs_mean)),
        ))
    return dict(group="test/s137", protocol="replayed_controls_rollout",
                trials_per_scenario=draws, rng_seed=MC_SEED, stiffness_bounds_pct=bounds,
                hermite_knots_pct=knots.tolist(), records=records)


def ringdown_limit_information(freq, beta, fps):
    """无穷长单次自由衰减中，消除振幅、相位和衰减率后的频率信息。"""
    # 各列为 exp(-beta*t) * t**p * Re(c * exp(i*2*pi*f*t))。
    coeff = np.array([1, -1j, -1, 2j * np.pi])
    powers = (0, 0, 1, 1)
    r = math.exp(-2 * beta / fps)

    def moments(z):
        return (1 / (1 - z), z / (1 - z)**2 / fps, z * (1 + z) / (1 - z)**3 / fps**2)

    real_sum = moments(r)
    complex_sum = moments(r * np.exp(4j * np.pi * freq / fps))
    gram = np.empty((4, 4))
    for i, ci in enumerate(coeff):
        for j, cj in enumerate(coeff):
            k = powers[i] + powers[j]
            gram[i, j] = 0.5 * (ci * np.conj(cj) * real_sum[k] + ci * cj * complex_sum[k]).real
    return gram[3, 3] - gram[3, :3] @ np.linalg.solve(gram[:3, :3], gram[:3, 3])


def ringdown_information(n, freq, beta, fps):
    t = np.arange(n) / fps
    envelope = np.exp(-beta * t)
    angle = 2 * np.pi * freq * t
    c, s = envelope * np.cos(angle), envelope * np.sin(angle)
    b = np.column_stack((c, s, -t * c))
    j = residual(-2 * np.pi * t * s, b)
    return j @ j


def ringdown_duration(freq, beta, shift, fps, amplitude_snr, info_inf):
    """t=0 起 n 帧占 n/fps 秒。无穷记录也达不到两倍标准差时返回空时长。"""
    floor = 1 / (amplitude_snr * math.sqrt(info_inf))
    if 2 * floor >= abs(shift):
        return dict(status="single_decay_floor", min_seconds=None, sd_floor_hz=floor)
    target_information = (2 / (abs(shift) * amplitude_snr)) ** 2
    lo, hi = 3, 4
    while ringdown_information(hi, freq, beta, fps) < target_information:
        lo, hi = hi, 2 * hi
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if ringdown_information(mid, freq, beta, fps) < target_information:
            lo = mid
        else:
            hi = mid
    return dict(status="crlb_reaches_shift", min_frames=hi, min_seconds=hi / fps, sd_floor_hz=floor)


def modal_budget(modes, dt):
    records = []
    fps, ratios = 30, (10, 30, 100)
    for i, (f, zeta, alpha) in enumerate(modes, 1):
        omega = 2 * np.pi * f
        beta = zeta * omega
        row = dict(mode=i, f_n_hz=f, omega_rad_s=omega, zeta=zeta, alpha=alpha,
                   delta_fn_over_fn_per_1pct=alpha * .01 / 2, decay_time_s=1 / beta)
        if zeta >= 1:
            row.update(f_d_hz=None, delta_fd_hz_per_1pct=None, status="no_oscillatory_pole")
        else:
            fd = f * math.sqrt(1 - zeta**2)
            shift = fd * alpha * .01 * (1 - 2 * zeta**2) / (2 * (1 - zeta**2))
            pole = complex(-beta, 2 * np.pi * fd)
            discrete = (1 + dt * pole / 2) / (1 - dt * pole / 2)
            row.update(f_d_hz=fd, delta_fd_hz_per_1pct=shift,
                       midpoint_pole_frequency_hz=float(np.angle(discrete) / (2 * np.pi * dt)))
            if alpha == 0:
                row["status"] = "zero_stiffness_slope"
            else:
                info_inf = ringdown_limit_information(fd, beta, fps)
                row.update(status="underdamped", duration_by_amplitude_snr={
                    str(a): ringdown_duration(fd, beta, shift, fps, a, info_inf) for a in ratios})
        records.append(row)
    return dict(fps=fps, h_step=0.01, amplitude_snr=ratios, true_phase_rad=0, healthy_frequency="known",
                noise="iid Gaussian", nuisance=["cosine amplitude", "sine amplitude", "decay rate"],
                time_definition="n/fps starting at t=0", records=records)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_evidence(path, data):
    """每行保留一个完整数值记录，便于同时查阅网格的两个轴。"""
    def encode(obj):
        return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ": "))
    fields = [f"  {encode(key)}: {encode(value)}" for key, value in data.items() if key != "records"]
    records = ",\n".join("    " + encode(row) for row in data["records"])
    fields.append('  "records": [\n' + records + "\n  ]")
    path.write_text("{\n" + ",\n".join(fields) + "\n}\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--openfast", type=Path, default=REPO.parent / "openfast")
    parser.add_argument("--s73-archives", type=Path, default=RECOVERY)
    parser.add_argument("--output-dir", type=Path, help="四份 JSON 的输出目录，省略时将全部 JSON 写到标准输出")
    args = parser.parse_args()
    root = args.openfast.resolve()
    example = root / "glue-codes/fast-farm/world_model/examples/nrel5mw"
    model, archive = example / "blade1.wm", example / "reference-data.zip"
    binary = root / "install/bin/FAST.Farm"
    recovery = args.s73_archives.resolve()
    dt, bounds, modes = model_header(model)
    if not np.isclose(dt, 0.025):
        raise ValueError("native comparison expects the 40 Hz NREL5MW model")
    with (tempfile.TemporaryDirectory(prefix="blade-observation-budget-", dir=os.getenv("TMPDIR")) as tmp,
          ZipFile(archive) as bundle):
        work = Path(tmp)
        signals = native_signals(bundle, recovery, work)
        camera, drivers = camera_budget(bundle, binary, model, work)
        mc = monte_carlo(binary, model, drivers["test/s137"], work, bounds)
    signals["sources_sha256"] = {p.name: digest(p) for p in
                                 (archive, recovery / "native-pairs.tar.zst", recovery / "split-zones.tar.zst")}
    camera["sources_sha256"] = {p.name: digest(p) for p in (binary, model, archive)}
    camera["model_range_pct"] = bounds
    modes_result = modal_budget(modes, dt)
    modes_result["model_sha256"] = digest(model)
    mc["sources_sha256"] = camera["sources_sha256"]
    outputs = dict(native_signals=signals, camera_budget=camera, monte_carlo=mc, modal_frequency=modes_result)
    if args.output_dir is None:
        print(json.dumps(outputs, ensure_ascii=False, allow_nan=False))
    else:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        for name, data in outputs.items():
            write_evidence(args.output_dir / (name + ".json"), data)


if __name__ == "__main__":
    main()
