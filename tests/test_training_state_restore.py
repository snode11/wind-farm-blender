from copy import deepcopy
import random
from types import SimpleNamespace

import numpy as np
import pytest
import torch

from wfrl import training_integrity as recovery


def test_restoring_rng_replays_the_next_draw_from_each_cpu_generator():
    original = random.getstate(), np.random.get_state(), torch.get_rng_state()
    try:
        checkpoint = recovery.capture_rng()
        py_draw = random.getrandbits(64)
        np_draw = np.random.random(4)
        torch_draw = torch.rand(4)
        recovery.restore_rng(checkpoint)
        assert random.getrandbits(64) == py_draw
        np.testing.assert_array_equal(np.random.random(4), np_draw)
        assert torch.equal(torch.rand(4), torch_draw)
    finally:
        random.setstate(original[0])
        np.random.set_state(original[1])
        torch.set_rng_state(original[2])


@pytest.mark.parametrize(("prefix", "mean", "variance"), [
    ("ret", np.array(-2.), np.array(.5)),
    ("obs", np.array([2, -4]), np.array([0, 3])),
])
def test_normalizer_owns_the_restored_moments(prefix, mean, variance):
    payload = {f"{prefix}_mean": mean.copy(), f"{prefix}_var": variance.copy(),
               f"{prefix}_count": 12.5}
    normalizer = SimpleNamespace()
    recovery.restore_normalizer(normalizer, payload, prefix, mean.shape)
    payload[f"{prefix}_mean"][...] = 100
    payload[f"{prefix}_var"][...] = 100
    np.testing.assert_array_equal(normalizer.mean, mean)
    np.testing.assert_array_equal(normalizer.var, variance)
    assert normalizer.count == 12.5


@pytest.mark.parametrize(("field", "bad"), [
    ("mean", [1.]), ("var", [1., -1.]), ("var", [float("nan"), 0.]),
    ("count", [1.]), ("count", 0.),
])
def test_invalid_normalizer_leaves_the_live_state_intact(field, bad):
    payload = {"obs_mean": [1., 2.], "obs_var": [3., 4.], "obs_count": 5.}
    payload[f"obs_{field}"] = bad
    normalizer = SimpleNamespace(mean=[10., 20.], var=[30., 40.], count=50.)
    with pytest.raises(ValueError, match="obs"):
        recovery.restore_normalizer(normalizer, payload, "obs", (2,))
    assert vars(normalizer) == dict(mean=[10., 20.], var=[30., 40.], count=50.)


@pytest.mark.parametrize("amsgrad_groups", [
    pytest.param((False, False), id="adam"), pytest.param((True, True), id="amsgrad"),
    pytest.param((False, True), id="mixed-amsgrad", marks=pytest.mark.xfail(
        strict=True, raises=ValueError,
        reason="restore_optimizer requires AMSGrad moments in ordinary Adam groups too",
    )),
])
def test_resumed_adam_groups_match_the_next_uninterrupted_step(amsgrad_groups):
    def optimizer_for(params):
        return torch.optim.Adam([{"params": [p], "amsgrad": flag}
                                 for p, flag in zip(params, amsgrad_groups)], lr=.03)

    def step(optimizer, params, gradients):
        for param, gradient in zip(params, gradients):
            param.grad = torch.full_like(param, gradient)
        optimizer.step()

    params = [torch.nn.Parameter(torch.tensor([1.])), torch.nn.Parameter(torch.tensor([-2.]))]
    original = optimizer_for(params)
    step(original, params, (2., -3.))
    payload = deepcopy(original.state_dict())
    restored_params = [torch.nn.Parameter(p.detach().clone()) for p in params]
    restored = optimizer_for(restored_params)
    recovery.restore_optimizer(restored, payload, learning=True)

    step(original, params, (-1., .5))
    step(restored, restored_params, (-1., .5))
    for live, resumed in zip(params, restored_params):
        torch.testing.assert_close(resumed, live, rtol=0, atol=0)
