"""Feedforward actors with centralized feedforward or recurrent critics.

FAST.Farm training uses per-episode processes, optional warmup, time-limit GAE,
and content-identified checkpoints. Recovery starts a separately identified
physical episode segment; it does not restore in-flight simulator state.
"""
import argparse
import os
import copy
import inspect
import random
import signal
import threading
from types import SimpleNamespace

import numpy as np
import torch
import torch.nn as nn

from wfrl.mappo_central import Actor, Critic, RunningMeanStd
from wfrl.policy_actions import (
    PolicyActionContract, duty_headroom, load_action_contract, load_obs_duty_limit,
)
from wfrl.safety import control_duty_limit
from wfrl.rewards import CHOICES as REWARD_CHOICES, exclude_reward_records, make_shaper

from wfrl import paths, windcond
from wfrl.fastfarm_workers import LocalSampler, NonFiniteSampleError, SamplerPool
from wfrl.training_integrity import (
    SCHEMA, canonical, source_input_identity as _source_input_identity,
    new_run, artifact_tag, save_checkpoint_exclusive, capture_rng, restore_rng,
    shaper_state, restore_shaper, validate_resume, file_digest,
    restore_normalizer, restore_optimizer,
)

DEVICE = torch.device("cpu")
CKPT_DIR = paths.CKPT
RUNS_DIR = paths.RUNS

# 训练用的本地观测键（3 维，和 FLORIS 版 actor 对齐，便于口径一致对照）
OBS_KEYS = ["yaw", "wind_speed", "wind_direction"]


def FastFarmDriver(*args, **kwargs):
    """Load the physics dependency only when a real sampler is constructed."""
    from wfrl.fastfarm_driver import FastFarmDriver as driver_type
    driver = driver_type.__new__(driver_type)
    driver.case_dir = None
    try:
        driver.__init__(*args, **kwargs)
    except BaseException as exc:
        try:
            driver.close(strict=True, purge=True)
        except BaseException as cleanup_error:
            cleanup_error.driver = driver
            raise cleanup_error from exc
        raise
    return driver


# ---------------------------------------------------------------------------
# GRU 时序 critic（可选）：吃全局状态序列，输出每步 V(s_t)
# ---------------------------------------------------------------------------
class RecurrentCritic(nn.Module):
    def __init__(self, state_dim, hidden=128):
        super().__init__()
        self.gru = nn.GRU(state_dim, hidden, batch_first=True)
        self.head = nn.Linear(hidden, 1)

    def forward(self, s_seq, h0=None, episode_starts=None):
        """Evaluate contiguous states, resetting hidden state before episode starts."""
        if episode_starts is None:
            out, hn = self.gru(s_seq, h0)
            return self.head(out).squeeze(-1), hn
        starts = torch.as_tensor(episode_starts, dtype=torch.bool, device=s_seq.device)
        if starts.shape != s_seq.shape[:2]:
            raise ValueError("episode_starts must have shape (batch, time)")
        hidden = h0
        values = []
        for t in range(s_seq.shape[1]):
            if hidden is not None:
                hidden = hidden * (~starts[:, t]).to(s_seq.dtype).view(1, -1, 1)
            out, hidden = self.gru(s_seq[:, t:t + 1], hidden)
            values.append(self.head(out).squeeze(-1))
        return torch.cat(values, dim=1), hidden


# ---------------------------------------------------------------------------
# FAST.Farm 采样器 —— 自己管回合生命周期
# ---------------------------------------------------------------------------
class FastFarmSampler:
    """Manage physical episodes, wind scheduling, warmup, and observation packing."""

    def __init__(self, env_id, episode_steps, warmup_steps=8, total_steps=None,
                 obs_keys=OBS_KEYS, load_coef=1.0, reward_shaper=None,
                 wind_schedule=None, wind_time_series=None, purge=True,
                 obs_duty=False, duty_penalty=0.0, scene_path=None, progress=None,
                 start_episode=0, upstream_request=None, physics=None,
                 episode_stride=1, worker_seed=None):
        from wfrl.physics_options import validate_physics
        self.physics = validate_physics({} if physics is None else physics)
        if scene_path is None and wind_time_series is not None and wind_schedule is not None:
            raise ValueError("BTS 来流由 wind_time_series 文件决定；请移除 wind_schedule，"
                             "BTS 模式不接受标量风速调度")
        self.progress = progress
        self.env_id = env_id
        self.scene_path = scene_path
        self.upstream_request = copy.deepcopy(upstream_request)
        self._rt = None
        self.ep_steps = int(episode_steps)
        self.warmup = int(warmup_steps)
        self.obs_keys = list(obs_keys)
        # 可选占空比观测和动作惩罚。
        #  obs_duty     —— obs 追加"占空比余量"列，策略从此看得见自己还能发多大；
        #  duty_penalty —— 动作被占空比清零时按被吃掉的幅度给负奖励（λ 权重）。
        self.obs_duty = bool(obs_duty)
        self.obs_duty_limit = None
        self.duty_penalty = float(duty_penalty)
        self.load_coef = float(load_coef)
        # 整形器**一个实例贯穿整个训练**：Centered 的 EMA 基线要跨回合保留，
        # 每回合清零等于给每个回合开头塞一段与策略无关的大信号。
        self.shaper = reward_shaper
        self.wind_schedule = wind_schedule or (lambda ep: (None, None))
        self.wind_time_series = wind_time_series
        self.purge = bool(purge)
        # 单回合预算：+2 步余量留给 close() 排空，保证训练数据里不出现被
        # 截断轮清空 rewards 的那一步（`multiagent_env.py:241` _clear_rewards）
        self.budget = (self.warmup + self.ep_steps + 2 if self.ep_steps > 0
                       else int(total_steps) + self.warmup + 8)
        self.episode_stride = episode_stride
        self.worker_seed = worker_seed
        self.episode = int(start_episode) - episode_stride
        self.n_spawns = 0
        self.drv = None
        try:
            self._spawn()
            self.obs_dim = len(self.obs_keys) + (1 if self.obs_duty else 0)
            self.act_dim = 1
            self.act_low, self.act_high = self.drv.act_low, self.drv.act_high
            self.state_dim = self.n * self.obs_dim
        except BaseException as exc:
            self._cleanup_failed_spawn(exc)
            raise

    def _cleanup_failed_spawn(self, cause):
        try:
            self._close_driver()
        except BaseException as cleanup_error:
            cleanup_error.sampler = self
            raise cleanup_error from cause

    # ------------------------------------------------------------------
    def _pack(self, m):
        """driver 测量 dict -> (n, obs_dim) 本地观测矩阵。

        obs_duty 开启时按训练固定的 obs_duty_limit 追加占空比余量。
        1 表示尚未占用，0 表示达到清零上限；不表示本步增量的限幅值。
        """
        cols = [np.asarray(m[k], dtype=np.float32) for k in self.obs_keys]
        if self.obs_duty:
            duty = np.asarray((m.get("duty") or {}).get(
                "yaw", np.zeros(self.n)), np.float32).ravel()
            cols.append(duty_headroom(duty, self.obs_duty_limit))
        return np.stack(cols, axis=1)                # (n, obs_dim)

    def _require_finite(self, packed, reward=None, *, when):
        """Reject a learner-facing sample that is not finite.

        The driver keeps invalid physical readings as NaN. Such a value must not
        reach the observation/return normalizers, the critic bootstrap or the
        actor distribution, so the sample is reported with its episode, field
        and turbine indices instead of being trained on.
        """
        bad = ~np.isfinite(packed)
        bad_reward = reward is not None and not np.isfinite(reward)
        if not bad.any() and not bad_reward:
            return
        names = self.obs_keys + (["duty_headroom"] if self.obs_duty else [])
        fields = [f"{name} (turbines {np.flatnonzero(bad[:, j]).tolist()})"
                  for j, name in enumerate(names) if bad[:, j].any()]
        if bad_reward:
            fields.append(f"reward ({reward!r})")
        raise NonFiniteSampleError(
            f"FAST.Farm episode {self.episode} {when} produced non-finite "
            f"{', '.join(fields)}")

    def _spawn(self):
        if self.progress is not None: self.progress.progress("warmup")
        self.episode += self.episode_stride
        ws, wd = self.wind_schedule(self.episode)
        reset_options = ({"upstream_request": self.upstream_request}
                         if self.upstream_request is not None else {})
        kw = {}
        if self.physics:
            kw['physics'] = self.physics
        if self.wind_time_series is not None:
            kw["wind_time_series"] = self.wind_time_series
        if self.scene_path is not None:
            # 错列等自定义布局：走 SceneRuntime 起 driver（预注册 env 只有正对一列）。
            # SceneRuntime 内部建 FastFarmDriver（已带滑动窗口占空比），warmup 也在
            # 它 reset 里做；我们读 rt.last_measure 当作 driver 的测量 dict m。
            from wfrl.scene.schema import load_scene
            from wfrl.scene.runtime import SceneRuntime
            sc = load_scene(self.scene_path)
            from wfrl.physics_options import apply_scene_physics
            apply_scene_physics(sc, self.physics)
            self._rt = SceneRuntime(sc, max_steps=self.budget,
                                    warmup_steps=self.warmup,
                                    load_coef=self.load_coef,
                                    reward_shaper=self.shaper)
            if wd is not None:
                reset_options["wind_direction"] = wd
            with exclude_reward_records(self.shaper):
                self._rt.reset(**reset_options)      # 内部含 warmup
            self.drv = self._rt.driver
            self.n = sc.n
            m = self._rt.last_measure
        else:
            if self.worker_seed is not None:
                reset_options["env_seed"] = int(np.random.SeedSequence(
                    [self.worker_seed, self.episode]).generate_state(1)[0])
            self.drv = FastFarmDriver(self.env_id, max_steps=self.budget,
                                      load_coef=self.load_coef,
                                      reward_shaper=self.shaper, **kw)
            self.n = self.drv.n
            with exclude_reward_records(self.shaper):
                m = (self.drv.reset(**reset_options) if self.wind_time_series is not None
                     else self.drv.reset(wind_speed=ws, wind_direction=wd, **reset_options))
                for _ in range(self.warmup):
                    m = self.drv.step(np.zeros(self.n))
        if self.obs_duty:
            limit = control_duty_limit(m, "yaw")
            if self.obs_duty_limit is not None and self.obs_duty_limit != limit:
                raise ValueError("obs_duty_limit must remain fixed across training episodes")
            self.obs_duty_limit = limit
        self._m = m
        self._t = 0
        self.u_inf = self.drv.u_inf
        self.n_spawns += 1
        print(f"[sampler] 回合 {self.episode} 起：u_inf={self.u_inf:.3f} m/s  "
              f"warmup={self.warmup} 步已丢弃  预算={self.budget}", flush=True)
        if self.progress is not None: self.progress.progress("sampling")
        packed = self._pack(m)
        self._require_finite(packed, when="initial observation")
        return packed

    def obs(self):
        return self._pack(self._m)

    def step(self, yaw_delta):                       # yaw_delta: (n,1) or (n,)
        req = np.asarray(yaw_delta).ravel().astype(float)
        yaw_before = np.asarray(self._m["yaw"], float).ravel()
        m = self.drv.step(req)
        r = float(m["reward"])
        if self.duty_penalty > 0.0:
            # 被吃掉的动作幅度 = 请求量 − 实际偏航变化（被占空比清零或状态边界裁掉）。
            # 按被吃掉的量给负奖励：发"会被清零的大动作"从此在回报上劣于"发可持续
            # 的小动作"，逼策略学会控制在占空比余量之内。
            yaw_after = np.asarray(m["yaw"], float).ravel()
            eaten = np.abs(req) - np.abs(yaw_after - yaw_before)
            eaten = np.clip(eaten, 0.0, None)
            r -= self.duty_penalty * float(np.mean(eaten))
        packed = self._pack(m)
        self._require_finite(packed, r, when=f"control step {self._t + 1}")
        self._m = m
        self._t += 1
        trunc = bool(m["done"]) or (self.ep_steps > 0
                                    and self._t >= self.ep_steps)
        return packed, r, trunc, m

    def new_episode(self):
        """Drain the completed physical episode before spawning the next one."""
        state = shaper_state(self.shaper) if self.shaper is not None else None
        self._close_driver()
        if state is not None:
            restore_shaper(self.shaper, state, validate=False)
        try:
            return self._spawn()
        except BaseException as exc:
            self._cleanup_failed_spawn(exc)
            raise

    def close(self):
        self._close_driver()

    def _close_driver(self):
        # scene 模式经 SceneRuntime.close（它会 purge 算例目录）；否则直接关 driver
        if getattr(self, "_rt", None) is not None:
            self._rt.close(purge=self.purge, strict=True)
            self._rt = None
        elif self.drv is not None:
            self.drv.close(purge=self.purge, strict=True)
        self.drv = None


# ---------------------------------------------------------------------------
# GAE —— 时间截断版
# ---------------------------------------------------------------------------
def compute_gae_trunc(rews, vals, next_vals, dones, gamma=0.99, lam=0.95):
    """回合边界是**时间截断**，不是终止状态。

    偏航控制这个任务没有真正的终止状态：回合结束只是"预算走完了"，此后世界照常
    存在。所以 δ 里必须照常 bootstrap `V(s_{t+1})`（用截断**前**那个观测，不是
    reset 之后的），只把 GAE 的递推链在边界处断开。`next_vals` 为各步在
    reset 前计算的下一状态价值，`dones` 只控制优势递推是否跨过回合边界。
    """
    def trajectory(rewards, values, following, boundaries):
        advantage = np.empty(len(rewards), np.float32)
        gae = 0.0
        for t in reversed(range(len(rewards))):
            delta = rewards[t] + gamma * following[t] - values[t]
            gae = delta + gamma * lam * (1.0 - boundaries[t]) * gae
            advantage[t] = gae
        return advantage

    if np.ndim(rews) == 1:
        adv = trajectory(rews, vals, next_vals, dones)
    else:
        adv = np.column_stack([trajectory(rews[:, i], vals[:, i], next_vals[:, i], dones[:, i])
                               for i in range(rews.shape[1])])
    return adv, adv + vals


# ---------------------------------------------------------------------------
# 训练
# ---------------------------------------------------------------------------
def experiment_config(env_id, iters, n_steps, **kwargs):
    """Resolve training defaults and aliases into the effective experiment config."""
    bound = inspect.signature(train).bind(env_id, iters, n_steps, **kwargs)
    bound.apply_defaults()
    config = dict(bound.arguments)
    if type(config["n_envs"]) is not int or config["n_envs"] < 1:
        raise ValueError("n_envs must be an integer >= 1")
    if config["n_envs"] == 1:
        del config["n_envs"]
    from wfrl.physics_options import (validate_physics, PHYSICS_KEYS,
                                    BLADE_TORSION_FIDELITY_KEY, BLADE_TORSION_DEFAULT_FIDELITY)
    overrides = validate_physics({} if config['physics'] is None else config['physics'])
    for key in ("purge", "tag_extra", "save_interval", "resume_from", "training_progress", "run_id"):
        config.pop(key)
    speed = config.pop("wind_speed")
    config["wind_sched"] = (config["wind_sched"] or
                            (f"pin:{float(speed)!r}" if speed is not None else "none")).strip()
    head, _, argument = config["wind_sched"].partition(":")
    head = head.lower()
    if head == "pin":
        config["wind_sched"] = "pin:" + repr(float(argument)).removesuffix(".0")
    elif head == "cycle":
        config["wind_sched"] = "cycle:" + ",".join(
            repr(float(x)).removesuffix(".0") for x in argument.split(",") if x.strip())
    elif head == "weibull":
        config["wind_sched"] = f"weibull:{int(argument) if argument else int(config['seed'])}"
    else:
        config["wind_sched"] = head + (":" + argument if argument else "")
    if config["scene"] is not None:
        from wfrl.scene.schema import load_scene
        from wfrl.physics_options import apply_scene_physics
        config["scene"] = apply_scene_physics(load_scene(config["scene"]), overrides).to_dict()
        config["wind_sched"] = "scene"
    elif head == "preset" and windcond.PRESETS.get(argument, {}).get("turb") is not None:
        raise ValueError("BTS 预设不能通过 --wind-sched 加载；"
                         "请使用 --scene 并在场景的 inflow.turbulence 中指定 BTS 文件")
    # The official UA parameter set is implicit in training identities.
    if overrides.get('dynamic_stall_parameters') == 'official':
        overrides.pop('dynamic_stall_parameters')
    if config['scene'] is not None:
        scene_physics = config['scene'].get('physics', {})
        if scene_physics.get('dynamic_stall_parameters') == 'official':
            scene_physics.pop('dynamic_stall_parameters')
        if not any(scene_physics.values()):
            config['scene'].pop('physics', None)
    # The default BeamDyn profile is implicit in both direct and scene identities.
    if overrides.get(BLADE_TORSION_FIDELITY_KEY) == BLADE_TORSION_DEFAULT_FIDELITY:
        overrides.pop(BLADE_TORSION_FIDELITY_KEY)
    if config['scene'] is not None:
        scene_physics = config['scene'].get('physics', {})
        if scene_physics.get(BLADE_TORSION_FIDELITY_KEY) == BLADE_TORSION_DEFAULT_FIDELITY:
            scene_physics.pop(BLADE_TORSION_FIDELITY_KEY)
        if not any(scene_physics.values()):
            config['scene'].pop('physics', None)
    config.pop('physics')
    physics = overrides
    if config['scene'] is not None:
        physics = config['scene'].get('physics', {})
    elif 'floris' in env_id.lower() and any(physics.values()):
        raise ValueError('physics options require the FAST.Farm backend')
    if any(physics.values()):
        # The first three keys are always serialized, as in existing checkpoints;
        # options added later appear only when enabled so old identities still match.
        baseline = ('tower_flex', 'dynamic_stall', 'tower_shadow')
        config['physics'] = {key: physics.get(key, False) for key in PHYSICS_KEYS
                             if key in baseline or physics.get(key, False)}
    if physics.get('dynamic_stall_parameters') == 'polar_consistent':
        if not physics.get('dynamic_stall', False):
            raise ValueError('polar_consistent requires dynamic_stall=True')
        config['physics']['dynamic_stall_parameters'] = 'polar_consistent'
    if BLADE_TORSION_FIDELITY_KEY in physics:
        if not physics.get('blade_torsion', False):
            raise ValueError('reference fidelity requires blade_torsion=True')
        config['physics'][BLADE_TORSION_FIDELITY_KEY] = physics[BLADE_TORSION_FIDELITY_KEY]
    for key in ("iters", "n_steps", "n_epochs", "mb_steps"):
        if config[key] <= 0:
            raise ValueError(f"{key} must be positive")
    if config["episode_steps"] < 0 or config["warmup_steps"] < 0:
        raise ValueError("episode_steps and warmup_steps must be nonnegative")
    return canonical(config)


def training_wind_schedule(config):
    """Preserve solver requests; the driver decides whether they can be applied."""
    direction = config["wind_direction"]
    if config["scene"] is not None:
        return lambda episode: (None, direction)
    # FLORIS 模式保留预设的原始风向；FAST.Farm 的应用与拒绝由底层接口负责。
    schedule = windcond.make_wind_schedule(config["wind_sched"], seed=config["seed"], backend="floris")
    if direction is None:
        return schedule
    return lambda episode: (schedule(episode)[0], direction)


def source_input_identity(scene=None):
    return _source_input_identity(paths.ROOT, scene)


def display_label(config, extra=""):
    algorithm = "zero" if config["policy"] == "zero" else ("gru-mappo" if config["recurrent"] else "mappo")
    return (f"{algorithm}_s{config['seed']}_{config['reward']}_E{config['episode_steps']}_"
            f"{config['wind_sched'].replace(':', '').replace(',', '-')}" +
            (f"_{extra}" if extra else ""))


def _training_components(obs_dim, act_dim, state_dim, recurrent, lr, checkpoint=None, learning=True):
    """Build software state; checkpoint validation completes before physics starts."""
    saved_rng = capture_rng() if checkpoint is not None else None
    try:
        actor = Actor(obs_dim, act_dim).to(DEVICE)
        critic = (RecurrentCritic(state_dim) if recurrent else Critic(state_dim)).to(DEVICE)
        optimizer = torch.optim.Adam(list(actor.parameters()) + list(critic.parameters()), lr=lr)
        obs_rms, ret_rms = RunningMeanStd((obs_dim,)), RunningMeanStd(())
        if checkpoint is not None:
            try:
                actor.load_state_dict(checkpoint["actor"])
                critic.load_state_dict(checkpoint["critic"])
                if any(not torch.isfinite(value).all() for model in (actor, critic)
                       for value in model.state_dict().values()):
                    raise ValueError("model parameters must be finite")
                with torch.no_grad():
                    distribution = actor.dist(torch.zeros((1, obs_dim), device=DEVICE))
                    value = (critic(torch.zeros((1, 1, state_dim), device=DEVICE))[0]
                             if recurrent else critic(torch.zeros((1, state_dim), device=DEVICE)))
                    if (not torch.isfinite(distribution.mean).all() or
                            not torch.isfinite(distribution.stddev).all() or
                            not (distribution.stddev > 0).all() or not torch.isfinite(value).all()):
                        raise ValueError("model evaluation must be finite")
            except (KeyError, TypeError, ValueError, RuntimeError) as exc:
                raise ValueError("resume actor/critic state is invalid or incompatible") from exc
            restore_optimizer(optimizer, checkpoint["optimizer"], learning=learning)
            restore_normalizer(obs_rms, checkpoint, "obs", (obs_dim,))
            restore_normalizer(ret_rms, checkpoint, "ret", ())
        return actor, critic, optimizer, obs_rms, ret_rms
    finally:
        if saved_rng is not None:
            restore_rng(saved_rng)


class _TrainingCancellation:
    """Signals request a stop at a complete update; cleanup restores prior handlers."""

    def __init__(self):
        self.requested = False
        self.handlers = {}

    def _request(self, signum, frame):
        self.requested = True

    def install(self):
        if threading.current_thread() is threading.main_thread():
            for name in ("SIGINT", "SIGBREAK"):
                signum = getattr(signal, name, None)
                if signum is not None:
                    self.handlers[signum] = signal.getsignal(signum)
                    signal.signal(signum, self._request)

    def restore(self):
        for signum, handler in self.handlers.items():
            signal.signal(signum, handler)


def train(env_id, iters, n_steps, n_epochs=10, mb_steps=64,
          gamma=0.99, lam=0.95, clip=0.2, lr=3e-4, ent_coef=0.005,
          vf_coef=0.5, max_grad=0.5, recurrent=False, seed=0,
          wind_speed=None, wind_direction=None,
          episode_steps=0, warmup_steps=8, wind_sched=None,
          reward="level", reward_ref=None, reward_alpha=0.01,
          load_coef=1.0, policy="learn", purge=True, tag_extra="",
          obs_duty=False, duty_penalty=0.0, scene=None,
          save_interval=0, resume_from=None, training_progress=None, run_id=None, physics=None,
          n_envs=1):
    config = experiment_config(**{key: value for key, value in locals().items()})
    upstream_request = {"training": {
        "wind_speed": wind_speed, "wind_direction": wind_direction, "wind_sched": wind_sched,
        "wind_speed_role": ("overridden_by_scene" if scene is not None else
                            "overridden_by_schedule" if wind_sched else "solver_request"),
        "wind_direction_role": "solver_request",
    }}
    wind_sched = config["wind_sched"]
    recovery = None
    policy_scene = None
    if scene is not None:
        from wfrl.scene.schema import load_scene
        policy_scene = load_scene(scene)
        from wfrl.physics_options import apply_scene_physics
        apply_scene_physics(policy_scene, physics or {})
        if list(policy_scene.controls) != ["yaw"]:
            raise ValueError("train_fastfarm requires scene controls ['yaw']; use Studio for other controls")
    source_identity = source_input_identity(scene)
    ckpt = None
    action_contract = None
    if resume_from:
        ckpt = torch.load(resume_from, map_location=DEVICE, weights_only=False)
        action_contract = load_action_contract(
            ckpt, controls=["yaw"],
            n_agents=policy_scene.n if policy_scene is not None else None,
            scene=policy_scene.to_dict() if policy_scene is not None else None,
            env_id=env_id)
        if action_contract.transform != "clip":
            raise ValueError("train_fastfarm resume requires the clip action contract")
        if ckpt.get("obs_duty") != bool(obs_duty) or ckpt.get("recurrent") != bool(recurrent):
            raise ValueError("resume obs_duty/recurrent settings must match the checkpoint")
        if not {"actor", "critic", "optimizer"} <= ckpt.keys():
            raise ValueError("resume requires a full training checkpoint with actor/critic/optimizer")
    components = None
    counts = (0, 0)
    if ckpt is not None:
        recovery = validate_resume(ckpt, config, source_identity)
        from wfrl.blender_bridge.training_progress import resume_counts
        if n_envs > 1 and ckpt.get("training_progress") is None:
            counts = recovery["control_steps"], recovery["agent_steps"]
        else:
            counts = resume_counts(ckpt)
        expected_obs_dim = len(OBS_KEYS) + int(obs_duty)
        if (ckpt["obs_dim"] != expected_obs_dim or ckpt.get("act_dim") != 1 or
                ckpt.get("obs_keys") != OBS_KEYS or
                (policy_scene is not None and ckpt["state_dim"] != policy_scene.n * expected_obs_dim)):
            raise ValueError("resume dimension/observation metadata is incompatible")
        components = _training_components(ckpt["obs_dim"], ckpt["act_dim"], ckpt["state_dim"],
                                          recurrent, lr, checkpoint=ckpt, learning=policy != "zero")
    run = new_run(config, source_identity, display_label(config, tag_extra),
                  parent=ckpt, progress_run_id=run_id)
    start_episodes = list(range(n_envs))
    if recovery is not None:
        boundaries = [recovery] if n_envs == 1 else recovery["environments"]
        start_episodes = [item["next_episode"] for item in boundaries]
        run["segment_start_iteration"] = ckpt["iteration"] + 1
        run["segment_start_control_steps"] = recovery["control_steps"]
        if n_envs == 1:
            run["start_episode"] = start_episodes[0]
        else:
            run["start_episodes"] = start_episodes
        run["parent_checkpoint_sha256"] = file_digest(resume_from)
    tag = artifact_tag(run)
    random.seed(seed)
    torch.manual_seed(seed)
    np.random.seed(seed)
    batch_steps = n_steps * n_envs
    total_steps = iters * batch_steps
    shapers = [make_shaper(reward, reference=reward_ref, alpha=reward_alpha) for _ in start_episodes]
    if recovery is not None:
        for shaper, boundary in zip(shapers, boundaries):
            restore_shaper(shaper, boundary["reward_shaper"])
        restore_rng(recovery["rng"])

    progress = None
    samplers = None
    # 最近一个已完成迭代的完整 checkpoint 内容；采样出现非有限值时据此保存可续训的中断点。
    completed_payload = None
    cancellation = _TrainingCancellation()
    try:
        cancellation.install()
        if training_progress:
            from wfrl.blender_bridge.training_progress import TrainingProgressWriter
            import uuid
            progress = TrainingProgressWriter(training_progress, run_id or uuid.uuid4().hex, *counts)
            progress.iteration = ckpt['iteration'] + 1 if ckpt is not None else 1
        if n_envs == 1:
            samplers = LocalSampler(FastFarmSampler, training_wind_schedule, progress)
        else:
            mpi = policy_scene.backend == "fastfarm" if policy_scene else "floris" not in env_id.lower()
            samplers = SamplerPool(n_envs, mpi=mpi, seed=seed,
                                   cancel_requested=lambda: cancellation.requested)
            if progress is not None:
                progress.progress("warmup")
        sampler_options = dict(env_id=env_id, episode_steps=episode_steps, physics=physics,
                               warmup_steps=warmup_steps, load_coef=load_coef, purge=purge,
                               total_steps=(iters - (ckpt["iteration"] if ckpt else 0)) * n_steps,
                               obs_duty=obs_duty, duty_penalty=duty_penalty,
                               scene_path=os.path.abspath(scene) if n_envs > 1 and scene is not None else scene,
                               upstream_request=upstream_request, episode_stride=n_envs)
        spawned = samplers.exchange("spawn", (
            (i, (config, dict(sampler_options, start_episode=ep, reward_shaper=shapers[i],
                              worker_seed=(seed + i) % 2**32 if n_envs > 1 else None)))
            for i, ep in enumerate(start_episodes)))
        specs, initial_obs = zip(*spawned)
        if any(other != specs[0] for other in specs[1:]):
            raise ValueError("Parallel sampler dimensions, observations and action bounds must agree")
        smp = SimpleNamespace(**specs[0])
        obs = np.stack(initial_obs)
        n = smp.n
        bounds = {"yaw": (smp.act_low, smp.act_high)}
        if action_contract is None:
            action_contract = PolicyActionContract.from_bounds(["yaw"], bounds, "clip")
        else:
            load_action_contract(
                ckpt, controls=["yaw"], n_agents=n,
                scene=policy_scene.to_dict() if policy_scene is not None else None,
                env_id=env_id)
            action_contract.validate_runtime(["yaw"], bounds)
        policy_metadata = {"controls": ["yaw"], "policy_source": "train_fastfarm",
                           "action_contract": action_contract.to_dict()}
        if smp.obs_duty:
            if ckpt is not None and load_obs_duty_limit(ckpt) != smp.obs_duty_limit:
                raise ValueError(
                    "resume obs_duty_limit must match the checkpoint: "
                    f"checkpoint={load_obs_duty_limit(ckpt):g}, runtime={smp.obs_duty_limit:g}")
            policy_metadata["obs_duty_limit"] = smp.obs_duty_limit
        if policy_scene is not None:
            policy_metadata["scene"] = policy_scene.to_dict()

        if ckpt is not None and (smp.obs_dim, smp.act_dim, smp.state_dim) != (
                ckpt["obs_dim"], ckpt["act_dim"], ckpt["state_dim"]):
            raise ValueError("resume sampler dimensions do not match validated software state")
        actor, critic, opt, obs_rms, ret_rms = (components if components is not None else
            _training_components(smp.obs_dim, smp.act_dim, smp.state_dim, recurrent, lr))
        ret_acc = np.zeros(n_envs, np.float64)
        start_iter = 1
        if ckpt is not None:
            start_iter = ckpt["iteration"] + 1
            hist = copy.deepcopy(ckpt["history"])
            print(f"[resume] 从 {resume_from} 恢复，继续从 iter {start_iter}/{iters}", flush=True)
        else:
            hist = {"reward": [], "power_mw": [], "power_norm": [], "u_inf": [],
                    "explained_var": [], "pg": [], "vloss": [], "episodes": [],
                    "raw_reward": []}

        print(f"[{tag}] env={env_id}  n={n}  obs_dim={smp.obs_dim}  "
              f"state_dim={smp.state_dim}  {iters} iters x {n_steps} steps x {n_envs} envs "
              f"(~{total_steps} control steps)\n"
              f"[{tag}] 回合={episode_steps or '单长回合'} 步  warmup={warmup_steps} 步  "
              f"来流调度={wind_sched}  奖励={reward}  load_coef={load_coef}  "
              f"策略={policy}", flush=True)
        if save_interval > 0:
            print(f"[{tag}] 定期保存：每 {save_interval} 轮保存一次 checkpoint", flush=True)

        # power_norm = P/u_inf^3，跨来流可比的功率口径；u_inf 逐步记录，
        # 因为回合边界会换来流。
        hist["cfg"] = config
        hist["run"] = run
        control_steps = recovery["control_steps"] if recovery else 0
        global_step = recovery["agent_steps"] if recovery else 0
        critic_hidden = None
        episode_start = np.ones(n_envs, bool)
        continuing = np.zeros(n_envs, bool)
        pending_episode = np.zeros(n_envs, bool)
        episode_control_steps = np.zeros(n_envs, int)
        prior_spawns = hist.get("n_spawns", 0) if recovery and n_envs > 1 else 0

        def critic_value(state_np, hidden, starts):
            st = torch.as_tensor(state_np, device=DEVICE)
            if recurrent:
                v, next_hidden = critic(st[:, None, :], hidden, episode_starts=starts[:, None])
                return v[:, 0].cpu().numpy(), next_hidden
            return critic(st[0] if n_envs == 1 else st).cpu().numpy(), None

        def checkpoint_payload(iteration, *, final=False):
            snapshots = samplers.exchange("snapshot", ((i, None) for i in range(n_envs)))
            environments = [
                dict(next_episode=episode + n_envs * int(steps > 0),
                     discarded_episode_steps=0 if pending else int(steps), reward_shaper=state)
                for (episode, _, state), steps, pending in zip(snapshots, episode_control_steps, pending_episode)]
            if final or n_envs > 1:
                hist["n_spawns"] = prior_spawns + sum(count for _, count, _ in snapshots)
            if final:
                summary = shapers[0]
                if n_envs > 1 and hasattr(summary, "stats"):
                    summary = copy.copy(summary)
                    for key in ("raw", "shaped"):
                        setattr(summary, key, [v for _, _, state in snapshots for v in state["state"][key]])
                hist["shaper_stats"] = summary.stats() if hasattr(summary, "stats") else {}
            run["control_steps"], run["agent_steps"] = control_steps, global_step
            return {"actor": actor.state_dict(), "critic": critic.state_dict(),
                    "optimizer": opt.state_dict(),
                    "obs_mean": obs_rms.mean, "obs_var": obs_rms.var, "obs_count": obs_rms.count,
                    "ret_mean": ret_rms.mean, "ret_var": ret_rms.var, "ret_count": ret_rms.count,
                    "obs_dim": smp.obs_dim, "act_dim": smp.act_dim, "state_dim": smp.state_dim,
                    "obs_keys": smp.obs_keys, "obs_duty": smp.obs_duty,
                    "duty_penalty": smp.duty_penalty, "recurrent": recurrent, "env_id": env_id,
                    **policy_metadata, "iteration": iteration, "history": hist,
                    "cfg": config, "run": run,
                    "recovery": {"schema": SCHEMA, "mode": "new_episode_segment",
                                 **(environments[0] if n_envs == 1 else {"environments": environments}),
                                 "control_steps": control_steps, "agent_steps": global_step,
                                 "rng": capture_rng()},
                    **({"training_progress": {"step": control_steps, "agent_step": global_step}}
                       if progress is not None or n_envs > 1 else {})}

        completed_iteration = start_iter - 1
        for it in range(start_iter, iters + 1):
            if cancellation.requested and completed_iteration >= start_iter:
                break
            if progress is not None: progress.progress("sampling", it)
            shape = (n_steps, n_envs)
            B_obs = np.empty((*shape, n, smp.obs_dim), np.float32)
            B_act = np.empty((*shape, n, smp.act_dim), np.float32)
            B_logp = np.empty((*shape, n), np.float32)
            B_state = np.empty((*shape, smp.state_dim), np.float32)
            B_val = np.empty(shape, np.float32)
            B_nextv = np.empty(shape, np.float32)
            B_rew = np.empty(shape, np.float32)
            B_raw = np.empty(shape, np.float32)
            B_done = np.empty(shape, np.float32)
            B_episode_start = np.empty(shape, bool)
            rollout_hidden = critic_hidden.detach().clone() if critic_hidden is not None else None
            B_power = np.empty(shape, np.float32)
            B_u = np.empty(shape, np.float32)

            for t in range(n_steps):
                reset = np.flatnonzero(pending_episode)
                if reset.size:
                    if n_envs > 1 and progress is not None:
                        progress.progress("warmup")
                    obs[reset] = samplers.exchange("new_episode", ((i, None) for i in reset))
                    episode_control_steps[reset] = 0
                    if n_envs > 1 and progress is not None:
                        progress.progress("sampling")
                B_episode_start[t] = episode_start
                raw_obs = obs.reshape(-1, smp.obs_dim)
                obs_n = obs_rms.norm(raw_obs).astype(np.float32)
                state_n = obs_n.reshape(n_envs, smp.state_dim)
                with torch.no_grad():
                    dist = actor.dist(torch.as_tensor(obs_n, device=DEVICE))
                    a = dist.sample()
                    logp = dist.log_prob(a).sum(-1)
                    v, critic_hidden = critic_value(state_n, critic_hidden, episode_start)
                a_np = a.cpu().numpy()
                a_clip = (np.zeros_like(a_np) if policy == "zero" else
                          action_contract.commands(a_np, n_envs * n)["yaw"][:, None])
                samples = samplers.exchange("step", enumerate(a_clip.reshape(n_envs, n, smp.act_dim)))
                observations, rewards, truncated, raw, power, wind = zip(*samples)
                obs = np.stack(observations)
                ret_acc = ret_acc * gamma + rewards
                ret_rms.update(ret_acc)
                B_rew[t] = rewards / np.sqrt(ret_rms.var + 1e-8)

                # 各环境用重置前的观测自举，与下一次决策共用更新后的观测统计。
                obs_rms.update(raw_obs)
                next_states = obs_rms.norm(obs).astype(np.float32).reshape(n_envs, smp.state_dim)
                with torch.no_grad():
                    B_nextv[t], _ = critic_value(next_states, critic_hidden, continuing)

                B_obs[t], B_act[t] = obs_n.reshape(B_obs[t].shape), a_np.reshape(B_act[t].shape)
                B_logp[t] = logp.cpu().numpy().reshape(n_envs, n)
                B_state[t], B_val[t] = state_n, v
                B_raw[t], B_power[t], B_u[t], B_done[t] = raw, power, wind, truncated
                control_steps += n_envs
                global_step += n_envs * n
                episode_control_steps += 1
                if progress is not None:
                    progress.step, progress.agent_step = control_steps, global_step
                pending_episode = np.asarray(truncated, bool)
                episode_start = pending_episode
                ret_acc[pending_episode] = 0.
                if pending_episode.all():
                    critic_hidden = None

            if critic_hidden is not None:
                critic_hidden = critic_hidden.detach()
            if progress is not None: progress.progress("updating", it)
            adv, ret = compute_gae_trunc(B_rew, B_val, B_nextv, B_done, gamma, lam)

            def flatten(batch):
                return torch.as_tensor(batch, device=DEVICE).flatten(0, 1)

            obs_t, act_t, logp_t = flatten(B_obs), flatten(B_act), flatten(B_logp)
            state_t, adv_t, ret_t = flatten(B_state), flatten(adv), flatten(ret)

            pg_log, v_log, ent_log, batch_sizes = [], [], [], []
            for _ in range(0 if policy == "zero" else n_epochs):
                if recurrent and n_envs == 1:
                    minibatches = [slice(None)]
                else:
                    idx = np.random.permutation(batch_steps)
                    full_batches, remainder = divmod(batch_steps, mb_steps)
                    # A lone extra control step shares a batch for advantage normalization.
                    n_batches = max(1, full_batches + (remainder > 1))
                    minibatches = np.array_split(idx, n_batches)
                for mb in minibatches:
                    dist = actor.dist(obs_t[mb])
                    new_logp = dist.log_prob(act_t[mb]).sum(-1)
                    ratio = (new_logp - logp_t[mb]).exp()
                    A = adv_t[mb].unsqueeze(-1).expand_as(ratio)
                    std = A.std() if A.numel() > 1 else A.new_zeros(())
                    A = (A - A.mean()) / (std + 1e-8)
                    pg = -torch.min(ratio * A,
                                    torch.clamp(ratio, 1 - clip, 1 + clip) * A).mean()
                    ent = dist.entropy().sum(-1).mean()
                    if recurrent:
                        # GRU 先按每个环境的时间顺序估值，再选取小批量中的控制步。
                        states = state_t.view(n_steps, n_envs, -1).transpose(0, 1)
                        v_seq, _ = critic(states, rollout_hidden, episode_starts=B_episode_start.T)
                        v = v_seq.T.reshape(-1)[mb]
                    else:
                        v = critic(state_t[mb])
                    vloss = ((v - ret_t[mb]) ** 2).mean()
                    loss = pg - ent_coef * ent + vf_coef * vloss
                    opt.zero_grad(); loss.backward()
                    nn.utils.clip_grad_norm_(
                        list(actor.parameters()) + list(critic.parameters()), max_grad)
                    opt.step()
                    pg_log.append(float(pg.detach())); v_log.append(float(vloss.detach()))
                    ent_log.append(float(ent.detach()))
                    batch_sizes.append(ratio.shape[0])

            ev = 1.0 - np.var(ret - B_val) / (np.var(ret) + 1e-8)
            mpg, mvl, ment = (float(np.average(log, weights=batch_sizes)) if log else float("nan")
                              for log in (pg_log, v_log, ent_log))
            if progress is not None:
                progress.iteration_stats(it, B_power.mean(), B_rew.mean(),
                                         mvl if v_log else None, ev)
            raw_mean = float(np.nanmean(B_raw)) if np.isfinite(B_raw).any() else float("nan")
            hist["reward"].append(float(B_rew.mean()))
            hist["raw_reward"].append(raw_mean)
            hist["power_mw"].append(float(B_power.mean()))
            # 逐步归一化再平均（而非用均值 u），回合中途换来流时才正确
            pnorm = float(np.mean(B_power * 1e3 / np.maximum(B_u, 1e-6) ** 3))
            hist["power_norm"].append(pnorm)
            hist["u_inf"].append(float(B_u.mean()))
            hist["explained_var"].append(float(ev))
            hist["pg"].append(mpg)
            hist["vloss"].append(mvl)
            hist["episodes"].append(int(np.count_nonzero(B_done)))
            completed_iteration = it
            print(f"[{tag}] it {it}/{iters}  steps {global_step}  "
                  f"rew(1step) {B_rew.mean():+.4f}  raw {raw_mean:.3f}  "
                  f"farm_power {B_power.mean():.2f}MW  "
                  f"P/u^3 {pnorm:.3f}  u {B_u.mean():.2f}  ep+{np.count_nonzero(B_done)}  "
                  f"pg {mpg:+.4f}  vloss {mvl:.4f}  "
                  f"ent {ment:.3f}  expl_var {ev:.3f}", flush=True)

            completed_payload = copy.deepcopy(checkpoint_payload(it))

            # 定期保存 checkpoint
            if save_interval > 0 and it % save_interval == 0:
                os.makedirs(CKPT_DIR, exist_ok=True)
                safe = env_id.replace("/", "_")
                ckpt_path = os.path.join(CKPT_DIR, f"mappo_fastfarm_{safe}_{tag}_iter{it}.pt")
                save_checkpoint_exclusive(completed_payload, ckpt_path)
                print(f"[{tag}] 定期保存 iter {it} -> {ckpt_path}", flush=True)

            if cancellation.requested:
                break

        os.makedirs(CKPT_DIR, exist_ok=True)
        safe = env_id.replace("/", "_")
        model_path = os.path.abspath(os.path.join(CKPT_DIR, f"mappo_fastfarm_{safe}_{tag}.pt"))
        interrupted = cancellation.requested and completed_iteration < iters
        run["checkpoint"] = model_path
        payload = checkpoint_payload(completed_iteration, final=True)
        if interrupted:
            run["status"] = "interrupted"
            save_checkpoint_exclusive(payload, model_path)
        try:
            samplers.close()
            samplers = None
            if not interrupted:
                run["status"] = "completed"
        finally:
            # The last update is recoverable even when the physical drain fails.
            if not interrupted:
                save_checkpoint_exclusive(payload, model_path)
        print(f"[{tag}] saved -> {model_path}", flush=True)

        _dump_hist(hist, env_id, tag)
        _plot_curves(hist, env_id, tag)
        if progress is not None:
            progress.progress("done", completed_iteration)
        return hist
    except BaseException as exc:
        if samplers is not None:
            try:
                samplers.close()
            except BaseException as cleanup:
                exc.add_note(f"While closing the samplers: {cleanup!r}")
        if isinstance(exc, NonFiniteSampleError):
            _save_non_finite_interruption(exc, completed_payload, env_id, tag)
        raise
    finally:
        try:
            if progress is not None:
                progress.close()
        finally:
            cancellation.restore()


def _save_non_finite_interruption(exc, payload, env_id, tag):
    """Keep the last completed iteration when sampling yields a non-finite value.

    The partial rollout is discarded. The saved state is the one a periodic
    checkpoint at that iteration holds, marked interrupted, so --resume-from
    continues in a new physical episode segment.
    """
    if payload is None:
        exc.add_note("No training iteration had completed, so no checkpoint was saved.")
        return
    safe = env_id.replace("/", "_")
    path = os.path.abspath(os.path.join(CKPT_DIR, f"mappo_fastfarm_{safe}_{tag}.pt"))
    run = payload["run"]
    run["status"] = "interrupted"
    run["interruption"] = "non_finite_sample"
    run["checkpoint"] = path
    try:
        os.makedirs(CKPT_DIR, exist_ok=True)
        save_checkpoint_exclusive(payload, path)
    except BaseException as save_error:
        exc.add_note(f"Saving the last completed iteration {payload['iteration']} failed: "
                     f"{save_error!r}")
    else:
        exc.add_note(f"Saved the last completed iteration {payload['iteration']} to {path}; "
                     "continue with --resume-from.")
        print(f"[{tag}] 采样出现非有限值，已保存第 {payload['iteration']} 轮 -> {path}",
              flush=True)


def _dump_hist(hist, env_id, tag):
    """把训练历史落 JSON，供 compare_static_dynamic.py 叠加对比。"""
    import json
    os.makedirs(RUNS_DIR, exist_ok=True)
    safe = env_id.replace("/", "_")
    out = os.path.join(RUNS_DIR, f"fastfarm_{safe}_{tag}_hist.json")
    with open(out, "x", encoding="utf-8") as f:
        json.dump({"env_id": env_id, "tag": tag, "hist": hist,
                   "checkpoint_sha256": file_digest(hist["run"]["checkpoint"])}, f)
    print(f"[{tag}] hist -> {out}", flush=True)


def _plot_curves(hist, env_id, tag):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    os.makedirs(RUNS_DIR, exist_ok=True)
    its = np.arange(1, len(hist["reward"]) + 1)
    fig, ax = plt.subplots(1, 3, figsize=(15, 4))
    ax[0].plot(its, hist["reward"], "-o", color="tab:blue")
    ax[0].set_title("shaped reward (1-step avg)"); ax[0].set_xlabel("iter")
    ax[1].plot(its, hist["power_mw"], "-o", color="tab:green", label="raw MW")
    ax[1].set_title("farm total power (MW, avg)"); ax[1].set_xlabel("iter")
    if hist.get("power_norm"):
        # 原始 MW 会被来流抽签整体缩放，跨 run 比较必须看归一化的那条
        ax1b = ax[1].twinx()
        ax1b.plot(its, hist["power_norm"], "--s", color="tab:olive", ms=3,
                  label=r"$P/u_\infty^3$")
        ax1b.set_ylabel(r"$P/u_\infty^3$  [kW/(m/s)$^3$]", color="tab:olive")
    ax[2].plot(its, hist["explained_var"], "-o", color="tab:red")
    ax[2].set_title("critic explained_var"); ax[2].set_xlabel("iter")
    for a in ax:
        a.grid(True, alpha=0.3)
    fig.suptitle(f"FAST.Farm {tag}  —  {env_id}")
    fig.tight_layout()
    safe = env_id.replace("/", "_")
    out = os.path.join(RUNS_DIR, f"fastfarm_{safe}_{tag}_curve.png")
    fig.savefig(out, dpi=120)
    print(f"[{tag}] curve -> {out}", flush=True)


DEFAULT_ENV = {"fastfarm": "Dec_Turb3_Row1_Fastfarm",
               "floris": "Dec_Turb3_Row1_Floris"}


def main():
    ap = argparse.ArgumentParser()
    from wfrl.physics_options import add_physics_arguments, physics_arguments
    add_physics_arguments(ap)
    ap.add_argument("--backend", default="fastfarm",
                    choices=["fastfarm", "floris"],
                    help="fastfarm=动态气弹(需 mpiexec)；floris=静态稳态(无需 MPI)")
    ap.add_argument("--env", default=None,
                    help="不填则按 backend 自动选同布局的 Turb3_Row1 环境")
    ap.add_argument("--iters", type=int, default=6)
    ap.add_argument("--n-steps", type=int, default=64, help="每轮每个环境采集的控制步数")
    ap.add_argument("--n-envs", type=int, default=1,
                    help="并行独立风场数 N，每轮共采集 N × n_steps 个控制步。默认 1 在进程内采样，"
                         "实验配置省略此项。N>1 时直接用 python 启动 learner，每个 FAST.Farm worker "
                         "由 WFCRL_MPIEXEC 或 PATH 中的 mpiexec -n 1 启动，OMP_NUM_THREADS 默认 1。"
                         "每个活动算例约 37 MB。N>1 计入实验身份，续训须使用相同 N。")
    ap.add_argument("--recurrent", action="store_true",
                    help="用 GRU 时序 critic（动态后端时延场景）")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--wind-speed", type=float, default=None,
                    help="钉死自由来流风速(m/s)。不给则走 benchmark 的随机抽样 —— "
                         "做后端/网络对照时**必须**给，否则比的是两次风况抽签"
                         "(功率 ~ u^3，实测单后端内部即可有 2.4x 跨度)")
    ap.add_argument("--wind-direction", type=float, default=None,
                    help="请求求解器来流方向(°，气象风向，270°=西风)。FAST.Farm 以平地布局绕场中心旋转实现，"
                         "每个回合固定；运行中途改变风向会被拒绝。湍流盒须覆盖旋转后的布局")

    # ---- 回合结构 ----
    ap.add_argument("--episode-steps", type=int, default=128,
                    help="每回合的控制步数。>0 时每回合重起一个 FAST.Farm 进程"
                         "(约 25 s)并按 --wind-sched 换来流;0 = 单长回合")
    ap.add_argument("--warmup-steps", type=int, default=8,
                    help="每次 spawn 后先用零动作空转的步数,这些步**不进训练数据"
                         "也不进训练统计**，用于丢弃尾流建立瞬态")
    ap.add_argument("--wind-sched", default=None,
                    help="逐回合来流调度:pin:U / preset:NAME / cycle:U1,U2,... / "
                         "weibull[:SEED] / none。不给则由 --wind-speed 推出 pin:U,"
                         "两者都没有就是 none")
    ap.add_argument("--no-purge", action="store_true",
                    help="回合结束后**不**删 __simul__ 下的算例目录(默认删)。"
                         "每回合一个 ~37 MB,长训练不删会撑爆磁盘")

    # ---- 奖励整形 ----
    ap.add_argument("--reward", default="level", choices=REWARD_CHOICES,
                    help="level=直接用已归一化的 P/u^3(默认);"
                         "centered=减 EMA 基线;reference=相对零偏航基线的百分比;"
                         "step=逐步相对差分")
    ap.add_argument("--reward-ref", type=float, default=None,
                    help="--reward reference 用的基线 r0,来自匹配来流下的零偏航"
                         "实测(先跑 --policy zero 拿 raw)")
    ap.add_argument("--reward-alpha", type=float, default=0.01,
                    help="--reward centered 的 EMA 更新率。要比策略改变功率的"
                         "时间尺度慢,否则基线会把增益一起吃掉")
    ap.add_argument("--load-coef", type=float, default=1.0,
                    help="载荷惩罚权重。实测 mean(P/u^3)=3.33、mean|load|=0.394 "
                         "⇒ 等权约需 8.4;默认 1.0 时载荷项只有功率项的 1/8")

    # ---- 执行机构约束 ----
    ap.add_argument("--obs-duty", action="store_true",
                    help="obs 追加占空比余量列，让策略看得见自己的动作会不会被清零")
    ap.add_argument("--duty-penalty", type=float, default=0.0,
                    help="动作被占空比清零时按被吃掉的幅度给负奖励的权重 λ（0=关）")

    # ---- 定期保存与恢复 ----
    ap.add_argument("--save-interval", type=int, default=0,
                    help="每 N 轮保存一次 checkpoint（0=关闭定期保存；结束或协作式中断仍保存）")
    ap.add_argument("--resume-from", type=str, default=None,
                    help="从完整 checkpoint 恢复软件状态，另起物理回合与 run；仅允许增加 iters")

    # ---- 基线 ----
    ap.add_argument("--policy", default="learn", choices=("learn", "zero"),
                    help="zero=零偏航基线:走完全相同的采样/回合/统计路径但不更新"
                         "网络。对照必须用它,别拿另一个脚本的数当基线")
    ap.add_argument("--tag", default="", help="附加到产物文件名的自定义后缀")
    ap.add_argument("--scene", default=None,
                    help="用场景 YAML 起 driver（错列等自定义布局，走 SceneRuntime）；"
                         "给了则忽略 --env/--backend 的预注册布局")
    ap.add_argument("--training-progress", default=None, help=argparse.SUPPRESS)
    ap.add_argument("--run-id", default=None, help=argparse.SUPPRESS)
    args = ap.parse_args()
    env_id = args.env or DEFAULT_ENV[args.backend]
    train(env_id, args.iters, args.n_steps, n_envs=args.n_envs,
          physics=physics_arguments(args),
          scene=args.scene,
          recurrent=args.recurrent, seed=args.seed,
          wind_speed=args.wind_speed, wind_direction=args.wind_direction,
          episode_steps=args.episode_steps, warmup_steps=args.warmup_steps,
          wind_sched=args.wind_sched, reward=args.reward,
          reward_ref=args.reward_ref, reward_alpha=args.reward_alpha,
          load_coef=args.load_coef, policy=args.policy,
          purge=not args.no_purge, tag_extra=args.tag,
          obs_duty=args.obs_duty, duty_penalty=args.duty_penalty,
          save_interval=args.save_interval, resume_from=args.resume_from,
          training_progress=args.training_progress, run_id=args.run_id)


if __name__ == "__main__":
    main()
