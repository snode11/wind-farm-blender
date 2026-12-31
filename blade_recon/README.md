# blade_recon：视频叶片几何与表面纹理

该目录提供可解释显式表面重建：用物理参数化叶片模型拟合各路原图轮廓，逐帧输出叶片状态，并用同一模型还原网格。默认求解采用轮廓；稳定 RGB 材料点重投影须显式启用，纹理融合使用冻结估计几何。职责与使用合同见[纹理辅助几何](docs/纹理辅助几何_职责与合同.md)，环境、动态输入和保存恢复见[运行与输入验证](docs/接入与正确性验证.md)。

当前局部材料点候选在固定独立协议下为 **Patch 2/8、Crack 7/8（87.5%，低于90%门槛）**，跨相机 RGB 对应 **0/264**。`same_material_error_m = null`、`primary_gains = null`，科学状态为 **`FAILED_GATE / NOT_ACCEPTED`**。完整比较、拒绝原因、软件检查和证据限制见[材料点对应实验报告](docs/材料点对应实验报告_2026-10-11.md)。软件运行、原生显示和合成回归不能替代该科学门槛。

工作区[内置示例](../blender_frontend/wfrl_blender/assets/blade_recon_mappo_tex/manifest.json)采用 T1 的三路 960×540 仿真图像和固定设计截面。13 维轮廓求解保存 117–177 s 的 601 个 10 Hz 状态，启用下方三相机命令中的遮挡处理与挥舞、摆振稳健先验，驱动为 [solve_mappo_two_camera.py](../scripts/reconstruction/solve_mappo_two_camera.py)，几何精度状态为 `NOT_ACCEPTED`。F/G 原始运行输入与冻结产物不在当前工作区或公开分发中，报告只支持所列测量，不能据此声称完整复现；正式结果、安装扩展和独立合成样例须分别核对来源。

## 1. 思路

```
三路原图(C1/C2/C3，各自 K 与外参，不拼接)
   │ 分割(YOLO 掩码 或 天空背景自动阈值) → 轮廓 → 距离变换
   ▼
状态 x = [方位角, 桨距×3, 挥舞1阶×3, 摆振1阶×3, 挥舞2阶×3] ← 当前CLI每帧13方向
   │ model.Rotor：NREL 5MW 外形 + ElastoDyn 振型 + 轴倾/预锥/弦长缩短 → 三片叶片网格
   │ 投影轮廓(截面包络) 与观测轮廓 双向倒角残差 + 时序先验 + 周期物理先验
   ▼
recon.json：每帧 x、标准差、逐截面"观测/推断"标记 → blender_view.py / preview.py
   │ texture.py：位姿固定，原图像素 → 叶片表面图集(可见性 + 质量权重 + 光照归一化 + 最佳视角融合)
   ▼
texture/blade{1,2,3}_tex.png：每片叶片一张纹理图 → blender_view.py --texture / preview.py --texture
```

**模型约束**：网格由“设计外形 + 结构振型 + 刚体姿态”生成，没有逐顶点自由度；允许形状受模板和低阶模态限制，这不等于已通过独立物理或几何精度验收。
不可见部分依赖模型和先验推断：

- **可观性门控**：某片叶片外侧不在任何画面里时，它的挥舞和摆振**不参与拟合**，避免这两个量被拿去吸收别处的残差。
- **周期物理先验**：只用看得清的叶片在线拟合以下关系：
  - 挥舞 = 平均推力 + 风切变 1P + 每片叶片的偏置
  - 摆振 = 重力 1P
  - 桨距 = 统一桨距 + 每片叶片的偏差

  看不见的叶片按自己的方位角从拟合结果推算。逐叶偏置单独拟合，可保留模型中的逐叶差异；该参数本身不能确诊气动不平衡。
- 可视化里**绿色 = 图像观测约束，橙色 = 模型推断**，两者不混在一起。

## 2. 文件

| 文件 | 作用 |
|---|---|
| `model.py` | 前向模型（纯 numpy，Blender 内也能 import） |
| `healthy_template.py` | 从封装的 NREL 几何生成固定设计截面 |
| `camera.py` | 针孔相机、三摄共光心扇形阵列（50°×40°，3264×2548） |
| `coverage.py` | **先跑它**：给定安装位置，叶片哪一段、在哪些方位角能被看到 |
| `check_alignment.py` | 用已知状态把模型轮廓叠到视频帧上，检查坐标/相机/机组参数是否对齐 |
| `recon.py` | 轮廓基线及显式纹理辅助几何候选 |
| `contour_refine.py` | 可选的亚像素边缘精修（`recon.py --refine-edges`，默认关闭） |
| `surface_tracks.py` / `texture_geometry.py` | RGB固定身份跟踪、门拒绝和一次三角面绑定重投影约束 |
| `evaluate.py` | 有真值时评分；观测区和推断区分开统计 |
| `preview.py` | 不依赖 Blender 的三维预览视频 |
| `blender_view.py` | Blender 中逐帧播放重建结果，可叠加真值线框 |
| `blender_export_cameras.py` | 从 Blender 场景导出 `cameras.json`，并换算到机组坐标系 |
| `synth.py` | 生成三路合成视频，状态与运行风况真值写入 `truth.json`。支持 `--random-wind` 随机采样独立风况、`--pitch-flap-gain` 变桨—挥舞耦合以及 `--exposure-ms` 运动模糊；`--texture` 另将缺陷描述写入同一 JSON，将反照率和高度图写入 `truth_texture.npz`。这些文件供独立评分使用 |
| `run.py` | 从仓库根目录调用外部 Python 环境的统一入口 |
| `input_adapter.py` / `input_bundle.py` | 静态与动态输入的统一帧、时钟和相机合同；动态清单由 `input_bundle.py` 严格校验 |
| `surface_geometry.py` / `window_surface_fit.py` | 固定材料坐标绑定，以及多帧共享材料坐标的离线窗口联合拟合研究 |
| `surface_texture.py` / `surface_io.py` | 原图 RGB 图集提取，以及带校验的 `blade-recon-surface.v1` 表面包读写 |
| `atlas.py` | 叶片表面图集：行 = 展向 r，列 = 截面周线弧长；表面坐标 (r, c)；Blender UV |
| `raster.py` | 三角形光栅化、z-buffer、带纹理渲染 |
| `texture.py` | 视频像素 → 叶片表面纹理 |
| `eval_texture.py` | 有缺陷真值时的纹理评分与对比图 |
| `docs/` | 算法说明（含公式、插图、演示讲稿）与出图脚本 `make_figures.py`、`make_texture_figures.py` |
| `交接说明_Blender验证.md` | 给 Blender 验证同事的步骤与检查清单 |
| `data/` / `out/` | 合成输入与保存结果；新运行使用独立输出目录 |

`surface_io.py` 写出的表面包记录扩展内置模型 `blender_frontend/wfrl_blender/_vendor/blade_recon/model.py` 的 SHA-256，前端只接受该身份。未启用健康模板时，`model.py` 与内置模型生成的顶点和轴线逐位相同；内置模型不支持健康模板，因此带健康模板的重建不能写成表面包。

`out/trial-20261004/` 保存10维轮廓求解的合成试跑和 Blender 后台抽检，只覆盖对应合成样例。冻结证据中的 `blade_recon0.2/` 目录布局、10维求解器及其查看脚本可从 git 提交 `7604bbb4` 取得。各份证据实际使用的代码以其自带的引擎副本和身份记录为准，可能与该提交不同。

## 3. 用法

以下命令从 `blade_recon/` 执行。合成示例使用新的输入和输出目录。各模块也可从仓库根目录以 `blade_recon.<模块名>` 导入；同一进程只用一种导入方式，否则同一个类会有两份互不相同的定义。

```bash
# 0) 安装位置可观性（不渲染，秒级）
python coverage.py --back 6 --down 3 --pitch-down 45

# 1) 自测：合成 20 s 三路视频 → 重建 → 评分 → 预览
python synth.py   --out data/new_synth20 --seconds 20 --fps 10 --scale 0.25
python recon.py   --data data/new_synth20 --out out/new_synth20 --overlay
python evaluate.py --recon out/new_synth20/recon.json --truth data/new_synth20/truth.json --skip 50
python preview.py --recon out/new_synth20/recon.json --truth data/new_synth20/truth.json --out out/new_synth20/preview.mp4

# 2) 你们的 Blender 视频
blender 场景.blend --background --python blender_export_cameras.py -- \
        --cams C1 C2 C3 --hub <轮毂对象名> --upwind <上风方向> --out <数据目录>/cameras.json
#    数据目录放 C1.mp4 C2.mp4 C3.mp4（或 C1/ C2/ C3/ 帧目录）
python recon.py --data <数据目录> --out <输出目录> [--masks <YOLO掩码根目录>] [--polarity bright] [--refine-edges] [--flap2-prior | --robust-hidden-flap] [--robust-hidden-edge]

# 3) 表面纹理（位姿不变，只做纹理）
python texture.py --data <数据目录> --recon <输出目录>/recon.json \
        [--masks <YOLO掩码根目录>] [--polarity bright] [--exposure-ms <曝光毫秒>] [--skip 50]
python preview.py --recon <输出目录>/recon.json --texture <输出目录>/texture --out <输出目录>/preview_tex.mp4
python preview.py --recon <输出目录>/recon.json --texture <输出目录>/texture --out <输出目录>/preview_tex_follow.mp4 \
        --follow-blade 1 --az 180 --el -10 --dist 25        # 跟拍叶片 1 外段

# 4) Blender 可视化
blender --python blender_view.py -- --recon <输出目录>/recon.json \
        [--truth truth.json] [--cameras <数据目录>/cameras.json] [--texture <输出目录>/texture]
```

静态轮廓输入的 YOLO 掩码按 `<masks>/C1/000000.png …` 存放，每帧一张与原图同尺寸的灰度 PNG。读入阈值为 127，二值图用 0 表示背景、255 表示叶片，可合并全部叶片。材料点对应另需核验固定 blade/face/bary 的可见性及同实例描述子支持。
静态输入使用外部掩码时，重建与纹理命令都须用 `--masks` 指向同一组文件。使用自动分割时，两条命令采用相同极性，默认 `dark`，叶片比天空亮时均选 `--polarity bright`。动态包从清单读取逐帧掩码。

### 合成数据参数

`synth.py` 生成参数化的合成叶片运动与灰度成像，**不是气弹仿真**。显式传入的运动参数优先于 `--random-wind` 的随机采样，实际生效的参数统一写入 `truth.json` 的 `wind_condition`（包含 `rpm`、`psi0`、`flap_mean`、`flap_1p`、`flap_phase_deg`、`edge_1p`、`flap2_1p`、`gust_terms`、`random_wind`、`seed`、`pitch`、`imb`、`pitch_flap_gain`、`noise` 和 `exposure_ms`）。

- `--random-wind`：布尔开关，默认关闭（`False`）。启用时按 `--seed` 的独立子随机数流采样转速（8.5–12.5 rpm）、初始方位角（0°–360°）、平均一阶挥舞（2.2–5.0 m）、一阶挥舞 1P 幅值（0.15–0.65 m）、风切变相位（−18° 至 18°）、一阶摆振 1P 幅值（0.24–0.36 m，关闭时固定 0.30 m）、二阶挥舞 1P 幅值（0.08–0.22 m，关闭时固定 0.15 m）及两项低频正弦波动（`gust_terms`）。
- `--rpm`：叶轮转速，单位 `rpm`。未指定（`None`）时默认 `12.1` rpm，启用 `--random-wind` 时随机采样；显式给出时覆盖随机采样。
- `--psi0`：初始方位角，单位 `°`。未指定（`None`）时默认 `0.0°`，启用 `--random-wind` 时随机采样；显式给出时覆盖随机采样。
- `--flap-mean`：平均一阶挥舞，单位 `m`。未指定（`None`）时默认 `3.5` m，启用 `--random-wind` 时随机采样；显式给出时覆盖随机采样。
- `--flap-1p`：一阶挥舞 1P 幅值，单位 `m`。未指定（`None`）时默认 `0.35` m，启用 `--random-wind` 时随机采样；显式给出时覆盖随机采样。
- `--pitch-flap-gain`：单叶桨距相对三叶均值的差值耦合到一阶挥舞的增益，单位 `m/°`（代码注释 `m/deg`），默认 `0.0`（纯几何解耦）。
- `--noise`：图像高斯噪声标准差，单位为灰度级（0–255），默认 `2.0`；为 0 时不叠加高斯噪声。
- `--exposure-ms`：单帧曝光时间，单位 `ms`，默认 `0.0`（瞬时采样，无运动模糊）；大于 0 时按叶尖像面位移取 2–16 个子帧做曝光平均（`--texture` 模式另在 `truth.json` 顶层记录 `exposure_ms`）。

浮点参数须为有限值，`--fps` 和 `--scale` 须大于 0，`--seconds`、`--rpm`、`--noise`、`--exposure-ms`、`--seed` 和 `--frames` 的帧号不得为负。未用 `--frames` 指定帧号时，`--seconds 0` 不渲染视频帧，仍写出相机参数和真值文件；`--png --frames` 给出帧号时按帧号渲染，与时长无关。参数无效时以退出码 2 结束，不创建输出目录。

从 `blade_recon/` 执行的合成示例（使用新的输出目录）：

```bash
python synth.py --out data/new_synth_wind --seconds 20 --fps 10 --scale 0.25 \
  --seed 7 --random-wind --rpm 10.5 --pitch 2 3.5 2 --imb 0 0 0 \
  --pitch-flap-gain -0.35 --noise 3.0 --exposure-ms 1.0
```

### 轮廓与隐藏叶片选项

`recon.py` 的前两次有效图像求解默认各评估最多 150 次（`--initial-max-nfev`），后续跟踪和亚像素精修每次默认最多 240 次（`--tracking-max-nfev`）。达到上限不代表收敛。

以下选项默认关闭。`--flap2-prior` 与 `--robust-hidden-flap` 互斥，摆振约束可与任一挥舞选项组合。两种挥舞选项都关闭时，跟踪中外侧入画截面不足的叶片沿用最近观测的二阶挥舞。

- `--drop-covered-contours` 按每次求解的有界初值确定被叶片投影覆盖的轮廓点，求解期间固定权重。只屏蔽模型到图像的残差，包括精修替换的边缘残差。反向距离、初始方位搜索、先验和 `observed_sections` 判定不变。启用时结果含 `params.drop_covered_contours=true`。
- `recon.py --refine-edges` 用灰度图的亚像素边缘精修轮廓解，适合固定外形与实际叶片吻合到约 1 px 的情况。未通过精修检查时保留轮廓解，逐帧记录见 `edge_refinement` 和[算法说明 §7.1](docs/算法说明_三摄视频叶片三维重建_v0.2.md#71-亚像素边缘精修可选)。
- `--flap2-prior` 按周期先验推算二阶挥舞。`--robust-hidden-flap` 用可见叶片的叶尖总挥舞（一阶 + 二阶）外推，隐藏叶片的二阶挥舞置零。合成对照见[§12.6](docs/算法说明_三摄视频叶片三维重建_v0.2.md#126-可选开关的合成对照)。
- `--robust-hidden-edge` 约束摆振的周期拟合，适用于叶片外段只在有限方位角内可见的情况。常数、正弦、余弦系数的高斯先验均值均为 0，标准差依次为 0.5、1.0、0.3 m。摆振更新超过 6 次后按各叶片方位角外推，此前使用最近观测值，隐藏叶片的取值限制在 ±2 m。关闭时使用递推最小二乘。参数见[算法说明 §8](docs/算法说明_三摄视频叶片三维重建_v0.2.md#8-周期物理先验)。
- `--static-occluders <JSON>` 仅用于 [MAPPO 双相机与三相机驱动](../scripts/reconstruction/solve_mappo_two_camera.py)。驱动将固定遮挡区写成逐帧未知轮廓标注，保留原图和掩码。省略时不生成标注。
  - 画面中有雷达光束显示时，使用 [`mappo_t1_static_occluders.json`](../configs/blade_recon/mappo_t1_static_occluders.json)，遮挡机舱和光束显示。
  - 画面中没有雷达光束显示时，使用 [`mappo_nacelle_occluder.json`](../configs/blade_recon/mappo_nacelle_occluder.json)，只遮挡 `NacelleT1` 中的机舱，`T1Down` 全图已知。

  两份配置仅适用于 960×540 原图和对应机位、角度与视场角。相机或画面裁剪有变时须重新核对遮挡区域。`cameras` 必须列出 `T1Down` 和 `NacelleT1`，无需遮挡可填 `{}`。三相机标定下可省略 `RoofUp`，表示该路无静态遮挡。整份配置至少声明一个区域。格式见[算法说明 §5.2](docs/算法说明_三摄视频叶片三维重建_v0.2.md#52-轮廓表示)。

### MAPPO 双相机与三相机求解

标定顺序须为 `T1Down、NacelleT1` 或 `T1Down、NacelleT1、RoofUp`，逐帧一致。这些名称只表示相机槽位。机组编号取自 `input/capture_report.json` 的 `turbine`。缺少该字段时，从报告中相机的父对象或挂载对象识别机组，无法唯一确定时拒绝处理。重建的 `source`、求解清单和同源纹理清单用 `turbine_id` 保存机组编号，机型配置仍使用 `turbine`。

求解驱动要求完整的 601 帧，支持上述挥舞和摆振选项，不启用亚像素精修。默认解析截面的桨距轴和叶根外形与封装设计不同，三相机建议同时使用 `--design-sections` 和 `--drop-covered-contours`。几何精度状态为 `NOT_ACCEPTED`。

[掩码脚本](../scripts/reconstruction/prepare_mappo_masks.py) 读取 `input/<相机名>/%06d.png`，先在 `input/` 下的临时目录按相机和原文件名写入二值 PNG，全部成功后将目录改名为 `masks`。已有 `masks` 时拒绝覆盖。前两路使用时间中位背景和颜色，`RoofUp` 使用蓝红通道差。三路均过滤小区域，再用 11×11 全 1 核膨胀并按八连通分组。叶片从画外伸入，因此只保留有原始前景触边的组及其相连碎片，去掉孤立标注和噪声。输出保留原始像素，不扩张轮廓。

从仓库根目录运行。下例使用无雷达光束显示的三相机采集，`capture` 指向含 `input/calibration.json` 和各路 RGB 目录的采集目录。已有掩码时跳过第一条 Python 命令，求解输出须为采集目录外的新目录。

```bash
capture=/path/to/T1
blade_recon/.venv-trial/bin/python scripts/reconstruction/prepare_mappo_masks.py \
  --source "$capture"
blade_recon/.venv-trial/bin/python scripts/reconstruction/solve_mappo_two_camera.py \
  --source "$capture" --output runs/mappo-t1-three \
  --static-occluders configs/blade_recon/mappo_nacelle_occluder.json \
  --design-sections --drop-covered-contours --tracking-max-nfev 240 \
  --robust-hidden-flap --robust-hidden-edge
```

`--design-sections` 在 `input/input_bundle.json` 中以 `healthy_template` 声明 `input/template.json`，轮毂与叶尖半径须匹配封装几何。结果 `reconstruction/recon.json` 内嵌截面。扩展可读取并恢复几何，预弯随桨距转动。配套真值或相机文件如含 `turbine`，须与重建的机型和模板一致。同源分屏按设计截面的半径、周长和前缘弧长比例校验图集。解析截面图集与独立 RGB 证据图集不能绑定到设计截面。

[同源贴图脚本](../scripts/reconstruction/prepare_mappo_same_source_texture.py)从求解目录读取 `REPORT.md`、输入包及保存结果，支持上述两种相机顺序。工作区示例来源为 `outputs/mappo-bundled-20261228-a01/solve/`。准备时保留显式模板和遮挡标注，拒绝在机舱遮挡区有正权重的 RGB 取样。使用新目录指定 `--output` 和 `--asset`，派生贴图不执行几何求解。扩展的正式纹理目录只接受 T1，其他机组须指定独立的 `--asset`。

准备和打包都要求帧号为从 0 到 600 的连续整数。时间须为有限数值，满足 `abs(t - k/10) <= 1e-9` 秒。生成记录 `<输出目录>/generation_command.json` 绑定 `recon.json`、`input/input_bundle.json` 和 `texture/` 内的全部产物。`--package-only` 要求记录完整且与当前文件一致。记录缺失或不匹配时，使用新的输出目录重新生成纹理。

以下双相机示例使用已有掩码，画面中有雷达光束显示。

```bash
blade_recon/.venv-trial/bin/python scripts/reconstruction/solve_mappo_two_camera.py \
  --output outputs/mappo-t1-example --robust-hidden-flap --robust-hidden-edge \
  --static-occluders configs/blade_recon/mappo_t1_static_occluders.json
```

### 多帧轮廓联合求解

[refine_window.py](../scripts/reconstruction/refine_window.py) 以已有重建的逐帧 13 维状态为初值，读取配套输入中的相机、轮廓及可用的未知区域标注。求解前按所选帧核对重建中保存的相机顺序、尺寸、内参和外参，标定不一致时不创建输出目录。窗口内联合拟合轮廓，使用桨距和形变的绝对先验、相邻帧差分以及方位角加速度约束。图像项按初值确定各方向是否参与，未参与图像项的状态仍受先验约束。

在仓库根目录运行。以下示例使用上方双相机驱动的输出，`--output` 指向尚不存在的目录。

```bash
blade_recon/.venv-trial/bin/python scripts/reconstruction/refine_window.py \
  --recon outputs/mappo-t1-example/reconstruction/recon.json \
  --input outputs/mappo-t1-example/input \
  --output outputs/mappo-t1-window-example/reconstruction
```

默认处理全部帧。`--frames FIRST LAST` 按源帧号选取闭区间，两端都须存在。帧号和时间须严格递增。每窗最多 80 帧，相邻窗口重叠 40 帧，重叠区前后各 20 帧分别取自前窗和后窗，每帧只输出一次。拼接时取重叠帧方位角差的中位数，按最接近的整数圈对齐后窗，再按相邻保留帧的时间差计算 RPM。默认 `--workers 4`，单窗直接在主进程求解。`--max-nfev` 默认每窗 60 次函数评估。

`solver_manifest.json` 记录各窗的求解和保留范围、耗时及收敛状态。`recon.json` 保存拼接后的状态，帧内的 `cost` 和 `nfev` 属于所在窗口。未收敛窗口的保留帧标为 `window_not_converged`，观测秩为零的帧也无效。无效帧仍输出，`observed_sections` 全为假。窗口求解不计算状态标准差，整体运行完成不保证每窗收敛。

该求解未通过 MAPPO 双相机开发数据的精度判准：15 个窗口中 11 个收敛，观测充分叶片的叶尖 RMSE 高于逐帧求解，超出允许增幅。它只用于离线研究，不作为默认重建流程，数值见本地报告 `outputs/mappo-window-13state-20261227-a01/REPORT.md`。

### 隐藏叶片状态离线平滑

[smooth_hidden_states.py](../scripts/reconstruction/smooth_hidden_states.py) 仅读取已完成的 `recon.json`，不使用原图、轮廓、参考轨迹或精度评分，在全序列上离线拟合三片叶片的周期运动并替换缺少有效图像观测的叶片状态。输入若已包含顶层 `hidden_state_smoothing` 字段会被拒绝，防止重复平滑；脚本同时校验 13 维 `state_names`、有限且严格递增的时间戳 `t`、有限输入 `state` 以及与机型截面数一致的二值 `observed_sections`。

脚本只接受 `--recon` 和 `--output` 两个必需参数，`--output` 目标文件已存在时直接报错拒绝覆盖。从仓库根目录运行：

```bash
blade_recon/.venv-trial/bin/python scripts/reconstruction/smooth_hidden_states.py \
  --recon outputs/mappo-t1-example/reconstruction/recon.json \
  --output outputs/mappo-t1-example/smoothed/recon.json
```

某帧某叶片的通道须同时满足以下条件，才计为有效测量并保留原值：

- `reconstruction_valid` 为 `true`，且外侧（`xi > 0.4`）截面至少 15% 被观测。
- 所涉分量的 `observation_std` 有限且非负，距各自上下界均大于 `0.001`。`total_flap` 合并一阶与二阶挥舞，任一阶贴界即整项排除。

其余样本用全序列拟合的预测值替换，预测值裁剪到上下界。拟合采用随机游走系数和零和的逐叶偏置，图像残差用 Huber 权重。

| 通道 | 替换的状态下标 |
|---|---|
| `pitch` | 1–3 |
| `edge` | 7–9 |
| `total_flap` | 叶尖总挥舞写入一阶挥舞 4–6，二阶挥舞 10–12 置为 `0.0` |

方位角不变。没有有效测量或全部已观测的通道保持原值。被替换项的 `posterior_std` 为 `null`，`observation_std` 和其余图像诊断保持不变。输出顶层的 `hidden_state_smoothing` 含 `parameters`（阈值与先验）、`channels`（各通道测量数与状态）和 `replacements`（逐条记录帧、叶片与被替换通道）。

本地报告 `outputs/mappo-geometry-20261227-a01/REPORT.md` 中，两路（`2cam-design`）和三路（`3cam-design`）相机的离线平滑均未通过冻结判准 C，观测充分样本的叶尖三维距离 RMSE 分别从 0.316669 m 升至 0.319130 m、从 0.324519 m 升至 0.333790 m。该脚本只用于离线研究，不是默认流程。

### 评分模型与样本身份

`evaluate.py --mode same-model-state` 只评估同一固定机型模型中的状态恢复，默认使用该模式。重建与真值须分别携带完整 `turbine` 配置，并且模型身份相同，包括固定健康模板的内容与摘要；尺寸、拓扑或模板不匹配时拒绝评分，不以重建模型代替真值模型。普通与 `--texture` 合成都在 `truth.json` 中写入独立机型身份。不同模型／网格的几何对应和独立表面误差不属于此评分器的能力。

既有真值缺少机型身份时，只能显式提供独立真值配置：`--truth-turbine <配置.json>`；该 JSON 可为完整机型配置或含 `turbine` 的对象。配置须来自生成真值的实际模型，不能复制重建结果来补出真值。采样帧编号须唯一、与真值对应；状态必须完整且有限，`observed_sections` 须与机型截面数一致。统计继续区分观测区与推断区，软件评分不构成实测或物理精度验收。

提供的 `t` 必须是有限秒数；配对帧双方均有 `t` 时，时间差不得超过 1 ns。显式时间独立于帧编号与名义 FPS，合法的偏移或非均匀时钟按原值比较，不以 `frame/fps` 替代。任一方缺少 `t` 的旧数据仍按帧身份评分，输出明确标记“时间未验证”。

相机投影使用完整 3×3 内参矩阵；缩放按实际偶数输出尺寸分别计算水平／垂直比例，并保留像素中心与 skew。

动态输入 allowlist 对同一实际 RGB／掩码文件只物化一次，逐帧／逐相机保留访问身份；选择帧和重映射注释不改写原始输入对象。

## 4. 自测结果（合成数据，20 s / 10 fps / 816×636，跳过第一圈）

安装：轮毂后 6 m、下 3 m，三路下俯 45°。每帧 0.62 s（CPU，单线程）。

| 指标 | 结果 |
|---|---|
| 方位角误差 | 均值 0.17°，最大 0.22° |
| 桨距误差 | 均值约 0.2°，P95 0.46° |
| 挥舞幅值误差 | 叶片可见时均值 0.15 m，P95 0.34 m；不可见时均值 0.41 m |
| 摆振幅值误差 | 均值 0.07~0.10 m |
| **截面网格误差（观测区）** | **均值 6.8 cm，P95 14 cm** |
| 截面网格误差（推断区） | 均值 16 cm，P95 56 cm，最大 1.2 m |
| 气动不平衡（叶 1 注入 +0.6 m 挥舞） | 准确指向叶 1，幅值误差约 1% |

表中数据来自冻结的 **10 维轮廓拟合**。合成真值另外含二阶挥舞，采用无运动模糊和镜头畸变的理想针孔成像。当前 CLI 拟合 13 维状态，包含三片叶片各自的二阶挥舞。上述误差只适用于表中合成对象。[合成基线设置与测量](docs/算法说明_三摄视频叶片三维重建_v0.2.md#121-设置)

## 5. 关键发现：安装朝向决定能重建什么

`coverage.py` 的几何结果采用轮毂后 6 m、下 3 m 的安装位。下表的“可见”指叶片 1 截面中心投影落入至少一路画幅，未检验结构遮挡或像素支持。

| 三路下俯角 | 一圈中能看到的最外截面 | 叶尖可见的方位角比例 |
|---|---|---|
| 0°（水平朝前） | **r = 29 m**，叶片外侧一半始终看不到 | 0% |
| 20° | 63 m | 2% |
| 45° | 63 m | 14% |
| 60° | 63 m | 27% |

光轴水平朝前时，叶尖相对光轴的夹角约为 atan(63/6) ≈ 84°，超出了 75° 的半视场。**要让叶尖部分有图像依据，阵列需要下俯 40°~60°。**
即使下俯 45°，一圈中被观测到的截面也只占约 13%，其余部分都是推断。所以输出时必须带着"观测/推断"标记。

## 6. 已知限制（位姿部分）

- 静态 `cameras.json` 只适用于静态相机；动态输入使用 `input_bundle.json` 的逐帧 `T_cv_from_model`、真实 frame/t、RGB 与显式掩码。见[运行与输入验证](docs/接入与正确性验证.md)。
- 当前 CLI 状态包含方位角、每片桨距、1 阶挥舞、1 阶摆振和 2 阶挥舞，共 13 维；没有独立弹性扭转自由度。跟踪时预测入画的外侧截面少于 3 个，三种挥舞／摆振方向由可观性门控冻结，取值依上述选项而定。图像不可辨识方向仍需按输出质量信息读取，13 维状态不代表每帧都可观。
- 叶片编号存在 120° 循环歧义：三片叶片外形相同时，"叶片 1"是相对编号。如果要和 SCADA 编号对应，需要一个可识别的标记，或已知某一时刻的方位角。
- 外形取 NREL 5MW 公开弦长、扭角和翼型族近似，不是精确的制造外形；翼型截面用 NACA00xx 与圆的混合近似。
- 第一圈内周期先验尚未建立，推断区误差较大，所以评分时跳过了第一圈。
- Blender显示、保存及重开证据按运行来源分别记录，见[运行与输入验证](docs/接入与正确性验证.md)。`blender_export_cameras.py`只导出单个静态时刻，不能代替动态输入bundle。
- `spin=-1`（反向转动）只在合成数据上测过一次（12 s，观测区网格误差 5.3 cm）。
- 本机未测试 4K 原分辨率下的速度。耗时大约随轮廓点数线性增长，主要取决于加密倍数 `DENSE` 和截面数；可以用 `--fit-scale` 降低求解分辨率。

## 7. 表面纹理

**做什么**：视频里肉眼看得到的表面特征，比如裂纹、修补块、腐蚀斑、污渍、明暗起伏，要在三维叶片上的**同一位置**也看得到。

**怎么做**：不生成纹理，只把原图像素搬过去。

1. 每片叶片一张图集：行 = 展向 r，每行 2.5 cm；列 = 截面周线弧长，768 列；
2. 每帧每路相机：纹素 → 三维点 → 投影到原图，经过 z-buffer 可见性、掠射角、离轮廓距离三项检查后取灰度；
3. 质量权重：像素脚印（米/像素）、离轮廓距离，给出曝光时间时再加运动模糊；
4. 光照归一化：除以展向 2 m × 弦向 0.6 m 的低频分量，只保留表面细节；
5. 融合：权重做约 0.5 m 尺度的平滑后，每个纹素取平滑权重最高的那**一个**视角。

**输出**（`<recon 目录>/texture/`）：

| 文件 | 内容 |
|---|---|
| `blade{1,2,3}_tex.png` | 纹理（BGRA）。150 = 平均亮度，**A = 0 = 从未看清** |
| `blade{1,2,3}_raw.png` | 不做光照归一化的原始亮度 |
| `blade{1,2,3}_res.png` | 展向分辨率伪彩图，说明可信程度 |
| `texture.json` | 图集定义、实际参与融合的帧号与时间，以及从叶根到叶尖的 5 m 分带覆盖率、已观测／应计背风面纹素数和分辨率。首尾分带按实际半径截取 |
| `texture_data.npz` | 浮点结果 |

缺陷位置统一用表面坐标表示：**(叶片, r, c)**，其中 r = 距转轴的展向半径，c = 从前缘量起的表面弧长，正值 = 背风面。

`eval_texture.py` 从 `fusion_frames` 中有有效重建和匹配真值的帧确定叶片编号。融合记录和重建均须提供有限时刻，真值提供时刻时一并核对，容差为 1 ns。只使用三份记录中帧号都唯一且循环位移可辨认的配对。证据不足或循环位移冲突时，`blade_shift`、对应的重建叶片及其分数均为 `null`。覆盖率按整张图集落入真值物理范围的纹素中心计数，`observed_core_texels` 和 `total_core_texels` 分别保存已观测数和应评数。对比图与质心使用局部窗口。

**保存的合成样例**采用原分辨率 3264×2548，12 s / 10 fps，下俯 45°，含 6 个已知缺陷。下表对应保存结果及图像。该图集缺少 `fusion_frames`，无法用当前评分规则确认真值叶片编号。

| 缺陷 | 结果 | 定位误差（展向 / 弦向） |
|---|---|---|
| D1 弦向裂纹 60×1.5 cm，r = 57 m | **看得到**，对比度保留 22% | −5 / −1 cm |
| D2 展向裂纹 60×1.5 cm，r = 51 m | **看得到**，对比度保留 26% | +6 / −3 cm |
| D3 修补块 40×30 cm（亮），r = 59 m | **看得到**，对比度保留 69% | −6 / −5 cm |
| D4 鼓包 50×50 cm、高 2 cm | **很淡**，只有明暗变化 | — |
| D5 前缘腐蚀 4 m | 保存的重建叶片 1 在该区域观测到 1,476 / 5,916 个纹素，按完整真值尺寸计 | — |
| D6 修补块 50×40 cm（暗，叶片 2），r = 45 m | **看得到**，对比度保留 43% | +24 / −8 cm |

**合成配置的限制**：以下数字仅对应上述合成配置；当前运行合同及科学状态见本页开头的入口。

- **展向压缩**：相机几乎顺着叶片看过去。叶尖附近**展向约 7 cm/像素，弦向约 1.5 cm/像素**；60 cm 的展向细线约占9个像素；
- **只看得到背风面**（吸力面）外侧 r = 10~60 m 的背风面 93~98% 被看到（背风面本身约占周长一半）。迎风面和大部分前缘看不到，在 Blender 中显示为证据色；
- **起伏不能测量**，只体现为明暗；
- **运动模糊**：r = 57 m 处线速度约 72 m/s。曝光 1 ms 时细节会被抹掉，**需要 ≤ 0.2 ms**；
- **原始合成配置的绝对位置误差最大约 0.25 m**，来自位姿误差。`texture.py` 融合使用冻结估计位姿；默认关闭的 RGB 固定身份点重投影候选可显式加入几何求解，职责与失败验收见[纹理辅助几何合同](docs/纹理辅助几何_职责与合同.md)；不能将该候选写成已完成光度精修或已验收的位置改善；
- **速度**：每帧约 4 s（CPU，原分辨率），属于离线处理；
- `blender_view.py --texture` 的显示、保存与重开范围见[运行与输入验证](docs/接入与正确性验证.md)。健康模板候选使用独立原生文件；安装 reader 对该模板的兼容性须单独核验，不能混用两种显示证据。

仓库的 `data/synth_tex/` 保留标定、状态与缺陷真值、真值纹理，缺少三路原始视频。`out/synth_tex/` 包含可直接查看的保存结果。完整运行需在新目录生成配套输入。[参考命令与数据限制](docs/算法说明_三摄视频叶片三维重建_v0.2.md#附录-c参考运行命令与数据限制)
