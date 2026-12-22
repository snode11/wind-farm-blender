import pickle

import numpy as np
import pytest

from wfrl.rewards import Centered, exclude_reward_records, summarize_records
from wfrl.safety import DUTY_LIMIT, control_duty_limit
from wfrl.training_integrity import shaper_state


def test_excluded_warmup_advances_the_reward_baseline_without_polluting_diagnostics():
    shaper = Centered(alpha=.5)
    shaper(10.)
    with exclude_reward_records(shaper):
        shaper(14.)
        with exclude_reward_records(shaper):
            shaper(16.)
    # EMA progresses from 10 to 12 to 14, including both excluded rewards.
    assert shaper(20.) == pytest.approx(6.)
    assert shaper.stats() == pytest.approx(dict(
        n=2, raw_mean=15., raw_std=5., shaped_mean=3., shaped_std=3., shaped_absmax=6.))
    assert shaper.records["raw_last"] == 20.


def test_interrupted_warmup_also_removes_partial_diagnostic_samples():
    shaper = Centered(alpha=.5)
    shaper(2.)
    with pytest.raises(RuntimeError, match="interrupted"):
        with exclude_reward_records(shaper):
            shaper(6.)
            raise RuntimeError("interrupted")
    assert shaper(5.) == pytest.approx(1.)
    assert shaper.stats() == pytest.approx(dict(
        n=2, raw_mean=3.5, raw_std=1.5, shaped_mean=.5, shaped_std=.5, shaped_absmax=1.))
    assert shaper.records["raw_last"] == 5.


def test_reward_records_match_full_samples_with_constant_size():
    rng = np.random.default_rng(3)
    groups = [rng.normal(3.3, .4, size) for size in (1, 500, 1700)]
    shapers = [Centered(alpha=.05) for _ in groups]
    shaped = [[shaper(value) for value in group] for shaper, group in zip(shapers, groups)]
    raw, shaped = np.concatenate(groups), np.concatenate(shaped)
    assert summarize_records(s.records for s in shapers) == pytest.approx(dict(
        n=2201, raw_mean=raw.mean(), raw_std=raw.std(), shaped_mean=shaped.mean(),
        shaped_std=shaped.std(), shaped_absmax=np.abs(shaped).max()), rel=1e-12)
    assert all(np.isscalar(value) for value in shapers[-1].records.values())
    assert len(pickle.dumps(shaper_state(shapers[-1]))) < 1000


def test_reward_records_without_samples_have_no_statistics():
    assert Centered().stats() == summarize_records([]) == {}


def test_effective_duty_limit_is_selected_per_control():
    measure = {"duty_limit": {"yaw": .25, "pitch": .15}}
    assert control_duty_limit(measure, "yaw") == .25
    assert control_duty_limit(measure, "pitch") == .15
    assert control_duty_limit({"duty_limit": {"pitch": .15}}, "yaw") == DUTY_LIMIT
    assert control_duty_limit({}, "yaw") == DUTY_LIMIT
