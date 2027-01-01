"""盲测预算的解析根、置信界、分组与时间单位核对。"""

import json
import math

import numpy as np
import pytest
from scipy.integrate import quad
from scipy.special import ndtr, ndtri
from scipy.stats import binom

from scripts.analysis.blade_world_model import blind_test_budget as budget


@pytest.fixture
def config():
    return json.loads(budget.DEFAULT_INPUT.read_text(encoding="utf-8"))


@pytest.mark.parametrize("f,zeta,expected80,expected90", [
    (1.08, 0.01, 39, 52), (0.68, 0.15, 919, 1230),
])
def test_normal_windows_and_independent_baseline(f, zeta, expected80, expected90):
    sd = math.sqrt(zeta / (math.pi * f * 600))
    effect = 0.01 * 0.2 / (2 * sd)
    for power, expected in [(0.8, expected80), (0.9, expected90)]:
        assert budget.detection_windows(effect, 0.05, power) == expected
        value = ((ndtri(0.975) + ndtri(power)) / effect) ** 2
        assert budget.detection_windows(effect, 0.05, power, groups=2) == math.ceil(2 * value)
        one_sided = ((ndtri(0.95) + ndtri(power)) / effect) ** 2
        assert budget.detection_windows(effect, 0.05, power, "one") == math.ceil(one_sided)
    assert budget.detection_windows(0, 0.05, 0.8) is None


def test_exact_binomial_bounds_and_smallest_planned_cohorts():
    confidence = 0.95
    assert budget.cp_upper(0, 59, confidence) == pytest.approx(1 - 0.05 ** (1 / 59))
    assert budget.cp_upper(0, 58, confidence) > 0.05 >= budget.cp_upper(0, 59, confidence)
    lower = 1 - budget.cp_upper(82 - 72, 82, confidence)
    assert binom.sf(71, 82, lower) == pytest.approx(0.05)
    assert lower > 0.8 > 1 - budget.cp_upper(11, 82, confidence)
    for rate, limit, n, allowed in [(0.10, 0.20, 82, 10), (0.01, 0.05, 124, 2)]:
        sample = budget.blind_sample_size(rate, limit, confidence, 0.8, 1000)
        assert (sample["n"], sample["max_errors"]) == (n, allowed)
        assert sample["pass_probability"] == pytest.approx(binom.cdf(allowed, n, rate))
        # 在每个更小样本量下，达到通过把握度所需的错误计数均过不了置信限。
        smaller = np.arange(1, n)
        needed = binom.ppf(0.8, smaller, rate)
        assert np.all(binom.cdf(needed, smaller, limit) > 0.05)
    assert budget.blind_sample_size(0.05, 0.05, confidence, 0.8, 1000)["n"] is None


def test_neighbor_geometry_and_fitted_softening_rays():
    u = np.array([1.0, 0.0])
    v = np.array([0.8, 0.6])
    assert budget.distance_multiplier(u @ v) == pytest.approx(1 / 0.6**2)
    equal = budget.binary_location(u, 20 * u, np.eye(2))
    assert math.isinf(budget.distance_multiplier(equal.rho))
    assert equal.required_strength(0.8) is None
    opposite = budget.binary_location(u, -u, np.eye(2))
    assert opposite.required_strength(0.8) == pytest.approx(ndtri(0.8))
    orthogonal = budget.binary_location(u, np.array([0.0, 3.0]), np.eye(2))
    # 零信号时两投影独立，双负的四分之一平局计错，其余按对称性各半。
    assert orthogonal.probability(0) == pytest.approx(3 / 8)
    scaled = budget.binary_location(u, 13 * v, np.eye(2))
    original = budget.binary_location(u, v, np.eye(2))
    strength = original.required_strength(0.8)
    # 给定目标投影 x，另一投影条件均值为 rho*x，方差为 1-rho²。
    reference, _ = quad(lambda x: math.exp(-(x - 2)**2 / 2) / math.sqrt(2 * math.pi) *
                        ndtr(x * (1 - 0.8) / 0.6), 0, np.inf)
    assert original.probability(2) == pytest.approx(reference, abs=1e-10)
    assert strength == pytest.approx(scaled.required_strength(0.8))
    assert original.probability(strength) == pytest.approx(0.8)
    n = math.ceil((strength / 0.5) ** 2)
    assert original.probability(0.5 * math.sqrt(n - 1)) < 0.8 <= original.probability(0.5 * math.sqrt(n))


def test_profile_variance_and_window_yield(config):
    sd, cov, g = budget.profile_data(config, "beam9_cross")
    data = config["references"]["beam9"]
    assert g[:, 0] == pytest.approx(np.array(data["e"]["target"]) / 2)
    assert sd == pytest.approx(config["c_sets"]["7P_crossing"] * np.sqrt(
        config["damping_sets"]["nominal"] / (np.pi * np.array(data["frequency_hz"]) * 600)))
    assert cov == pytest.approx(np.diag(sd**2))
    profile = config["profiles"]["beam9_cross"]
    profile["relative_sd"] = [0.01] * 4
    profile["modal_correlation"] = (0.75 * np.eye(4) + 0.25).tolist()
    _, cov, _ = budget.profile_data(config, "beam9_cross")
    assert cov[0, 1] == pytest.approx(0.000025)
    sample = budget.exposure(9, config, 0.5)
    assert (sample["effective_h"], sample["attempt_windows"], sample["attempt_h"]) == (1.5, 18, 3)
    config["window_design_effect"] = 1.5
    assert budget.exposure(9, config, 0.5)["attempt_windows"] == 28


def test_blade_softening_moves_the_rotor_cluster_mean_by_a_third(config):
    # 单叶频率平方增量 3*gap 投影到循环子空间，均匀耦合把集体模态移开。
    f0, blade_shift = 1.0852, -1e-5
    gap = ((1 + blade_shift) ** 2 - 1) / 3
    matrix = f0**2 * np.diag([1 + 3 * gap, 1, 1]) + (1.738**2 - f0**2) / 3
    pair = np.sqrt(np.linalg.eigvalsh(matrix)[:2]) / f0 - 1
    assert pair == pytest.approx([2 * blade_shift / 3, 0], rel=1e-4, abs=1e-12)
    blade_sd, blade_cov, blade_g = budget.profile_data(config, "beam9_cross")
    _, _, g = budget.profile_data(config, "rotor_cross")
    assert g / blade_g == pytest.approx(np.full_like(g, pair.mean() / blade_shift), rel=1e-4)
    sd, cov, _ = budget.profile_data(config, "rotor_cross_independent")
    assert sd == pytest.approx(blade_sd / math.sqrt(2))
    assert cov == pytest.approx(blade_cov / 2)
    config["profiles"]["rotor_cross"]["cluster"]["blades"] = 0
    with pytest.raises(ValueError):
        budget.profile_data(config, "rotor_cross")


def test_cost_with_separate_wind_waves_and_unit_conversion(config):
    source = budget.DEFAULT_INPUT.parent.parent / "operating-pilot" / "cost.json"
    pilot = json.loads(source.read_text(encoding="utf-8"))
    calculated = budget.compute_cost(21, 3, config)
    for measured in pilot["rows"]:
        cost = calculated[str(measured["order"])]
        assert cost["cpu_core_h"] == pytest.approx(measured["total_cpu_h"])
        assert cost["disk_GiB"] == pytest.approx(measured["total_retained_bytes"] / 2**30)
        for k in ("8", "16"):
            assert cost["wall_h"][k] == pytest.approx(measured["wall_h"][k]["shared_load"])
            assert cost["exclusive_core_wall_h"][k] == pytest.approx(measured["wall_h"][k]["exclusive_core_estimate"])
    wind = pilot["one_full_wind_s"]["wall"]
    rate = config["cost"]["grids"]["11"]["wall_s_per_sim_s"]
    assert budget.compute_cost(17, 17, config)["11"]["wall_h"]["8"] == pytest.approx(3 * (wind + 720 * rate) / 3600)


def test_blind_denominators_and_cap(config):
    result, detection, location = budget.calculate(config)
    assert {(r["sides"], r["power"], r["h"], r["groups"]) for r in detection} == {
        (s, p, h, k) for s in ["one", "two"] for p in [0.8, 0.9]
        for h in [-0.01, -0.02, -0.05] for k in [1, 2]}
    parked = next(r for r in location if r["profile"] == "parked37_cross" and
                  r["features"] == "four" and r["metric"] == "equal" and r["neighbor"] == "inner")
    assert parked["rho"] == pytest.approx(0.90315504245)
    for name, plan in result["blind_designs"].items():
        row = next(r for r in plan["by_true_detection"] if r["true_detection"] == plan["selected_true_detection"])
        groups = budget.BASELINES[config["blind_designs"][name]["baseline"]]
        trials = row["damaged_decisions"] + row["healthy_decisions"]
        sample = row["per_group_per_decision"]
        assert sample["effective_windows"] == max(row["required_n_per_group"].values())
        assert row["blind_decision_seeds"] == trials
        assert row["baseline_runs"] == (groups - 1) * trials * sample["attempt_windows"]
        assert row["physical_runs"] == row["wind_boxes"] == trials * groups * sample["attempt_windows"]
        assert row["within_test_time_cap"] == (sample["accepted_h"] <= config["cap_h"])
    assert result["blade_id_required_windows"] is None


def test_continuous_record_pays_one_startup_per_group(config):
    name = "方案检出验证"
    config["blind_designs"][name]["split_into_windows"] = False
    config["cap_h"] = 0.5
    result = budget.calculate(config)[0]["blind_designs"][name]
    row = next(r for r in result["by_true_detection"] if r["true_detection"] == 0.9)
    assert row["within_test_time_cap"] is False
    assert row["physical_runs"] == row["wind_boxes"] == 82 + 124
    windows = row["required_n_per_group"]["detection"]
    assert row["native_s_per_run"] == 120 + windows * 600
    assert row["native_sim_h"] == pytest.approx(206 * (120 + windows * 600) / 3600)
