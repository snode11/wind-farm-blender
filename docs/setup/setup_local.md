# 本地环境配置与入口分流

完整项目的 Python 安装入口为根目录 [requirements.txt](../../requirements.txt)，覆盖 WFCRL、FLORIS、FAST.Farm Python 接口、训练、Blender 后端接口、相机视频与重建工具。本说明同时提供系统组件、资源恢复和启动要求；依赖解析成功不等于目标机器上的求解器、训练和窗口运行已经验证。

## 1. Blender 离线演示

使用 Blender **5.2+**，按[安装说明](../blender/INSTALL.md)取得公开扩展 ZIP，安装后完全重启。公开包与开发机日常安装分别按[发布状态](../blender/发布状态与验证范围.md)识别。

通过 **N → MAPPO → 打开几何重建示例…** 在同一分屏切换几何／同源纹理，也可查看三机柔性回放、三相机和 NREL 缺陷编辑器。601 样本同源纹理与独立 120 样本合成资源使用不同来源和时钟；独立合成工具不在统一重建侧栏显示。随包查看无需 conda、Bridge、FAST.Farm 或网络。

项目源码入口为 `main`。公开扩展使用 Release 的安装 ZIP，已发布源码按版本标签获取。日常安装的版本、逐文件身份和适用验证见[日常安装核对](../../publication/daily-installation.json)。操作见[前端说明](../../前端readme.md)。软件检查不代表重建精度、现场净空精度或稳定 60 FPS 验收。

## 2. macOS 完整 Python 环境

从实际 Git 根目录 `wind farm RL` 工作。根项目支持普通安装 `python -m pip install .`；修改源码时使用 editable 安装 `python -m pip install -e .`。两种安装均提供 `wfrl` 模块和内置机型定义 `wfrl/turbines/*.yaml`、`*.yml`；直接构建的 wheel 及从 sdist 构建的 wheel 也包含这些机型资源，`load_turbine_spec("nrel5mw")` 从实际安装包读取定义。

[requirements.txt](../../requirements.txt) 提供简要安装提示与 Python 依赖。[pyproject.toml](../../pyproject.toml) 声明普通包的核心与功能分组。先安装 Miniforge（M 系列 Mac 选 **arm64**，Intel 选 **x86_64**），执行 `xcode-select --install` 并等待完成，重新打开终端。下载 WFCRL 基础包到下载目录，从 `main` 源码根目录执行下列命令。[Miniforge](https://conda-forge.org/download/) · [WFCRL 基础包](https://github.com/snode11/wind-farm-blender/releases/download/v0.5.1/wfcrl-dependency-0.5.1.tar.gz)

```bash
conda create -n wfrl-full -c conda-forge python=3.11 pip git openmpi "mpi4py>=3.1.5,<5" \
  openfast=3.5.3 "cmake<4" c-compiler cxx-compiler fortran-compiler ffmpeg
conda activate wfrl-full
python scripts/restore_wfcrl.py ~/Downloads/wfcrl-dependency-0.5.1.tar.gz
python -m pip install -r requirements.txt
python -m pip check
```

`main` 和 `v0.5.2.1` 的[恢复脚本](../../scripts/restore_wfcrl.py)校验公开 0.5.1 基础包与[随源码分发的补充包](../../dependencies/wfcrl-workspace-sources.tar.gz)，将两者还原为 `wfcrl-env/`。补充包提供实时风向、海上方向变换和 `compact24` 等研究入口所需的源码与模板。目标目录已存在时，同一条命令逐文件核对并列出缺失或内容不同的路径，保留本地修改、编译产物和其他额外文件。可用 `--destination /path/to/new-dir` 恢复独立副本。复现已发布的 0.5.1 时，从 `v0.5.1` 标签取得项目源码，在其根目录直接解压同版依赖包。公开附件见[交付说明](../PUBLICATION.md)。

pip 同时安装 WFCRL 与根项目的可编辑包。上述 Conda 命令安装 Python 3.11、OpenFAST **3.5.3**（含原生 `FAST.Farm`）、OpenMPI、编译工具及 FFmpeg。`cmake<4` 用于编译资源包中的控制器工程，编译和后端检查见下节。Blender 单独安装。[OpenFAST 官方安装说明](https://openfast.readthedocs.io/en/dev/source/install/)

数值组合使用 NumPy 1.26.4、FLORIS 3.5、Gymnasium 0.29.1、PettingZoo 1.24.3、SB3 2.3.2 和 OpenCV 4.11；同一环境只安装 `opencv-python`，不同时安装其他提供 `cv2` 的包。Intel macOS 的 PyTorch 固定为 2.2.2，Apple Silicon 使用 `torch>=2.2,<3`；Python、MPI、求解器和控制器须使用相同 CPU 架构，避免混用 Rosetta 与原生二进制。MPI 安装方式见 [mpi4py 官方说明](https://mpi4py.github.io/mpi4py/stable/html/install.html)。

本入口包含重建工具的通用依赖；`blade_recon/requirements.txt` 和 `blade_recon0.2/requirements.txt` 固定的是独立研究环境，不能叠加安装到本环境。完整环境不声明精确复现这些固定环境的测量结果，第三方研究模型源码、权重和输入仍按各自资源说明取得。按需安装时可选 `camera-video`、`nrel-reconstruction`、`tip-preview` 或 `train`。根项目的 `all` 与 `train` 当前声明相同的三个依赖，即 PyTorch、SB3 和 TensorBoard。

依赖角色：WFCRL 提供物理环境及 Gymnasium / PettingZoo 接口；SB3 提供 PPO；`wfrl/sb3_wrapper.py` 对齐单智能体接口，`wfrl/mappo_sb3.py` 包装参数共享 IPPO；`wfrl/mappo_central.py` 则实现集中式 MAPPO。共享参数和 `Dec_` 前缀不等于集中式 critic。

当前入口、模型与计数口径见[PPO/IPPO/MAPPO 配置](../training/MAPPO_SETUP.md)。训练脚本位于 `scripts/train/`，评估与分析脚本位于 `scripts/analysis/`。参数共享 IPPO 的训练入口固定启用进度条，运行前需另装 `tqdm` 和 `rich`。以下命令从仓库根目录执行。

```bash
# 执行会训练或求解并写入 results
python scripts/train/train_ppo.py --timesteps 100000
python scripts/train/train_mappo.py --timesteps 50000
python -m wfrl.mappo_central --timesteps 50000
tensorboard --logdir results/logs/ppo_wf
python scripts/analysis/eval_visualize_ppo.py
```

输出由 [wfrl/paths.py](../../wfrl/paths.py) 统一到 `results/checkpoints/`、`results/logs/`、`results/runs/` 和 `results/eval_outputs/`。正式 CLI 检查点拒绝覆盖已有路径，Studio 校验临时文件后原子替换指定路径。四个 SB3 入口（单智能体 PPO、参数共享 IPPO、多模态 IPPO 与 HornsRev2 PPO）均以各自的 `.manifest.json` 原子提交同代模型与归一化文件。复制时须保留清单及其引用的两个文件；加载时仅在清单不存在时使用固定名称配对。[检查点写入与产物选择](../training/MAPPO_SETUP.md#检查点写入与产物选择)

SB3 的 `--eval-only` 与 `--resume` 必须加载完整兼容的模型／归一化配对，缺项或不兼容时明确失败；[评估、续训和动作合同](../training/MAPPO_SETUP.md#评估续训与归一化)按实际训练路线使用。

## 3. FAST.Farm 动态后端与实时 Bridge

仓库已有 [FastFarmDriver](../../wfrl/fastfarm_driver.py)、[动态 MAPPO 训练](../../scripts/train/train_fastfarm.py)、[场景运行器](../../wfrl/scene/runtime.py)和 [Bridge 会话](../../wfrl/blender_bridge/backend_session.py)。

Bridge 的 Interactive 在 POSIX 平台通过 `IsolatedTrainer` 启动独立 worker，由 `wfrl/studio/trainer.py` 执行共享 actor、集中式 critic 的训练；Formal Training 委托独立命令行入口，SB3 PPO/IPPO 使用各自包装器。[算法与统计口径](../training/MAPPO_SETUP.md#interactive-的采样与更新)按实际入口区分。后端 Python 源码、公开扩展 ZIP 和本机已安装扩展分别识别，安装 Python 包不会替换 Blender 扩展。

完成上节安装后，激活 `wfrl-full`，在仓库根目录编译机组控制器 `DISCON` 与 supercontroller `SC_DLL`。每条命令成功后再继续：

```bash
wfrl_solver_root="$PWD/wfcrl-env/wfcrl/simulators/fastfarm"
cmake -S "$wfrl_solver_root/src/DISCON" -B "$wfrl_solver_root/src/DISCON/build-mac" \
  -DCMAKE_Fortran_COMPILER="$(command -v mpifort)"
cmake --build "$wfrl_solver_root/src/DISCON/build-mac"
cmake --install "$wfrl_solver_root/src/DISCON/build-mac"
cp "$wfrl_solver_root/servo_dll/DISCON.dll" "$wfrl_solver_root/servo_dll/DISCON_WT1.dll"
cmake -S "$wfrl_solver_root/src/SC_DLL" -B "$wfrl_solver_root/src/SC_DLL/build-mac" \
  -DCMAKE_Fortran_COMPILER="$(command -v mpifort)"
cmake --build "$wfrl_solver_root/src/SC_DLL/build-mac"
cmake --install "$wfrl_solver_root/src/SC_DLL/build-mac"
```

控制器使用 `.dll` 文件名，但在 macOS 上必须是本机架构的 Mach-O 动态库。Python、MPI、求解器与控制器使用同一架构和兼容的 MPI 运行时；不能使用 Windows 二进制。检查路径、文件类型，再运行短仿真：

```bash
export WFCRL_FASTFARM_EXECUTABLE="$CONDA_PREFIX/bin/FAST.Farm"
export WFCRL_OPENFAST_EXECUTABLE="$CONDA_PREFIX/bin/openfast"
file "$WFCRL_FASTFARM_EXECUTABLE" "$wfrl_solver_root/servo_dll/"{DISCON_WT1,SC_DLL}.dll
openfast -v
mpiexec -n 1 python scripts/experiments/smoke_fastfarm.py
```

M 系列 Mac 的文件类型应包含 `arm64`，Intel 为 `x86_64`。短仿真须正常退出、打印测量数据并出现 `SMOKE_OK`；这些命令是安装与检查入口，不代表目标机器已经通过验收。生成新来流还需可用的 TurbSim，Blender 5.2+ 及扩展按[安装说明](../blender/INSTALL.md)准备。手动视频监管要求 `os.waitid` / `os.WNOWAIT`；已检查的 macOS Python 3.11 环境不具备这些接口，不能据此环境声明该功能可用。

机组控制器 `wfcrl-env/wfcrl/simulators/fastfarm/src/DISCON/DISCON.F90` 的基线行为：未下发外部变桨指令时，集体变桨 PI 按 8 °/s 速率上限从上一指令推进，并限制在 0–90°；发电机转速达到额定，或原生桨距不小于 1° 时，转矩取恒功率段。下发外部变桨时，以外部指令与基线 PI 输出的较大值为目标，逐叶片指数滤波后输出桨距指令，转矩分段只按转速判定；下发外部转矩时以外部参考替代基线值，再执行共同的转矩上限和变化率限制。修改控制器源码后须在各平台重新编译 `DISCON_WT1.dll`。在本机 macOS arm64 单机算例的控制窗口中，8 m/s 为 9.04 rpm、0°、1.707 MW，12 m/s 为 12.10 rpm、约 3.0°、5.000 MW，28 m/s 为 12.10 rpm、约 25.9°、5.000 MW；这些是该平台的运行结果，不是其他平台的验收结论。

macOS 本机求解通过 [MPI 环境配置](../../wfrl/mpi_runtime.py) 默认使用 `OMPI_MCA_btl=self,tcp` 和 `OMPI_MCA_btl_tcp_if_include=lo0`，避免动态生成的求解器进程选择不可达的数据接口。Blender 启动器、隔离 worker、`FastFarmDriver` 和上面的冒烟入口共用此配置；直接脚本须在导入 `mpi4py` 或 `wfcrl` 前调用 `configure_local_mpi()`。已有 BTL、PML 和 TCP 接口包含／排除配置保持优先，Linux 与 Windows 不添加这些默认值。新建 MPI 作业会清除继承的作业身份，已在运行的 MPI rank 保留自身身份。此默认值适用于同一台 Mac，多主机运行须显式配置可达接口；它不设置 PRTE 的管理通信接口。修改配置后重新启动后端进程。

求解脚本可通过 `WFCRL_FASTFARM_EXECUTABLE`、`WFCRL_OPENFAST_EXECUTABLE`、`WFCRL_TURBSIM_EXECUTABLE` 或 `PATH` 定位二进制；Blender 启动器使用自身的 `--python`、`--mpi`、`--fastfarm` 参数或对应配置。机组控制器、supercontroller 路径由算例输入决定，必须分别核对。执行下列入口前，恢复选定场景需要的资源和模型权重，见[分发说明](../PUBLICATION.md)。解释器选择与生命周期的验证范围见[前端使用说明](../../前端readme.md)和[发布状态](../blender/发布状态与验证范围.md)。

当前 macOS Blender 启动器入口是：

```bash
# 后端/场景运行入口，与内置离线示例分开使用
scripts/blender/run_wfrl_macos.sh --help
```

它委托 `scripts/blender/wfrl_launcher.py launch`，使用实际配置的解释器和已安装扩展；修改仓库源码不会自动更新已安装扩展。`WFRL_LAUNCHER_PYTHON` 指定启动器 Python，`--python`／`WFRL_PYTHON` 指定 Bridge Python，两者均需项目核心依赖 psutil；可共同指向已安装项目依赖的环境。不能将“离线示例能播放”推定为 Bridge 或 FAST.Farm 环境可用。

当前工作区启动器保留虚拟环境解释器路径，使用所选后端 Python 解析 YAML 并统一后端预检与 MPI 配置判定。监管按 PID／创建时间和继承的运行标识覆盖本机后代，父进程退出不结束监管；身份不可读时保留 UNKNOWN 与两份恢复文件。Bridge 独立声明当前会话，界面换连接不改写启动器归属；`stop-session` 使用记录的固定端点并校验活进程身份。普通重连保留原身份，认领新后端须显式确认且不停止旧任务。连接恢复的 `state_revision` 语义需要匹配的前端与 Bridge；源码合同见[维护说明](../../blender_frontend/README.md#55-实时连接与控制生命周期)，公开源码与日常工作区构建的适用范围分别见[源码验证](../blender/发布状态与验证范围.md#源码软件合同与验证)和[日常安装身份](../../publication/daily-installation.json)。

### 正式训练保存与停止

正式 CLI 接收 SIGINT，或平台提供的 SIGBREAK 后，在下一个完整更新边界保存检查点再退出；`save_interval=0` 也保存。恢复先核对模型、统计、实验身份及 `training_progress` 与 `recovery`／`run` 的计数，不一致时在启动后端前拒绝。恢复另起物理回合，不恢复 FAST.Farm 任意时刻的内部状态，见[中断与恢复](../training/MAPPO_SETUP.md#正式-cli-的中断与恢复)。

Bridge 在 POSIX 上只向训练主进程发送协作式 SIGINT；超时后才终止所属进程树。停止后复核退出码，并分别报告 `STOPPED`、`FAILED` 和清理是否确认；强制退出不证明应用层已完成保存。未确认清理时不能启动下一任务，Driver 也不删除算例目录。Windows 的 CTRL_BREAK 失败与实机限制见[正式训练停止合同](../development/BlenderBridge协议.md#正式训练的停止与清理)。

底层 `max_steps` 包含 reset 所需的初始观测交换，warmup 从剩余控制交换中扣除，详见[Driver 预算](../training/MAPPO_SETUP.md#交换预算与结束)。超速监测事件不停止训练或改变动作／奖励，正式 CLI 采样不调用该监测；reward 的同一步归一化要求也有当前保留的功率窗口偏差，分别见[安全监测](../training/MAPPO_SETUP.md#安全监测的范围)与[奖励要求及实际状态](../training/MAPPO_SETUP.md#奖励归一化要求与实际状态)。

### Windows FAST.Farm 后端

Windows 路线尚未在实机上运行验证；以下为源码支持的配置要求。

- 正式进程使用新进程组与共享控制台发送 CTRL_BREAK。发送失败时直接进入终止流程，状态注明“应用层收尾未确认”；即使进程清理确认，任务结果仍保留 `FAILED`。替身信号用例不构成 Windows 实机验证。
- MPI：安装 Microsoft MPI 运行时与 SDK，在命令提示符中用官方启动器 `"C:\Program Files\Microsoft MPI\Bin\mpiexec.exe" -n 1 python ...` 启动。驱动检查 MPI 作业环境标记，Windows 下默认还检查已设置的 `MSMPI_BIN` 路径是否含 `Program Files`。
- 求解器：Windows 版 FAST.Farm 及其 Intel 运行时 DLL。`wfcrl` 优先使用 `WFCRL_FASTFARM_EXECUTABLE`，随后依次检查 Python 所在目录中的候选文件、相对工作目录的 `simulators/fastfarm/bin/FAST.Farm_x64_OMP_2023.exe`、Python 目录下的 `Library/bin/FAST.Farm.exe` 以及 `PATH`；该变量须在导入 `wfcrl` 前设置。
- 控制器：仓库与资源包不提供 Windows 版 `DISCON_WT1.dll`。在 Intel oneAPI 命令行中从 `wfcrl-env\wfcrl\simulators\fastfarm` 编译：

```bat
cmake -S src\DISCON -B src\DISCON\build-win -G "NMake Makefiles" -DCMAKE_BUILD_TYPE=Release -DCMAKE_Fortran_COMPILER=ifx -DCMAKE_POLICY_VERSION_MINIMUM=3.5 -DCMAKE_Fortran_FLAGS="/fpp /real-size:64 /libs:static"
cmake --build src\DISCON\build-win
copy /Y src\DISCON\build-win\DISCON.dll servo_dll\DISCON_WT1.dll
```

  `ifx` 的 CMake 编译器标识为 `IntelLLVM`，`CMakeLists.txt` 的 Intel 分支不会自动加参数，须如上显式传入；CMake 4 需要 `CMAKE_POLICY_VERSION_MINIMUM`。`dumpbin /dependents` 应只列出系统库。`SC_DLL.dll` 须为链接 MS-MPI 的 Windows x64 版本。
- 检查：用官方 `mpiexec` 运行 `scripts/experiments/smoke_fastfarm.py`，再按上文单机风速核对转速、桨距与功率。

## 4. 兼容配置与输入约束

命令中的仓库路径、conda 解释器与 MPI 路径须指向实际机器配置。遇到 `UnicodeDecodeError 'gbk'` 时，须检查实际进程退出码和日志，不能仅凭错误文本判断任务成功。

稳态 FLORIS 返回当前来流与偏航的稳态解，没有动态尾流传播过程；动态 FAST.Farm 按输入与物理模型推进时序，湍流是否存在及其幅度取决于实际来流配置。示意性的“第 10 步到第 40 步风速变化”不构成保留运行数据，换种子也不能保证轨迹几乎相同。

训练测量与限制见[尾流控制研究](../training/WAKE_STEERING_BREAKTHROUGH.md)，长期原型见工业 AGI Prototype [计划](../proposal/platform/工业AGI_4D世界模型_可实现性审计与Prototype计划.md)。
