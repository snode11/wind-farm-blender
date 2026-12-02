# 离线激光净空数据生产

## 当前双束数据与可携带包

NREL / WFRL 公开扩展与开发机日常安装的版本、载荷及检查范围见[发布状态](../../docs/blender/发布状态与验证范围.md)。项目源码入口为 `main`。GW184 **0.4.0** 是独立刚性三相机与合成缺陷场景，不运行本页雷达后处理。

日常观看使用 **MAPPO → 净空 → 双束净空 / S1**，或显式选择 **TLS 候选 / S1**，无需重新后处理或求解。两种结果共享原 40 Hz 源，默认方法为 `hub-axis.v1`。

- `postprocess_dual_beam.py --source <完整v3源包> --calibration configs/lidar/dual-beam-inner-manual-contract.json --output <新目录>` 按全部保存网格计算内侧安装的 S1 命中及 S2/S3 同刻同叶片重建。省略 `--source` 时使用内置 MAPPO 源包，省略 `--calibration` 时使用诊断标定 `dual-beam-diagnostic.json`。
- `package_dual_beam.py --package <双束结果目录> --output <新目录>`：生成可携带目录，包含全部源数据的 `source/`，并重新校验。两个输出都使用新目录，保留原始运行和既有结果。
- `audit_dual_beam_accuracy.py --package <双束包> --output <新目录>` 按机组及全场分别报告有效配对数、可评分数和缺少独立净空真值的原因。端点扰动可保留估计，缺真值时其误差为 `null`。抽稀延迟字段 `maximum_extra_delay_relative_to_source_s` 的基准是报告中的实际 `source_fps`。
- `python scripts/lidar/audit_measurement_window.py <源包> <输出目录>` 比较清单中的测量窗（缺省 ±3°）与 ±15° 扩展窗。ElastoDyn v2 从原算例读取经摘要核对的初始 VTP，以叶尖截面质心评分。BeamDyn v3 使用包内零载表面，以叶尖轮廓到同高度运动塔壁的最近距离评分。共同样本核对后保留源记录，质心净空单列为 `center_truth_m`。`window-summary.json` 和 `window-rows.json` 分别保存统计与逐行结果。

TLS 候选使用显式 `postprocess_dual_beam.py --method hub-tls.v1`；未覆盖方法时保留标定中声明的方法，历史标定缺省仍用 `hub-axis.v1`。每个新结果保存实际生效配置和独立版本；旧法继续作为默认。`compare_dual_beam_methods.py` 重算公共/自身有效集合、全固定窗口覆盖与经过最低净空；`verify_dual_beam_isolation.py` 检查全网格真值删除/污染和独立 eigh 求解；`stress_dual_beam_pointing.py` 在固定窗口内改变指向后重新射线求交。开发压力结果与名义回放单列，仍为 `PENDING_ACCEPTANCE`。实施结果、证据与复算命令见TLS [候选研究说明](../../docs/lidar/双束TLS候选实施与验证总报告.md)。

残差与来源诊断使用 `diagnose_dual_beam_tls_residuals.py --package <TLS包> --baseline <旧法包> --output <新目录>`，对全部有效对进行评分后的方向/长度反事实分解、真实首交拓扑及表面偏移诊断，真值仅限诊断。`audit_dual_beam_observability.py --source <v3源包> --calibration <标定> --output <新目录>` 仅读取独立零载参考和固定标量，执行预声明解析 TEST 形状的首交/Jacobian/零空间探针，未验证形状先验时认证输出为 UNKNOWN。[残差与来源研究说明](../../docs/lidar/双束TLS候选实施与验证总报告.md)

`verify_dual_beam_source_provenance.py --source <v3源包> --output <新目录>` 支持 FAST.Farm 风场包和独立 OpenFAST 单机验证包。风场包使用各机组的 `Case.T*.out`、风场和控制器输入。单机验证包使用 `FFTest_WT1.out`、运行输入清单、零载参考及原始和 XZ 表面摘要。未留存的原始文件列入证据缺口，保留文件的摘要不符时报完整性失败。仅供接口探测的包或未知运行类型返回 `UNSUPPORTED_SOURCE`。`--provenance-root` 可指定保留原相对路径的证据根目录。

父进程取消时，runner 在 `finally` 中对本次创建的子进程有界 terminate/wait，必要时 kill/wait；`KeyboardInterrupt` 继续传播，状态记为 `CANCELLED`。`cleanup_confirmed` 与退出码单独记录清理确认，未确认时保留 PID 和错误，配置标为 `*_CLEANUP_UNCONFIRMED`。该清理不操作无关进程。

独立求解入口 `run_dual_beam_validation.py --output <新目录> --reference <独立零载参考>` **启动独立单机 OpenFAST 求解**，复制完整输入并保留动态 VTP 的无损 XZ、原字节哈希、退出状态和共享数据预算。在仓库根目录执行 `python -m scripts.lidar.export_dual_beam_validation_source <run> <reference> <新源目录> --start <s> --end <s>`，从完整原始时钟、零载参考和 40/80 Hz VTP 导出源几何。表面/支撑接口容差为 2 mm，结构分量容差为 5 mm。塔顶三个平移通道逐轴按 `(m)` 或 `(mm)` 换算后比较。任一轴缺测时，接口审计记录缺失通道、零个三维比较和空最大误差，状态为部分核验。

`compare_dual_beam_time_refinement.py` 核对两次运行的 DT、DT_Out、VTK_fps 及其余冻结输入。粗细层的同一方法必须使用相同标定、重建参数、评分窗与真值定义。报告分别保留共同保存时刻、细网格新增时刻、未知与经过最低值。两级敏感性只用于研究诊断。公开安装包内置原开发片段的旧法和 TLS 结果。12 m/s、9 rpm 工程工况的留存来源和复算入口见[独立验证研究说明](../../docs/lidar/双束TLS候选实施与验证总报告.md)。

当前布局为 S1/S2/S3 = 10°/12°/14°；S1 报警独立于双束有效性，旧 B2 回放仍可使用。40 Hz 保存记录不能替代设备原始采样或现场延迟验证。同一开发片段 400 对的旧法 / TLS MAE 分别为 4.268685 / 0.776096 m，两种方法仍为 REVIEW_ONLY / PENDING_ACCEPTANCE。[格式合同](../../wfrl/lidar/REPLAY_FORMAT.md#dual-beam-review-v1)和[发布范围](../../docs/blender/发布状态与验证范围.md)分别说明数据与交付状态。

原 0.3.12 ZIP 的记录检查为：T1/T2/T3 的 33/33/28 次完整过叶均有 S2/S3 同刻同叶片有效配对，共 94/94 次、400 个有效采样，每次至少连续 3 个保存采样点。这是保存网格的窗口统计，不能理解为每帧持续触发或禁止 S1 命中。S1 有效叶片命中独立报警；该覆盖统计不是现场漏报率。

## 塔架运行与预弯包审计

- 在仓库根目录执行 `python -m scripts.lidar.validate_farm_run <探针JSON> <求解日志> <新报告>`。按源输出速率逐点核对 117–177 s 的三机时钟、转速和各叶片实际桨距，区间结果保存在 `physical_interval_audit`。完成状态还需完整的连续三机控制记录。物理或控制审计失败时写出诊断报告并报错，保留原探针状态和记录。`--legacy-yaw-radians` 的换算结果另存于 `corrected_records`。
- `python -m scripts.lidar.audit_tower_run <柔性塔探针JSON> <求解日志> <报告>` 核对同一区间的完整源时钟、控制记录、塔架自由度、三轴塔顶位移及各叶片实际桨距。`tower_checks` 按机组列出实际输出速率、样本数、塔顶位移范围和转速范围。
- `compare_tower_numerics.py baseline half quarter tower40 --output <报告>` 检查四个独立运行的原始输入。前三个运行必须使用 20 个塔节点和 DT、DT/2、DT/4，最后一个使用 40 个塔节点和基准 DT。报告的 `roles` 保留各角色的实际设置、输入与输出身份。
- `package_prebend_probe.py` 将单机探针封装为 v3。缺少无效光束原因的探针须能以保存几何重建相符的首交，输出目录在正式读包检查通过后生效。`validate_tower_package.py` 用对应模型的根部框架和零载叶尖检查保存的 T1 结构位移。
- `audit_prebend_package.py` 和 `audit_scan_candidate.py` 接受 `--budget <JSON文件>`，省略时读取源包清单绑定的 `measurement-acceptance.json`。预算对象可直接放在 JSON 顶层或 `budget` 内，必须包含非负有限的 `E95_m`、`Emax_m` 和取值为 0–1 的 `Vmin_sample_fraction`、`Vmin_passage_fraction`。报告在 `provenance.json` 记录实际预算、路径、选择方式与 SHA-256。

## 历史 normal/close 生产流程

以下流程适用于 `results/lidar/packages/normal-v1.1` 与 `close-v1.1` 的本地 FAST.Farm 结果包。两者来自 36 秒真实求解的 18–36 秒窗口。`report.md` 给出逐束误差、手册定义、求交与真值参考点，以及解析和独立时空细化的全部实数。

示例使用本机 `wfrl-mac` 环境的 Python 和 FAST.Farm。求解器按 `--executable`、环境变量 `WFCRL_FASTFARM_EXECUTABLE`、`PATH` 中的 `FAST.Farm` 依次选取。后处理需要 NumPy，`OPENBLAS_NUM_THREADS=1` 限制小矩阵计算的线程数。保存工况规定转速 9 rpm、变桨 0° 并关闭 ServoDyn，无需策略 checkpoint。

在仓库根目录执行以下命令。示例用新运行名保护已交付数据；正常工况用 8 m/s，较小净空工况用 12 m/s，其他配置一致。`--source-case` 可显式指定完整原始算例目录；默认来源见 `run_physics.py`，当前是保留的 NREL 5MW 历史算例。源目录不会修改。示例命令运行后会在 `results/lidar/raw/` 下生成新运行目录，在 `results/lidar/packages/` 下生成新结果包，这些产物不随仓库分发。

```sh
export OPENBLAS_NUM_THREADS=1
export WFCRL_FASTFARM_EXECUTABLE=/opt/anaconda3/envs/wfrl-mac/bin/FAST.Farm
/opt/anaconda3/envs/wfrl-mac/bin/python scripts/lidar/run_physics.py --name normal-new --wind 8 --fps 80
/opt/anaconda3/envs/wfrl-mac/bin/python scripts/lidar/run_physics.py --name normal-new-spatial --wind 8 --fps 80 --refine
/opt/anaconda3/envs/wfrl-mac/bin/python scripts/lidar/run_physics.py --name normal-new-temporal --wind 8 --fps 160 --dt 0.003125 --refine

/opt/anaconda3/envs/wfrl-mac/bin/python scripts/lidar/process_physics.py results/lidar/raw/normal-new
/opt/anaconda3/envs/wfrl-mac/bin/python scripts/lidar/process_physics.py results/lidar/raw/normal-new-spatial --evaluation-only
/opt/anaconda3/envs/wfrl-mac/bin/python scripts/lidar/process_physics.py results/lidar/raw/normal-new-temporal --evaluation-only

/opt/anaconda3/envs/wfrl-mac/bin/python scripts/lidar/validate_physics.py results/lidar/raw/normal-new results/lidar/raw/normal-new-spatial results/lidar/raw/normal-new-temporal evidence/lidar-implementation/validation-normal-new.json
/opt/anaconda3/envs/wfrl-mac/bin/python scripts/lidar/publish_physics.py normal-new normal evidence/lidar-implementation/validation-normal-new.json --destination results/lidar/packages/normal-new
```

较小净空重复该链路，把名称换为 `close-new`、风速换为 `12`、publish 第二参数换为 `close`。正常/较小工况依据先定的风速选取，不按照误差挑片段。每个工况先运行 19 个展向节点、原 DT，再运行 37 节点保持原 DT，最后保持 37 节点将积分时间步与输出时间步减半。这样分别检查空间差异与时间差异。完整 80/160 Hz 掠塔网格均包含漏测；没有只对旧网格有效命中配对。

`--evaluation-only` 只用于细化对照，仍计算固定掠塔区中每个预期样本的真值、三束首交与估计，并保留完整运动时钟。此模式跳过所有叶片碰撞证书计算，明确输出 `collision_excluded: null`；不能用这种结果发布客户包。正式基础包处理必须不带此参数，它对每个保存时刻三片叶片执行保守分离检查。

保护与证据规则：

- 使用新目录生成发布包。发布器从基础、空间细化和时间细化三次运行的原始 ASCII 与 VTP 复算两组几何差值，逐项核对空间、时间及汇总误差后才写入 `READY`。
- 算例准备成功后，`exit_status.json` 记录求解器退出码或启动错误。处理器逐行检查四位小数 ASCII 时钟（允许打印误差 0.000051 秒），并按三片叶片各自的数字 VTP 帧号核对完整集合。缺帧、重号或多帧均中止该次处理。时间细化要求积分步长和输出周期同时减半，配对使用共同保存时刻。
- VTP 原生表面来自 AeroDyn 节点位置、截面姿态和翼型坐标。原始完整表面大约每个基础工况 9 GB，37 节点/160 Hz 工况约 36 GB；原始输出存档与演示包分开，前端只读取小型 JSON 包。
- 坐标为 FAST 全局 x 下风、y 横风、z 向上。雷达 `[-2,0,87.6] m`；B1/B2/B3 相对垂直向下向负 x 偏转 `6.45/8.5/10.54°`。`Y_lidar=2 m` 对应手册图 2-5 主轴方向偏距；固定 `R_TIP=2.67 m`，不读取实时真值修正估计。
- 叶尖参考点是最外 AeroDyn 翼型截面周界坐标均值。塔为刚性圆锥，半径从塔底 3 m 线性降至 87.6 m 高处 1.935 m。该参考点的同高度塔壁距离不是整片叶片的全局最小碰撞距离。
- 正式包碰撞证书覆盖每个保存的 80 Hz 状态，不是连续时域无碰撞证明。细化数值是有限两级差异，不是严格误差上界；没有约定现场精度或算法验收容差。
- `validation.json` 的 full-grid sampling 条目保留新增采样点改变误差极值的证据；不得只引用小的匹配时间差异就声称所有误差收敛。

手册依据：MolasCL V3.0 第 3.5.3 节、图 3-26（印刷页 33 / PDF 页 34）；角度与塔筒半径定义见图 2-5（印刷页 8 / PDF 页 9）。原手册正文用 `X_lidar`、净空公式用 `Y_lidar`，这里明确映射为向叶轮方向的主轴水平安装偏距。雷达不模拟现场回波处理、硬件噪声或厂家专有融合。

官方原生表面依据：[OpenFAST visualization surface definitions, Table 4](https://openfast.readthedocs.io/en/dev/_downloads/5f2ddf006568adc9b88d8118dc3f1732/FAST8_README.pdf)。


## 数值比较证据合同

新生成结果采用 `numerical-comparison-v2` 证据合同：包内保存数值比较证据，发布前检查解析结果、空间/时间运行链、物理配置、退出状态及完整采样网格，缺少内容不能标记 READY。`READY` 表示包完成且通过该合同检查；精度状态仍是未约定容差，不能解释为现场精度或数值收敛达标。旧版包保留供追溯和兼容读取。

发布窗口及采样率来自运行配置，时长必须大于18秒启动剔除段。独立 normal/close 的专用启动入口使用[交付清单](../../dist/lidar-delivery.json)，说明见[独立净空演示数据](../../dist/README-lidar.md)。清单与两包均为正式运行输入。已有包可离线读取。重新发布须能读取上述三次运行的原始几何、输出、逐样本测量及验证证据。当前下载与运行范围见[发布状态](../../docs/blender/发布状态与验证范围.md)。


上述手册引用对应《MolasCL 激光净空监测雷达使用手册 V3.0》，SHA-256 为 `1a126ba6420f47136b17986064908215d6b0d7e0d574ff56247c1255b07a0363`。
