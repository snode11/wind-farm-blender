# PPO 算法执行细节（风电场偏航控制项目）

> 环境：`Ablaincourt_Floris`（7 台风机）｜算法：集中式单智能体 PPO（Stable-Baselines3）｜后端：FLORIS 稳态尾流。当前入口是 `scripts/train/train_ppo.py`、适配层是 `wfrl/sb3_wrapper.py`；本文不是多智能体 MAPPO 说明。

---

## 一、项目依赖栈

```
wfcrl (conda env)
├── floris 3.5          ← 风场物理仿真（稳态尾流求解器，纯 Python）
├── wfcrl-env           ← Gymnasium/PettingZoo RL 接口（Inria/IFP）
├── stable-baselines3 2.3.2  ← PPO 实现
├── torch >=2.2,<3     ← 根 pyproject.toml 的训练依赖范围，不是已安装版本证明
├── numpy 1.26.4       ← 仓库 Windows FLORIS 历史兼容组合
├── tensorboard >=2.14 ← 当前训练依赖范围
└── matplotlib          ← 尾流场 + 时序图输出
```

上表 FLORIS/Gymnasium/SB3/NumPy 的固定版本来自 `wfcrl-env/requirements-floris-local.txt` 历史组合，实际环境需另核对；[安装与动态后端分流见本地配置](../setup/setup_local.md)[和算法配置](MAPPO_SETUP.md)。

**三者分工**：
- **Gymnasium**：接口协议（reset/step 签名标准），不含算法/环境
- **WFCRL**：提供「环境」——FLORIS 风场仿真，遵守 Gym 标准
- **SB3**：提供「算法」——PPO 等 RL 算法，也遵守 Gym 标准
- **sb3_wrapper.py**：修补 WFCRL 与 SB3 的三处接口不兼容

---

## 二、环境：FLORIS 稳态仿真

### 什么是稳态

FLORIS 每次 `step()` 不模拟尾流传播过程，而是直接用解析公式算出：
「如果当前偏航角永远保持，最终稳定下来的风况和功率是多少？」

- **每步独立**，不依赖上一步的尾流状态
- **瞬间生效**：改变偏航角，下一步立刻看到新风况（无传播延迟）
- **无湍流噪声**：reward 是干净的确定值

FAST.Farm 按物理时间推进尾流。来流是否含有湍流以及各机组受尾流影响的时刻取决于输入风场、布局与所选工况。

### 风场布局

下图仅示意沿风向遇到尾流时的读数。Ablaincourt 的七台机组具有不同的 X、Y 坐标，顺风次序随来向变化。实际布局见恢复依赖中的 `wfcrl-env/wfcrl/environments/data_cases.py`。

```
来流风 →→→→ [T1] ~~尾流~~ [T2] ~~尾流~~ [T3] ...  共7台
上游风机     8 m/s        ↓6.2 m/s       ↓5.5 m/s
                     站在尾流里，风速被削弱
```

偏航控制目标：调整 T1 偏航角，把尾流"偏转"到 T2 旁边，T2 吃到更强的风，总功率提升。

### `env.step(yaw)` 的输出

```python
# env 为 WFCRLSB3Wrapper，action 为 (7,) 偏航动作
obs, reward, terminated, truncated, info = env.step(action)
```

| 字段 | 类型 | 含义 |
|------|------|------|
| `obs["yaw"]` | (7,) | 执行后 7 台风机的偏航角 |
| `obs["freewind_measurements"]` | (2,) | 上游来流 [风速 m/s, 风向°]，全场共享 |
| `obs["wind_speed"]` | (7,) | 各机组的局部风速（m/s） |
| `obs["wind_direction"]` | (7,) | 各机组的局部风向（°） |
| `reward` | float | 适配层把原始环境形状 (1,) 的奖励数组转为标量；由平均功率/来流立方、可用载荷惩罚和奖励整形决定，不等于 7 台 MW 总功率 |
| `info["power"]` | (7,) | 各机组的功率（MW） |

FLORIS 根据各转子的速度场计算局部风速与风向。机组间的差别由来流、机位和偏航决定。

reward 的有效要求是用同一步功率与来流归一化。本页 FLORIS 接口直接读取当前稳态功率；FAST.Farm 的 MPI 功率缓冲在 `window=1` 时取最近两条功率、来流只取最新一条，尚不满足严格同步要求。为保持与既有训练结果可比，该偏差暂不修改；[要求、实际状态及来源](MAPPO_SETUP.md#奖励归一化要求与实际状态)分别记录，不与后续 VecNormalize 缩放混同。

---

## 三、适配层：sb3_wrapper.py

WFCRL 与 SB3 有三处接口不兼容，`WFCRLSB3Wrapper` 逐一修复：

```
SB3 (PPO)  ⇄  WFCRLSB3Wrapper  ⇄  WFCRL WindFarmEnv (FLORIS)
              └─── 翻译三处不兼容 ───┘
```

| 问题 | WFCRL 实际返回 | SB3 期待 | 修复 |
|------|--------------|---------|------|
| `reset()` 缺 info | `obs` | `(obs, info)` | 补 `return obs, {}` |
| reward 是数组 | `np.array([8730.0])` | `float` | `float(np.asarray(r).squeeze())` |
| action_space 是 Dict | `Dict({"yaw": Box(7)})` | `Box(7,)` | 对外展平成 Box，step 时包回 Dict |

**观测空间保持 Dict 不动**——SB3 的 `MultiInputPolicy` 原生支持 Dict 观测。
`get_inner_env()` 遍历包装器的 `.env`，返回底层 WFCRL 风场环境；其 `mdp.interface.fi` 提供绘图使用的 FLORIS 接口。

---

## 四、网络结构：Actor-Critic 双 MLP

`ppo_ablaincourt` **不是预训练基座**，而是 PPO 从零训练出的一对 MLP。
"PPO 是算法"（规定怎么更新参数），"MLP 是被训练的网络"。

```
Dict obs (4 个 key)
      │
      ▼
CombinedExtractor（无参数）    把每个 Box key 展平后拼接 → 23 维特征
      │
      ├──────────────┬──────────────┐
      ▼              ▼
  Actor MLP      Critic MLP        （SB3 v2 默认不共享主干）
  23→128→128     23→128→128         激活 = Tanh
      │              │
  action_net     value_net
  128 → 7        128 → 1
      │              │
      ▼              ▼
   μ (7,)         V(s) 标量
   + log_std(7)
```

- **CombinedExtractor**：不是 MLP，仅把 Dict 展平拼成 23 维向量，无可学习参数。actor/critic 共享此层。
- `MultiInputPolicy` vs `MlpPolicy` 唯一区别就是这个特征提取器（处理 Dict vs 单 Box），后面都是 MLP。

### 策略网络 π（Actor）—— 对角高斯分布

连续动作（7 维 yaw 增量）用对角高斯：

```
π(a|s) = N(a; μ_θ(s), σ²)

μ_θ(s)：actor MLP 根据状态算出 → 依赖 s（决策中心）
σ：log_std，7 个可学习参数    → 不依赖 s（全局探索强度）
a ~ N(μ, σ²)
```

**为什么是"对角"高斯**：7 维高斯本需 7×7 协方差矩阵（49 参数、须正定、难训）。
"对角"= 只保留对角线、非对角相关项设 0，等价于假设 7 个动作维度独立，
只需 7 个 σ，参数少且稳定。风机间协调靠 μ 共享状态 s 隐式实现。

**σ 不是固定值也不是 MLP 输出**：是独立的 `log_std` 参数（初始 log_std=0 → σ=1.0），
随训练由梯度自动调整。存 log 是为保证 σ>0（σ=exp(log_std)）。
TensorBoard 的 `train/std` 记录七个动作分量的标准差均值；策略均值由另一组参数计算。

- 训练：`a ~ N(μ,σ²)` 采样（带随机探索）
- 推理：`deterministic=True` 直接取 μ，丢掉随机性

### 价值网络 V（Critic）

```
23 维特征 → 128 → 128 → 1
输出标量 V(s)：从当前状态出发预期累计折扣回报
```

作用：提供 **advantage 的基线**。PPO 不直接用回报做梯度，而是用
`A = Q(s,a) − V(s)`，减去基线大幅降低梯度方差。
critic 只用于训练，部署时可扔掉。

**explained_variance**（判断训练健康度的头号指标）：
```
explained_variance = 1 − Var(return − V_pred) / Var(return)
= 1  → V 完美预测（0.99 的历史报告缺失匹配验证证据）
= 0  → V 和瞎猜均值一样差（无归一化版）
< 0  → 比瞎猜还差
```

---

## 五、优势 A（Advantage）与 GAE

### 直觉定义

```
A(s,a) = Q(s,a) − V(s)
         └实际这个动作的价值  └状态平均价值（基线，critic 输出）

A > 0：这动作比平均好 → 提高其概率
A < 0：比平均差       → 降低其概率
```

**为什么减基线**：若某状态所有动作回报都≈1000，直接用回报分不出好坏且方差大；
减去基线后（1010→+10，990→−10）凸显相对好坏，梯度方差骤降。这是 critic 存在的全部意义。

### GAE 计算（gamma=0.99, gae_lambda=0.95）

不显式算 Q，用 GAE 反向递推：

```
① TD 误差（单步）：δ_t = r_t + γ·V(s_{t+1}) − V(s_t)
② 指数加权累加：   A_t = δ_t + (γλ)·δ_{t+1} + (γλ)²·δ_{t+2} + ...
③ 训练目标：       return_t = A_t + V(s_t)   ← critic 的拟合目标
```

λ 控制视野：λ→0 只看一步（偏差大方差小），λ→1 看到幕尾（偏差小方差大），0.95 是标准折中。

**必须采满 n_steps 才能算**：GAE 反向递推，第 t 步优势依赖 t 之后的 δ。

---

## 六、损失函数：三部分组成

```python
loss = L_policy + 0.5·L_value + 0.005·L_entropy
       (actor)     (critic,vf_coef)  (探索,ent_coef)
```

### L_policy（Actor）—— 用 GAE 的 advantage A

```python
ratio = exp(log_prob_new − log_prob_old)          # 新旧策略概率比
L_policy = −min( ratio·A,  clip(ratio, 0.8, 1.2)·A )   # clip_range=0.2
```

### L_value（Critic）—— 用 GAE 的 return

```python
L_value = mean((V_pred − returns)²)  # 总损失另乘 vf_coef=0.5
```

### L_entropy —— 与奖励无关，鼓励探索

```python
L_entropy = −H(π)
```

**信号来源澄清**：
- 直接进 loss 的是 **GAE 的产物**（advantage → actor，return → critic）
- **reward** 只是 GAE 输入原料（经 δ = r + γV' − V 进入），不直接进 loss
- **Q 值** PPO 压根不算（用 V + GAE 隐式代替 A = Q − V）

### 关于 ratio 和 old/new（关键理解）

- **π_old = 采集这批数据时冻结的策略快照**（log_prob 当场存下，是定值）
- **π_new = 当前正在被梯度更新的策略**
- old **不是**"慢一步的策略"。每步更新时用同版 θ 采样又立刻算 ratio → ratio 恒=1，clip 失效
- PPO 靠"冻结 old + 对同批数据更新多次"让 new 逐步偏离 old，ratio 才 ≠ 1，clip 才有约束对象
- clip 目的：一批 rollout 样本分小批量训练 10 遍时防止策略被推太猛

---

## 七、完整执行流程（一次 PPO 迭代）

### 环境重置 + obs 归一化

```python
obs = venv.reset()   # Dict, 每 key 前带 n_envs=1 维
# VecNormalize 对每个 key 独立归一化：
norm_obs[key] = clip((obs[key] − mean[key]) / sqrt(var[key]+1e-8), −10, 10)
```

**为什么必须 VecNormalize**：原始 obs 量纲差异大（风向~270、风速~8、yaw~0），
奖励经过来流归一化和可用载荷惩罚，不能按“200 步 × 8 kW”直接解释回报。归一化用于改善数值尺度；旧文报告的 explained_variance≈0.99 只是历史训练健康度，不代表策略收益或当前重验结果。

### 前向传播（一步决策）

```
norm_obs → CombinedExtractor → features(23)
  → actor MLP → μ(7);  log_std → σ(7);  a ~ N(μ,σ²);  log_prob
  → critic MLP → V(s)
SB3 按 Box 边界裁剪 a → 包装器提交 {"yaw": 裁剪后的动作副本} → FLORIS → 新观测、奖励
奖励经 VecNormalize 缩放；时间截断时 SB3 在写入前加入终点价值的折扣自举项
```

### 采集 rollout（重复 n_steps=1024 步）

采集期间，DictRolloutBuffer 按时间、环境以及各字段自身维度存储下列量。

| 字段 | 形状 | 用途 |
|------|------|------|
| observations | Dict；各 key 含 (1024, 1, …) 时间/环境维 | 更新时重新提取并拼接成 23 维特征 |
| actions | (1024, 1, 7) | 重算 log_prob_new → ratio |
| rewards | (1024, 1) | GAE 算 δ |
| episode_starts | (1024, 1) | GAE 截断（幕结束不向后累加）|
| values | (1024, 1) | critic 当时的 V(s)，GAE 用 |
| log_probs | (1024, 1) | 旧策略概率，算 ratio |

**为什么要采集 1024 步**（不是每步更新）：
1. PPO 是 on-policy，需批量样本降低梯度方差（策略梯度含期望 E[·]）
2. GAE 需时序上下文才能反向递推
3. clip 需要 old log_prob 且 new 相对 old 有偏离才有意义
- 太小：采样低效、方差大；太大：策略老化偏离 on-policy 假设。1024-2048 是经验折中。
- 1024 步 ≈ 5 幕（每幕 max_num_steps=200）

### GAE 算 advantage + return

```python
for t in reversed(range(1024)):
    δ_t = rewards[t] + γ·values[t+1]·(1−done) − values[t]
    A_t = δ_t + γ·λ·(1−done)·A_{t+1}
returns = A + values                         # 使用未标准化 GAE，作为 critic 目标
advantages = (A − A.mean()) / (A.std() + 1e-8) # actor 更新时按 mini-batch 标准化
```

### 参数更新（n_epochs=10 × 8 mini-batch = 80 次梯度步/轮）

```python
# batch_size=128, 1024/128=8 个 mini-batch
# 每个 mini-batch：
μ_new,σ_new = actor(obs);  V_new = critic(obs)
log_prob_new = Normal(μ_new,σ_new).log_prob(action).sum(1)
ratio = exp(log_prob_new − log_prob_old)
L = L_policy + 0.5·L_value + 0.005·L_entropy
optimizer.zero_grad(); L.backward()
clip_grad_norm_(params, 0.5)      # max_grad_norm=0.5
optimizer.step()                  # Adam, lr=3e-4
# 同时更新 actor(μ网络+log_std) 和 critic(V网络)
```

TensorBoard `train/` 组记录：explained_variance / value_loss / policy_gradient_loss /
entropy_loss / approx_kl / clip_fraction / std 等（第一次梯度更新后才出现）。

### 循环 + 保存

清空 buffer → 回到环境采样。默认每轮采集 1024 步、进行 80 次参数更新；请求 100000 步时完成 98 轮 rollout，实际采集 100352 步并进行 7840 次参数更新。

```python
from scripts.train.train_ppo import save_checkpoint_pair

model_path, normalization_path = save_checkpoint_pair(model, venv)
```

`train_ppo.py` 用 `training_integrity.atomic_write()` 在各目标的同目录写临时文件并加载校验，以相同 `generation` 发布 `ppo_ablaincourt.<generation>.zip` 和 `vecnormalize.<generation>.pkl`。两者完整后原子替换 `ppo_ablaincourt.manifest.json`，清单记录文件名和 SHA-256。定期保存也通过 `ppo_wf_<steps>_steps.manifest.json` 提交同一步数、同代的模型与统计。新代提交失败时保留原清单及其完整配对，移除未提交产物和临时文件；成功后保留旧代文件。

续训和评估先校验清单、摘要，再固定同一代的模型与统计路径；随后校验配对标识、空间、统计量和折扣因子。仅在清单不存在时兼容读取固定名称 `ppo_ablaincourt.zip` 与 `vecnormalize.pkl`；清单或引用文件损坏时明确失败，不回退。保存合同与产物命名见[各入口保存合同](MAPPO_SETUP.md#检查点写入与产物选择)。

**推理**：raw obs → normalize_obs(用 pkl) → actor MLP → μ（deterministic，丢 σ）
→ 按动作 Box 边界裁剪 μ → 包装器提交 yaw 增量副本 → WFCRL 执行控制约束 → FLORIS 输出新尾流场与功率

---

## 八、超参数对照表

| 超参 | 值 | 作用位置 |
|------|-----|---------|
| learning_rate | 3e-4 | Adam 步长 |
| n_steps | 1024 | 每次更新前采集步数（rollout buffer） |
| batch_size | 128 | mini-batch，1024/128=8 个 |
| n_epochs | 10 | 每批数据复用次数 |
| gamma | 0.99 | 折扣因子 |
| gae_lambda | 0.95 | GAE 偏差/方差权衡 |
| clip_range | 0.2 | policy loss clip 边界 [0.8,1.2] |
| ent_coef | 0.005 | 熵项权重 |
| vf_coef | 0.5 | value loss 权重 |
| max_grad_norm | 0.5 | 梯度裁剪 |
| net_arch | [128,128] | actor/critic 隐藏层 |
| policy | MultiInputPolicy | 处理 Dict 观测 |

---

## 九、当前运行入口

从仓库根目录、已安装匹配依赖的环境执行。下列命令会求解/训练并写入 results；仅在相应计算任务中使用。

```bash
python scripts/train/train_ppo.py --timesteps 100000
python scripts/train/train_ppo.py --eval-only
tensorboard --logdir results/logs/ppo_wf
```

最终模型与统计由 `results/checkpoints/ppo_ablaincourt.manifest.json` 选择，定期检查点按步数使用独立清单。`--eval-only` 与 `--resume` 均校验清单及其完整配对；缺失、损坏或配对标识冲突时明确报错。只有清单不存在时读取 `ppo_ablaincourt.zip` 与 `vecnormalize.pkl`；无配对标识的模型仍需另外核对来源。

可视化分析入口 `scripts/analysis/eval_visualize_ppo.py` 复用 `train_ppo.CheckpointPair.require()`，先校验清单和 SHA-256，再固定同一代模型与归一化统计；清单切换不会改变已选配对。仅在清单不存在时读取固定名称 `ppo_ablaincourt.zip` 与 `vecnormalize.pkl`；清单或引用产物损坏时停止，不回退。加载后通过公共配对校验核对空间、有限统计量、折扣因子及配对标识，冻结观测统计并使用原始奖励。评估图输出到 `results/eval_outputs/`；正常结束或加载、评估失败时关闭已创建的环境。

`--resume` 恢复观测与奖励统计及累计步数，`--timesteps` 指追加的全场控制步数，实际按完整 rollout 向上取整。评估固定观测统计、使用原始奖励。训练前评估使用当前训练环境统计量的独立副本：新训练评估初始策略，续训评估加载的策略。该评估不构成零偏航对照，不能仅靠 before/after 日志宣称匹配零动作收益。

---

## 十、当前状态与历史边界

单智能体 PPO 与 SB3 适配层已经存在；100k 训练、explained_variance≈0.99 和可视化成果属于未核验的历史报告。FLORIS 的集中式单智能体 PPO 与参数共享 IPPO 的样本数、输入和动作维度不同，比较需统一口径。

FAST.Farm 当前已经有 [动态驱动](../../wfrl/fastfarm_driver.py)、[集中式 MAPPO 训练入口](../../scripts/train/train_fastfarm.py)及可选 GRU critic，不再是“未实现”。动态运行需要匹配的 MPI、求解器、控制器与算例，不能只改本脚本 ENV_ID；本脚本和 `WFCRLSB3Wrapper` 仍是 yaw-only 的 FLORIS 单智能体路径。[完整分流见算法配置](MAPPO_SETUP.md)。
