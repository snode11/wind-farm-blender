"""用已归档的结构灵敏度、合成频率精度和单核计时估算盲测规模。"""

import argparse
import csv
import hashlib
import json
import math
from dataclasses import dataclass
from functools import lru_cache
from itertools import product
from pathlib import Path

import numpy as np
from scipy.integrate import quad
from scipy.optimize import brentq
from scipy.special import ndtr, ndtri
from scipy.stats import beta, binom


DEFAULT_INPUT = (Path(__file__).resolve().parents[3] / "docs/development/blade-world-model"
                 / "evidence/blind-test-budget/inputs.json")
BASELINES = {"known": 1, "equal": 2}
ZONES = ("target", "inner", "outer")
SECONDS_PER_HOUR = 3600
BYTES_PER_GIB = 1024**3


def detection_windows(effect, alpha, power, sides="two", groups=1):
    """返回每组独立有效窗数。effect 为单窗效应与标准差的比。"""
    if sides not in ("one", "two") or groups not in (1, 2):
        raise ValueError("检验须选 one 或 two，基线组数须为 1 或 2")
    if not (0 < alpha < 0.5 and 0.5 < power < 1 and math.isfinite(effect)):
        raise ValueError("请核对误报率、检出率及标准化效应")
    if effect == 0:
        return None
    tail = alpha / (2 if sides == "two" else 1)
    return math.ceil(groups * ((-ndtri(tail) + ndtri(power)) / effect) ** 2)


def distance_multiplier(rho):
    """同一距离准则下，消去可自由拟合的一列所需的数据倍数。"""
    if not -1 <= rho <= 1:
        raise ValueError("余弦须在 [-1, 1] 内")
    if abs(rho) == 1:
        return math.inf
    return 1 / ((1 - rho) * (1 + rho))


def joint_positive(m1, m2, corr):
    """两个单位方差正态量同时大于零的概率，以一维条件积分计算。"""
    if corr >= 1:
        return float(ndtr(min(m1, m2)))
    if corr <= -1:
        return float(max(0, ndtr(m1) + ndtr(m2) - 1))
    conditional_sd = math.sqrt((1 - corr) * (1 + corr))

    def integrand(z):
        density = math.exp(-0.5 * z * z) / math.sqrt(2 * math.pi)
        return density * ndtr((m2 + corr * z) / conditional_sd)

    excluded, _ = quad(integrand, -np.inf, -m1, epsabs=1e-12, epsrel=1e-12)
    return float(ndtr(m2) - excluded)


@dataclass(frozen=True)
class BinaryLocation:
    """两个区段各自拟合非正幅度。两者都拟合为零或同向平局时拒判。"""

    rho: float
    target_score: float
    difference_score: float
    score_correlation: float

    def probability(self, strength):
        if self.difference_score == 0:
            return 0.0
        return joint_positive(strength * self.target_score, strength * self.difference_score,
                              self.score_correlation)

    def required_strength(self, correct_rate):
        if not 0.5 < correct_rate < 1:
            raise ValueError("二分类目标正确率须在 (0.5, 1) 内")
        if self.difference_score == 0:
            return None
        upper = -ndtri((1 - correct_rate) / 2) / min(self.target_score, self.difference_score)
        return brentq(lambda x: self.probability(x) - correct_rate, 0, 1.01 * upper)


def binary_location(target, neighbor, covariance):
    """灵敏度及噪声协方差均用分类器所采用的坐标表示。"""
    target_norm, neighbor_norm = np.linalg.norm(target), np.linalg.norm(neighbor)
    if min(target_norm, neighbor_norm) == 0:
        return None
    u, v = target / target_norm, neighbor / neighbor_norm
    rho = float(np.clip(u @ v, -1, 1))
    difference = u - v
    if np.linalg.norm(difference) <= 8 * np.finfo(float).eps:
        return BinaryLocation(1, 0, 0, 0)
    first_sd = math.sqrt(u @ covariance @ u)
    diff_sd = math.sqrt(difference @ covariance @ difference)
    score_corr = np.clip((u @ covariance @ difference) / (first_sd * diff_sd), -1, 1)
    # 以方向差的平方计算 1-rho，可保留近乎同向时的有效数字。
    diff_mean = target_norm * (difference @ difference) / 2
    return BinaryLocation(rho, target_norm / first_sd, diff_mean / diff_sd, float(score_corr))


def cp_upper(errors, n, confidence):
    """二项错误率的单侧 Clopper–Pearson 上界，正确率下界取其补数。"""
    if not (0 <= errors <= n and n > 0 and 0 < confidence < 1):
        raise ValueError("二项计数或置信水平无效")
    return 1.0 if errors == n else float(beta.isf(1 - confidence, errors + 1, n - errors))


@lru_cache(maxsize=256)
def blind_sample_size(true_error, error_limit, confidence, assurance, max_n):
    """逐个样本量反演单侧精确检验，返回达到指定通过概率的最小 n。"""
    if not (0 <= true_error <= 1 and 0 < error_limit < 1 and
            0 < 1 - confidence < assurance < 1 and max_n >= 1):
        raise ValueError("请核对真实错误率、验收界、置信水平、通过把握度及搜索上限")
    if true_error >= error_limit:
        return {"n": None, "reason": "真实错误率达到或超过验收界，无法达到指定通过把握度"}
    tail = 1 - confidence
    for start in range(1, max_n + 1, 256):
        ns = np.arange(start, min(start + 256, max_n + 1))
        cut = binom.ppf(tail, ns, error_limit).astype(int)
        cut -= binom.cdf(cut, ns, error_limit) > tail
        pass_probability = binom.cdf(cut, ns, true_error)
        matches = np.flatnonzero(pass_probability >= assurance)
        if matches.size:
            i = matches[0]
            n, k = int(ns[i]), int(cut[i])
            upper = cp_upper(k, n, confidence)
            return {"n": n, "max_errors": k, "min_correct": n - k, "error_upper": upper,
                    "correct_lower": 1 - upper, "pass_probability": float(pass_probability[i])}
    return {"n": None, "reason": "配置的搜索上限内未达到通过把握度"}


def exposure(n, config, fraction):
    """每组信息量、通过质量门槛的时长和按可用率规划的采集量。"""
    if n is None:
        return None
    if not 0 < fraction <= 1 or config["window_design_effect"] < 1:
        raise ValueError("可用窗比例须在 (0, 1] 内，窗间设计效应须 ≥1")
    accepted = math.ceil(n * config["window_design_effect"])
    attempts = math.ceil(accepted / fraction)
    t = config["window_s"]
    return {"effective_windows": n, "effective_h": n * t / SECONDS_PER_HOUR,
            "accepted_windows": accepted, "accepted_h": accepted * t / SECONDS_PER_HOUR,
            "attempt_windows": attempts, "attempt_h": attempts * t / SECONDS_PER_HOUR}


def window_row(n, groups, config):
    hours = None if n is None else n * config["window_s"] / SECONDS_PER_HOUR
    row = {"groups": groups, "effective_n_per_group": n,
           "effective_h_per_group": hours, "total_effective_n": None if n is None else groups * n,
           "total_effective_h": None if hours is None else groups * hours}
    for q in config["usable_fractions"]:
        sample = exposure(n, config, q)
        row[f"attempt_n_per_group_q{q:g}"] = sample["attempt_windows"] if sample else None
        row[f"attempt_h_per_group_q{q:g}"] = sample["attempt_h"] if sample else None
    return row


def profile_data(config, name):
    profile = config["profiles"][name]
    reference = config["references"][profile["reference"]]
    m = len(config["modes"])
    if profile.get("relative_sd") is None:
        f = np.array(reference["frequency_hz"], dtype=float)
        c = np.array(config["c_sets"][profile["c"]], dtype=float)
        damping = np.array(config["damping_sets"][profile["damping"]], dtype=float)
        for v in (f, c, damping):
            if v.shape != (m,) or not (np.isfinite(v) & (v > 0)).all():
                raise ValueError(f"{name} 的频率、c、阻尼须逐模态给出正有限值")
        sd = c * np.sqrt(damping / (np.pi * f * config["window_s"]))
    else:
        sd = np.array(profile["relative_sd"], dtype=float)
    if sd.shape != (m,) or not (np.isfinite(sd) & (sd > 0)).all():
        raise ValueError(f"{name} 的单窗相对标准差无效")
    corr = np.eye(m) if profile.get("modal_correlation") is None else np.array(profile["modal_correlation"])
    if (corr.shape != (m, m) or not np.isfinite(corr).all() or
            not np.allclose(corr, corr.T) or not np.allclose(np.diag(corr), 1)):
        raise ValueError(f"{name} 的模态相关矩阵须对称且对角为 1")
    cov = np.outer(sd, sd) * corr
    gradients = np.column_stack([reference["e"][z] for z in ZONES]) / 2
    if cluster := profile.get("cluster"):
        # 单叶软化时，同阶循环簇的均频只移动单叶频移的 1/叶数。簇内误差按独立极点数平均。
        if cluster["blades"] < 1 or cluster["independent_poles"] < 1:
            raise ValueError(f"{name} 的叶数和独立极点数须 ≥1")
        gradients = gradients / cluster["blades"]
        sd = sd / math.sqrt(cluster["independent_poles"])
        cov = cov / cluster["independent_poles"]
    if gradients.shape != (m, len(ZONES)) or not np.isfinite(gradients).all():
        raise ValueError(f"{name} 的三区段 e 需要与模态对应")
    return sd, cov, gradients


def modal_tables(config):
    detect, location, profiles, information, required = [], [], {}, {}, {}
    spec = config["detection"]
    goal = config["localization"]["correct_rate"]
    location_features = set(config["localization"]["features"])
    location_features.update(d["features"] for d in config["blind_designs"].values() if d["include_binary_location"])
    t = config["window_s"]
    design_effect = config["window_design_effect"]
    cap_windows = math.floor(config["cap_h"] * SECONDS_PER_HOUR / t) / design_effect
    for name in config["profiles"]:
        sd, cov, gradients = profile_data(config, name)
        norms = {}
        profiles[name] = {"relative_sd": sd.tolist(), "whitened_target_norm": norms}
        for feature, modes in config["feature_sets"].items():
            idx = [config["modes"].index(m) for m in modes]
            if not idx or len(set(idx)) != len(idx):
                raise ValueError(f"模态组合 {feature} 为空或重复引用模态")
            sigma = cov[np.ix_(idx, idx)]
            g = gradients[idx]
            white = np.linalg.solve(np.linalg.cholesky(sigma), g)
            norm = float(np.linalg.norm(white[:, 0]))
            information[name, feature] = norms[feature] = norm
            for h, sides, power, groups in product(spec["h"], spec["sides"], spec["powers"], BASELINES.values()):
                n = detection_windows(abs(h) * norm, spec["alpha"], power, sides, groups)
                detect.append({"profile": name, "features": feature, "h": h, "sides": sides,
                               "power": power, **window_row(n, groups, config)})
            if feature not in location_features:
                continue
            for metric, matrix, noise in (("equal", g, sigma), ("whitened", white, np.eye(len(idx)))):
                for i, neighbor in enumerate(ZONES[1:], start=1):
                    pair = binary_location(matrix[:, 0], matrix[:, i], noise)
                    strength = pair.required_strength(goal) if pair else None
                    if metric == "whitened":
                        required[name, feature, neighbor] = strength
                    rho = pair.rho if pair else None
                    line = distance_multiplier(rho) if pair else None
                    ray = distance_multiplier(max(0, rho)) if pair else None
                    for h, groups in product(spec["h"], BASELINES.values()):
                        n = None if strength is None else math.ceil(groups * (strength / abs(h)) ** 2)
                        p_cap = pair.probability(abs(h) * math.sqrt(cap_windows / groups)) if pair else None
                        location.append({"profile": name, "features": feature, "metric": metric,
                                         "neighbor": neighbor, "rho": rho, "line_multiplier": line,
                                         "ray_multiplier": ray, "h": h, "correct_rate": goal,
                                         "p_at_cap": p_cap, **window_row(n, groups, config)})
    return detect, location, profiles, information, required


def compute_cost(records, wind_boxes, config, collection_s=None):
    """风盒与求解分别按整批排队，所有运行均为单线程的成本外推。"""
    unit = config["cost"]
    seconds = config["startup_s"] + (config["window_s"] if collection_s is None else collection_s)
    wind_scale = seconds / unit["reference_run_s"]
    wind_cpu = unit["wind_cpu_s"] * wind_scale
    wind_wall = unit["wind_wall_s"] * wind_scale
    result = {}
    for order, rate in unit["grids"].items():
        record_cpu = seconds * rate["cpu_s_per_sim_s"]
        record_wall = seconds * rate["wall_s_per_sim_s"]
        record_bytes = (rate["record_retained_bytes"] +
                        (seconds - unit["reference_run_s"]) * rate["output_bytes_per_sim_s"])
        retained = records * record_bytes + wind_boxes * unit["wind_bytes"] * wind_scale + unit["batch_bytes"]
        wall, exclusive = {}, {}
        for k in unit["parallel_slots"]:
            winds, runs = math.ceil(wind_boxes / k), math.ceil(records / k)
            wall[str(k)] = (winds * wind_wall + runs * record_wall) / SECONDS_PER_HOUR
            exclusive[str(k)] = (winds * wind_cpu + runs * record_cpu) / SECONDS_PER_HOUR
        result[order] = {"cpu_core_h": (records * record_cpu + wind_boxes * wind_cpu) / SECONDS_PER_HOUR,
                         "wall_h": wall, "exclusive_core_wall_h": exclusive, "disk_GiB": retained / BYTES_PER_GIB}
    return result


def count_design(config, endpoint, true_rate, assurance):
    v = config["validation"]
    if endpoint == "detection":
        error, limit = 1 - true_rate, 1 - v["min_detection"]
    else:
        error, limit = true_rate, v["max_false_alarm"]
    return blind_sample_size(error, limit, v["confidence"], assurance, v["max_n"])


def blind_option(config, design, true_rate, information, required):
    key = (design["profile"], design["features"])
    groups = BASELINES[design["baseline"]]
    magnitude = abs(design["h"])
    detector_n = detection_windows(magnitude * information[key], design["alert_alpha"],
                                   true_rate, design["sides"], groups)
    needed = {"detection": detector_n}
    if design["include_binary_location"]:
        for neighbor in ZONES[1:]:
            strength = required[(*key, neighbor)]
            needed[neighbor] = None if strength is None else math.ceil(groups * (strength / magnitude) ** 2)
    positive = count_design(config, "detection", true_rate, design["assurance"])
    healthy = count_design(config, "false_alarm", design["true_false_alarm"], design["assurance"])
    row = {"true_detection": true_rate, "required_n_per_group": needed,
           "damaged_decisions": positive["n"], "healthy_decisions": healthy["n"]}
    if None in needed.values() or positive["n"] is None or healthy["n"] is None:
        return {**row, "cost": None, "reason": "当前输入下没有有限预算或未达到所需通过把握度"}
    sample = exposure(max(needed.values()), config, design["usable_fraction"])
    decisions = positive["n"] + healthy["n"]
    attempts = sample["attempt_windows"]
    if design["split_into_windows"]:
        runs_per_group, windows_per_run = attempts, 1
    else:
        runs_per_group, windows_per_run = 1, attempts
    runs = decisions * groups * runs_per_group
    collection_s = windows_per_run * config["window_s"]
    run_s = config["startup_s"] + collection_s
    both_pass = positive["pass_probability"] * healthy["pass_probability"]
    return {**row, "per_group_per_decision": sample, "within_test_time_cap": sample["accepted_h"] <= config["cap_h"],
            "joint_pass_if_independent": both_pass, "blind_decision_seeds": decisions,
            "independent_baseline_groups": decisions * (groups - 1),
            "physical_runs_per_decision_including_baseline": groups * runs_per_group,
            "test_runs": decisions * runs_per_group, "baseline_runs": decisions * (groups - 1) * runs_per_group,
            "physical_runs": runs, "wind_boxes": runs, "native_s_per_run": run_s,
            "native_sim_h": runs * run_s / SECONDS_PER_HOUR, "cost": compute_cost(runs, runs, config, collection_s)}


def calculate(config):
    if (config["window_s"] <= 0 or config["startup_s"] < 0 or config["cap_h"] <= 0
            or config["window_design_effect"] < 1 or any(h >= 0 for h in config["detection"]["h"])):
        raise ValueError("请核对时长、设计效应及负值软化幅度")
    detect, location, profiles, information, required = modal_tables(config)
    v = config["validation"]
    counts = []
    for endpoint, rates in (("detection", v["true_detection"]), ("false_alarm", v["true_false_alarm"])):
        for rate in rates:
            for assurance in v["assurance"]:
                counts.append({"endpoint": endpoint, "true_rate": rate, "assurance": assurance,
                               **count_design(config, endpoint, rate, assurance)})
    pilot = config["pilot"]
    boxes = pilot["wind_seeds"]
    runs = boxes * pilot["cases_per_seed"]
    scales = {}
    for name, design in config["blind_designs"].items():
        if design["h"] >= 0:
            raise ValueError("规模选项中的软化幅度须为负数")
        rates = sorted(set(v["true_detection"]) | {design["true_detection"]})
        scales[name] = {"selected_true_detection": design["true_detection"],
                        "by_true_detection": [blind_option(config, design, p, information, required) for p in rates]}
    budget = {"profiles": profiles, "blind_sample_sizes": counts,
              "pilot": {"physical_runs": runs, "wind_boxes": boxes, "cost": compute_cost(runs, boxes, config)},
              "blind_designs": scales, "blade_id_required_windows": None,
              "blade_id_required_inputs": config["pending_inputs"]}
    return budget, detect, location


def write_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: format(v, ".10g") if isinstance(v, float) else v for k, v in row.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_INPUT, help="完整的预算输入 JSON")
    parser.add_argument("--output-dir", type=Path, help="保存预算 JSON 及两张 CSV 的目录，省略时输出到标准输出")
    args = parser.parse_args()
    raw_input = args.config.read_bytes()
    config = json.loads(raw_input.decode("utf-8"))
    budget, detection, location = calculate(config)
    budget["input_sha256"] = hashlib.sha256(raw_input).hexdigest()
    if args.output_dir:
        out = args.output_dir
        out.mkdir(parents=True, exist_ok=True)
        (out / "budget.json").write_text(json.dumps(budget, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                                         encoding="utf-8")
        write_csv(out / "detection.csv", detection)
        write_csv(out / "localization.csv", location)
    else:
        # 无限的几何倍数以字符串保留，未确定的窗数仍为 JSON null。
        locations = [{k: "inf" if isinstance(v, float) and math.isinf(v) else v for k, v in row.items()}
                     for row in location]
        print(json.dumps({**budget, "detection": detection, "localization": locations}, ensure_ascii=False,
                         allow_nan=False))


if __name__ == "__main__":
    main()
