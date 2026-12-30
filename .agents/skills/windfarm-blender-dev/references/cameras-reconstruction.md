# 相机、资源与重建

用于 Down、机舱相机、C1/C2/C3、预览与采集、T1 Down 合成画面、资源释放、重建求解与纹理及合成缺陷任务。模块路径以 `blender_frontend/wfrl_blender/` 为基准，“仓库”路径从 Git 根目录解析。

## 模块与合同入口

| 功能 | 主要模块／仓库入口 | 专题 |
| --- | --- | --- |
| 重建对照与纹理 | `split_reconstruction*.py`、`split_turbine_context.py`、`blade_recon_*.py` | [操作说明](../../../../前端readme.md)、[Blade Recon](../../../../docs/blender/BladeRecon可视化使用说明.md) |
| Down、机舱与三相机 | `cameras.py`、`nacelle_camera.py`、`stacked_camera_rig.py`、`custom_camera*.py` | [Down](../../../../docs/blender/T1Down机舱下视.md)、[机舱](../../../../docs/blender/NREL机舱相机.md)、[三相机](../../../../docs/blender/T1三相机使用说明.md) |
| 手动 Down／侧视机位、标注与外形 | `manual_down_cameras.py`；入口 `manual_down.py`；`manual_down_ui.py` 只切换调用视口，运动与导出由对应模块管理 | [Down 实现结构](../../../../blender_frontend/README.md#手动-down-相机与导出)、[视频作业](video-jobs.md#手动-down-视频) |
| T1 Down 合成画面 | `down_synth/` | [实现结构](../../../../blender_frontend/README.md#t1-down-合成画面)、[操作](../../../../docs/blender/T1Down机舱下视.md#独立-down-仿真画面) |
| 重建求解与内置资源 | 仓库 `blade_recon/`、`scripts/reconstruction/`；资源 `assets/blade_recon_mappo_tex/`、`assets/examples/mappo_reconstruction_split.blend` | [求解器用法](../../../../blade_recon/README.md)、[算法与内置资源](../../../../docs/development/叶片三维重建算法.md) |
| 缺陷编辑与分析 | `nrel_defects/`、`repair_marks.py` | [NREL 缺陷编辑器](../../../../docs/blender/NREL缺陷编辑器.md) |

## 光学、预览与资源生命周期

- Down 随各自机舱／塔顶运动，不随叶轮或锁定世界重力；手动 Down 以条目 `yaw_object` 为父级，俯仰取相机属性 `wfrl_down_pitch_deg`（按手动叶片外形设定），回放 Down 无此属性时用 `DOWN_PITCH_DEG`。
- Down、独立机舱相机与 C1/C2/C3 分别维护光学和复位规则；三相机按真实槽位路由、共用时钟，支架端贴合，不追踪叶片或强制三等分。
- `custom_camera_geometry.validate_research_position()` 无法从安装表面取得有限最近距离时报告“安装校验失败”；研发确认不绕过空几何检查，失败保留相机及布局。
- 观察视口关闭画幅外遮罩和额外画幅边界；文件加载、扩展注册及切换视图均不得重新启用。相机真实 FOV、内参与导出画幅分别保留。
- 相机编辑预览的播放画质与 HUD 读取 `playback.is_playing(context.scene)`，不借另一场景的播放状态。
- 宽／高画幅预览按与正式分辨率相同的整数舍入保证短边至少 16 像素，仍受 GPU 上限约束；不裁画幅，不改 FOV、正式采集分辨率或原画质。
- 替换相机须事务重绑场景、局部视口与退出快照，保留忙时保护、撤销及失败回滚；复位保留时刻、播放和自由视图。
- 原生观察代理通过约束跟随姿态；姿态、输出尺寸和记录焦距不触发代理重建或取景复位。来源、FOV、裁剪距离和场景画幅比例变化重新校准代理，保持相机／自由视角模式；会话释放后停止巡检，资源清理失败仍保留重试。
- 相机 Object 的外部 Scene 直接引用、对象成员与外部／无归属局部视口在发布前拒绝；独立 Object 可共享 Camera DATA，保留其名称与参数。
- 预览失效回调须跨文件加载保留、重载不重复、卸载无残留。
- 保存写真实槽位与原画质，保留局部镜头，失败也恢复观察状态；采集中异常或原生修改须中断并保留用户修改。 工作区采集逐组追加 `frames.jsonl`，活动清单按稀疏进度检查点写入，终态保存准确组数。
- 相机抓帧结束先恢复可恢复的场景状态、释放GPU目标与UI计时器；PNG线程未退出时保持 `FINALIZING` 和占用。线程实际退出后才写最终清单、准确组数并发布仍匹配会话的界面结果；done事件不代替线程退出，不提供跨进程续采集。
- 关闭只释放自有资源，容忍删除的 RNA，失败可重试；保护共享、fake-user、shape-key 及无关数据。

## 外形、重建与合成缺陷

- rootkink 为合成展示外形，沿用 NREL 运动、载荷与测量；切换结束冲突会话，网格与共享引用共同提交或回滚。
- 重建右侧只有叶片是估计，塔筒、机舱和轮毂是共享仿真结构，随源姿态更新并核验绑定。
- 前端只提供完整风机几何／同源纹理；同源纹理绑定 manifest、模型、摘要与保存样本时钟。独立算法研究数据和显式脚本不作为日常界面入口。
- 播放、切模式及恢复保留手动视角，增强不生成未观测细节或检测结果。窗口或侧栏尺寸变化引起的自动取景在播放期间暂缓，暂停后按最后布局执行一次；显式取景照常执行（`test_split_reconstruction.py`）。
- 便携场景保留 packed 图片、无 linked libraries，以 `__WFRL_BUNDLED_MAPPO__` 和 manifest SHA-256 识别内置源；只恢复同哈希包，不匹配清空报错，不任意回退或使用不支持的 `//` 路径。
- 缺陷是 `physics_coupled=False` 的 NREL 合成几何，不直接套用 GW184；预览不写提交配置，删除辅助轮廓不删缺陷。
- G 分析冻结完整三相机配置，变更后重新冻结。
- 保留完整画幅与真实遮挡；入框、射线可见、全周期无遮挡、图像检测、拼接及实体标定分别判断。

[动态研究查看器](../../../../wfrl/nrel_reconstruction/README.md)可能使用冻结源码，不随工作区修改更新；[GW184](../../../../projects/gw184-single/README.md)使用独立模型与配置，不混用 NREL 身份。

## T1 Down 合成画面

- `down_synth/` 是独立的二维合成场景，不使用风机几何、回放运动或物理结果，与回放 Down、手动 Down 分别维护。
- 渲染与标注共用 `geometry.exposure_outline()` 的轮廓。修改快门、卷帘、摆动或爬升时，同时核对画面与 `tip_px`、`blade_bbox_px`。
- 结构不符的旧场景保留原样，只有显式重建才替换。Look 与 Lights 参数写入本场景材质实际绑定的节点组，共用同一节点组的场景会同时改变。
- 导出以备份和回滚发布媒体与 JSON。PNG 帧号与标注不一致，或同名 JSON 属于另一种输出格式时拒绝发布，保留原文件。
- 录制状态按 `Scene.session_uid` 归属，场景改名不影响快照。标注在渲染第一帧前逐帧生成并流式写入临时目录，标注错误时不渲染。
- 成像默认值是待现场影像或相机规格核对的假设，见[实现结构](../../../../blender_frontend/README.md#t1-down-合成画面)。

## 重建求解与内置资源

扩展读取已保存的重建，不含求解器。MAPPO 求解驱动要求完整的 601 帧，标定相机按 `T1Down、NacelleT1` 或 `T1Down、NacelleT1、RoofUp` 排列。静态遮挡配置必须列出前两路，三相机采集省略 `RoofUp` 时该路无静态遮挡。掩码脚本要求 960×540 RGB 和尚不存在的 `input/masks`。下视和机舱相机用时间中位背景与颜色筛选，屋顶相机用蓝红通道差筛选。三路均按面积过滤，再按膨胀后的八连通组保留原始触边叶片及相连碎片。

解析截面的桨距轴和叶根外形与封装设计不同。三相机建议使用 `--design-sections` 和 `--drop-covered-contours`。两项默认关闭。前者将固定截面作为 `healthy_template` 写入输入包，后者按每次求解的初值固定模型到图像的轮廓权重。跟踪预算 `--tracking-max-nfev` 默认 240。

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

`blade_recon_data.py` 和 `blade_recon_template.py` 校验内嵌设计、尺寸和哈希，按随桨距转动的预弯恢复网格和轴线。真值和相机附带的机型须连同模板一致。同源分屏载入及重开时核对 `radii_m`、`perimeter_m` 和 `tau_le`。设计截面只接受匹配图集，独立 RGB 证据和解析截面贴图不能与之混用。宿主验证见 `test_blade_recon_template.py`、`test_blade_recon_data.py` 和 `test_blade_recon_texture_data.py`。

工作区内置 MAPPO 同源纹理使用三相机与固定设计截面。采集时逐帧隐藏 `WFRL.Deflection.T1.*` 和雷达光束并核对 `hide_render`，记录实际来源文件摘要。示例来源为 `outputs/mappo-bundled-20261228-a01/solve/`。独立求解不会自动更新内置样本、图集和示例场景。

1. 按上方三相机命令求解。求解目录须含 `REPORT.md`、`input/`、`reconstruction/`。保留 `template.json`、`annotations.json` 和原始 RGB、遮罩，核对机舱遮挡区没有正权重插值取样。
2. `scripts/reconstruction/prepare_mappo_same_source_texture.py --source <求解目录> --output <新目录>` 生成同源图集，并写入 `--asset` 指向的资源目录，默认为正式资源。目标中已有内容不同的文件时会拒绝发布，因此先用新的 `--asset` 目录生成，核对后再替换正式资源。
3. 在 Blender 后台打开示例场景，以 `scripts/reconstruction/update_split_reconstruction_scene.py -- --recon <recon.json> --output <新场景>` 写出新场景，核对后替换示例。该脚本要求重建摘要与第 2 步更新的 manifest 一致。
4. 更新脚本默认来源及原生测试中固定的来源目录和几何摘要，再构建扩展。`scripts/blender/build_extension.py` 核对 manifest、模型等价性及采集来源，不匹配时拒绝构建。

- 默认输入和求解记录在本机 `outputs/`，不全部随 Git 提供，缺失时如实报告，不用其他采集代替。
- `model_compatibility.json` 记录全部状态的实际比较结果。解析模型要求逐位一致。设计截面需要调用扩展的 `DesignRotor`，半径、截面、弦长、扭角、面和 float32 逐面角 UV 逐位一致，顶点与轴线最大分量差各不超过 1e-9 m。打包按重建中的 `healthy_template` 选择规则，不覆盖 `_vendor`。
- 误差与仿真参考比较得出。参与过设计选择的数据属于开发证据，`geometry_precision_status` 保持 `NOT_ACCEPTED`。
- 已保存的 `.blend` 保留自身几何，更新扩展不会改写。

## 可观察的验收

涉及取景、绑定或运动的修改，按相关用例选择多个关键姿态，记录场景／对象／相机槽位、时刻、FOV、画幅和观察结果，配合结构化状态与所需视觉证据。后台投影与几何检查、可见窗口、GPU 原图采集分别验证；发现显示或遮挡问题时保留输入及实际失败，不依据截图推定实体标定或图像识别效果。

## 按行为选检查

宿主文件位于 `blender_frontend/tests/`，原生脚本位于 `blender_frontend/tests/blender/`；标为“仓库”的路径从 Git 根目录解析。表格用于按行为定位；脚本模式、输入、输出、超时及完成条件以[验证入口](verification.md)和脚本本身为准。

| 范围 | 宿主入口 | 原生入口 |
| --- | --- | --- |
| 重建、纹理与共享结构 | `test_split_reconstruction.py`、`test_split_mappo_texture.py`、`test_mappo_texture_package.py` | 后台 `split_turbine_context_regression.py`；窗口 `reconstruction_workflow_window.py`。 |
| T1 Down 合成画面 | `test_down_synth_*.py` | 后台 `down_synth_regression.py`、`down_synth_ui_regression.py`、`down_synth_look_regression.py`、`down_synth_light_regression.py`、`down_synth_weather_regression.py`、`down_synth_shutter_regression.py`，按受影响的合同选择。 |
| 重建求解与内置资源 | 仓库 `blade_recon/tests/`（需 OpenCV）、`tests/test_cy_mappo_texture_integrity.py`、`tests/test_update_split_reconstruction_scene.py` | 后台 `mappo_same_source_texture_regression.py`、`split_turbine_context_regression.py`；不证明几何精度或窗口显示。 |
| 相机预览与宽／高画幅 | `test_camera_projection.py`、`test_custom_camera_preview.py` | 宿主检查场景播放归属、短边下限及 GPU 舍入边界；后台 `live_contracts_regression.py` 核对预览尺寸、FOV 与正式输出保持，不测 GPU 像素或 FPS。 |
| 机舱相机与 Down | `test_camera_projection.py`、`test_nacelle_visibility.py` | 后台 `nacelle_camera_intrinsics_regression.py`、`farm_down_mount_regression.py`、`t1_down_mount_regression.py`、`nacelle_camera_regression.py`；仓库 `scripts/blender/check_nrel_nacelle_camera.py` 做投影、射线与渲染检查。 |
| 三相机布局与绑定 | `test_stacked_camera_rig.py`、`test_custom_cameras.py`、`test_custom_camera_v3.py` | 后台 `three_camera_default_regression.py`、`custom_camera_edit_binding_regression.py`；按钮交互另验。 |
| 相机窗口、释放与采集 | `test_native_camera_lifecycle.py`、`test_custom_camera_retirement.py`、`test_custom_camera_capture.py` | 后台 `custom_camera_retirement_regression.py`、`custom_camera_capture_regression.py`；窗口 `native_camera_enabled_regression.py`、`frontend_layout_regression.py`、`custom_camera_capture_window.py`、`native_camera_save_regression.py`。 |
| 非手动 FarmFlex 序列事务 | `test_custom_camera_capture.py` | 后台 `farm_capture_transaction_regression.py` 使用真实 Scene／Window／ViewLayer 与回放、图像、播放适配器检查上下文、时间映射、清单和恢复保护，不证明 GPU 像素或原生播放。 |
| 同源纹理失败资源归属 | `test_split_mappo_texture.py`、`test_split_reconstruction_ui.py` | 后台 `split_mappo_texture_rollback_regression.py` 检查分配与激活失败、共享／用户保留资源、Scene 生命周期及完整样本重试；不证明渲染像素或性能。 |
| 原生观察代理与姿态 | `test_native_camera_lifecycle.py` | 后台 `native_camera_proxy_regression.py` 使用真实相机和约束、视口适配器核对身份、姿态、光学失效和释放；窗口 `native_camera_proxy_window.py` 核对定时更新、取景、光学变化、短播放与清理重试。两者支持模块及精确目录校验，均不证明完整片段 FPS。 |
| 相机加载与场景共享 | `test_custom_camera_retirement.py`、`test_custom_camera_preview.py` | 后台 `custom_camera_load_invalidation_regression.py` 检查真实文件加载、通知、几何指纹与适配渲染请求；`custom_camera_shared_object_regression.py` 检查跨场景 Object 拒绝及独立 Object 共享 Camera DATA。两者只接受新输出目录，不验证 GPU 像素或窗口操作。 |
| 缺陷编辑与播放 | `test_nrel_defects.py`、`test_nrel_editor_playback.py` | 后台 `nrel_editor_resource_regression.py`、`nrel_defect_editor_regression.py`；窗口 `nrel_defect_window_regression.py`、`nrel_editor_playback_regression.py`。 |
