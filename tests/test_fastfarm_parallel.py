"""Parallel rollout, recovery and worker ownership contracts without a solver."""
import copy
import importlib.util
import json
import runpy
import signal
import sys
import time
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import DEFAULT, Mock

import numpy as np
import psutil
import pytest
import torch

from scripts.train import train_fastfarm as train
from wfrl import fastfarm_workers as workers
from wfrl.blender_bridge.training_progress import resume_counts
from wfrl.training_integrity import experiment_identity, find_completed_run, validate_resume


def test_single_environment_configuration_and_identity():
    expected = dict(env_id="fake", iters=2, n_steps=4, n_epochs=10, mb_steps=64,
                    gamma=.99, lam=.95, clip=.2, lr=.0003, ent_coef=.005, vf_coef=.5,
                    max_grad=.5, recurrent=False, seed=0, wind_direction=None,
                    episode_steps=0, warmup_steps=8, wind_sched="none", reward="level",
                    reward_ref=None, reward_alpha=.01, load_coef=1., policy="learn",
                    obs_duty=False, duty_penalty=0., scene=None)
    assert train.experiment_config("fake", 2, 4) == expected
    assert train.experiment_config("fake", 2, 4, n_envs=1) == expected
    parallel = train.experiment_config("fake", 2, 4, n_envs=3)
    assert parallel == dict(expected, n_envs=3)
    assert experiment_identity(expected, "solver") != experiment_identity(parallel, "solver")
    for invalid in (0, -1, 1.5, True):
        with pytest.raises(ValueError, match="n_envs"):
            train.experiment_config("fake", 2, 4, n_envs=invalid)


def test_source_identity_tracks_learner_and_worker_code(tmp_path, monkeypatch):
    monkeypatch.setattr(train.paths, "ROOT", tmp_path)
    lookup = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None if name == "wfcrl" else lookup(name))
    learner = tmp_path / "scripts" / "train" / "train_fastfarm.py"
    worker = tmp_path / "wfrl" / "fastfarm_workers.py"
    learner.parent.mkdir(parents=True)
    worker.parent.mkdir()
    learner.write_text("steps = 1\n")
    original = train.source_input_identity()
    worker.write_text("workers = 1\n")
    added_worker = train.source_input_identity()
    worker.write_text("workers = 2\n")
    edited_worker = train.source_input_identity()
    learner.write_text("steps = 2\n")
    assert len({original, added_worker, edited_worker, train.source_input_identity()}) == 4


@pytest.fixture
def fake_farms(tmp_path, monkeypatch):
    groups, spawns = [], []

    class Driver:
        n, act_low, act_high = 2, -5., 5.

        def __init__(self, env_id, *, reward_shaper, **options):
            self.shaper = reward_shaper
            self.closed = False

        def reset(self, wind_speed, wind_direction, env_seed, upstream_request):
            self.u_inf = wind_speed
            self.t = 0
            self.horizon = 2 + int(wind_speed) % 2
            spawns.append((wind_speed, env_seed, self))
            return self.measure()

        def measure(self):
            return dict(yaw=np.array([self.t, -self.t]), wind_speed=np.full(2, self.u_inf),
                        wind_direction=np.full(2, 270.), done=self.t == self.horizon,
                        power=np.array([self.u_inf, self.t]))

        def step(self, actions):
            self.t += 1
            return dict(self.measure(), reward=self.shaper(self.u_inf + self.t))

        def close(self, *, strict, purge):
            assert strict and purge
            self.closed = True

    class Group:
        def __init__(self, n_envs, *, mpi, seed, cancel_requested=None):
            self.hosts = [workers.LocalSampler(train.FastFarmSampler, train.training_wind_schedule)
                          for _ in range(n_envs)]
            self.initial = []
            self.steps = []
            groups.append(self)

        def exchange(self, command, requests):
            outputs = []
            for i, payload in requests:
                if command == "spawn":
                    self.initial.append(copy.deepcopy(vars(payload[1]["reward_shaper"])))
                outputs.append(self.hosts[i].dispatch(command, payload))
            if command == "step":
                self.steps.append(outputs)
            return outputs

        def close(self):
            for host in self.hosts:
                host.close()

    monkeypatch.setattr(train, "FastFarmDriver", Driver)
    monkeypatch.setattr(train, "SamplerPool", Group)
    monkeypatch.setattr(train, "CKPT_DIR", tmp_path / "ckpt")
    monkeypatch.setattr(train, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(train, "_plot_curves", lambda *args: None)
    monkeypatch.setattr(train, "source_input_identity", lambda *args: "fixture")
    return groups, spawns


@pytest.mark.parametrize("recurrent", [False, True])
def test_parallel_rollouts_and_resume(fake_farms, tmp_path, recurrent):
    groups, spawns = fake_farms
    options = dict(env_id="fake", n_envs=2, iters=1, n_steps=4, episode_steps=4, warmup_steps=0,
                   n_epochs=1, mb_steps=3, reward="centered", recurrent=recurrent, save_interval=1,
                   wind_sched="cycle:6,7,8,9,10,11,12,13")
    history = train.train(**options, training_progress=tmp_path / "progress")
    assert history["episodes"] == [3] and history["n_spawns"] == 4
    assert history["shaper_stats"]["n"] == 8
    np.testing.assert_equal([s[0] for s in spawns], [6, 7, 8, 9])
    assert len({s[1] for s in spawns}) == 4
    assert all(driver.closed for _, _, driver in spawns)
    final = torch.load(history["run"]["checkpoint"], weights_only=False)
    assert resume_counts(final) == (8, 16)
    assert final["obs_count"] == pytest.approx(16.0001)
    assert final["ret_count"] == pytest.approx(8.0001)
    step_counts = {s["step"].item() for s in final["optimizer"]["state"].values()}
    assert step_counts == {3}  # 8 个独立风场样本，按 3、3、2 更新。
    returns = [0., 0.]
    discounted, power = [], []
    for row in groups[0].steps:
        for i, (_, reward, done, _, p, _) in enumerate(row):
            returns[i] = .99 * returns[i] + reward
            discounted.append(returns[i])
            if done:
                returns[i] = 0.
            power.append(p)
    assert final["ret_mean"] == pytest.approx(sum(discounted) / 8.0001)
    assert history["power_mw"] == [np.mean(power)]
    last_progress = json.loads((tmp_path / "progress").read_text().splitlines()[-1])
    assert (last_progress["step"], last_progress["agent_step"]) == (8, 16)
    assert find_completed_run(tmp_path / "runs", history["cfg"], "fixture")

    periodic = next((tmp_path / "ckpt").glob("*_iter1.pt"))
    first = torch.load(periodic, weights_only=False)
    states = first["recovery"]["environments"]
    assert states == final["recovery"]["environments"]
    assert [s["next_episode"] for s in states] == [4, 5]
    assert [s["discarded_episode_steps"] for s in states] == [0, 1]
    raw = np.array([[7, 8, 9, 10], [8, 9, 10, 10]])
    records = [s["reward_shaper"]["state"]["records"] for s in states]
    assert [(r["n"], r["raw_last"]) for r in records] == [(4, 10.), (4, 10.)]
    np.testing.assert_allclose([r["raw_mean"] for r in records], raw.mean(1))
    np.testing.assert_allclose([r["raw_m2"] for r in records], raw.var(1) * 4)
    assert history["shaper_stats"]["raw_mean"] == pytest.approx(raw.mean())
    assert history["shaper_stats"]["raw_std"] == pytest.approx(raw.std())
    continued = dict(options, iters=2)
    for wrong in (1, 3):
        with pytest.raises(ValueError, match="n_envs"):
            train.train(**dict(continued, n_envs=wrong), resume_from=periodic)
    for damage in ("next_episode", "discarded_episode_steps", "reward_shaper"):
        bad = copy.deepcopy(first)
        del bad["recovery"]["environments"][1][damage]
        with pytest.raises(ValueError, match="episode|shaper"):
            validate_resume(bad, train.experiment_config(**continued), "fixture")
    assert len(groups) == 1

    for path in (periodic, history["run"]["checkpoint"]):
        resumed = train.train(**continued, resume_from=path)
        assert resumed["run"]["start_episodes"] == [4, 5]
        assert resumed["n_spawns"] == 8
        assert resumed["episodes"] == [3, 3]
        assert [item[0] for item in spawns[-4:]] == [10., 11., 12., 13.]
        assert groups[-1].initial == [s["reward_shaper"]["state"] for s in states]
        saved = torch.load(resumed["run"]["checkpoint"], weights_only=False)
        assert resume_counts(saved) == (16, 32)


def test_time_limit_gae_follows_each_environment():
    rewards = np.array([[1., 10.], [2., 20.], [3., 30.]], np.float32)
    values = np.zeros_like(rewards)
    next_values = np.array([[2., 4.], [4., 6.], [6., 8.]], np.float32)
    dones = np.array([[1., 0.], [0., 1.], [0., 0.]], np.float32)
    adv, returns = train.compute_gae_trunc(rewards, values, next_values, dones, gamma=.5, lam=1.)
    np.testing.assert_array_equal(adv, [[2., 23.5], [7., 23.], [6., 34.]])
    np.testing.assert_array_equal(returns, adv)


def test_recurrent_replay_matches_batched_online_values_across_rollouts(fake_farms, monkeypatch):
    sampled, masks, replayed = [], [], []

    class RecordingCritic(train.RecurrentCritic):
        def forward(self, states, h0=None, episode_starts=None):
            assert states.shape[0] == 2
            if h0 is not None:
                assert h0.shape[1] == 2
            value, hidden = super().forward(states, h0, episode_starts)
            if torch.is_grad_enabled():
                replayed.append(value.detach())
            else:
                sampled.append(value)
                masks.append(np.array(episode_starts))
            return value, hidden

    monkeypatch.setattr(train, "RecurrentCritic", RecordingCritic)
    train.train("fake", 2, 4, n_envs=2, episode_steps=4, warmup_steps=0,
                recurrent=True, lr=0., n_epochs=1, mb_steps=8, wind_sched="cycle:6,7,8,9")
    torch.testing.assert_close(torch.cat(replayed, dim=1), torch.cat(sampled[::2], dim=1))
    np.testing.assert_array_equal(np.concatenate(masks[::2], axis=1),
                                  [[1, 0, 1, 0, 1, 0, 1, 0], [1, 0, 0, 1, 0, 0, 1, 0]])


def test_interrupt_saves_parallel_update_and_closes_both_farms(fake_farms, monkeypatch):
    groups, spawns = fake_farms
    real_exchange = train.SamplerPool.exchange

    def interrupt(group, command, requests):
        result = real_exchange(group, command, requests)
        if command == "step" and len(group.steps) == 1:
            signal.raise_signal(signal.SIGINT)
        return result

    monkeypatch.setattr(train.SamplerPool, "exchange", interrupt)
    options = dict(env_id="fake", iters=3, n_envs=2, n_steps=2, n_epochs=1,
                   wind_sched="cycle:6,7", warmup_steps=0)
    hist = train.train(**options)
    assert len(groups[0].steps) == 2 and hist["run"]["status"] == "interrupted"
    saved = torch.load(hist["run"]["checkpoint"], weights_only=False)
    assert resume_counts(saved) == (4, 8)
    assert [b["discarded_episode_steps"] for b in saved["recovery"]["environments"]] == [0, 2]
    assert all(driver.closed for _, _, driver in spawns)
    validate_resume(saved, hist["cfg"], "fixture")


@pytest.mark.parametrize("retry_fails", [False, True], ids=["retry-succeeds", "retry-fails"])
def test_final_checkpoint_survives_parallel_close_failure(fake_farms, tmp_path, monkeypatch, retry_fails):
    _, spawns = fake_farms
    first_error = OSError("second farm close failed")
    retry_error = OSError("second farm retry failed")
    attempts = []
    close_driver = train.FastFarmDriver.close

    def close(driver, **options):
        attempts.append(driver)
        if driver is spawns[1][2]:
            if attempts.count(driver) == 1:
                raise first_error
            if retry_fails:
                raise retry_error
        close_driver(driver, **options)

    monkeypatch.setattr(train.FastFarmDriver, "close", close)
    options = dict(env_id="fake", n_envs=2, iters=1, n_steps=1, n_epochs=1,
                   warmup_steps=0, wind_sched="cycle:6,7", save_interval=0)
    with pytest.raises(OSError) as raised:
        train.train(**options, training_progress=tmp_path / "progress")

    first, second = (driver for _, _, driver in spawns)
    checkpoints = list((tmp_path / "ckpt").glob("*.pt"))
    assert (len(checkpoints), attempts.count(first), attempts.count(second)) == (1, 1, 2)
    assert raised.value is first_error
    if retry_fails:
        assert any(str(retry_error) in note for note in raised.value.__notes__)
    assert first.closed and second.closed == (not retry_fails)
    saved = torch.load(checkpoints[0], weights_only=False)
    assert saved["iteration"] == 1 and resume_counts(saved) == (2, 4)
    assert saved["run"]["status"] == "running"
    validate_resume(saved, dict(saved["cfg"], iters=2), "fixture")
    assert not list((tmp_path / "runs").glob("*_hist.json"))
    assert all(json.loads(line)["phase"] != "done"
               for line in (tmp_path / "progress").read_text().splitlines())


def test_concurrent_fastfarm_case_names_preserve_directory_layout(monkeypatch):
    from wfcrl import interface

    case = SimpleNamespace(simulator="Farm", t_init=3, max_iter=7, dt=1,
                           num_turbines=3, dict=lambda: {})
    generated = []

    class CasePath(Exception):
        pass

    def capture(parameters, output_dir):
        generated.append(output_dir)
        raise CasePath

    monkeypatch.setattr(interface, "create_ff_case", capture)
    monkeypatch.setattr(interface.time, "time", lambda: 1.5)
    pids = iter((11, 12))
    monkeypatch.setattr(interface.os, "getpid", lambda: next(pids))
    for _ in range(2):
        with pytest.raises(CasePath):
            interface.FastFarmInterface.from_case(case)
    for pid, path in zip((11, 12), generated):
        prefix = f"__simul__/fastfarm/Farm__10s__3T_1.5_{pid}_"
        assert path.startswith(prefix) and path.endswith("/")
        assert path[len(prefix):-1].isdigit()


def test_worker_launch_uses_one_mpi_rank(monkeypatch):
    monkeypatch.setenv("WFCRL_MPIEXEC", "/fake/mpi")
    monkeypatch.setattr(workers.shutil, "which", lambda name: name)
    argv = workers._worker_command(True, "address", 17)
    assert argv == ["/fake/mpi", "-n", "1", sys.executable, "-m", "wfrl.fastfarm_workers", "address", "17"]
    assert not any("train_fastfarm.py" in part for part in argv)
    assert workers._worker_command(False, "address", 17) == argv[3:]


@pytest.mark.parametrize("text", ["", "soon", "0", "-5", "nan", "inf"])
def test_invalid_connect_timeout_is_refused_before_launching(monkeypatch, text):
    monkeypatch.setenv("WFRL_SAMPLER_CONNECT_TIMEOUT", text)
    launch = Mock()
    monkeypatch.setattr(workers, "OwnedProcesses", launch)
    with pytest.raises(ValueError, match="WFRL_SAMPLER_CONNECT_TIMEOUT"):
        workers.SamplerPool(2, mpi=False, seed=0)
    launch.assert_not_called()


def test_connect_timeout_comes_from_the_environment(monkeypatch):
    monkeypatch.delenv("WFRL_SAMPLER_CONNECT_TIMEOUT", raising=False)
    assert workers._connect_timeout() == 60.
    monkeypatch.setattr(workers, "_worker_command", lambda mpi, address, seed:
                        [sys.executable, "-c", "from threading import Event; Event().wait()"])
    monkeypatch.setenv("WFRL_SAMPLER_CONNECT_TIMEOUT", "0.2")
    with pytest.raises(TimeoutError, match=r"0\.2 seconds"):
        workers.SamplerPool(2, mpi=False, seed=0)


@pytest.mark.parametrize("cancel", [True, False], ids=["cancel", "timeout"])
def test_initial_connection_without_listener_reaps_workers(monkeypatch, cancel):
    monkeypatch.delenv("WFRL_SAMPLER_CONNECT_TIMEOUT", raising=False)
    monkeypatch.setattr(workers, "_worker_command", lambda mpi, address, seed:
                        [sys.executable, "-c", "from threading import Event; Event().wait()"])
    timeout = .1
    if not cancel:
        monkeypatch.setattr(workers, "_CONNECT_TIMEOUT_SECONDS", timeout, raising=False)

    connect = workers.Client
    first_attempt = None

    def bounded_connect(address, **kwargs):
        nonlocal first_attempt
        now = time.monotonic()
        if first_attempt is None:
            first_attempt = now
        assert now - first_attempt < 1., "Sampler pool kept retrying the missing endpoint"
        return connect(address, **kwargs)

    monkeypatch.setattr(workers, "Client", bounded_connect)
    cancel_requested = Mock(side_effect=[False, True]) if cancel else None
    # Keep the pool reachable after the constructor raises to inspect its resources.
    pool = workers.SamplerPool.__new__(workers.SamplerPool)
    start = time.monotonic()
    try:
        with pytest.raises(KeyboardInterrupt if cancel else TimeoutError, match="sampler worker 0 to connect"):
            pool.__init__(2, mpi=False, seed=0, cancel_requested=cancel_requested)
        finished = time.monotonic()
        assert first_attempt is not None and finished - first_attempt < 1.
        if cancel:
            assert cancel_requested.call_count == 2
        else:
            assert finished - start >= timeout
        assert pool.closed and not Path(pool.directory.name).exists()
        assert len(pool.owners) == 2
        assert all(owner.process.returncode not in (None, 0) and not owner.alive() for owner in pool.owners)
    finally:
        for owner in pool.owners:
            if owner.process is not None and owner.process.poll() is None:
                owner.process.kill()
                owner.process.wait(timeout=1.)
        pool.directory.cleanup()


@pytest.fixture
def pool_with_fake_workers(monkeypatch, request):
    owners = [Mock(token=f"worker-{i}") for i in range(2)]
    connections = [Mock(closed=False), Mock(closed=False)]
    for owner, connection in zip(owners, connections):
        owner.process.poll.return_value = None
        owner.process.returncode = 0
        owner.alive.return_value = False
        connection.recv.return_value = (True, None)
    monkeypatch.setattr(workers, "OwnedProcesses", Mock(side_effect=owners))
    monkeypatch.setattr(workers, "Client", Mock(side_effect=connections))
    monkeypatch.setattr(workers, "wait", lambda pending, timeout: list(pending))
    pool = workers.SamplerPool(2, mpi=False, seed=0)
    request.addfinalizer(pool.directory.cleanup)
    return pool


@pytest.mark.parametrize("released", [False, True], ids=["still-open", "handle-released"])
def test_pool_close_retries_only_failed_connection(tmp_path, monkeypatch, released):
    pool = _start_authenticated_workers(tmp_path, monkeypatch)
    first, second = pool.connections.values()
    failure = OSError("parent connection close failed")
    close_first = first.close

    def fail_close():
        if released:
            close_first()
        raise failure

    monkeypatch.setattr(first, "close", Mock(wraps=close_first, side_effect=fail_close))
    monkeypatch.setattr(second, "close", Mock(wraps=second.close))
    for connection in (first, second):
        monkeypatch.setattr(connection, "send", Mock(wraps=connection.send))
    reap = Mock(wraps=pool._reap)
    cleanup = Mock(wraps=pool.directory.cleanup)
    monkeypatch.setattr(pool, "_reap", reap)
    monkeypatch.setattr(pool.directory, "cleanup", cleanup)

    with pytest.raises(RuntimeError) as raised:
        pool.close()
    assert raised.value.__cause__ is failure
    assert not pool.closed
    assert first.closed is released and second.closed
    first.close.assert_called_once_with()
    second.close.assert_called_once_with()
    reap.assert_called_once_with()
    assert not Path(pool.directory.name).exists()

    first.close.side_effect = None
    pool.close()
    assert pool.closed and first.closed
    pool.close()
    assert first.close.call_count == (1 if released else 2)
    second.close.assert_called_once_with()
    reap.assert_called_once_with()
    cleanup.assert_called_once_with()
    for connection in (first, second):
        connection.send.assert_called_once_with(("close", None))


def test_pool_close_retries_failed_reap_without_resending_close(pool_with_fake_workers, monkeypatch):
    pool = pool_with_fake_workers
    failure = OSError("reaping failed")
    reap = Mock(wraps=pool._reap, side_effect=[failure, DEFAULT])
    monkeypatch.setattr(pool, "_reap", reap)
    with pytest.raises(RuntimeError) as raised:
        pool.close()
    assert raised.value.__cause__ is failure
    assert not pool.closed
    assert not Path(pool.directory.name).exists()

    pool.close()
    assert pool.closed and reap.call_count == 2
    for connection in pool.connections.values():
        connection.send.assert_called_once_with(("close", None))
        connection.close.assert_called_once_with()


def test_pool_close_retries_only_directory_cleanup(pool_with_fake_workers, monkeypatch):
    pool = pool_with_fake_workers
    cleanup = Mock(wraps=pool.directory.cleanup, side_effect=[OSError("directory busy"), DEFAULT])
    monkeypatch.setattr(pool.directory, "cleanup", cleanup)
    with pytest.raises(RuntimeError, match="directory busy"):
        pool.close()
    assert not pool.closed and Path(pool.directory.name).is_dir()
    pool.close()
    assert pool.closed and not Path(pool.directory.name).exists()
    assert cleanup.call_count == 2
    for connection, owner in zip(pool.connections.values(), pool.owners):
        connection.send.assert_called_once_with(("close", None))
        connection.close.assert_called_once_with()
        owner.alive.assert_called_once_with()


def test_pool_close_reports_each_failed_worker(pool_with_fake_workers, monkeypatch):
    pool = pool_with_fake_workers
    # Advance past each deadline after one unsuccessful inspection.
    ticks = iter(range(0, 200, 11))
    monkeypatch.setattr(workers, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    failures = [OSError("first inspection failed"), RuntimeError("second inspection failed")]
    for owner, failure in zip(pool.owners, failures):
        owner.alive.side_effect = [failure, failure, failure, False]

    with pytest.raises(RuntimeError) as raised:
        pool.close()
    assert raised.value.__cause__ is failures[0]
    for index, failure in enumerate(failures):
        assert any(f"worker {index}" in line and str(failure) in line
                   for line in str(raised.value).splitlines())
    assert not pool.closed and not Path(pool.directory.name).exists()
    assert all(owner.alive.call_count == 3 for owner in pool.owners)
    pool.close()
    assert pool.closed
    assert all(owner.alive.call_count == 4 for owner in pool.owners)


@pytest.mark.parametrize("connection_fails", [False, True])
def test_pool_reports_worker_exit_codes_once(pool_with_fake_workers, connection_fails):
    pool = pool_with_fake_workers
    if connection_fails:
        pool.connections[0].close.side_effect = [OSError("connection busy"), None]
    for owner, code in zip(pool.owners, (2, 3)):
        owner.process.returncode = code

    with pytest.raises(RuntimeError) as raised:
        pool.close()
    assert "Sampler worker 0 exited with code 2" in str(raised.value)
    assert "Sampler worker 1 exited with code 3" in str(raised.value)
    assert ("connection busy" in str(raised.value)) == connection_fails
    assert pool.closed == (not connection_fails)
    pool.close()
    assert pool.closed
    assert all(owner.alive.call_count == 1 for owner in pool.owners)


def test_abort_preserves_exchange_error_and_retries_unfinished_items(pool_with_fake_workers):
    pool = pool_with_fake_workers
    first, second = pool.connections.values()
    first.recv.return_value = (False, "remote step failed")
    second.send.side_effect = [None, RuntimeError("abort send failed")]
    first.close.side_effect = [OSError("parent close failed"), None]
    pool.owners[0].alive.side_effect = [RuntimeError("process inspection failed"), False]
    pool.owners[0].process.returncode = 19
    pool.owners[0].process.poll.return_value = 19
    pool.owners[0].signal.side_effect = RuntimeError("abort termination failed")

    with pytest.raises(RuntimeError, match="remote step failed") as raised:
        pool.exchange("step", [(0, None), (1, None)])
    notes = "\n".join(raised.value.__notes__)
    for detail in ("abort send failed", "abort termination failed",
                   "parent close failed", "process inspection failed"):
        assert detail in notes
    assert not pool.closed and not Path(pool.directory.name).exists()
    second.close.assert_called_once_with()
    pool.owners[1].alive.assert_called_once_with()

    pool.close()
    assert pool.closed
    assert first.close.call_count == pool.owners[0].alive.call_count == 2
    second.close.assert_called_once_with()
    pool.owners[1].alive.assert_called_once_with()
    assert first.send.call_count == second.send.call_count == 2


def test_failed_close_reply_does_not_repeat_acknowledged_close(pool_with_fake_workers):
    pool = pool_with_fake_workers
    pool.connections[1].recv.return_value = (False, "remote close failed")
    with pytest.raises(RuntimeError, match="remote close failed"):
        pool.close()
    assert pool.closed
    pool.connections[0].recv.assert_called_once_with()
    pool.connections[0].send.assert_called_once_with(("close", None))


def test_pool_closes_remaining_worker_after_partial_close(pool_with_fake_workers):
    pool = pool_with_fake_workers
    assert pool.exchange("close", [(0, None)]) == [None]
    pool.owners[0].process.poll.return_value = 0
    pool.close()
    assert pool.closed
    for connection in pool.connections.values():
        connection.send.assert_called_once_with(("close", None))


def _start_authenticated_workers(tmp_path, monkeypatch, failure="none", **pool_options):
    script = tmp_path / "worker.py"
    script.write_text("""
import os, signal, subprocess, sys, time
from multiprocessing.connection import Listener
from pathlib import Path
signal.signal(signal.SIGINT, signal.SIG_IGN)
address, index, failure, folder = sys.argv[1:]
folder = Path(folder)
with Listener(address, authkey=os.environ['WFRL_FASTFARM_WORKER_TOKEN'].encode()) as server, server.accept() as conn:
    try:
        while True:
            command, payload = conn.recv()
            if index == '1' and failure == 'crash' and command == 'spawn':
                child_env = os.environ.copy()
                del child_env['WFRL_FASTFARM_WORKER_TOKEN']
                child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],
                                         start_new_session=True, env=child_env)
                (folder / 'orphan').write_text(str(child.pid))
            if command == 'step':
                (folder / ('step' + index)).touch()
                deadline = time.monotonic() + 5
                while len(list(folder.glob('step*'))) != 2:
                    if time.monotonic() > deadline:
                        raise RuntimeError('steps were not sent concurrently')
                    time.sleep(.01)
            if index == '1' and command == failure:
                conn.send((False, 'injected ' + command + ' error'))
                break
            if index == '1' and failure == 'crash' and command == 'step':
                os._exit(19)
            result = payload if command == 'echo' else [os.environ['OMP_NUM_THREADS'], os.environ.get('PMIX_RANK')]
            if failure == 'stalled-step':
                if command == 'spawn':
                    shaper = payload[1]['reward_shaper']
                    spec = dict(n=1, obs_dim=3, state_dim=3, act_dim=1, act_low=-5., act_high=5.,
                                obs_keys=['yaw', 'wind_speed', 'wind_direction'], obs_duty=False, duty_penalty=0.)
                    result = spec, [[0., 8., 270.]]
                elif command == 'step':
                    if index == '1':
                        (folder / 'waiting').touch()
                        if not conn.poll(3) or conn.recv() != ('release', None):
                            raise RuntimeError('test worker did not receive its release')
                        (folder / 'released').touch()
                    result = [[0., 8., 270.]], shaper(1.), False, 1., 1., 8.
                elif command == 'snapshot':
                    from wfrl.training_integrity import shaper_state
                    result = int(index), 1, shaper_state(shaper)
            conn.send((True, result))
            if command == 'close':
                break
    finally:
        (folder / ('closed' + index)).touch()
""")
    monkeypatch.setattr(workers, "_worker_command", lambda mpi, address, seed:
                        [sys.executable, str(script), address, str(seed), failure, str(tmp_path)])
    return workers.SamplerPool(2, mpi=True, seed=0, **pool_options)


@pytest.mark.parametrize("interrupt", [True, False], ids=["sigint", "no-signal"])
def test_parallel_wait_for_unresponsive_worker(tmp_path, monkeypatch, interrupt):
    pools = []

    def make_pool(n_envs, *, mpi, seed, **options):
        assert n_envs == 2
        pool = _start_authenticated_workers(tmp_path, monkeypatch, "stalled-step", **options)
        pools.append(pool)
        return pool

    monkeypatch.setattr(train, "SamplerPool", make_pool)
    monkeypatch.setattr(train, "source_input_identity", lambda *args: "fixture")
    monkeypatch.setattr(train, "CKPT_DIR", tmp_path / "ckpt")
    monkeypatch.setattr(train, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(train, "_plot_curves", lambda *args: None)
    monkeypatch.setattr(workers, "_CANCEL_GRACE_SECONDS", .15, raising=False)
    cancellation = train._TrainingCancellation()
    monkeypatch.setattr(train, "_TrainingCancellation", lambda: cancellation)
    real_wait = workers.wait
    waiting_since = None
    released = False

    def wait(pending, timeout):
        nonlocal waiting_since, released
        ready = real_wait(pending, timeout)
        if not ready and (tmp_path / "waiting").exists():
            if waiting_since is None:
                waiting_since = time.monotonic()
                if interrupt:
                    signal.raise_signal(signal.SIGINT)
                    assert cancellation.requested
            elif not released and time.monotonic() - waiting_since >= 1.:
                pools[0].connections[1].send(("release", None))
                released = True
        return ready

    monkeypatch.setattr(workers, "wait", wait)
    previous_handler = signal.getsignal(signal.SIGINT)
    options = dict(env_id="fake", iters=1, n_steps=1, n_envs=2, warmup_steps=0, n_epochs=1)
    if interrupt:
        with pytest.raises(KeyboardInterrupt, match=r"step.*\[1\]"):
            train.train(**options)
        assert pools[0].owners[1].process.returncode != 0
        assert not released and not (tmp_path / "released").exists()
        assert not list((tmp_path / "ckpt").glob("*.pt"))
    else:
        history = train.train(**options)
        assert history["run"]["status"] == "completed"
        assert resume_counts(torch.load(history["run"]["checkpoint"], weights_only=False)) == (2, 2)
        assert released and (tmp_path / "released").is_file()
    assert waiting_since is not None and signal.getsignal(signal.SIGINT) == previous_handler
    assert pools[0].closed and not Path(pools[0].directory.name).exists()
    assert all(not owner.alive() for owner in pools[0].owners)
    assert (tmp_path / "closed0").is_file()


def test_authenticated_workers_exit_and_remove_directory(tmp_path, monkeypatch):
    pool = _start_authenticated_workers(tmp_path, monkeypatch)
    directory = Path(pool.directory.name)
    try:
        assert directory.is_dir()
        assert len({owner.process.pid for owner in pool.owners}) == 2
        assert all(owner.process.poll() is None for owner in pool.owners)
        assert pool.exchange("echo", [(1, "second"), (0, "first")]) == ["second", "first"]
    finally:
        pool.close()
    assert pool.closed and not directory.exists()
    for index, owner in enumerate(pool.owners):
        assert owner.process.poll() == 0 and not owner.alive()
        assert pool.connections[index].closed
        assert (tmp_path / f"closed{index}").is_file()


@pytest.mark.parametrize("failure", ["step", "crash", "close"])
def test_worker_failure_closes_siblings_and_reaps_processes(tmp_path, monkeypatch, failure):
    monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    if failure == "close":
        monkeypatch.setenv("OMP_NUM_THREADS", "3")
    monkeypatch.setenv("PMIX_RANK", "inherited")
    pool = _start_authenticated_workers(tmp_path, monkeypatch, failure)
    expected_omp = "3" if failure == "close" else "1"
    assert pool.exchange("spawn", enumerate([None, None])) == [[expected_omp, None]] * 2
    expected_error = "disconnected|exited" if failure == "crash" else f"injected {failure} error"
    with pytest.raises(RuntimeError, match=expected_error):
        pool.exchange("step", enumerate([0, 1]))
        pool.close()
    pool.close()
    assert (tmp_path / "closed0").is_file()
    assert all(owner.process.poll() is not None and not owner.alive() for owner in pool.owners)
    if failure == "crash":
        pid = int((tmp_path / "orphan").read_text())
        assert not psutil.pid_exists(pid) or psutil.Process(pid).status() == psutil.STATUS_ZOMBIE


def test_non_finite_parallel_sample_keeps_last_completed_iteration(fake_farms, monkeypatch):
    _, spawns = fake_farms
    driver_steps = [0]
    step = train.FastFarmDriver.step

    def step_with_nan(driver, actions):
        driver_steps[0] += 1
        measured = step(driver, actions)
        if driver_steps[0] == 6:
            measured["wind_speed"] = np.array([measured["wind_speed"][0], np.nan])
        return measured

    monkeypatch.setattr(train.FastFarmDriver, "step", step_with_nan)
    options = dict(env_id="fake", iters=3, n_envs=2, n_steps=2, n_epochs=1,
                   wind_sched="cycle:6,7", warmup_steps=0)
    with pytest.raises(workers.NonFiniteSampleError, match=r"wind_speed \(turbines \[1\]\)") as raised:
        train.train(**options)
    assert "Saved the last completed iteration 1" in "\n".join(raised.value.__notes__)
    assert all(driver.closed for _, _, driver in spawns)
    path, = (Path(train.CKPT_DIR)).glob("*.pt")
    saved = torch.load(path, weights_only=False)
    assert saved["run"]["status"] == "interrupted" and resume_counts(saved) == (4, 8)
    validate_resume(saved, train.experiment_config(**options), "fixture")


def test_pool_reports_worker_non_finite_sample_by_type(pool_with_fake_workers):
    pool = pool_with_fake_workers
    first = next(iter(pool.connections.values()))
    first.recv.return_value = (False, {"error": "non_finite_sample", "message": "episode 4 yaw",
                                       "traceback": "worker traceback"})
    with pytest.raises(workers.NonFiniteSampleError,
                       match=r"Sampler worker 0 failed during step: episode 4 yaw\nworker traceback"):
        pool.exchange("step", [(0, None), (1, None)])
    pool.close()


def test_worker_sends_non_finite_sample_as_typed_failure(monkeypatch):
    sent = []

    class Connection:
        def __enter__(self): return self
        def __exit__(self, *exc): return False
        def recv(self): return "step", None
        def send(self, message): sent.append(message)

    class Listener:
        def __init__(self, address, authkey): pass
        def __enter__(self): return self
        def __exit__(self, *exc): return False
        def accept(self): return Connection()

    class Host:
        closed = False
        def __init__(self, *args): pass
        def dispatch(self, command, payload): raise workers.NonFiniteSampleError("episode 4 yaw")
        def close(self): Host.closed = True

    monkeypatch.setattr(workers, "Listener", Listener)
    monkeypatch.setattr(workers, "LocalSampler", Host)
    monkeypatch.setattr(workers.signal, "signal", lambda *args: None)
    monkeypatch.setenv(workers._TOKEN, "token")
    monkeypatch.setattr(sys, "argv", ["worker", "address", "0"])
    with pytest.raises(workers.NonFiniteSampleError):
        workers.main()
    (ok, value), = sent
    assert not ok and value["error"] == "non_finite_sample" and value["message"] == "episode 4 yaw"
    assert "NonFiniteSampleError" in value["traceback"] and Host.closed


def test_worker_main_module_preserves_non_finite_sample_type(monkeypatch, pool_with_fake_workers, tmp_path):
    driver = Mock(n=1, u_inf=8.)
    driver.reset.return_value = dict(yaw=[np.nan], wind_speed=[8.], wind_direction=[270.])
    monkeypatch.setattr(train, "FastFarmDriver", Mock(return_value=driver))
    monkeypatch.setattr(train, "training_wind_schedule", lambda config: None)
    connection = Mock()
    options = dict(env_id="fake", episode_steps=2, warmup_steps=0)
    connection.recv.side_effect = [("spawn", ({}, options)), EOFError]
    listener = Mock()
    listener.accept.return_value = nullcontext(connection)
    monkeypatch.setattr("multiprocessing.connection.Listener", lambda *a, **kw: nullcontext(listener))
    monkeypatch.setattr(signal, "signal", lambda *args: None)
    monkeypatch.setenv(workers._TOKEN, "token")
    monkeypatch.setattr(sys, "argv", ["worker", "address", "0"])
    monkeypatch.delitem(sys.modules, "wfrl.fastfarm_workers")
    with pytest.raises(train.NonFiniteSampleError, match="initial observation.*yaw"):
        runpy.run_module("wfrl.fastfarm_workers", run_name="__main__")
    driver.close.assert_called_once()
    connection.send.assert_called_once()
    pool = pool_with_fake_workers
    pool.connections[0].recv.return_value = connection.send.call_args.args[0]
    with pytest.raises(train.NonFiniteSampleError, match="worker 0 failed during spawn: .*yaw") as raised:
        pool.exchange("spawn", [(0, None)])
    pool.close()
    monkeypatch.setattr(train, "CKPT_DIR", str(tmp_path))
    train._save_non_finite_interruption(raised.value, {"iteration": 1, "run": {}}, "fake", "fixture")
    path, = tmp_path.glob("*.pt")
    saved = torch.load(path, weights_only=False)
    assert saved["iteration"] == 1 and saved["run"]["status"] == "interrupted"
    assert saved["run"]["interruption"] == "non_finite_sample"
