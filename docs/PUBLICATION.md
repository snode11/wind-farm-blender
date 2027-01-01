# 源码与项目资源

发布版本为 **0.5.2.5**（GitHub 标签 `v0.5.2.5`，Blender manifest 为 `0.5.2+5`）。安装与公开载荷身份以 `publication/daily-installation.json` 和发布交付记录为准。

项目入口为 [snode11/wind-farm-blender](https://github.com/snode11/wind-farm-blender)，当前源码分支为 [`main`](https://github.com/snode11/wind-farm-blender/tree/main)。[项目资源 Release](https://github.com/snode11/wind-farm-blender/releases/tag/project-resources-v1) 提供大型保存数据、研究证据、便携依赖源码与演示材料；它不是新版 Blender 扩展。现有公开扩展 ZIP、日常安装和源码的身份见[发布状态与验证范围](blender/发布状态与验证范围.md)。

## 文件用途与取得方式

| 内容 | 位置与分发 |
| --- | --- |
| 当前实现、测试、配置与文档 | Git 分支中的 `wfrl/`、`scripts/`、`tests/`、`blender_frontend/`、`blade_recon/`、`projects/` 等 |
| 普通 Python 包 | `wfrl` 模块及内置机型 YAML，核心依赖为 PyYAML 与 psutil。完整后端的 WFCRL、求解器和场景按下列资源取得 |
| 扩展正式载荷 | `blender_frontend/wfrl_blender/assets/` 与 `_vendor/` 随 Git 提供；构建不需要重新运行 FAST.Farm |
| normal/close 独立净空演示 | [交付清单](../dist/lidar-delivery.json)与 `results/lidar/packages/normal-v1.1/`、`close-v1.1/` 是专用启动入口的正式运行输入，须一同保留；与扩展内置柔性 MAPPO 数据分别使用，操作见[独立演示](blender/用户使用手册.md#12-独立激光净空雷达正常较小净空片段) |
| 后端 Replay 示例权重 | `results/checkpoints/mappo_fastfarm_Dec_Turb3_Row1_Fastfarm_mappo_s0_level_E128_none.pt` 随 Git 提供；保存权重不代表训练已重现 |
| NREL 几何导出输入 | `projects/nrel5mw-reference/template/` 保存正式资产实际读取的 19 份模板输入；导出器默认使用此位置 |
| WFCRL 源码与完整模板 | `v0.5.2.5` 与 `main` 使用 [0.5.1 依赖基础包](https://github.com/snode11/wind-farm-blender/releases/download/v0.5.1/wfcrl-dependency-0.5.1.tar.gz)（基线 `eec42a7e1fab8464088fcb375338d451d75ae3f2`）与随分支提供的[源码补充包](../dependencies/wfcrl-workspace-sources.tar.gz)。[恢复脚本](../scripts/restore_wfcrl.py)校验两者并恢复到 `wfcrl-env/`。上游许可证随基础包提供，控制器须在目标机编译 |
| GW184 几何、运动、相机与来源 | `projects/gw184-single/` 随 Git 提供，包含两份 DTU 原始参考输入；官方来源与固定摘要见[来源说明](../projects/gw184-single/sources/README.md) |
| 单叶片视频与动态研究 | `nrel-video`、`nrel-dynamic` 资源包含保存输入、数值结果、评分及独立查看器；`runtime-inputs` 提供试片与编码适配器读取的原始 PNG 采集输入 |
| 三相机重建与同源纹理 | `blade-reconstruction`、`same-source` 资源包含合成输入、保存重建及纹理再生成所需数据；附件按清单原路径解压，其中 `blade_recon0.2/` 下的文件与 Git 中 `blade_recon/` 的同名文件字节相同；扩展日常运行直接使用正式载荷 |
| 表面材料点与雷达研究 | `blade-surface`、`lidar-research` 资源包保留正负结果、原始观测、数值数组与独立评分；合成真值与求解输入保持各自角色 |
| 相机视频运行输入 | `camera-video` 提供演示视频与保存清单；`runtime-inputs` 提供帧映射、相机几何数组与 MediaMTX 配置；完整包的输入限制见下文 |
| 0.5.2.5 扩展与源码 | [v0.5.2.5 Release](https://github.com/snode11/wind-farm-blender/releases/tag/v0.5.2.5) 提供 [wfrl_blender-0.5.2+5.zip](https://github.com/snode11/wind-farm-blender/releases/download/v0.5.2.5/wfrl_blender-0.5.2%2B5.zip)、inventory、SHA-256、标签源码归档及交付清单；大小、文件数及归档摘要见[交付身份](../publication/blender-0.5.2.5.json)。日常安装使用此 ZIP，后台检查范围见[发布验证记录](../publication/blender-0.5.2.5/verification.json)。真实输入、完整媒体、FPS 和科学精度未验证 |
| 软件验证与展示 | Git 保留小型判定、来源与测试输入；`frontend-evidence` 资源包提供所选可见窗口证据。演示视频和两份正式演示文稿独立提供 |

开发机已核对文件清单、新进程模块来源、四个面板、6 个配置文件和 11 项扩展设置。在日常配置副本中安装 ZIP 后，X100 仿真记录保护、MAPPO 同源纹理回放与保存重开、分屏整机参考和中英文风场加载均通过后台检查。其他功能回归、窗口／GPU、实体输入、性能和科学精度未验证。安装包路径、SHA-256 和备份位置见[日常安装记录](../publication/daily-installation.json)。

公开 0.5.2.5 扩展包含 X100 机舱 XZ、同帧侧壁距离和零载荷参考。离线覆盖与安装搜索工具通过源码归档提供。本机 `outputs/x100-analysis/` 保存关键源码摘要、几何基准、GPU／RGB、窗口合同与生命周期、场景历史等证据，适用范围见[源码验证](blender/发布状态与验证范围.md#x100-工作区源码验证)。该目录按本地输出规则忽略，不能据本地存在推定已进入Git或资源Release；临时测试场景、探针、重复报告和可再生缓存不属于运行依赖。

0.5.2.5 扩展包含 X100 面积材料采样、安装搜索报告导入和叶片关联／连续估计。有限候选搜索和叶尖评价使用配套源码。以下目录由 Git 忽略，本地证据不随扩展分发，本地保存也不能证明已上传到资源 Release。

- `outputs/x100-search-LG/` 保存[仿真报告](../outputs/x100-search-LG/report.html)。[安装搜索](blender/X100观测研究.md#有限候选比较与本地证据)依据 `screening-all.csv`、`full-12.csv`、`full-12.json` 和 `stability-per-config.csv`，观测只含叶片与塔架，机械筛选使用含支架包络。[叶尖评价](blender/X100观测研究.md#三叶叶尖位置误差)依据 `tip-errors.csv`、`geometry.json` 和 `detections.json`。搜索未评价界面默认的 512 点预算。
- `outputs/x100-observation-research/` 保存[软件、后台导入与窗口像素检查](blender/发布状态与验证范围.md#x100-观测研究工作区验证)的报告、日志、源码摘要与画布图像。临时场景、合成输入及隔离配置不作为分发或复验依赖。

公开完整源码归档为 [GitHub 自动源码 ZIP](https://github.com/snode11/wind-farm-blender/archive/refs/tags/v0.5.2.5.zip)，对应 [`v0.5.2.5` 源码标签](https://github.com/snode11/wind-farm-blender/tree/v0.5.2.5)；附件身份见[交付清单](https://github.com/snode11/wind-farm-blender/releases/download/v0.5.2.5/wfrl-delivery-0.5.2.5.json)。归档包含该发布源码快照、操作与实现文档及已列入分发的轻量证据，覆盖所列前后端源码、独立雷达正式运行输入与匹配证据；扩展从固定源码构建的摘要与源码归档身份见[交付身份](../publication/blender-0.5.2.5.json)。归档保留 v0.5.2.5 标签内的文档快照；公开附件与安装验证的当前状态以 main 分支的说明及交付身份为准。附件下载复验为 NOT_RUN。大型资源继续使用[资源 Release](https://github.com/snode11/wind-farm-blender/releases/tag/project-resources-v1)，路径、字节数与 SHA-256 见 [resources.json](../publication/resources.json)。同专题的编号附件是独立归档，须全部取得后才具备清单声明的完整输入；附件名称不改变项目相对路径。恢复冻结实验时最后解压 `zz-frozen-code-originals.tar.gz`，保留原字节脚本与摘要合同，显式适配调用环境。

## 实验资料

0.5.1 的[实验摘要](../publication/blender-0.5.1/experiment-summary.md)索引该版本的遥测、偏航、高风速和物理选项对照。四份偏航／高风速 CSV 独立提供，`wind-farm-inflow-0.5.1.zip` 提供四个湍流盒及阵风输入。归档校验文件随 Release 提供，CSV 身份见交付清单，数据范围及完整时序的可用性见摘要。

`main` 提供[世界模型工况摘要](development/世界模型工况与叶片时空数据.md)、[偏航疲劳与动态失速报告](development/偏航疲劳与动态失速复验.md)以及相应研究脚本和协议。原生求解输入、长时序、数组和实验归档保存在本地 `outputs/validation/`。复核逐项使用记录中对应的源、时钟、求解器和采样窗。

叶片刚度的种子 73 物理基线提供 15 条单机原生输出。资源 Release 保存完整时序，`main` 提供整段与分区指标、三个离线复算脚本和压缩包校验文件。将此附件解压到独立工作目录即可复算。[下载原生输出](https://github.com/snode11/wind-farm-blender/releases/download/project-resources-v1/blade-stiffness-s73-native-outputs-v1.tar.zst) · [采样窗、指标和复算命令](development/blade-world-model/README.md#种子-73-的原生轨迹)

可微模型在种子 91 和 137 上的证据随 `main` 提供。九份原始 JSON 覆盖预测、刚度梯度、软化反演和含原生复核的计时，一份逐时刻 CSV 提供两个闭环窗口的健康与扰动配对读数。本地 OpenFAST 的 `blade-world-model` 工作树另存 Fortran 研究模块、复算脚本、冻结模型和参考包。[技术报告、文件摘要与复算条件](development/blade-world-model/README.md#种子-91-和-137-的可微模型)

## 恢复与使用

克隆源码分支，在仓库根目录执行以下命令，逐个恢复需要的资源附件：

```sh
git clone --branch main https://github.com/snode11/wind-farm-blender.git
cd wind-farm-blender
tar -xzf /path/to/resource-part.tar.gz
```

通用资源附件在源码根目录解压。WFCRL 使用下列专用恢复入口，命令从 `main` 源码根目录执行：

```sh
python scripts/restore_wfcrl.py /path/to/wfcrl-dependency-0.5.1.tar.gz
python -m pip install -r requirements.txt
```

恢复脚本在临时目录合并两个通过 SHA-256 核对的归档。已有 `wfcrl-env/` 时逐文件核对，内容不同即列出差异并退出。可用 `--destination` 指定一个新目录恢复独立副本。复现 `v0.5.1` 标签时，直接在标签源码根目录解压同版公开依赖基础包。macOS 的 Python、OpenMPI、编译工具和应用程序准备方式见[本地配置](setup/setup_local.md#2-macos-完整-python-环境)。根项目的最小包可使用 `python -m pip install .`，源码开发使用 `python -m pip install -e .`，两者均提供内置机型 YAML。

macOS 通过 conda-forge 安装 OpenFAST 3.5.3（含 FAST.Farm）与 OpenMPI，并从恢复的 WFCRL 资源源码编译机组控制器和 supercontroller；简要命令见根目录 [requirements.txt](../requirements.txt)，完整步骤见[本地配置](setup/setup_local.md#3-fastfarm-动态后端与实时-bridge)。pip 只安装 Python 依赖，生成新来流另需可用的 TurbSim。在 WFCRL 接口中，`WFCRL_FASTFARM_EXECUTABLE` 优先指定 FAST.Farm，接口还检查 Python 环境、平台默认位置和 `PATH`。独立 OpenFAST 验证脚本支持 `WFCRL_OPENFAST_EXECUTABLE`，随机阵风预览支持 `WFCRL_TURBSIM_EXECUTABLE`。湍流盒生成入口 `scripts/inflow/generate_turbsim.py` 用 `--turbsim` 指定程序，默认先查当前 Python 环境，再查 `PATH`。Python 包安装和后端源码变更不更新公开扩展附件或本机已安装扩展；Interactive、Formal Training 与 SB3 的入口及统计定义见[算法配置](training/MAPPO_SETUP.md)。

仅离线使用公开扩展时，按[安装说明](blender/INSTALL.md)安装专用 ZIP 即可，无需恢复研究数据和后端环境。源码扩展可在新输出目录构建；源码发布不证明新生成 ZIP 已通过公开安装版的所有窗口和平台验收。

## 证据身份与限制

面向阅读的文档与报告公开副本对机器专属路径、环境位置及个人标识做了可携带化处理；原始文件保留在本地。绑定内容摘要的正式运行资产、normal/close 清单与冻结科学输入保留原字节和来源定位字符串，避免破坏严格加载、同源身份或复现合同；这些定位字符串不代表随包提供作者机器目录或环境。资源清单分别记录原始摘要和公开摘要，处理过的公开副本以公开摘要核对。原证据中记录的源文件／报告摘要仍标识原始对象，不能用来宣称去路径后的副本逐字相同。科学测量、阈值、失败状态与 `null` 未据此改写。

当前源码包含拒绝／非有限重建候选的历史与先验保护、停止未确认时持续监管并保留身份、完整播放覆盖约束、单次数据校验复用、PNG 采集纹理分配控制和安全构建输出；当前候选的软件检查见[源码验证](blender/发布状态与验证范围.md#源码软件合同与验证)。[verification.json](../publication/verification.json)标识另一份资源分发源码快照：其前端宿主检查为 726 项通过／3 项跳过；后端全套为 837 项通过／5 项跳过，并通过两项额外的已存在数据损坏检查；拒绝帧数值回归 5 项通过；GW184 使用匹配参考输入为 47 项通过／1 项跳过。命令、依赖环境、跳过条件和范围见该记录；这些结果不转记为当前候选或正式安装包证据。

相机基础视频包的 1200 张 PNG 母版未分发，当前工作区也不具备这些母版，不能声明完整包校验通过。五分钟包的 `source/video.mp4` 未单独复制；其固定摘要与基础包 `video.mp4` 相同，完整校验前需将该现存基础视频恢复到嵌入来源位置。视频播放、帧映射与完整来源验证分别使用。

普通离线结果包不含原始 FAST.Farm VTP，Bridge 的原始叶尖几何回放仍需完整原始运行目录；缺失时明确拒绝，不能使用示意几何代替。材料点 F/G 实验的原始输入、冻结脚本及完整运行产物不在当前工作区和本资源分发中；当前报告不能支持其完整精确复现。CoTracker 的第三方源码和权重不随资源包分发，相关固定来源与许可见研究 provenance。研究精确重跑还需要匹配的外部依赖、求解器及实际输入；本资源分发不声明已经重跑。

几何／纹理与材料点研究保持 `NOT_ACCEPTED / FAILED_GATE`；叶尖显示精度的源码全时间轴、本地 0.3.36 安装抽样和当前公开包及本机安装的精度验收范围分别见[验证范围](blender/发布状态与验证范围.md#研究与物理边界)。雷达保持 `REVIEW_ONLY / PENDING_ACCEPTANCE`，动态研究保持 `DY1 NOT PASSED`。软件测试和保存场景不能替代物理精度、实物相机、长期运行或 Windows/Linux 验收。

## 不分发的本地内容

个人申请材料、第三方论文和设备手册、商业构想草稿、环境、机器偏好和凭证不纳入分发。缓存、打包副本、失效过程文件、旧候选稿和非正式侦察图像按可恢复方式存放在工作区之外；恢复映射与已有隔离区一并保全。有效输入、冻结方法、正负结果及验收证据保留在项目中。外层 `wfcrl-env-me/` 是独立 RL 源码树，不能作为重复目录删除，也不整体混入 Blender 项目；本项目实际读取的几何输入已有独立归属。资源范围不包括已移出当前工作区的历史产物。

来源与许可证按文件适用范围保留，见[第三方来源](../THIRD_PARTY.md)。根目录没有统一覆盖所有研究数据和参考资源的许可证，扩展 manifest 的 MIT 声明不替第三方资源重新授权。
