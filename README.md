# Wind Farm Blender

发布版本为 **0.5.2.5**（GitHub 标签 `v0.5.2.5`，Blender manifest 为 `0.5.2+5`）。安装与公开载荷身份以 `publication/daily-installation.json` 和发布交付记录为准。GitHub 主分支的后端、研究工具与依赖见 [main 分支的 FAST.Farm 源码](#main-分支的-fastfarm-源码)。

面向风场仿真观察、相机数据制作和叶片重建研究的 Blender 工作台。公开扩展包含 [X100 仿真、文件回放与本地采集通道](docs/blender/X100雷达.md)，厂家设备解码与实测验收尚未完成。GW184 独立运行包要求 Blender 5.2+。

NREL 扩展声明的最低版本为 Blender 5.2.0。在 macOS 上，**5.2.1 LTS** 已通过 ZIP 安装和指定后台检查。**5.3.1** 已通过源码后台检查，尚未验证 ZIP 安装和可见窗口。

| 产品 | 公开版本 | 用途与使用方式 |
| --- | --- | --- |
| NREL 5MW / WFRL 公开扩展 | **0.5.2.5** | NREL／rootkink 叶片外形、T1/T2/T3 Down、独立风机手动控制、单路／三路 Down 视频及逐帧 JSON、现场视频分屏、三机柔性回放、几何／同源纹理分屏、六类合成缺陷、三相机与双束／TLS；[下载扩展 ZIP](https://github.com/snode11/wind-farm-blender/releases/download/v0.5.2.5/wfrl_blender-0.5.2%2B5.zip)，使用 Install from Disk 安装并重启 |
| GW184 三相机与叶片缺陷 | **0.4.0** | GW184 尺寸合成刚性模型、固定三相机与六类缺陷；[下载独立运行 ZIP](https://github.com/snode11/wind-farm-blender/releases/download/v0.4.0/gw184_three_camera_defects-0.4.0.zip)，完整解压后启动 |

在 **N → Down 仿真画面** 可生成 T1 Down 合成视频，设置天气、传感器噪声与卷帘读出时间，导出 MP4 或 PNG 序列及逐帧叶片标注。[相机操作](前端readme.md#t1-down-合成画面)

公开扩展提供 **N → X100 → 显示 → 打开点云窗口**，独立显示最新点云，支持传感器角度、正视、俯视、侧视和机舱 XZ，以及缩放平移与属性着色；导航不改变观测、风机运动或相机 RGB。操作和限制见 [X100 雷达](docs/blender/X100雷达.md)。

公开扩展的 **N → X100** 提供几何仿真、工程检测仿真、文件回放和本地采集通道。原安装位置、机舱侧面、T1 Down 相机位和尾部吊物口切换同一台雷达。机舱 XZ 显示同帧塔筒侧壁距离和可选零载荷参考。覆盖评价使用配套源码的离线工具。操作见[X100 雷达](docs/blender/X100雷达.md)。

扩展可导入同源安装搜索报告，分别显示原始点云和叶片模型估计。工作区的[安装搜索](docs/blender/X100观测研究.md#有限候选比较与本地证据)只观测叶片与塔架，机械筛选使用含支架包络。检测支持不连续，推荐模式仍为 **GEOMETRY**。界面默认的 512 点预算未经搜索评价。检测模型未经实机标定，仿真排名不构成实际安装建议。详见[三叶叶尖误差](docs/blender/X100观测研究.md#三叶叶尖位置误差)和[研究验证](docs/blender/发布状态与验证范围.md#x100-观测研究工作区验证)。

## main 分支的 FAST.Farm 源码

本机日常安装使用 **0.5.2.5** 发布 ZIP，对应源码标签 `v0.5.2.5`。[公开交付](publication/blender-0.5.2.5.json) · [本机安装](publication/daily-installation.json)

| 功能 | 主分支提供什么 |
| --- | --- |
| 多风场采样 | FAST.Farm 训练入口支持 `--n-envs N`，每个独立风场由自己的 MPI 进程运行，训练器汇总样本并更新策略。[并行 FAST.Farm 风场](docs/training/MAPPO_SETUP.md#并行-fastfarm-风场) |
| 风向与 VTK 风场 | 平地算例可设初始来向。陆上解析风可在运行中通过 Python 指定新来向和过渡时长。VTK 默认滚动回收，可选保留整段输入。[风况接口](docs/training/FASTFarm风况.md#运行中指定风向) |
| TurbSim 湍流盒 | 按风速、湍流强度和种子生成风盒，可指定宽度和所需方向。覆盖工具核查已有风盒的转子、计算域和平流时长。[生成与覆盖](docs/training/TurbSim湍流盒.md#风向覆盖) |
| BeamDyn 叶片 | NREL 5 MW 直叶片可选 `fast`、`reference` 或 24 站、1/520 s 的 `compact24`。三叶叶尖扭角由原生旋转分量推导，性能工具可复用匹配的三线程参考 `reference_omp3`。[配置与对照](docs/development/BeamDyn叶片弹性扭转.md) |
| OC3 海上单桩 | 20 m 水深的固定式 OC3 可同时使用斜来流和 BeamDyn，按场地坐标变换波传播方向，输出波面和泥线载荷。[海上模型](docs/development/OC3海上单桩与波浪.md) |
| Blender 与 Bridge | Bridge 的场景配置可覆盖初始风向和实时解析风开关。工作区扩展的遥测卡标明叶尖扭角的派生来源，详情保留站号、原生分量和采样时刻。[场景配置](docs/development/BlenderBridge协议.md#场景风况覆盖) · [遥测操作](前端readme.md#10-连接后端与维护) |
| 实验与数据工具 | 支持复算旧格式和带计时的偏航 CSV，分块读取超过 16 MiB 的完整原生输出，并导出发电、空转和锁定停机的三叶展向数据。仓库提供偏航疲劳、动态失速和世界模型工况的脚本、协议与摘要，原始长时序保存在本地。[脚本入口](scripts/README.md) · [实验摘要与证据](docs/development/世界模型工况与叶片时空数据.md) |

从 `v0.5.2.5` 或 `main` 配置后端时，用 `python scripts/restore_wfcrl.py /path/to/wfcrl-dependency-0.5.1.tar.gz` 恢复 `wfcrl-env/`。脚本会校验并合并 0.5.1 公开基础包与仓库补充包，后续按目标系统安装 Python 依赖并编译控制器。[源码补充包](dependencies/wfcrl-workspace-sources.tar.gz) · [完整安装步骤](docs/setup/setup_local.md#2-macos-完整-python-环境)

本机源码回归记录为 **787 项通过**。三机 36 s 算例在两种 VTK 保留方式下原生数值逐值一致。三机 `compact24` 的 3 s 步进预算验证适用于记录中的 Apple M5 Pro、本机编译求解器和指定工况。[验证环境、结果与限制](docs/blender/发布状态与验证范围.md#fastfarm-工作区源码与原生验证)

## 叶片可微世界模型

本仓库提供单机叶片刚度研究的技术报告、逐种子记录和配对观测。种子 73 的 15 条原生轨迹可下载，配套脚本可离线复算整段刚度信号和分区辨识结果。可运行的 FAST.Farm 世界模型、冻结系数与参考包位于开发机独立的 OpenFAST 工作树。[种子 73 的原生轨迹与复算](docs/development/blade-world-model/README.md#种子-73-的原生轨迹)

新风种子 137 上，10 秒叶尖位移和截面弯矩预测 NRMSE 为 **1.97% 和 2.26%**。固定控制、有可比健康参照时，**−1.50%** 的软化估得 **−1.4579%**，原生复核后的加权残差为初始值的 **2.82%**。两个正向闭环算例在只使用绝对观测时均触及参数上界。[模型、反演的适用条件与研究判断](docs/development/blade-world-model/README.md)

## 当前身份与安装来源

GitHub 默认分支为 [`merge/0.3.42.8`](https://github.com/snode11/wind-farm-blender/tree/merge/0.3.42.8)。默认分支与 [`main`](https://github.com/snode11/wind-farm-blender/tree/main) 均提供本版前端、后端、研究工具和文档。NREL 的 [v0.5.2.5 Release](https://github.com/snode11/wind-farm-blender/releases/tag/v0.5.2.5) 提供专用扩展 ZIP；安装使用 `wfrl_blender-0.5.2+5.zip`，发布源码使用 `v0.5.2.5` 标签。源码提交、构建 ZIP 与本机安装分别识别，GitHub 自动 Source code 用于源码查看与构建。

开发机日常扩展模块为 `bl_ext.user_default.wfrl_blender`。Blender 5.2.1 LTS 加载发布版扩展 `0.5.2+5`。[内附示例](blender_frontend/wfrl_blender/assets/blade_recon_mappo_tex/manifest.json)采用 T1Down、NacelleT1、RoofUp 和封装叶片设计截面，保存 13 维轮廓求解结果。公开包、日常安装的版本与载荷分别取自下列身份记录；源码工作区的模块职责见[实现与维护](blender_frontend/README.md)。项目启动器、重建求解器和构建工具使用项目源码。

公开扩展与本机安装的 X100 入口为 **N → X100**，支持同一台雷达的原安装位／机舱侧面切换、固定动静颜色与可切换速度色标、窄窗口显示和记录终态提示。安装对象或父级的约束、动画使标定失效时撤回观测；采样优化保留相同材料点与差分定义。操作见[X100 说明](docs/blender/X100雷达.md)，本机文件身份、后台注册与配置保留范围见[安装记录](publication/daily-installation.json)。

0.5.2.5 项目源码提供[停止重试与本机进程监管](blender_frontend/README.md#55-实时连接与控制生命周期)、[实验配对／价值归一化／GRU／续训](docs/training/MAPPO_SETUP.md#fastfarm-实验身份与-gru)及[同模型评分](blade_recon/README.md#评分模型与样本身份)。扩展 ZIP 包含命令水位恢复、相机采集事务结果、后台视频取消和相机几何缓存；Bridge、训练、评分和启动器通过完整源码归档提供。载荷按 `build-info.json`、inventory 和[交付身份](publication/blender-0.5.2.5.json)核对。

<!-- release-identity:start -->
| 对象 | 版本 | 身份依据 |
| --- | --- | --- |
| NREL 公开安装包 | **0.5.2.5** | [wfrl_blender-0.5.2+5.zip](https://github.com/snode11/wind-farm-blender/releases/download/v0.5.2.5/wfrl_blender-0.5.2%2B5.zip)；257 个文件；[交付身份](publication/blender-0.5.2.5.json) |
| 开发机日常安装 | **0.5.2.5** | 与公开包同一载荷；257 个文件、166 个新进程模块已核对；[安装身份](publication/daily-installation.json) |
<!-- release-identity:end -->

身份、[发布核对](docs/blender/发布状态与验证范围.md#软件验证的适用对象)与[当前安装核对](publication/daily-installation.json)的适用范围见[发布状态与验证范围](docs/blender/发布状态与验证范围.md)。升级后完全重启 Blender。

**已知限制**　在同一文件中停用再启用扩展后，MAPPO 回放不会自动恢复。可点击 **加载 MAPPO 离线回放** 恢复。此现象在 Blender 5.2.1 LTS 和 5.3.1 的源码后台注册检查中复现，未验证偏好设置窗口操作。

0.5.2.5 扩展提供三机三叶响应统计与曲线，并包含后台 PNG 完成确认、回合曲线边界、连接恢复及三相机共享资源保护；配套启动器与 Bridge 通过源码归档提供。合同与保存证据见[源码软件合同与验证](docs/blender/发布状态与验证范围.md#源码软件合同与验证)。日常安装的载荷与检查范围见[安装身份](publication/daily-installation.json)。

公开扩展在 **N → WFRL** 提供回放、相机、手动、导出和后端页面，保留原页签。主入口按实际数据与播放归属显示状态，离线保存结果、独立手动刚性运动和后端运行分别说明。公开包包含主入口、录制与后台 PNG 渲染；用法见[前端操作](前端readme.md#wfrl-主入口)。工作区的源码变动不自动替换公开附件或日常安装。

公开 0.5.2.5 前端按网格与数值消费者选择形变计算范围，保留隐藏 T1 的结构叶尖测量和共享塔架运动，并复用已校验遥测数组。后端的完整功率校验、断连期间的生命周期推进与进度合并、Interactive 联合动作 PPO 使用项目 Python 源码，说明见[前端与后端接口](blender_frontend/README.md#55-实时连接与控制生命周期)及[训练配置](docs/training/MAPPO_SETUP.md)。普通 Python 包的机型资源与依赖见[本地配置](docs/setup/setup_local.md#2-macos-完整-python-环境)。

当前交互前端为 Blender；后端 `wfrl.studio` 提供 `Trainer` 与 `Snapshot`，通过 Bridge 运行策略与训练。checkpoint 操作见[Blender 策略评估](docs/demos/Blender策略评估.md)。

FAST.Farm 实时遥测提供按求解器采样时间对齐的曲线与 JSON 导出，支持转速、叶尖变形、塔底／转轴和叶片载荷；使用匹配的扩展与配套 Bridge。通道来源与时间定义见[实现与维护](blender_frontend/README.md#55-实时连接与控制生命周期)。

## 实验资料

0.5.1 随附[中文实验摘要](publication/blender-0.5.1/experiment-summary.md)、偏航／高风速 CSV、四组 TurbSim 来流及匹配的后端依赖源码。摘要覆盖风向／尾流、动态失速参数、BeamDyn 扭转、OC3 单桩、偏航和高风速；完整时序是否保留、统计窗口、失败状态与待确认门槛分别说明。附件见 [0.5.1 Release](https://github.com/snode11/wind-farm-blender/releases/tag/v0.5.1)。

## 工作区训练与后端

正式 CLI 与 Studio 检查点通过同目录临时文件校验后原子发布，CLI 拒绝覆盖已有文件；SB3 参数共享 IPPO、单智能体 PPO、多模态和 HornsRev2 入口均通过清单切换同一代模型和归一化统计。各入口的载入条件见[保存合同](docs/training/MAPPO_SETUP.md#检查点写入与产物选择)。正式 CLI 的协作式中断在完整更新边界保存，`save_interval=0` 也保存，恢复计数不一致时在启动后端前拒绝。

Bridge 在 fatal 后停止向当前连接接纳新快照／训练统计，保留可发送的可靠事件供恢复补发；正式进程停止分别核对任务结果与资源清理，Windows 实机尚未验证。详见[Bridge 消息与停止合同](docs/development/BlenderBridge协议.md)。Driver 的缺测、角度单位、交换预算与算例保留见[接口说明](docs/training/MAPPO_SETUP.md#fastfarmdriver-测量与交换预算)。

超速监测只记录事件，不停止训练或改变动作／奖励，正式 CLI 采样不调用该监测。reward 应使用同一步功率和来流；当前 MPI 功率窗口与来流未严格同步，为保持与既有训练结果可比暂不修改，见[安全监测](docs/training/MAPPO_SETUP.md#安全监测的范围)及[奖励要求与实际状态](docs/training/MAPPO_SETUP.md#奖励归一化要求与实际状态)。以上按工作区后端源码说明，不代替公开包或实际安装验证。

## 当前功能

- **风机手动控制**：**N → 风机控制 → 创建 / 进入手动场景** 提供 T1/T2/T3 或全部风机的朝向、统一／分别变桨、RPM、叶轮角度与运行／暂停／停转，支持朝下／侧向／顺桨预设、相对角度微调、三机参数概览、JSON 姿态保存／选择性载入及撤销重做。批量启用分别变桨保留已启用机组的独立桨距。使用独立刚性场景和环境，保留原 demo；不产生功率、载荷、尾流或测量结果。[操作说明](docs/blender/风机手动控制.md)。
- **手动 Down 视频与现场视频**：手动场景的 **Down 相机** 分组提供 NREL／rootkink 叶片外形切换、T1/T2/T3 Down 及左右侧视相机、叶片编号，以及所选风机单路或三路（中心／左／右）Down 视频导出：H.264 MP4 与逐帧 JSON，按转速和变桨速度逐帧计算，可叠加示意性相机抖动、叶片挥舞弯曲与塔架运动。**现场视频** 分组将视图分屏为 Down 仿真与现场 RTMP／RTSP 流。[操作与限制](docs/blender/风机手动控制.md#down-相机与视频导出)。
- **离线物理结果回放**：三台 NREL 5 MW 风机、九片叶片及柔性塔架，播放 117–177 s 的 60 秒 MAPPO 保存记录，提供偏航、功率、转矩、挠度和净空对照。离线观看无需 Python 后端、MPI、FAST.Farm 或网络。
- **叶片外形**：MAPPO 侧栏可选择默认 NREL 或合成的 rootkink 外形；切换保留时刻、所选机组和相机设置，继续使用 NREL 保存运动与读数。[操作与使用边界](前端readme.md#3-时间回放与观察视角)。
- **几何／同源纹理分屏**：通过 **N → MAPPO → 打开几何重建示例…** 进入两侧完整风机，在几何与同源纹理间切换。共享播放、单帧步进与暂停；人工观察点仅定位一次，播放保留手动缩放和绕转，保存重开恢复模式与视图。
- **相机观察**：观察视口不显示画幅外遮罩或额外画幅边界；姿态和采集元数据变化复用代理与手动取景，光学变化按真实 FOV 校准。关闭并完成资源释放后停止观察定时器，重新打开恢复监听。
- **三相机与图像采集**：共盒 C1/C2/C3、整盒安装与默认复位，支持 2×2、三列、独立单路、单路放大和同刻／时间序列 PNG。第四格是静态安装示意；采集使用独立原始画质设置。
- **合成缺陷编辑**：NREL 九片叶片上的六类缺陷支持预览、确认／取消、健康对照、撤销重做、JSON 和 `.blend` 保存；外观随保存的柔性运动，不改变结构与气动物理。
- **雷达研究结果**：默认 `hub-axis.v1` 与显式选择的 `hub-tls.v1` 共用 40 Hz 源，S2/S3 配对和独立 S1 报警分别显示；保留旧 B2 入口与无效／过期状态。
- **后端操作**：配置完整环境后可连接 Bridge，使用 Replay 推理、Interactive 训练或 Formal Training。扩展 ZIP 不包含后端服务、MPI 或求解器。

## 快速开始

1. 下载 NREL 的专用扩展 ZIP，保留压缩格式。
2. 在 Blender 的 **Edit → Preferences → Get Extensions → Install from Disk** 安装并启用 WFRL Blender，完全退出后重启。
3. 按 **N → MAPPO → 打开几何重建示例…**，用模式按钮切换几何与同源纹理；当前文件未保存时按 Blender 提示处理。
4. 需要普通三机回放时，新建 General 场景后在 **N → MAPPO** 点击 **加载 MAPPO 离线回放**；在 **View → 三相机 · T1 · 研发** 中选 **2×2 展示** 或 **三列对照** 观察三路画面。**恢复默认三相机** 可复位盒体和三路参数。

GW184 使用[独立包操作说明](docs/blender/GW184三相机与缺陷编辑器.md)，不通过扩展安装。

## 源码与运行资源

仓库按运行职责组织；脚本入口与环境要求见[脚本索引](scripts/README.md)。

| 目录 | 职责 |
| --- | --- |
| `blender_frontend/` | Blender 扩展、正式离线资产及前端检查 |
| `wfrl/`、`scripts/`、`tests/`、`scenes/` | 后端、训练、数据工具、合同测试与场景配置 |
| `dependencies/` | 当前源码的 WFCRL 补充包，与指定公开基础包一同恢复 |
| `blade_recon/`、`research/`、`projects/` | 独立研究实现、对照基线与机型输入；按各自 README 使用 |
| `docs/` | 当前操作、实现合同、待实施要求及按对象解释的验证说明 |
| `publication/`、`evidence/` | 发布与安装身份、原始软件验证及来源证据 |
| `outputs/`、`results/` | 保存输入、研究结果和本地运行产物；已跟踪资产须按引用与资源清单保留 |
| `dist/`、`slides/` | 独立净空演示清单、包身份旁文件与演示材料 |

完整项目的 Python 环境统一使用根目录 [requirements.txt](requirements.txt)，文件顶部提供 macOS 简要安装命令。由 conda 安装匹配架构的 Python 3.11、OpenMPI 与 OpenFAST 3.5.3（含原生 FAST.Farm）。从 `main` 部署时，使用 [恢复脚本](scripts/restore_wfcrl.py)核对并合成公开基础包与仓库补充包，再安装 Python 依赖。动态后端还需本机编译两个控制器。下载、恢复、编译与短仿真检查见[完整环境配置](docs/setup/setup_local.md#2-macos-完整-python-环境)。

当前源码、测试、研究工具与文档使用 [`main`](https://github.com/snode11/wind-farm-blender/tree/main) 分支。运行资源与证据分别随 Git 或 [project-resources-v1](https://github.com/snode11/wind-farm-blender/releases/tag/project-resources-v1) 提供，具体位置及取得方式见[分发说明](docs/PUBLICATION.md)。NREL 离线扩展构建所需正式载荷随 Git 提供；其他入口按需恢复对应资源。

| 用途 | 必须保留的内容 |
| --- | --- |
| 扩展构建与离线回放 | `blender_frontend/wfrl_blender/assets/`、`_vendor/`，以及构建使用的规范 `wfrl/` 源码 |
| 手动 Down 视频 | 扩展源码或安装扩展，以及 `blender_frontend/wfrl_blender/assets/` 内的 rootkink／NREL 几何、地形纹理与环境 HDR；视口快速路径和三路导出需要 FFmpeg |
| 独立净空演示 | [交付清单](dist/lidar-delivery.json)指定 `results/lidar/packages/normal-v1.1/`、`close-v1.1/` 两个完整结果包；[专用启动入口](scripts/blender/打开净空雷达演示.command)使用项目源码，不安装扩展或启动求解器 |
| 后端 Replay | 兼容后端环境，以及 `results/checkpoints/mappo_fastfarm_Dec_Turb3_Row1_Fastfarm_mappo_s0_level_E128_none.pt` |
| GW184 项目 | `projects/gw184-single/` 的 geometry、motion、cameras 与 sources；两份 DTU 原始输入随 Git 提供，官方来源与固定摘要见[来源说明](projects/gw184-single/sources/README.md) |
| 验证与研究复查 | 分发清单标识的原始测量、摘要、日志和图像；每项证据只适用于其记录的输入与载荷 |

公开 0.5.2.5 扩展包含独立风机手动控制、相机异常资源清理、同源重建稳定刷新、完整播放覆盖和循环判定、回放包单次校验复用及 PNG 采集纹理分配控制。拒绝帧与非有限重建结果的历史／先验保护、启动器停止确认及构建输出保护属于项目侧工具，按[源码使用说明](docs/blender/INSTALL.md#从项目源码构建)独立取得；源码同步与公开发布均不会替换本机日常安装。

## 验证与限制

源码检查的命令、依赖、跳过条件与记录范围见[分发说明](docs/PUBLICATION.md#证据身份与限制)及其对应源码快照；各项结果只适用于记录的源码与输入，不作为当前公开 ZIP 或日常安装的重复验收。

公开 ZIP 的文件、源码标签、SHA-256 和下载地址见[交付身份](publication/blender-0.5.2.5.json)。在日常配置副本中安装 ZIP 后，X100 仿真记录保护、MAPPO 同源纹理回放与保存重开、分屏整机参考和中英文风场加载均通过后台检查。日常安装已核对文件、模块来源、面板注册和配置保留。未运行双束越界安装位专项、窗口／GPU、性能或科学精度检查。详见[发布验证记录](publication/blender-0.5.2.5/verification.json)和[安装记录](publication/daily-installation.json)。

同源纹理是 **SAME_SOURCE_SIMULATION**：601 个 10 Hz 保存样本对应 117–177 s，60 Hz 时间轴每 6 帧保持一个样本。示例使用 T1Down、NacelleT1、RoofUp 三路图像。放大与增强不会补出未观测表面。几何／纹理仍为 **NOT_ACCEPTED**，图集模糊、条带、接缝和叶尖错贴限制保留。

外部材料点研究候选为 Patch **2/8**、Crack **7/8**、跨相机接受 **0/264**，仍为 **FAILED_GATE / NOT_ACCEPTED**，`same_material_error_m` 与 `primary_gains` 为 `null`；该研究候选未用于内置图集或几何求解。材料点 F/G 的原始输入、冻结脚本和完整运行产物未分发，报告不能支持完整精确复现。叶尖显示精度按[工作区源码与安装载荷](docs/blender/发布状态与验证范围.md#研究与物理边界)分别判定；工作区保存数据对照通过 0.2 mm／5 mm 显示门槛，本地 0.3.36 安装版另有 45 帧抽样记录；发布独立复验为 NOT_RUN，抽样不代表完整时间轴或科学精度验收。雷达仍为 **REVIEW_ONLY / PENDING_ACCEPTANCE**。

Windows/Linux、稳定 30／60 FPS、长期运行、实物相机标定、自动缺陷检测、现场精度及安全保护均未验收。三相机参考姿态的重叠不等于全周期无遮挡或拼接成功；合成缺陷几何可见不证明图片可辨识。

## 使用与资料

- [安装说明](docs/blender/INSTALL.md) · [前端操作](前端readme.md) · [完整用户手册](docs/blender/用户使用手册.md)
- [功能总览与规划](docs/blender/Blender前端功能总览与规划.md) · [当前待实施要求](前端更新计划.md)
- [实现与维护](blender_frontend/README.md) · [三相机](docs/blender/T1三相机使用说明.md) · [NREL 缺陷](docs/blender/NREL缺陷编辑器.md) · [Blade Recon](docs/blender/BladeRecon可视化使用说明.md)
- [包与证据索引](docs/blender/README.md) · [雷达算法](wfrl/lidar/README.md) · [材料点研究结果](blade_recon/docs/材料点对应实验报告_2026-10-11.md)
