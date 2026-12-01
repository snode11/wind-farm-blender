import pytest

from wfrl.rewards import Centered, exclude_reward_records
from wfrl.safety import DUTY_LIMIT, control_duty_limit


def test_excluded_warmup_advances_the_reward_baseline_without_polluting_diagnostics():
    shaper = Centered(alpha=.5)
    shaper(10.)
    with exclude_reward_records(shaper):
        shaper(14.)
        with exclude_reward_records(shaper):
            shaper(16.)
    # EMA progresses from 10 to 12 to 14, including both excluded rewards.
    assert shaper(20.) == pytest.approx(6.)
    assert shaper.raw == [10., 20.]
    assert shaper.shaped == [0., 6.]


def test_interrupted_warmup_also_removes_partial_diagnostic_samples():
    shaper = Centered(alpha=.5)
    shaper(2.)
    with pytest.raises(RuntimeError, match="interrupted"):
        with exclude_reward_records(shaper):
            shaper(6.)
            raise RuntimeError("interrupted")
    assert shaper(5.) == pytest.approx(1.)
    assert shaper.raw == [2., 5.]
    assert shaper.shaped == [0., 1.]


def test_effective_duty_limit_is_selected_per_control():
    measure = {"duty_limit": {"yaw": .25, "pitch": .15}}
    assert control_duty_limit(measure, "yaw") == .25
    assert control_duty_limit(measure, "pitch") == .15
    assert control_duty_limit({"duty_limit": {"pitch": .15}}, "yaw") == DUTY_LIMIT
    assert control_duty_limit({}, "yaw") == DUTY_LIMIT
