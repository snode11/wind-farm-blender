"""FAST.Farm control-step statistics and PPO updates with in-memory drivers."""
import copy

import numpy as np
import pytest
import torch

from scripts.train import train_fastfarm as trainer
from wfrl.fastfarm_workers import LocalSampler
from wfrl.rewards import make_shaper
from wfrl.scene.runtime import SceneRuntime
from wfrl.scene.schema import Scene, Turbine, dump_scene


class CountingDriver:
    n, act_low, act_high, u_inf = 1, -5., 5., 8.

    def __init__(self, env_id, *, reward_shaper, **options):
        self.shaper = reward_shaper

    def measure(self, reward):
        return dict(yaw=[self.t], wind_speed=[self.u_inf], wind_direction=[270.],
                    power=[float(self.t)], reward=reward, done=False)

    def reset(self, **options):
        self.t = 0
        self.shaper.reset()
        return self.measure(0.)

    def step(self, action):
        self.t += 1
        return self.measure(self.shaper(float(self.t)))

    def close(self, **options):
        pass


class InProcessPool:
    def __init__(self, n_envs, **options):
        self.workers = [LocalSampler(trainer.FastFarmSampler, trainer.training_wind_schedule)
                        for _ in range(n_envs)]

    def exchange(self, command, requests):
        return [self.workers[i].dispatch(command, copy.deepcopy(payload)) for i, payload in requests]

    def close(self):
        for worker in self.workers:
            worker.close()


@pytest.fixture
def fake_farms(monkeypatch, tmp_path):
    monkeypatch.setattr(trainer, "FastFarmDriver", CountingDriver)
    monkeypatch.setattr(trainer, "SamplerPool", InProcessPool)
    monkeypatch.setattr(trainer, "CKPT_DIR", tmp_path / "ckpt")
    monkeypatch.setattr(trainer, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(trainer, "_plot_curves", lambda *args: None)
    monkeypatch.setattr(trainer, "source_input_identity", lambda *args: "test-source")


@pytest.fixture(params=["driver", "scene"])
def scene_path(request, monkeypatch, tmp_path):
    if request.param == "driver":
        return None

    def build(runtime):
        runtime.driver = CountingDriver("scene", reward_shaper=runtime.reward_shaper)

    monkeypatch.setattr(SceneRuntime, "_build_driver", build)
    return dump_scene(Scene(turbines=[Turbine("T1", 0., 0.)]), tmp_path / "scene.yaml")


@pytest.mark.parametrize("n_envs", [1, 2])
def test_warmup_excluded_from_control_stats_across_resume(fake_farms, scene_path, n_envs):
    options = dict(env_id="fake", n_envs=n_envs, n_steps=2, episode_steps=1,
                   warmup_steps=2, policy="zero", reward="centered", reward_alpha=.5,
                   scene=scene_path)
    reference = make_shaper("centered", alpha=.5)
    controls = []
    checkpoint = None
    for iters in (1, 2):
        for _ in range(options["n_steps"]):
            reference.reset()
            reference(1.)
            reference(2.)
            controls.append(reference(3.))

        history = trainer.train(**options, iters=iters, resume_from=checkpoint)
        stats = history["shaper_stats"]
        assert stats["n"] == history["run"]["control_steps"] == len(controls) * n_envs
        assert stats["raw_mean"] == 3.
        assert stats["shaped_mean"] == pytest.approx(np.mean(controls))
        checkpoint = history["run"]["checkpoint"]
        recovery = torch.load(checkpoint, weights_only=False)["recovery"]
        for boundary in recovery.get("environments", [recovery]):
            state = boundary["reward_shaper"]["state"]
            records = state["records"]
            assert (records["n"], records["raw_mean"], records["raw_m2"], records["raw_last"]) == (
                len(controls), 3., 0., 3.)
            assert records["shaped_mean"] == pytest.approx(np.mean(controls))
            assert records["shaped_m2"] == pytest.approx(np.var(controls) * len(controls))
            assert records["shaped_absmax"] == np.abs(controls).max()
            assert state["ema"] == reference.ema


def test_step_percentage_uses_last_warmup_reward(fake_farms, scene_path):
    shaper = make_shaper("step")
    sampler = trainer.FastFarmSampler("fake", episode_steps=1, warmup_steps=2,
                                      reward_shaper=shaper, scene_path=scene_path)
    try:
        assert shaper.reference == 2.
        _, reward, _, _ = sampler.step([0.])
        assert reward == (3. - 2.) / 2.
    finally:
        sampler.close()


@pytest.mark.parametrize("n_steps,n_envs,mb_steps,recurrent,sizes", [
    (129, 1, 64, False, [65, 64]),
    (128, 1, 64, False, [64, 64]),
    (130, 1, 64, False, [44, 43, 43]),
    (5, 2, 3, True, [4, 3, 3]),
    (5, 1, 2, True, [5]),
])
def test_ppo_minibatch_sizes_order_gradients_and_loss(
        fake_farms, monkeypatch, n_steps, n_envs, mb_steps, recurrent, sizes):
    rollout, batches, mean_grad_norms, rollout_vloss = [], [], [], []

    class RecordingActor(trainer.Actor):
        def __init__(self, *args):
            super().__init__(*args)
            self.mu[-1].weight.register_hook(lambda grad: mean_grad_norms.append(grad.norm().item()))

        def dist(self, obs):
            if torch.is_grad_enabled():
                batches.append(obs.detach())
            else:
                rollout.append(obs.detach())
            return super().dist(obs)

    gae = trainer.compute_gae_trunc

    def record_loss(rewards, values, *args):
        advantages, returns = gae(rewards, values, *args)
        rollout_vloss.append(np.square(returns - values).mean())
        return advantages, returns

    monkeypatch.setattr(trainer, "Actor", RecordingActor)
    monkeypatch.setattr(trainer, "compute_gae_trunc", record_loss)
    history = trainer.train("fake", 1, n_steps, n_envs=n_envs, n_epochs=1, mb_steps=mb_steps,
                            recurrent=recurrent, warmup_steps=0, lr=0., seed=7)

    assert [len(batch) for batch in batches] == sizes
    order = np.arange(n_steps * n_envs)
    if not (recurrent and n_envs == 1):
        order = np.random.RandomState(7).permutation(order)
    torch.testing.assert_close(torch.cat(batches), torch.cat(rollout)[order, None, :])
    assert len(mean_grad_norms) == len(sizes)
    assert all(np.isfinite(norm) and norm > 0 for norm in mean_grad_norms)
    assert history["vloss"] == pytest.approx(rollout_vloss)
