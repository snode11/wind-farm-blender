# NREL 5MW / WFRL Blender 前端实现与维护

发布版本为 **0.5.2.5**（GitHub 标签 `v0.5.2.5`，Blender manifest 为 `0.5.2+5`）。安装与公开载荷身份以 `publication/daily-installation.json` 和发布交付记录为准。

用户操作见[前端说明](../前端readme.md)，当前交付和验证见[发布状态](../docs/blender/发布状态与验证范围.md)，待实施要求见[前端更新计划](../前端更新计划.md)。扩展声明的最低版本为 Blender 5.2.0。在 macOS 上，**5.2.1 LTS** 已通过 ZIP 安装和指定后台检查。**5.3.1** 已通过源码后台检查，尚未验证 ZIP 安装和可见窗口。

## 运行来源与能力范围

| 对象 | 身份与范围 |
| --- | --- |
| 公开安装包 | [NREL 0.5.2.5](https://github.com/snode11/wind-farm-blender/releases/tag/v0.5.2.5)；载荷见[交付身份](../publication/blender-0.5.2.5.json)；WFRL 主入口、录制安全收尾、视口隔离、可取消后台 PNG 渲染、叶片外形选择、T1/T2/T3 Down 及独立风机手动控制、姿态预设、相对微调、三机概览、姿态 JSON、完整风机几何／同源纹理切换、三机柔性回放、默认三相机复位、六类合成缺陷，以及相机清理、稳定刷新、采集与播放保护。 |
| 本地工作区 | manifest **0.5.2+5**，按实际检出提交和改动识别。扩展包含 X100 工程检测、安装报告导入及叶片估计，以及限速变桨、单路／三路 Down 视频、示意性叶片摆动与塔架运动和现场视频分屏。配套源码提供离线雷达研究工具、Bridge、训练与启动器。 |
| 项目源码 | [`main`](https://github.com/snode11/wind-farm-blender/tree/main)；包含当前实现、测试与研究工具。公开扩展的匹配源码使用 `v0.5.2.5` 标签；当前分支、公开 ZIP 和日常安装分别识别。 |
| 本地日常安装 | `bl_ext.user_default.wfrl_blender` 从开发机的用户扩展目录加载。文件核对、新进程模块来源、持久启用及配置保留见[身份摘要](../README.md#当前身份与安装来源)和[安装核对](../publication/daily-installation.json)。 |
| GW184 | [0.4.0 独立运行包](../docs/blender/GW184三相机与缺陷编辑器.md)；184 m 尺寸合成刚性模型、固定三相机和六类缺陷。模型与配置不能直接替代 NREL。 |

日常安装使用 [0.5.2.5 发布 ZIP](../publication/blender-0.5.2.5.json)，验证范围见[发布验证记录](../publication/blender-0.5.2.5/verification.json)。[安装核对](../publication/daily-installation.json)覆盖安装清单、新进程模块来源、四个面板和用户配置。在日常配置副本中安装 ZIP 后，X100 仿真记录保护、MAPPO 同源纹理回放与保存重开、分屏整机参考和中英文风场加载均通过后台检查。可见窗口、GPU 绘制、实体输入、性能和科学精度未验证。

公开包 SHA-256 和匹配验证见[发布状态](../docs/blender/发布状态与验证范围.md)。工作区源码、构建 ZIP、已安装扩展与公开附件按安装记录核对，不能依据版本号推定文件相同。日常启动器加载安装版；发布不会自动升级日常安装，更新安装后需要完全重启 Blender。

默认 MAPPO 为保存的预弯 v3 三机 60 秒结果，视口绘制不启动 FAST.Farm。几何／纹理 `NOT_ACCEPTED`、雷达 `REVIEW_ONLY / PENDING_ACCEPTANCE` 保持；叶尖显示门槛的源码与安装结论见[验证范围](../docs/blender/发布状态与验证范围.md#研究与物理边界)。源采样频率、显示时间轴和实际绘制帧率分别报告。

0.5.2.5 的 MAPPO 侧栏提供 **叶片外形**，默认 `nrel5mw`，可选择 `rootkink`（界面名“自改结构（叶根拐点改型）”）。工作区回放面板在顶层直接显示该选择。X100 仿真记录期间（包括写盘尚未完成时）或仿真会话正在关闭时，`_set_blade_model()` 拒绝切换到其他外形，`_load_demo_scene()` 在改变场景、播放状态或后端模式前拒绝重新加载 MAPPO 或双束结果包。`runtime.select_mode()` 在重置前端状态或关闭连接前拒绝切换后端模式，包括切回 Demo。面板显示拒绝原因，原有几何绑定和记录保持不变。外形切换成功后，`_resample_x100()` 对无待应用修改的 X100 仿真会话重新调用 `runtime.start()`，有待应用修改时则提示用户应用配置。公开 ZIP 包含该外形选择；运行来源按实际加载模块和[安装身份](../publication/daily-installation.json)识别。

## X100 雷达

工作区仿真通过 `wfrl_x100_observation_mode` 选择默认GEOMETRY或DETECTIONS，编辑后应用。GEOMETRY显示确定性几何点；DETECTIONS显示经过四维聚类、噪声和门限的工程检测点，可能缺测或出现虚警，检测帧不带 `material_ids`。工作区 DETECTIONS 使用 `calibration.calibrated_config()`（按实测无人机 PLY 拟合，`USER_CALIBRATED`）与已应用视场；状态行显示帧内实际 `calibration_status`，回放的未校准帧保持 UNCALIBRATED。源码检测模式使用16384积分预算和最多4096输出点；当前构建清单包含 `detection.py` 与 `clearance.py`，隔离包验证入口覆盖检测模式和净空，实际发布／安装结论按对应载荷记录核对。模式、默认值和安装评价见[观测模式](../docs/blender/X100雷达.md#观测模式)及[本地候选结果](../docs/blender/X100观测研究.md#有限候选比较与本地证据)。

0.5.2.5 扩展在独立侧栏标签 **N → X100** 提供 X100 入口（`WFRL_PT_X100` 及配置、显示、帧与数据流、记录子面板）；同时注册 `WFRL_PT_X100Blades` 和安装报告导入操作器。仿真的“原安装位置／机舱侧面／T1 Down 相机位／尾部吊物口”按钮通过 `runtime.apply_mount_preset()` 切换同一台传感器的安装标定，使用当前量化源时刻准备新观测；重复有效预设复用原帧，预算编辑仍在下一新样本生效；侧面位置由 `scene.nacelle_side_installation()` 按静态侧壁确定。已有会话时切换预先准备观测与 GPU 数据，成功后提交对象变换、配置与会话身份；无会话时写入安装参数后直接启动会话，由其采样首帧，失败回滚参数；必需GPU准备失败或提交失败回滚，可选分析失败独立标记不可用；复用有效的几何快照和安装对象，保留对象选择与可见性，失败保留旧观测与未应用参数。X100 支持 T1 同源只读几何采样、名义视场与点云、严格 PLY 读取、显式索引记录／回放及独立本地实时通道。规范实现位于 `wfrl/radar_x100/`，构建按清单复制到 `_vendor/radar_x100/` 并保存源码摘要；Blender 适配位于 `radar_x100/` 与 `panels/radar_x100.py`。来源身份、各流时钟与完整性独立于现有理想激光／双束净空。

工作区的 `sampling.py` 使用参考面积、随机平移Halton序列与固定重心坐标生成材料点，算法身份为 `shifted-halton.v1`；`SceneSampler.sampling_plan()` 缓存与来源绑定的计划，小预算保留大预算前缀。`installation.py` 和离线 `optimize_mount.py` 提供有限安装集合的完整过叶覆盖搜索；`WFRL_OT_X100SearchApply` 读取报告，由 `selected_installation()` 重算排序并核对来源、几何、采样算法、安装包络、机械筛选策略、错误及有效推荐，沿用安装事务，保留当前采样预算。`tracking.py` 根据点云、同刻塔面、根部方向和名义叶尖径向坐标做叶片走廊关联、稳健局部拟合和因果平滑；Blender先验以轮毂为原点、局部Z末端取 `TipRad`，不读取材料标签或变形叶尖。估计拒绝状态、模型塔距与拟合段由独立面板／机舱XZ绘制，原始帧及侧壁诊断仍保留所有点。详细入口与限制见[观测研究](../docs/blender/X100观测研究.md)。

`radar_x100/runtime.py` 保留 `Session`、启动／停止、轮询、历史恢复与公开调用入口；`observations.py` 实现采样、来源更新和显示重试，`mount_presets.py` 实现安装事务，`session_recording.py` 实现记录归属及索引回放，`estimation.py` 实现配对上下文、同帧分析和叶片／净空派生。`runtime.apply_mount_preset()` 及 `Session` 相应方法继续委托这些模块。

`Session.derive_blades()` 在主线程会话更新中派生，不依赖观察窗口；GEOMETRY使用 `tracking.BladeTracker`，DETECTIONS委托 `derive_clearance()` 使用 `clearance.ClearanceTracker`，另需径向速度、位置误差及无载叶片形状先验。关闭开关清除结果和因果历史，当前帧拒绝时不显示旧净空；派生异常保留合法原始帧。规范模块由 `RADAR_MODULES` 纳入 `_vendor/radar_x100/`。离线 `track_clearance_passage()` 的分段Kalman／RTS结果明确标“跟踪外推”，不改变前端因果更新，阈值与分母见[观测研究](../docs/blender/X100观测研究.md#工程检测净空与离线跟踪)。

工作区 `SideWallQuery` 在同一上下文、帧身份与点数组内共享成功的塔面最近点查询，供叶片跟踪和距离诊断复用。ROI 分别生成有效性与统计，扩大 ROI 只补算未查询点；失败点可重试，换帧或点数组变化使缓存失效，派生叶尖查询独立。离线安装搜索在同一源时刻和候选安装位复用只读 `SceneSample` 与遮挡几何，分别保留各采样配置；面积权重身份、机械筛选、两类观测指标及推荐规则见[X100 安装覆盖搜索](../docs/blender/X100观测研究.md#安装覆盖搜索)。

`SceneSampler.material_sample()` 为速度差分只计算所选材料顶点；遮挡树复用核对来源、几何身份、时刻及只读世界顶点／三角面内容，同刻变换或网格变化也使缓存失效，多边形列表仅在拓扑内容相同时复用。安装对象及父级存在约束或动画时撤回观测，记录失败终态保留在所属场景。

独立画布的辅助顶点统一使用C连续的 `float32` 数组提交GPU；拟合线和叶尖十字使用 `POLYLINE_UNIFORM_COLOR`，在原始点云之后按画布区域裁剪绘制。后台 `radar_x100_observations.py` 核对原始帧、来源绑定及推理输入边界；窗口 `radar_x100_estimation_window.py` 读回拟合线／叶尖区域像素，核对关闭、恢复及原帧和时刻保留。脚本控制不等于外部键鼠验收，实际保存证据见[研究验证](../docs/blender/发布状态与验证范围.md#x100-观测研究工作区验证)。

工作区源码通过 `radar_x100/core.py` 使用规范 `schema.PROFILE` 派生默认视场和点数上限；已应用视场 `wfrl_x100_field_of_view` 与视场形状 `wfrl_x100_field_of_view_shape`（`ANGULAR`／`PROJECTIVE`）由 `SceneSampler.field_of_view`／`field_of_view_shape` 传给 GEOMETRY／DETECTIONS，`view.install()`／`set_field_of_view()` 按形状生成视场线（`PROJECTIVE` 为直边矩形视锥），`display.frame_field_of_view()`／`frame_field_of_view_shape()` 供点云窗口读取帧视场，`display.fov_corners()` 给出四条角线。`scene.down_camera_installation()` 由 T1 Down 相机位姿与视场给出 `DOWN_CAMERA` 预设，`mount_presets` 为其设定 `PROJECTIVE`，其余预设为 `ANGULAR`；`scene.rear_hatch_installation()` 由静态机舱尾端、底面和横向偏移 `REAR_HATCH_LATERAL_M` 给出 `REAR_HATCH` 预设，视轴对准 6 点钟叶尖并保持方位轴水平；`schema.UNIT_ENVELOPE` 给出安装单元包络；`radar_x100/housing_model.py` 生成显示用雷达模型（外壳、支架、接头、线缆、安装板，多材质单网格，`wfrl_x100_role=physical`），`view.frame_unit()` 与 `wfrl.x100_frame_unit` 把 3D 视口对准安装中的雷达；`view.sync_housing_visibility()` 在会话建立与安装预设切换后检查场景相机光心，落在显示模型包围盒内时隐藏模型（视口与渲染），原可见性记在 `wfrl_x100_hidden_for_camera`，相机离开后按记录恢复，不改动用户自行设置的可见性；隐藏模型不参与求值，其世界矩阵由安装点推算；`schema.DISPLAY_DEFAULTS` 单独定义示意长度和画布余量。`configuration.py` 比较会话应用时的来源配置与当前编辑值，显示未应用差异；显示设置、下一新样本预算与下一次记录目录不属于待应用配置。安装快捷按钮成功后同步实际应用配置，不自动热切换编辑值。

`Session.recording_health()` 委托 `session_recording.recording_health()`，把记录状态、失败原因、目录与已写帧数保存在所属场景；记录状态取自 `session_recording.recording_state()`，结束记录且写盘线程仍存活时为 `FINALIZING`，记录器已失败时直接为 `FAILED`，面板读取同一函数；结束失败记录后，常规刷新保留该终态，新记录启动才清除上次错误。所属场景已删除时不写入失效 RNA，写盘线程仍须完成关闭，随后释放会话归属。`Fanout` 的追加或关闭异常停止记录并置为 `FAILED`，保留 `INCOMPLETE`；正常关闭排空已接受工作，失败后释放待处理项，写盘前重新校验帧元数据。

工作区源码的 `Session.stop_recording()`（委托 `session_recording.stop_recording()`）和 `runtime.stop()` 返回布尔完成状态；`False` 表示已停止接收记录、写盘线程仍在收尾，不等待线程或释放归属。`runtime.tick()` 自动确认终态；写盘未退出时拒绝新记录及会话替换。`Fanout.request_close()` 发出停止请求并释放待显示项，外部采集端的 `Fanout.close()` 则等待线程退出。加载／历史恢复按各自场景重绑；卸载时只保留必要的写盘收尾轮询，完成后停止计时器。

工作区源码的单帧 PLY 要求显式来源声明，并在显示与记录中保留该声明的性质；完整记录目录保留原始来源。几何采样在暂停和新帧前核对机舱外壳绑定、局部变换及网格数据，发生原生编辑时撤回旧观测，重新应用配置才能绑定修改后的静态几何。独立采集脚本的记录失败状态同时反映到非零进程退出码。源码行为与公开附件、日常安装分别核对。

工作区的 `radar_x100/output.py` 提供按场景绑定的独立点云窗口，使用 Image Editor 的专用 GPU 画布读取现有会话最新帧；`radar_x100/display.py` 与场景叠加共用只读属性着色，提供传感器角度投影及米制正交视图。窗口不创建相机或场景实体、不驱动观测或运动、不积累历史帧；导航状态与点云批次属于观察窗口。点云窄窗通过控件换行保持字号，动静属性使用固定分类色，速度支持固定对称或逐帧色标；窗口色标选择只影响观察。关闭观察不关闭雷达会话，文件加载、撤销／重做与卸载释放窗口、绘制句柄和轮询资源。该窗口包含于 0.5.2.5 公开扩展。

工作区源码的 `display.CanvasCache` 为每个观察窗口保留背景／按钮、网格／边框、色带和机舱参考四个当前辅助层。`output.OutputWindow` 按实际尺寸、UI scale、视图、bounds、缩放／平移和色带依赖重建，GPU 引用限于所属绘制上下文；上下文归属改变或绘制异常清除缓存，关闭及加载／历史／卸载生命周期释放引用。动态点云、未知状态和文字独立更新；点云裁剪缓存也包含实际画布矩形和 UI scale。该缓存和配置提示包含于公开扩展，本机载荷按安装记录识别。

源码和 0.5.2.5 公开包均包含几何采样、文件回放与本地通道基础能力。真实 PLY 对照、厂家 UDP／SDK 解码、实机标定、航迹与相机投影仍待外部资料及独立验证；不提供现场精度或安全保护结论。操作见 [X100 雷达](../docs/blender/X100雷达.md)，合同与采集入口见[规范数据核心](../wfrl/radar_x100/README.md)。

工作区源码的 `wfrl/radar_x100/analysis.py` 保持纯 NumPy 数学边界；`SceneSampler.analysis_context()` 只提取中心取样的塔面及允许的变换，`SideWallQuery` 使用共同锚点后的专用 BVH 选面，再以 float64 Voronoi 区域计算精化最近点。`Session` 以运行代、会话、来源、帧、时钟、回放索引及标定身份配对上下文；分析、原始帧、显示和记录分层失效。`output.tick()` 登记当前窗口需求并派生，`draw()/consume()` 不采样、不建立或查询 BVH。核心导入和构建 vendor 清单包含 analysis，不手改生成副本。在线接口不读取真实材料、叶片身份或变形叶尖。侧壁区域由 `tower_side_polygon_ids()` 核对构造语义，按 loop triangle 的 polygon_index 映射，排除封口；保持 tower_mesh 二元组和 FarmFlex 塔五元组，覆盖刚塔回退。原始／有限／投影／像素裁剪索引逐层保留，不按塔距删点。分析上下文和结果不进入原始记录，旧记录无上下文时不借当前Scene补历史。

`SceneSampler.sampling_transaction()` 仅在一次同步观测中复用绑定校验，finally 释放；tick 的原生编辑校验及独立 sample 调用保留；面拓扑经连续角点属性 `.corner_vert` 读取，属性缺失时退回 `loops.vertex_index`。窗口轮询继续接收状态、LIVE 过期和录制健康，按帧、样式及错误签名请求重绘；`runtime.tick()` 只在所属场景的观测帧、点云批次、显示有效性或视场开关按对象身份变化，以及会话关闭时请求该场景 3D 视口重绘。`RotorClock.configure()` 先校验整组参数再按旧 RPM 积分并提交。相机 `render_group`、状态摘要、snapshot/readback 及 PNG 写入提供默认关闭的 `performance` 聚合 CPU 计时，不改变画幅、RGB、取消或终态；嵌套计时不能相加或解释成 FPS。操作与覆盖报告见 [X100 雷达](../docs/blender/X100雷达.md#机舱局部分析)。

工作区源码的新几何帧由采样事务执行一次完整来源校验；暂停帧和相机采集期间保留每次轮询的校验，独立零载荷参考仍单独校验来源。同帧距离分析只缓存成功结果，临时失败在同一冻结帧上每隔至少 0.25 秒重试；ROI 改变可立即重新计算。失败清除距离结果并保留原始帧，不重采样、不改写记录。

场景 X100 叠加的 GPU batch 构建／绘制失败保留合法原帧，以至少 0.25 秒间隔尝试重建显示；该操作不采样、不改变预算或时钟、不重复记录。来源失效仍撤回观测。机舱 XZ 的点色、色条、单位和说明统一采用连续塔筒侧壁距离，普通 MS 与速度视图保留各自语义。

独立零载荷参考在同一来源／绑定代内复用已完整验证的只读输入，只逐帧变换曲线；来源、参考内容或绑定变化重新验证，原始参考不进入观测求解。相机编辑预览的 fingerprint 保留逐次对象成员和 evaluated pose 核对，在几何字节未失效且状态相同时复用完整摘要；正式采集仍在绘制前后完整读取和哈希几何。手动 Down 的关系扫描保持实时校验，不缓存跨场景归属。

## 合成缺陷与默认补漆

`repair_marks.py` 管理 T1/B1 距叶根约 34 m 的 **1.4 × 0.7 m** 浅灰补漆。三角面索引和重心权重通过 Geometry Nodes 跟随旋转、变桨与柔性运动；仅原始 T1/B1 带此默认标记，重建叶片和 GW184 独立模型不受影响。

源码缺陷会话首次构造以独立临时所有者记录九片原 Mesh、柔性绑定、Scene 元数据和候选资源；全部激活、helper 与列表同步成功后才发布会话并释放原自有网格。失败恢复原身份，清理未确认时保留临时所有者供重新打开或关闭重试。

`nrel_defects/` 管理九片叶片的六类缺陷、预览确认／取消、撤销重做、健康对照和参考身份绑定的 JSON。`farm_flex.rebind_blade()` 与 `deform_points()` 使修改拓扑、支持区域和轮廓沿同一保存运动更新。保存只记录已提交配置。合成外观不改变气动、刚度、载荷或雷达源；G 的几何可见性不等于图片可辨识。叶片表面点选只接收发起视图绘制区内的事件，侧栏、标题栏和其他区域的事件交给界面，编辑器或其草稿关闭时点选结束；绘制区判断与相机选点共用 `viewport.in_window_region()`。操作和约束见[NREL 缺陷编辑器](../docs/blender/NREL缺陷编辑器.md)。

## 当前主要结构

- `panels/home.py` 与 `home_state.py`：WFRL 主入口、只读任务摘要、播放器归属、当前结果／时刻、已应用相机与草稿／观察／采集状态，以及独立后端状态；各模块 `status_for(scene)` 与 `can_start(action, scene)` 共享前台资源冲突判断，独立文件复制不使用全局 busy 锁。主页提供 X100／研究任务跳转和手动 Down／三路 Down 视频入口；复用回放、相机、手动和导出面板的现有操作器，不管理运动时钟。导航保存在 WindowManager，进入／返回独立手动场景时保留所选页面；卸载移除导航属性。
- `manual_scene.py`、`manual_control.py`、`manual_motion.py`、`manual_pose.py`、`manual_down.py` 与 `panels/manual_control.py`：独立刚性场景、墙钟积分、限速变桨、姿态预设、按机组当前值微调、三机概览、严格姿态 JSON，以及手动场景的 Down 相机、叶片外形与 Down MP4 导出；`manual_dynamics.py` 提供视口实时与导出共用的示意性叶片挥舞弯曲与塔架运动。`manual_pose.py` 只使用标准库，定义 `wfrl.manual-pose.v1` 和角度边界；Blender 操作器先校验所选机组再写入参数、对象与时钟，导入后暂停。文件保存不暂停运行，运动相位以同一墙钟时刻采样；[操作说明](../docs/blender/风机手动控制.md)。
- `manual_scene_links.py`：`Scene.wfrl_manual_scene` 是由 `bind()`／`resolve()` 实现的 Python 属性。原场景以稳定的手动归属标识（`wfrl_manual_scene_owner`）查找其独立场景，手动场景以 Scene 指针 `wfrl_manual_return_scene` 保存返回目标，避免双向 Scene ID 引用形成依赖环。名称改变不影响查找；候选手动场景须返回到该原场景，复制的原场景不能认领另一原场景的手动模型，归属不明确时不返回目标。`restore()` 在扩展 `load_post` 与手动控制的加载／撤销／重做恢复回调中规范存储关联；缺少标识的保存文件仅通过唯一返回关系恢复关联，显式解除的关联保持断开。
- `live_stream.py` 与 `live_stream_view.py`：现场视频分屏。`live_stream.py` 校验流地址并以 FFmpeg 子进程解码为固定尺寸 RGBA 帧，只保留最新一帧，按完整帧的单调时钟判断停滞，收回直播帧率并在回收解码器后重连；`live_stream_view.py` 只切换并分割发起调用的 3D 视图，形成左侧手动场景 Down 相机与右侧图像编辑器，其他视口的相机、取景和绘制设置保持。缺少可用的调用视图时报告错误，不选择其他视口。启动前保存调用视图；Down 切换、分屏、解码器或绘制／计时器启动失败时回收已取得的分屏和资源，恢复原相机、透视／正交模式、视图矩阵、位置、旋转、距离、相机缩放偏移、裁剪、着色、叠加层与侧栏状态。图像编辑器以绘制回调显示最新帧，标题栏提供关闭按钮。每个 Blender 进程一个会话。停止、关闭右侧区域、加载文件或停用扩展时释放纹理并在后台结束 FFmpeg，确认进程及读取线程退出后释放占用。Blender 正常退出时回收仍由直播模块持有的 FFmpeg 进程。离开原布局也会停止拉流，返回时按布局标记收回直播区域。布局标记可随 `.blend` 重开。操作器为 `wfrl.live_stream_start`／`wfrl.live_stream_stop`。
- `blade_root_display.py`：回放外形对应的叶根展示附件事务，`mesh_fingerprint()` 为叶根附件计算网格几何指纹。叶片切换失败时恢复接头，保留原材质及用户数据；不改写运动、载荷或测量资源。关联复制的场景共用整套装配，正在回放的场景切换外形时，共用场景的外形设置随之更新。只链接了接头的其他场景视为外部使用，切换会被拒绝。载入文件时，共用接头已符合某个场景的外形设置，就不会被设置不同的另一场景改动，提示只出现在后者。后者也不会先于前者接管共用风机的回放，结果与场景名称的排序无关。
- `panels/farm_replay.py` 提供共享播放、单步、复位及功能页。普通三机回放提供进度定位，统一重建对照隐藏进度滑块。净空页提供各机 Down 和机舱相机，工具页的「机组、视角与云台」提供完整视角控制。切换视角保留回放时刻。T1 左右分屏在切换机组前保存相机及可见性。若异步取景失败，布局任务按原分区还原视口，并在发起窗口恢复场景相机及机组的视口和渲染可见性。
- `split_reconstruction.py`、`split_reconstruction_timing.py`、`split_reconstruction_ui.py`：保存分屏生命周期、完整风机显示、独立视口、固定采样映射、统一入口、模式切换及左下角状态说明；底层样本步进工具保留，统一侧栏使用单帧步进。规范资源为 `assets/examples/mappo_reconstruction_split.blend`。
- `split_mappo_texture.py` 与 `assets/blade_recon_mappo_tex/`：同源纹理同步回放，使用 T1Down、NacelleT1、RoofUp 的 601 个保存状态及动态标定生成三张固定 RGBA 图集，共用 MAPPO 的 60 Hz 时间轴。`split_texture_settings.py` 保存同源纹理的显示选择并在失败切换时回滚状态。来源、模型等价和安装边界见[发布状态与验证范围](../docs/blender/发布状态与验证范围.md)。
- `deflection.py`：T1 三叶片独立未受载参考、实际结构叶尖及根系 xyz 分量。参考随同刻塔顶与转子运动；源通道对照按实际可用性显示。
- `tower_motion.py`：读取并校验 v2 塔架截面与机舱变换，插值运动；`farm_flex.py` 同步塔筒网格、叶片、机舱及雷达挂载。
- `assets/mappo/`：包含默认预弯 v3 离线记录，无需求解器、Bridge 或项目路径；数据格式代次与扩展版本号分开管理。
- `assets/dual_beam/` 与 `assets/dual_beam_tls/`：两个结果层共享 `assets/mappo/` 的 40 Hz 源数据；默认 `hub-axis.v1`，显式选择 `hub-tls.v1`。
- `stacked_camera_rig.py` 与 `panels/stacked_camera_rig.py`：共盒三相机、支架安装端贴合、盒体末端转向、确认／取消／撤销及默认布局复位。
- `custom_cameras.py`：槽位、相机参数、布局及兼容处理；`native_camera_views.py`：独立原生单路／三路观察窗口。观察代理通过约束跟随位置和朝向，姿态、输出尺寸及记录焦距变化保留代理身份和手动视角；来源相机、FOV、裁剪距离或场景画幅比例变化时重建光学代理，保持相机／自由视角模式。文件加载后 `panels/custom_cameras.migrate_loaded()` 删除没有编辑会话持有的已保存草稿及其未使用的镜头数据，未确认的草稿不阻塞后续编辑、清除、启用切换、撤销和采集。观察会话释放后停止巡检计时器，未释放资源仍按间隔重试清理。
- `custom_camera_capture.py`：同刻或时间序列原图采集；`custom_camera_preview.py`：保留预览计算与质量恢复支持，普通原生观察不依赖逐帧 PNG 采集。
- `assets/cameras/t1-three-camera-default.json`：默认三相机取景配置，加载 MAPPO 时应用；显式重载与普通播放分开处理。
- `cameras.py`：观察相机与云台预设；Down 在各机舱底壳偏后缘侧求交定位，光心沿局部 −Z 外伸 0.2151 m，朝叶轮侧偏离正下 7.5°；采用独立 8 mm、16:9 垂直 60°光学预设，保留归属校验、失败清理与完整画框。[Down 参数与边界](../docs/blender/T1Down机舱下视.md)。
- `nacelle_camera.py`：单路机舱相机的机械转轴安装基准、8 mm 镜头及独立 59°/40°视场；`nacelle_visibility.py`：三角面与视锥裁剪、展向覆盖及有限首命中采样。[参数与当前模型限制](../docs/blender/NREL机舱相机.md)。

手动场景以 `wfrl_scene_kind=manual` 标识，使用独立命名空间的对象、网格、材质、World 与图片，复用 NREL 参考几何构造，不加载 demo 的柔性结果驱动。每台风机通过场景内对象指针绑定偏航、转子及叶片；控制前检查归属、装配层级和跨场景共享。每次校验只收集一次其他场景的对象身份，再查询各受控对象是否共享。RPM 按单调墙钟积分，改变速度保留相位；“全部”只传播正在编辑的字段，参数差异以“多值”提示，集体桨距统一覆盖三片叶片。批量设置分别变桨模式时，`_batch_update` 跳过已处于目标模式的机组；只在从关闭切换为开启时，以该机当前集体桨距初始化三片叶片。暂停时可设置叶轮角度；全部零 RPM 时禁用运行。静止风机默认顺桨 90°；运行把开始转动的风机设为 0° 集体桨距，暂停和停转设回 90°，均按场景变桨速度（默认 5 °/s）推进，复位立即到位。参数和姿态随 `.blend` 保存，加载、撤销、重做、退出及失效绑定均暂停运动。首次创建与损坏重建分别形成撤销记录，重建保留返回视图。材质预览使用独立天空和轻量地形，退出恢复源场景预览设置。面板进入／返回保留源场景及播放位置，活动后端连接阻止进入；手动运动不写入后端或回放时钟，也不产生物理测量值。手动场景与三相机、缺陷编辑器的串联暂缓，不属于当前交付范围。

限速变桨：`pitch_b{i}_deg`／`pitch_deg` 是设定桨距，每台机组另存 `pitch_actual_b{i}_deg`（叶片对象实际使用）与 `pitch_start_b{i}_deg`（本次变桨起点）。场景属性 `wfrl_manual_pitch_rate_deg_s` 为 0 时设定即到位；大于 0 时修改桨距字段只记录起点，`tick()` 按墙钟以 `manual_motion.pitch_at()` 推进实际桨距并在到位后停止唤醒。旧文件缺少实际桨距时（`pitch_state_ready` 为假）以设定值初始化。姿态预设、复位与姿态文件载入立即到位，微调遵循变桨速度；变桨速度不属于 `wfrl.manual-pose.v1`。

### 手动 Down 相机与导出

| 模块 | 职责 |
| --- | --- |
| [manual_down.py](wfrl_blender/manual_down.py) | 薄入口，直接导出相机、运动、视频函数、常量、操作器及 `register()`／`unregister()`；`__init__.py` 从此注册，`live_stream_view.py` 从此导入 `ffmpeg_executable()` |
| [manual_down_cameras.py](wfrl_blender/manual_down_cameras.py) | Down／左右侧视机位、叶片编号、叶片外形与镜头重新对准 |
| [manual_down_motion.py](wfrl_blender/manual_down_motion.py) | 帧计划、姿态采样、导出与现场相机抖动、静止姿态恢复，以及 `manual_dynamics` 的运动调用 |
| [manual_down_jobs.py](wfrl_blender/manual_down_jobs.py) | 单路／三路编排、预检、唯一导出所有权、原生渲染回调、快照恢复、样本写入、发布与清理重试 |
| [manual_down_render.py](wfrl_blender/manual_down_render.py) | FFmpeg 查找与进程／写帧线程回收、GPU 离屏绘制、导出视口适配与恢复 |
| [manual_down_ui.py](wfrl_blender/manual_down_ui.py) | 三个操作器、导出对话框参数、场景属性及回调注册／卸载 |

`_EXPORT` 与 `_JOBS` 只由 `manual_down_jobs.py` 持有；其他实现模块通过 `is_exporting(scene)`、`_check_owner(job)` 与 `stop_exports()` 访问占用和生命周期。入口直接引用所属模块的函数，不包装回调；注册、重复注册检查与卸载使用同一个函数对象。测试故障注入指向实际所属模块：姿态采样 patch `manual_down_motion.apply_motion`，收尾与原生回调 patch `manual_down_jobs`，编码与绘制 patch `manual_down_render`，机位创建 patch `manual_down_cameras`。

`manual_down_cameras.py` 为手动场景每台风机创建 `<owner>.Turbine.<机组>.DownCamera`（`wfrl_down_camera=True`，父级为该机 YawRoot），由 `cameras.down_gimbal()` 按与回放 Down 相同的挂点射线、偏移和光学预设安装，俯仰取相机自定义属性 `wfrl_down_pitch_deg`（`manual_down_pitch()` 按叶片外形取 `MANUAL_DOWN_PITCH_DEG`：rootkink −78°，NREL 与回放相同的 −82.5°；回放 Down 无此属性，仍用 `DOWN_PITCH_DEG`）；`apply_blade_model()` 切换外形后由 `_reaim_down_cameras()` 重新对准中心相机并重算侧视相机；`cameras.is_down_camera()` 统一识别回放与手动场景的 Down 相机。`wfrl_manual_blade_model` 以 `foreach_set` 原位改写三机共享的叶片网格（NREL 与 rootkink 拓扑相同），并重新标记叶尖色带。

`manual_down_ui.WFRL_OT_ManualDownView` 的操作器 ID 为 `wfrl.manual_down_view`，只向调用的 3D 视图设置本地相机并适配画框。侧栏调用使用同一区域的 WINDOW region；缺少有效区域时取消，不回退到其他视口。它也供 `live_stream_view.start()` 在调用区域的上下文中使用。

`manual_down_jobs.export_down_video()` 暂停场景，按导出开始时的叶轮角度、RPM、起点／设定桨距与变桨速度生成逐帧计划（`manual_down_motion._plan()`／`pose_at()`），由 `apply_frame()` 直接写入转子与叶片变换，不改动机组属性；长度为时长或帧数，分辨率取 `VIDEO_SIZES`，输出 MPEG-4 / H.264 与同名逐帧 JSON（含 `render_mode`、`encoder`、`gpu`、`blade_labels`）。导出前校验目标路径和原生控制冲突，并记录目标路径、目录身份和文件状态。提交时复核导出前的状态。每路视频以完整相机画幅和单视图渲染，结束后恢复场景的渲染区域、多视图和图片位深。逐帧样本流式写入作业私有 JSON。姿态失败或样本不完整会阻止发布。成片与完整 JSON 通过 `video_output.publish_staged()` 暂存、提交和失败回滚。渲染方式如下。

- `VIEWPORT_MATERIAL`／`VIEWPORT_SOLID` 需要窗口中的 3D 视图，`_prepare_view()` 临时切换为本地 Down 相机、对应着色并关闭叠加层，导出期间同步阻塞。`ffmpeg_executable()` 找到 FFmpeg（偏好 `video_ffmpeg`，否则 PATH）时，`GPUOffScreen.draw_view3d(do_color_management=True)` 按 Down 相机矩阵绘制，读回经过场景显示变换的 RGBA8，由后台线程送入 FFmpeg。单路与三路共用 `_offscreen_command()`（libx264 veryfast、CRF 18、yuv420p），按 sRGB 输入以 BT.709 矩阵转换为有限范围 YUV，标记 TV 范围、BT.709 矩阵与原色及 sRGB 传递函数。单路找不到 FFmpeg 时调用 `render.opengl(animation=True, view_context=True)` 并由 `frame_change_pre` 推进姿态。视口方式使用 Standard 视图变换、单采样、关闭抖动与合成，结束后恢复。
- `SCENE`（EEVEE，采样数可设）与 `WORKBENCH`：`render.render`；窗口中以 `INVOKE_DEFAULT` 运行，由 `render_complete`／`render_cancel` 收尾，后台同步渲染。渲染启动失败时同样释放作业并恢复设置。

每帧由 `apply_motion()` 依次执行 `apply_frame()`、`manual_dynamics.apply()`（导出参数 `dynamics=True`，对话框“叶片摆动与塔架运动”，默认取场景属性 `wfrl_manual_structural_motion`）和 `apply_shake()`。相机抖动幅度为 `SHAKE_MAX_DEG`·(min(rpm, `SHAKE_RPM_REF`)/`SHAKE_RPM_REF`)²（0.9°，14 RPM）。`_start_motion()` 先调用 `manual_dynamics.live_detach()` 撤下视口实时弯曲；`manual_dynamics.start()` 为所选风机的三片叶片换用一份临时网格（`.FlapBend`，已应用倒角等原有修改器，原修改器暂时隐藏），并添加 Geometry Nodes 修改器 `WFRL.ManualFlap`（节点组 `WFRL.ManualFlapBend`）：沿叶片局部 z 按 (3s²−s³)/2 的悬臂形状，把顶点向塔筒方向（叶片局部坐标中的水平顺风方向）偏移；同时以塔基为轴倾斜该机 Root，产生塔顶前后位移。偏移量由 `sample()` 按种子生成：三片共同分量、每片独立分量与 1P 风切变分量，乘以 `load_factor(rpm, pitch)`。`min_shake_tilt()` 用 `tip_offset()` 计入弯曲后的叶尖。Blender 只有在窗口重绘时才释放被替换的 GPU 网格缓冲，阻塞的离屏循环在结构运动开启时每 15 帧调用一次 `wm.redraw_timer`，否则内存会随帧数持续增长。`_end_motion()` 移除修改器，恢复共享网格、原修改器显示状态和 Root 姿态，并删除临时网格。逐帧数值写入 JSON 的 `structural_motion`。

视口实时运动由 `manual_control.MOTION_HOOKS` 中的 `manual_dynamics.live_update(scene, now)` 在每次 `tick()` 的叶轮更新之后执行：每台风机的幅度以 2 s 一阶滞后趋向 `load_factor(rpm 或 0, 实际桨距)`，大于 0 时该机组的叶片改用三台风机共用的 `.FlapBend` 网格，每片叶片各建一个几何节点修改器并引用同一节点组，回落到 0 后恢复。恢复所需的原网格名、原修改器显示状态和 Root 基准矩阵保存在对象自定义属性 `wfrl_flap_restore`／`wfrl_flap_base` 中；场景不再显示时由 `STOP_HOOKS` 中的 `live_stop()` 恢复，`save_pre` 在保存前恢复刚性模型，`load_post`／`undo_post`／`redo_post` 按自定义属性清理残留。`apply_blade_model()` 改写共享网格前同样撤下实时弯曲，下一次 tick 重新生成。叶尖偏移另含 `make_signals()` 按种子生成的每片固定偏差 `bias`（`BLADE_IMBALANCE_M`），使三片叶片经过塔筒时净空不同。

视口相机抖动由 `manual_down_motion.live_shake_update()` 在 `MOTION_HOOKS` 中紧随 `live_update` 执行（场景属性 `wfrl_manual_camera_shake`），也可通过 `manual_down.live_shake_update()` 调用。幅度以同一 2 s 滞后趋向 `shake_amplitude(rpm)`。`_shake_shape()` 的实时 3P 相位为三倍叶轮方位角（弧度）加种子相位，其余正弦分量按视口经过时间推进。导出时 3P 由转速与导出时间决定。俯仰经 `min_shake_tilt()` 限制，作用于该机全部 Down／侧视相机。静止姿态与上次写入的抖动姿态存于相机自定义属性 `wfrl_shake_base`／`wfrl_shake_pose`；当前姿态与上次写入不同（复位、重算侧视相机、视图导航）时以当前姿态为新的静止姿态。`side_camera_matrix()` 使用 `rest_matrix()`。`_start_motion()`、`save_pre`、`STOP_HOOKS` 与 `load_post`／`undo_post`／`redo_post` 恢复静止姿态。

导出期间场景标记 `wfrl_manual_exporting`，`tick()` 与编号监听跳过该场景。`manual_down_jobs._finish()` 在成功、失败或取消时等待原生渲染和编码资源退出，按仍有效的作业身份恢复场景、视图与姿态，再清理自有暂存；未完成时保留 `STOPPING`／`FINALIZING` 占用，由同一个 `_retry_exports` 计时器重试。场景加载、撤销／重做后失去归属的作业只回收资源，不向替代场景写入旧状态。

`manual_down_cameras.ensure_side_cameras(scene, turbine)` 在同一 YawRoot 下创建 `<owner>.Turbine.<机组>.DownCamera.Left` 和 `DownCamera.Right`，复制中心相机的镜头参数。`side_camera_matrix()` 将中心静止位姿绕转子主轴旋转 ±`TRIPLE_STEP_DEG`，同时改变位置与方向；在相应叶轮方位下，侧视与中心视图的叶片投影相同，背景随机位改变。`TRIPLE_STEP_DEG=47°` 来自约定的 59° 视场与 12° 重叠，153° 是该约定下的合计视场；实际 16:9 Down 镜头的水平视场约 91.5°，实际重叠更大。`manual_down_render._draw_offscreen_multi()` 共用一个离屏缓冲区，每帧生成一次运动样本、依次绘制三路并交给各自的 FFmpeg 管道；三路视频逐帧同步。`wfrl.manual_triple_down_video` 在面板同一“Down 相机”分组下提供“导出三路 Down 视频 MP4…”按钮，中心路路径由对话框选取，左、右路自动加 `_left`、`_right` 后缀写入同一目录；三路导出只支持视口方式且要求 FFmpeg。

手动场景光照：天空 HDRI 中提取的太阳（`world.use_sun_shadow`）是唯一投射阴影的光源；场景 Sun 灯 `use_shadow=False`，只作补光，避免每座塔筒出现两个方向不同的影子。`manual_scene._ensure_environment()` 进入或聚焦已有手动场景时同样校正。

叶片编号：`ensure_down_camera()` 在每个 Down 相机下创建右上角深色框 `Legend.Back` 与三个文字物体 `Legend.B1..3`（B1／B2／B3），使用自发光材质、关闭阴影可见性并标记 `wfrl_down_label`；不属于该编号框的 `Label.B1..3`、对应 `.Back` 与 `Legend.Title` 物体在此删除。`current_blade()` 取各叶片半展长截面中心在相机坐标中与视线夹角最小的叶片，`update_labels()` 只显示其编号；可见性仅在变化时写入，以避免逐帧重建依赖关系。`manual_control.POSE_LISTENERS` 在手动姿态刷新时调用编号更新；场景属性 `wfrl_manual_blade_labels` 控制显示。

### T1 Down 合成画面

`down_synth/` 生成与风机几何无关的 T1 Down 二维合成画面，侧栏类别为“Down 仿真画面”，由 `__init__.py` 以 `down_synth.register()`／`unregister()` 注册。[进入、录制与导出操作](../docs/blender/T1Down机舱下视.md#独立-down-仿真画面)

| 模块 | 职责 |
| --- | --- |
| [shapes.py](wfrl_blender/down_synth/shapes.py) | 读取 `assets/down_synth/blade_outlines.json`（`wfrl.down_synth.blade_outline.v2`），按挠度等级插值参考轮廓与叶尖色带 |
| [plan.py](wfrl_blender/down_synth/plan.py) | 解析形态序列、安排与拼接划过计划（`wfrl.down_synth.plan.v2`），`state_at()` 按时刻给出轨迹位置、挠度、摆动和爬升 |
| [geometry.py](wfrl_blender/down_synth/geometry.py) | `blade_outline()` 计算单一姿态的轮廓，`exposure_outline()` 按快门与输出尺寸生成渲染和标注共用的条带，并计算画内边界框 |
| [textures.py](wfrl_blender/down_synth/textures.py) | 生成程序地面（斑块、划痕、车辙、盐碱斑、碎石）与塔筒污渍纹理，计算图片适配的 UV 变换 |
| [scene.py](wfrl_blender/down_synth/scene.py) | 搭建场景与材质，按帧更新网格、背景、天气与文字 |
| [post.py](wfrl_blender/down_synth/post.py) | 构建每个场景专属的相机合成树，处理镜头水滴、光学模糊、暗角、调色、感测器噪声与 OSD 文字 |
| [export.py](wfrl_blender/down_synth/export.py) | EEVEE 动画渲染、MP4／PNG 及 JSON 发布、导出状态与临时资源清理 |
| [recorder.py](wfrl_blender/down_synth/recorder.py) | 记录设置快照，按快照分段连续导出 |
| [ui.py](wfrl_blender/down_synth/ui.py) | `Scene.wfrl_synth` 属性组、操作器与面板 |

#### 轮廓与场景

`shapes.py`、`plan.py`、`geometry.py` 和 `textures.py` 均可在 Blender 以外使用。六种参考等级的轮廓来自相应现场帧的原始分辨率叶片掩膜。资源以原帧高度为单位，`reference_tip` 是原帧叶尖位置，`grid` 是各行距叶尖的纵向距离，`left`／`right` 是外缘相对叶尖的水平偏移。边界沿弧长高斯平滑，叶尖附近收窄平滑宽度，陡边回折用单调曲线衔接，原帧下缘以外沿末端切线外推。轮廓在相邻参考等级间逐行线性插值。`tip_bands` 存储等级 1～4 的红、白、红色带下端位置，在这些等级之间线性插值。0～0.5 级隐藏色带，0.5～1 级沿用 1 级色带位置并逐渐显色。扩展仅分发量取的数值。

画面坐标 `(u, v)` 以合成画面高度为单位，原点在左上角，`u` 向右，`v` 向下。场景宽高比 `aspect` 存在 `wfrl_down_synth_aspect`。全局快门按同一姿态计算资源 `grid` 上 1301 行的左右轮廓，含叶尖摆动与整支叶片的爬升。卷帘按裁切后的输出行分别计算姿态，在行内保留参考轮廓的折点。`_blade_update()` 将条带映射为世界坐标 `(u − aspect/2, 0.5 − v)`。重建卷帘拓扑时仅在 `face_starts` 指定的位置连面，使相邻行的姿态跃变保持分开。叶片和阴影共享网格，阴影用对象自己的材质。没有采到叶片时将两者移出画面。

`wfrl_down_synth=True` 标识合成场景。正交相机俯视使用自发光材质的平面，采用 Standard 视图变换。从地面向相机依次可见地面、叶片阴影、远雾、塔筒及底缘、叶片、近雾、雨雪与光晕。场景结构版本为 `SCENE_VERSION=7`，Look 与 Lights 节点组版本为 `LOOK_VERSION=5`。`validate()` 核对场景版本、所需对象的归属、水滴场及其合成通道、雾材质的 `Fog U`、`Fog V`、`Time` 和合成树的 `Sensor sequence`。

从普通场景进入时，`ui._entry_scene()` 按 `session_uid` 优先选择上次使用且仍有效的合成场景，其次取第一个有效场景。有效场景按已有设置刷新计划和外观。若候选场景均无效，则仍进入其中一个，保留其设置、快照和计划，面板显示校验原因。文件中没有合成场景时才自动新建。`recreate=True` 仅替换当前合成场景，新场景使用默认设置并沿用原名，旧快照随旧场景移除。`remove_scene()` 保留其他场景仍引用的资源及其依赖。返回时优先按进入前的普通场景名查找，找不到时取第一个普通场景。

#### 成像、照明与天气

场景表面先受光，EEVEE 将地面、塔筒、叶片、阴影、雾、雨雪与光晕渲染进完整图像（Combined）。每个场景的 `scene.compositing_node_group` 先用这张图像合成镜头水滴的折射偏移、失焦与受光边缘，再依次执行全画面光学高斯模糊、暗角、饱和度、对比度、色调、感测器噪声和 OSD 文字叠加。

`apply_look()` 从本场景叶片的活动材质查找含 `BladeGain` 的 Look 节点组，`apply_lights()` 再从该组查找含 `Fill_Falloff` 的 Lights 节点组。缺少对应绑定时才查找或创建兼容版本的节点组。从其他文件追加的场景按自身的绑定更新，引用同一节点组的材质共享该组参数。

地面、塔筒、塔筒底缘和叶片的不透明材质共享本场景的 `Drop field` 节点组。离相机最近的不透明表面写入两个自定义颜色通道（AOV）。`Lens optics` 携带折射偏移与覆盖率，`Lens rim` 携带边缘的受光亮度与混合权重。新增不透明材质须在 `_drop_passes()` 接入同一水滴场并写入这两个 AOV，否则其覆盖的像素会缺少水滴效果。雾、阴影和雨雪随 Combined 一起折射。

`WFRL_Synth_Lights` 将世界坐标转入矩形灯的局部坐标系。以半宽和半高归一化后，到灯心的距离为 r。软边矩形乘 `max(0, 1 − fill_falloff × r²)` 得到共享遮罩 `FillMask`。遮罩乘地面照度得到 `Fill`。最多 4 处椭圆强光叠加为 `Spots`，各灯可带高斯光晕。`_emit(..., lit=...)` 和水滴材质使用下表的 Look 端口。表面颜色乘以环境增益与局部增益之和。关闭矩形补光时，`Fill`、`BladeFill` 和 `TowerFill` 均为零。

| 受光端口 | 对象 | 环境增益 | 局部光照增益 |
| --- | --- | --- | --- |
| `Ground` | 地面 | `Gain` | `Fill + Spots` |
| `Blade` | 叶片 | `BladeGain` | `FillMask × BladeFill + Spots` |
| `Tower` | 塔筒 | `Gain` | `FillMask × TowerFill + Spots` |
| `Weather` | 雨丝、雪花、水滴边缘 | `Gain` | `WeatherLight × (FillMask × BladeFill + Spots)` |
| `Fog` | 远雾、近雾 | `Gain` | `FogLight × (Fill + Spots)` |

叶片阴影按“阴影偏移”平移，透明度取决于矩形补光占地面亮度的比例、阴影浓度和叶缘渐变。远、近雾面按相同的 `Fog U`、`Fog V` 与 `Time` 采样同一雾纹。地面叠加两层后得到总雾量，叶片和塔筒只叠加近雾。以下设置随录制快照保存，在普通导出 JSON 的 `imaging` 和录制导出的 `segments[i].imaging` 中可查。

| `Scene.wfrl_synth` 字段 | 默认值 | 含义 |
| --- | --- | --- |
| `fog_near` | 0.5 | 近雾不透明度占同一像素总雾不透明度的比例，取 0～1。默认比例为建模假设，待现场雾天画面确认。 |
| `fog_light` | 1.0 | 同时缩放远、近雾所受的地面补光与局部强光，取 0～2。默认值为假设，待现场画面确认。 |
| `fill_falloff` | 0.3 | 共享矩形遮罩从灯心到边缘的衰减系数，取 0～1，0 为均匀补光。默认值为假设，待现场画面确认。 |
| `weather_light` | 1.0 | 雨、雪和水滴边缘的局部光照增益相对叶片的倍数，取 0～2。同时缩放矩形补光与局部强光，取 0 时只用环境亮度。 |
| `ir_mode` | `False` | 开启时，用中性灰表示叶尖红漆的近红外反射亮度。全画面去饱和由饱和度控制。 |
| `ir_red_level` | 0.85 | 红外模式下红漆亮度与白漆亮度之比，取 0～1.2。默认比值为建模假设，待现场红外画面确认。 |
| `precip_mode` | `SCREEN` | 雨按倾角下落、雪向下飘动。`NADIR` 使雨雪沿射线汇向消失点，越近移动越慢、投影越小。 |
| `nadir_u`、`nadir_v` | 1.34、0.21 | `NADIR` 消失点距画面左缘、上缘的距离，均以画面高度为单位，允许位于画外。默认点取参考画幅塔筒底缘中点，为建模假设，待现场降水画面确认。 |
| `weather_seed` | 1 | 决定雨雪、水滴位置以及雾纹与感测器噪声的采样地址。同一设置、种子与输出帧可复现。不同种子独立取样，生成各自的雾纹和噪声序列。 |
| `rolling_shutter_ms` | 0 ms | 裁切后从首行中心到末行中心的读出时间，范围 0～50 ms。0 为全局快门。默认值为假设，待现场画面及相机规格确认。 |

雨雪的投影拖影按画面高度计。设 v 为投影速度（画面高度／秒），曝光秒数 t 为 `shutter / 有效帧率`，其中有效帧率为 `render.fps / render.fps_base`。雨丝全长为 `max(0.004, v × t)`。雪花保留本体直径，沿运动方向的全长为 `2 × 投影半径 + v × t`。两者在关闭叶片运动模糊时仍随快门和帧率变化。

镜头水滴按 40 个固定槽生成。天气种子、槽位与下滑周期共同决定水滴位置、半径与速度。`lens_drops` 启用前 `round(40 × lens_drops)` 个槽，调节密度时，共有槽中的水滴沿原轨迹移动。`_set_drop_field()` 将活动槽的椭圆投影写入水滴场，并清除停用槽的影响。滴内取滴后景物的颜色，边缘按 `Weather` 端口受光。

#### 相机合成

- **光学模糊与暗角。** `blur_px` 以 2688 像素宽为基准，合成树的高斯半径为 `0.845 × blur_px × 输出宽 / 2688` 像素。EEVEE 的 `render.filter_size` 在合成场景及导出中设为 1.5 px，用于几何抗锯齿。模糊后按距光心的归一化半径施加暗角，r ≤ 0.35 保持亮度，超出后按 `vignette × ((r − 0.35) / 0.75)²` 衰减，衰减量最多为 1。
- **全画面调色。** 在线性 RGB 中按 Rec.709 求亮度 `Y = 0.2126 R + 0.7152 G + 0.0722 B`。对每个通道 C 计算 `Y + saturation × (C − Y)`，再以线性 0.18 为枢轴、`1 + contrast` 为斜率调整对比度，最后逐通道乘 `tint`。
- **感测器噪声。** `noise` 表示线性 18% 灰处的总标准差除以 0.18，`read_noise` 是线性绝对读出标准差。令 `s = 0.18 × noise`、`r = min(read_noise, s)`、`k = (s² − r²) / 0.18`。对调色后的各通道取 `L = max(通道值, 0)`，噪声标准差为 `√(k × L + r²)`。RGB 共用同一个零均值、单位方差的样本，灰阶保持中性。`noise=0` 时两项均为零。`_prepare_noise_clock()` 按 `weather_seed` 和整帧时刻设置 `Sensor sequence` 的空间偏移与噪声时间坐标，同一帧的曝光子采样共用该时钟。
- **OSD 与预览。** 时间戳和相机标签由 `CompositorNodeStringToImage` 在合成分辨率栅格化，最后叠到画面上。进入有效场景时，当前窗口的 3D 视口切到材质预览和相机视图，并启用 `shading.use_compositor='CAMERA'`。视口缩放与实际显示像素的对应关系尚未实测。

#### 成像预设噪声

各档读出值为建模假设，待现场画面确认。预设还写入画面与叶片亮度、雾色、雨丝倾角（12°）和红外开关。沙尘雾色为暖褐色，雪天为偏蓝的浅灰，其余为中性灰。`NIGHT_IR` 和 `NIGHT_FILL` 开启红外色带并将饱和度设为 0，只有 `NIGHT_FILL` 开启矩形补光。晴、阴、雨、暴雨、雾、沙尘和雪天预设关闭局部强光并保留灯位和参数。傍晚与夜间各档保留各灯开关。

| 预设 | `noise`（18% 灰相对标准差） | `read_noise`（线性绝对标准差） |
| --- | ---: | ---: |
| 晴天 `CLEAR` | 0.0225167 | 0.0008 |
| 阴天 `OVERCAST` | 0.0259808 | 0.0010 |
| 雨天 `RAIN` | 0.0323316 | 0.0012 |
| 暴雨 `HEAVY_RAIN` | 0.0346410 | 0.0015 |
| 雾天 `FOG` | 0.0173205 | 0.0008 |
| 沙尘 `DUST` | 0.0230940 | 0.0010 |
| 雪天 `SNOW` | 0.0230940 | 0.0009 |
| 傍晚 `DUSK` | 0.0721688 | 0.0030 |
| 夜间 `NIGHT` | 0.1616581 | 0.0045 |
| 夜间红外 `NIGHT_IR` | 0.1899482 | 0.0050 |
| 夜间补光灯 `NIGHT_FILL` | 0.0964175 | 0.0040 |

#### 划过与拼接

每个序列项指定一次划过的等级，可依次附加 `@轨迹高度`、`/斜率`、`r转速`。逗号、分号或空白均可分隔划过。四个字段都接受带可选正负号的整数或小数，包括 `.5`、`0.` 和 `+.5@.5/-.05r.5`。等级范围为 0～4，轨迹高度为 0～1，斜率绝对值上限为 0.1，转速为 0.5～40 rpm。同次划过保持入画前选定的等级，从等级 `a` 切换到 `b` 应写为两次划过 `a, b`。

划过速度为 `aspect × 6 × rpm / 画面覆盖角度`，单位为画面高度每秒。相邻划过的中心间隔按前一次的 `60 / (3 × rpm)` 秒计算，必要时延长至两次划过之间留有间隙。入画与出画分别按左、右轮廓在画面高度内的最大伸展计算，并留出摆动余量。直线轨迹为 `v = y + k (u − aspect/2)`。叶尖横向偏移为 `tip_sway × sin(2π(f·t + 相位))`，其中 `t` 从该次划过开始计时，幅度上限 `MAX_TIP_SWAY=0.02`。`shapes.sway_profile()` 将摆动从尖端平滑衰减至距尖端 `TIP_SWAY_LENGTH=0.08` 处的零。

启用 `climb` 后，每次划过用独立随机流按 `climb_probability` 抽取是否爬升，并按高度范围和方向确定 `climb`（向下为正）。`climb_px_min`／`climb_px_max` 以 1520 像素高的参考画面计，上限为 200 px。`climb_offset()` 在画面竖直中线两侧共 `climb_width × aspect` 宽的区间内求值。`STEP` 给出 2n−1 段等宽台阶（1/n…1…1/n），`SAWTOOTH` 给出 n 个线性上升后回落的齿，区间外偏移为零。`state_at()` 返回含爬升的 `tip_v` 和单独的 `climb` 值。`clamp_track()` 按斜率与爬升量约束轨迹，使画内轨迹位于 `TRACK_MIN_V` 与 `TRACK_MAX_V` 之间。计划以 JSON 存在 `wfrl_down_synth_plan`，决定场景帧率和帧范围。

`concat_plans()` 按整帧拼接同帧率、同宽高比的计划。`segments` 中的 `frame_start`、`frame_end` 均为从 1 起算的含端点帧号，切点时刻 `frame_end / fps` 归下一段。按次数（`PASSES`）的段在两次划过之间衔接。按时长（`DURATION`）的段会裁去越过段尾的划过部分。`state_at()` 与 `pass_at_or_after()` 均遵守段界。再次拼接时展开原片段，复制各段及其设置，按累计帧数平移段界并重排片段和划过索引。空段和每次划过的 `tip_sway`／`tip_sway_hz` 均保留，`frame_records()` 按输出帧所属片段的 `rolling_shutter_ms` 和划过范围生成标注。

#### 背景与运动模糊

`Scene.wfrl_synth.backgrounds` 每项含 `kind`、`texture_seed`、`image_path`、`fit` 与 `show_tower`。`generate_ground(scene, index)` 显示指定项，`wfrl_down_synth_background_shown` 记录显示索引。程序地面按 1520 像素高生成，按种子和尺寸复用 `WFRL_Synth_Ground_<种子>` 图片。程序项的塔筒取本项种子，图片项的塔筒取列表首项种子。图片适配默认为 `COVER`（等比居中裁切），`STRETCH` 将完整图片拉伸铺满。`background_info()` 将 `fit` 写入背景信息。

“更新背景”刷新列表选中项。程序项原位重算地面与塔筒纹理，图片项按文件路径重读。编辑、刷新或删除背景时，`prune_background_images()` 回收已无合成场景列表引用且 Blender 用户数为零的本地程序地面和塔筒图片。其他场景列表、材质引用的图片以及外部载入的图片均保留。导出期间跳过回收。

`background_mode` 支持 `FIXED`、`SEQUENCE`、`RANDOM`。后两者按当前或下一次划过的索引和 `background_passes` 选择背景，导出前 `prepare_backgrounds()` 预载各项。EEVEE 在 `render_pre` 锁定输出帧，按该帧选择录制段、背景与天气。水滴位置在同一帧的曝光子采样期间固定。叶片随 `frame_current + frame_subframe` 移动，启用卷帘时，各行在该子采样时刻上叠加自己的读出延迟。`sync_weather_inputs` 在 `depsgraph_update_pre` 与 `frame_change_post` 同步水滴可见性，并在同帧快门或帧率变化时更新雨雪的投影拖影。

`_stage_post()` 按目标帧取该段的模糊、暗角、调色、噪声参数、`weather_seed` 与文字。动画在 `render_init` 准备首个输出帧，在 `render_write` 准备下一输出帧，以供合成器预读。`render_pre` 按当前帧准备，时间线单帧渲染使用当前帧的时间戳与噪声种子。结束或取消后释放锁定帧，合成参数回到时间线当前帧。

#### 录制与导出

`recorder._RECORDING` 以 `Scene.session_uid` 标识活动录制。场景改名后计时器仍读取原场景，另一场景沿用旧名也有独立快照。开始一段录制时，当前设置替换该场景原有的快照列表。重复开始或对未录制的场景调用停止均直接返回。计时器每 0.5 秒比较设置，变化稳定 2 秒后追加快照，结束录制时补记最后一次不同的设置。

`scene.settings_dict()` 将 RNA 集合写成字典列表，`apply_settings()` 通过 `quiet()` 抑制写回期间的 UI 回调。快照以 JSON 存在场景的 `wfrl_down_synth_snapshots`，排除 UI 选择 `spot_index` 和导出选项 `export_format`、`export_scale`、`record_passes`。`load_pre` 清空内存中的活动录制并注销计时器，已随 `.blend` 保存的快照可继续用于导出。

录制面板的“每条划过次数”对应 `record_passes`，范围 1～50，默认 3。导出操作器把当前值统一传给各快照，面板按快照数乘当前值显示总划过数。`recorder.build_plan()` 将每条快照存入 `segments[i].settings`，以 `PASSES` 建段并拼接。导出格式与尺寸取导出面板当前值。只有帧率、运动模糊开关与快门曝光时长（`shutter`）整段沿用第一条。`render_level_differences()` 比较这三项，面板和成功导出提示会列出差异。卷帘读出时间（`rolling_shutter_ms`）、天气种子、光学模糊、暗角、调色、感测器噪声和 OSD 文字按段生效。缺少卷帘字段的快照按 0 ms 读取。

普通导出和录制导出各用一次同步的 `render.render(animation=True)` 调用，通过 `temp_override(scene=...)` 指定场景。窗口等待渲染完成，`render_post` 更新进度。导出启用 `render.use_compositing`，将 `render.filter_size` 设为 1.5 px，媒体先写入作业临时目录。`EXPORT_SIZES` 提供 2688 × 1520、1280 × 720 和 1344 × 760。输出宽度覆盖整幅合成画面，垂直方向按中心对齐。

`output_paths()` 去掉所选路径的扩展名，H.264 视频写入 `<名称>.mp4`，PNG 序列写入 `<名称>_frames/`，两种格式共用 `<名称>.json`。同格式输出可以覆盖。渲染前和发布前均调用 `_check_output_format()`，若同一基本名已有另一种格式的媒体、同名 JSON 无法确认格式或 `format` 不匹配，或其 `output` 指向同目录中已有的另一种格式媒体，则导出报错。

`_finish_outputs()` 在目标目录独占创建 `.<名称>.json.wfrl-backup/`，目录已存在时停止发布。格式复核通过后，先在备份目录暂存 JSON，再将原媒体与原 JSON 移入备份，然后移动新媒体，最后用 `os.replace()` 放置新 JSON。PNG 只替换 `frame_*.png`，帧目录内的其他文件保留。备份、移动媒体或发布 JSON 失败时，撤回已尝试写入的文件（含部分写入），逆序恢复原件，并移除新建的空帧目录。发布成功或回滚完成后清除备份，恢复受阻时保留备份并在错误中给出其路径。

成功或异常退出时，`_job()` 释放占用、移除进度回调、结束进度显示并清理临时目录，同时恢复原渲染路径、分辨率、缩放比例、抗锯齿滤波宽度与合成开关。录制导出另恢复原设置并重建场景计划。

普通导出使用 `wfrl.down_synth.export.v1`，录制导出使用 `wfrl.down_synth.recording.v1`。两种 JSON 均记录计划、成像参数、渲染器和 `frames_state`。录制 JSON 另存 `passes_per_snapshot` 以及每段的帧范围、快照与背景。输出像素原点在左上，x 向右、y 向下。`frame_px_per_height = 输出宽度 / aspect`，`frame_offset_y_px = (输出高度 − frame_px_per_height) / 2`。

普通 JSON 的 `imaging.rolling_shutter_ms` 和录制 JSON 的 `segments[i].imaging.rolling_shutter_ms` 给出对应的读出时长。两者的顶层 `rolling_shutter` 对象约定如下。

| 字段 | 取值与含义 |
| --- | --- |
| `direction`、`frame_time_reference`、`row_index` | `top_to_bottom` 自上而下读出。`first_output_row_center` 将帧时刻定义为裁切后输出首行的中心时刻。`zero_based_after_crop` 从该行起按 0 编号。 |
| `row_time_s`、`outside_frame` | 行时刻为 `time_s + rolling_shutter_ms / 1000 × row / max(output_height − 1, 1)`。画外部分按 `nearest_output_row_time` 使用最近输出行的时刻。 |
| `segment_boundary` | 各行只采样该输出帧所属段的划过。 |
| `pose_reference`、`tip_px` | 姿态取采到的最上方叶片截面的读出时刻，叶尖坐标取该截面裁切前的左端点。 |

逐帧标注在渲染第一帧之前写入临时目录并核对帧数，出错时不渲染，已有的同名输出保持不变。渲染完成后，标注与视频或图片一起发布。

| 逐帧标注 | 含义 |
| --- | --- |
| `visible` | 该帧的全局快门或逐行读出是否采到叶片轮廓。采到的轮廓也可能完全在输出画框外。 |
| `tip_px` | 渲染所用轮廓最上方截面的左端点，含横向摆动与爬升，四舍五入至 0.01 px，可在画外。`climb_px` 单列该姿态的纵向爬升，向下为正。 |
| `blade_bbox_px` | 同一渲染轮廓与输出画框相交部分的 `[x0, y0, x1, y1]`。卷帘按行裁切各条带，结果向外取整至 0.01 px。右、下边界可取输出宽、高。轮廓与画框没有交集时省略。 |

主机测试覆盖轮廓与计划、像素标注与录制、灯光预设、雨雪投影速度与快门、水滴轨迹、18% 灰噪声与读出底噪，并将卷帘条带与每行时刻独立求得的轮廓比对。导出用例检查标注错误在渲染前报告、两种入口的格式冲突、同格式替换、部分写入回滚和恢复受阻时的备份。[计划测试](tests/test_down_synth_plan.py) · [标注与录制测试](tests/test_down_synth_labels.py) · [预设与降水测试](tests/test_down_synth_light.py) · [天气与曝光测试](tests/test_down_synth_weather.py) · [感测器噪声测试](tests/test_down_synth_post.py) · [卷帘与种子测试](tests/test_down_synth_shutter.py) · [导出发布与回滚测试](tests/test_down_synth_export.py)

Blender 后台回归比对实际网格顶点与 JSON 投影，检查成像预设与补光、MP4／PNG 输出、录制分段、标注异常与发布异常的收尾和载入文件停止录制。界面回归检查无效场景的保留、重建与共享数据、图片适配与刷新、程序纹理回收、录制面板、场景改名后的快照归属和跨段曝光采样。[渲染与导出回归](tests/blender/down_synth_regression.py) · [界面与曝光回归](tests/blender/down_synth_ui_regression.py)

成像回归读取灰阶、色块、黑白边缘与文字，核对光学模糊随输出宽度的变化、暗角、调色、噪声统计和 OSD，并比对录制第二段指定帧的动画与单帧像素。照明与天气回归测量补光衰减、雾与红外受光、雨雪曝光长度及镜头水滴，并在 20 ms 卷帘下比对叶片边缘有无水滴的像素。卷帘回归测量跨行位移、叶尖与边界框、跨段读出和不同种子的噪声与雾纹。[成像像素回归](tests/blender/down_synth_look_regression.py) · [照明像素回归](tests/blender/down_synth_light_regression.py) · [天气像素回归](tests/blender/down_synth_weather_regression.py) · [卷帘与种子像素回归](tests/blender/down_synth_shutter_regression.py)

## 源码资源生命周期

扩展注册使用逆序资源账本，子模块取得资源前登记对应清理，部分注册失败仍执行所有逆操作并汇总错误；失败清理保留重试。卸载在释放播放器归属前只取消 WFRL 管理的实际播放场景，普通场景的原生播放不受影响。

### 作业终态与恢复

完成输出或记录错误不等于资源已经释放。正常完成、失败和取消均应先完成自有进程／线程及暂存资源收尾，再发布最终状态；收尾期间继续保留作业占用。

| 作业 | 中间状态与最终结果 |
| --- | --- |
| 普通PNG动画 | worker运行中写 `RUNNING` 和逐帧进度，结束时写 `RENDERED`（声明帧已写完）或 `FAILING`（已记录错误，进程尚待退出）。控制端等待其退出后写 `COMPLETE`／`FAILED`／`CANCELLED`；成功须正常退出、帧数齐全且进度有效。FAILING保留失败原因，不因随后取消改为成功或取消 |
| 相机抓帧 | 请求结束后先恢复允许恢复的场景状态、释放GPU目标和UI计时器；PNG写入线程尚存活时保持 `FINALIZING` 与占用。线程实际退出后才释放写入器、写最终complete／incomplete清单及准确组数，按仍匹配的场景会话发布界面结果；done事件不能代替线程退出 |
| X100 记录 | 结束记录后停止接收新帧；写盘线程关闭索引、原子写入含索引摘要的最终清单并删除 `INCOMPLETE` 后，记录器才进入 `COMPLETE`，此前为 `FINALIZING`。场景与面板在写盘线程退出前显示 `FINALIZING`，退出后公布 `COMPLETE`；清单或标记写盘失败进入 `FAILED` 并立即显示，保留原因和 `INCOMPLETE` |
| 已有MP4导出／RTSP | MP4复制、私有暂存清理线程全部退出后，才公开 `SUCCEEDED`／`CANCELLED`／`FAILED` 和最终路径；提交期间为 `COMMITTING`。RTSP在 `STOPPING` 中等待自有FFmpeg／MediaMTX及停止线程收尾，再公开STOPPED或错误；若进程未退出，保留句柄与active占用，ERROR不构成清理完成证明 |

普通动画恢复从场景保存的目录读取匹配job身份、帧数和状态。已有终态可恢复显示；残留RUNNING／FAILING／RENDERED若记录的进程仍存活或身份不可确认，进入 `RECOVERING` 并保留占用，只读轮询，不按保存PID认领控制或发送取消信号。进程确认退出后读取可信终态；若只剩中间状态则写FAILED，不能凭RENDERED或文件数补认成功。它不续渲染缺失帧。


取消、加载与卸载对MP4复制只作有界等待；线程、取消事件和私有暂存仍保留归属，退出前拒绝新复制，取消不删除已提交目标。相机抓帧和文件复制不提供跨Blender进程续作业；同进程的未退出资源仍按上述占用规则处理。视频状态变化仅请求相关UI区域重绘，稳定状态不反复请求完整视口绘制。

Synthetic 撤销／重做清除 Python 数据绑定和样本缓存，按恢复后的 Object／Mesh／材质和 packed RGBA 重新绑定；独立样本游标、分屏导航和其他场景状态分别保留。

## 当前三相机维护要点

三台相机共同安装在 T1 机舱外伸支架末端，光心随整个盒体运动，各路保留独立方向与视场。贴合约束作用于支架安装端，不能把盒体背面贴住机舱当作默认安装；自由 XYZ 操作会解除贴合约束。

工作区源码的相机发布在任何退休、重绑或删除前核对 Object 归属。其他 Scene 的直接引用（包括时间线相机标记）、对象成员，以及外部或无当前场景归属的局部相机视口，会使编辑确认、布局替换或清除被拒绝；用户须先解除外部关联或创建独立相机对象。不同 Object 共享 Camera DATA 仍受支持，共享数据保留名称、身份与光学参数。当前场景的相机、局部视口与退出快照在同一事务中重绑，失败保持原布局。

精确预览的场景失效回调持久化并在加载后幂等注册；模块重载替换其自有旧回调，卸载清除自有回调并保留无关 handler。依赖图版本按所属场景区分，其他场景更新不使本场景的预览、采集摘要或相机历史缓存失效；文件加载使全部场景的预览失效。静止画面中的同帧几何变化也会使预览请求失效；回调与请求验证不等于 GPU 像素或实际 FPS 验收。

工作区的编辑预览按所属场景的播放归属选择画质。宽／高画幅在名义预览预算不足时提高长边，按正式输出相同的整数像素舍入规则保持短边至少 16 px、原视场角和完整画幅；仍执行 GPU 纹理上限校验，不修改正式输出分辨率或采集规则。

**恢复默认三相机** 复用已保存的默认 JSON，不改变回放帧、播放状态或用户自由视图。布局和原生状态都已默认时保持对象身份与历史；原生对象状态损坏时显式复位可修复。当前源码通过 `custom_cameras._publish()` 在同一事务中重绑定场景、当前场景的相机时间标记、局部视口及同场景未关闭控制器的 `snapshot`、`external_snapshot`、`session.snapshot` 相机引用，覆盖编辑确认、布局替换与默认复位；引用随相机对象一起提交或回滚。`_refresh_references()` 仅在 WATCH / LAYOUT 刷新当前观察相机。

当前目标是同一叶片的连续视场与相邻重叠，不要求三等分，不按目标叶长范围裁切图像。C2 可能因透视关系看到较远叶尖；不要求只有 C3 可见叶尖。默认参考时刻为 117 s，固定相机在旋转中允许叶片进出画面，不自动追踪叶片。

`panels/custom_cameras.py` 按参数、图像版本、错误、时钟、区域尺寸及拖动状态变化请求重绘，静止 WATCH／AIM 仍保留生命周期看护。操作器通过自身 Timer 的推进量过滤其他定时器事件，摇杆继续按时间积分；原生 Event 不提供定时器归属时也不把全部 TIMER 事件算作有效节拍。首次画面、加载／异常和交互结束仍触发必要刷新。

原生窗口用临时观察相机表达各路视场，共用场景和时钟。观察视口不显示画幅外遮罩和额外画幅边界；已保存的项目相机在加载或扩展注册时清除遮罩，切换视图不重新启用。周围场景保持可见，正式采集仍按相机真实 FOV 和画幅输出。重建、同源纹理和独立纹理相机的保存状态也遵守无遮罩显示。分屏侧栏初始化期间若暂不可编辑，保留当前页签并完成视图布局；原生属性异常会结束布局任务并显示错误。默认 GRID 为 2×2，第四格是 `installation_schematic.py` 生成的静态安装示意；STRIP 为三列对照。两种布局均有播放／暂停、单步及单路放大；镜头切换和预览画质操作只接受观察会话所属场景的上下文。独立 WATCH 和放大固定使用 SOLID 材质颜色显示，无单路画质切换；返回三路恢复其原画质。PNG 采集使用独立原始质量设置；完成、取消或异常退出时恢复仍由采集持有的回放状态。外部寻址、播放或暂停使采集失效，并保留用户当前时刻及播放状态，不用采集前的快照覆盖。

工作区的 PNG 采集调用 `render_group(..., create_texture=False)`，回读真实 RGBA 像素并完整核对求值几何，不建立显示纹理。非手动 FarmFlex 序列绑定窗口、场景、视图区域、View Layer 和冻结的时间映射；`frame_set()` 返回后按 RNA 子帧精度核对请求时刻，第三方回调改帧使采集失效并放弃时钟恢复。绘制前后、异步写入与提交前核对归属，外部上下文或映射变化使事务未完成，保留已提交组及用户修改。恢复期间发生变化时不恢复旧时间属性或自动重播。每次采集保护检查只生成一份新的布局，同时用于保存参数摘要和原生相机状态摘要；模型签名读取求值后的顶点与面，不构建碰撞查询需要的法线和 BVH。各次保护检查仍重新读取几何、修改器及镜头状态，不跨整段采集复用布局。相机编辑预览直接持有离屏目标的 GPU 纹理，显示不读回再上传像素；只有整组成功才替换上一组，最多保留两组目标，失败保留旧画面及其错误提示。两条路径共用颜色管理、相机参数、场景状态校验和资源清理；提取次数减少不等于已测得 FPS 或 GPU 性能提升。

GPU 取图和元数据冻结在 Blender 主线程完成；`ImageWriter` 只接收独立像素字节、尺寸和目标路径，在工作线程压缩并写入 PNG。每次最多处理一组图像，等待期间事件循环继续运行；写入成功且场景、相机与时钟保护检查通过后，主线程才提交该组元数据与完成计数。普通取消等待当前组结束，文件重载或会话失效立即保持未完成并撤销后续写入；正在编码的单张图像可以结束写入，但不能把事务改为完成。未结束的写入退出前不能开始另一采集，不积压图像队列。

采集操作器以最终事务的 `manifest.status` 判断结果：只有 `complete` 才报告导出成功；状态恢复失败、取消或会话失效均返回未完成，并保留清单中的原因与已写入图像。工作区逐组向 `frames.jsonl` 追加已提交元数据；活动 `manifest.json` 在完成组数为 2 的幂时保存检查点，最终清单记录准确组数。

预览的连续输入保持 250 ms 刷新预算，镜头输入停稳 50 ms 后可提前更新，实际间隔仍不小于上一组绘制耗时；首次画面无需等待已有图像的冷却。预览几何摘要按依赖图更新复用求值顶点，变换与对象成员每次读取；源／时钟／依赖图变化、几何修改或看护回调失效均清理缓存，采集不使用该字节缓存。持有离屏纹理的预览图在 `rgba()` 显式请求时才回读像素；采集的 `create_texture=False` 路径继续直接提供真实 `pixels`，现有采集调用不依赖预览缓存。

当前源码中，观察会话分别保留代理对象与镜头数据引用，分步释放绘制回调、代理和窗口，并独立恢复预览画质及主视口。已经删除的 RNA 不阻止其余清理；未释放的资源保留供再次关闭重试。布局事务提交后，释放失败的旧相机对象与镜头数据也分别进入重试队列；对象已删除仍可回收其镜头数据，数据仍有用户时等待后续清理。正常释放时仍被其他对象共享的数据不纳入失败重试队列。准备／观察失败保存在场景的 `wfrl_native_camera_error` 并显示于三相机主面板，成功完成重开后清除。

相机窗口的播放按钮和时间提示按实际场景播放归属显示。另一场景占用播放器或活跃播放器归属不明时，播放与单步按钮禁用；空格键请求和直接调用同样拒绝暂停或抢占该播放器。关闭及延迟恢复也保留另一场景的播放。源码同步不改变既有公开 ZIP 或日常安装的身份。

工作区的单路与三路播放按钮复用回放重播入口：位于终帧时从起点播放，播放期间采用 Blender 的 `STOP_END_FRAME` 模式停在片尾，丢帧不使片段意外循环。片尾停止请求绑定场景、读取器与播放代次；关闭后的延迟续播也校验播放代次，期间发生新的播放、暂停或加载就使旧请求失效。中途关闭保留当前时刻和同场景播放，不抢占其他场景。

[源码窗口验证](../outputs/camera-reopen-verification/final-native/result.json)记录 macOS Blender 5.2.1 独立窗口中的单路完整片段、终帧关闭重开三路、三路完整片段、重复切换、暂停、关闭续播及旧延迟恢复失效。三路均有推进与终帧绘制记录；脚本调用原生操作器，不等同于物理鼠标操作、稳定 FPS、安装载荷或跨平台验收。记录中的源码摘要界定证据范围。

相机视锥并集、射线可见性与拼接成功是不同检查。参考姿态的连续投影和重叠已有证据；根部连接件、机舱和叶片自身仍会遮挡局部表面，完整无遮挡尚未通过。不能隐藏真实结构制造几何通过结果，也不能将此仿真安装作为实体标定。

`playback_benchmark.py` 区分完成、超时、中止、错误与缺绘制。场景须从声明起点推进至终段；循环只接受末端到起点边界的已验证原生播放转换，寻址不能作为完成证据。每路须有声明激活时刻对应的起始绘制、持续推进、终段、有效最终状态和新鲜心跳；晚启用从实际激活时刻检查，只有场景静止的显式暂停区间可从推进间隔中扣除。FPS 或单个 PASS 字段不能替代这些证据。旧停止异常根因仍未定位，当前完整片段性能与跨平台稳定性继续单独验证。

## 启动与模式切换

在已配置完整后端环境的 macOS 上使用以下入口，先把示例路径替换为自己的路径：

```bash
cd "/path/to/wind farm RL"
scripts/blender/run_wfrl_macos.sh \
  --blender "/Applications/Blender.app/Contents/MacOS/Blender" \
  --python /path/to/wfrl-env/bin/python \
  --scene scenes/turb3_row.yaml \
  --mpi /path/to/mpiexec \
  --fastfarm /path/to/FAST.Farm
```

启动器预检环境并启动自己拥有的 Bridge；Blender 加载**已安装扩展**，停在 MAPPO 的 T1 侧前方首帧。默认状态为 **OFFLINE RESULTS**，Bridge 在 `127.0.0.1:8765` 待用，不自动连接或开始运行。这条入口需要完整后端环境；只看离线演示时直接打开扩展并点击“加载 MAPPO 离线回放”，或用便携入口，无需 Python 后端、MPI、FAST.Farm 和网络。

`--python` 和 `WFRL_PYTHON` 选择的解释器入口保留符号链接路径，使虚拟环境的依赖与解释器配置在预检和 Bridge 子进程中生效。`WFRL_LAUNCHER_PYTHON` 单独指定启动器解释器，缺省为 `python3`；启动器与后端解释器都需要项目核心依赖 `psutil>=5.9,<8`，缺失时预检拒绝启动。可将两者设为同一个已安装项目依赖的环境。

0.5.2.5 安装版会同时建立推荐三相机配置，默认关闭叶尖轨迹和挠度辅助物。主视图仍先显示 T1 总览，进入 **View → 三相机 · T1 · 研发 → 2×2 展示** 查看。仅更新仓库 README 不会改变已运行的 Blender 扩展。

需要后端时，进入 **Item → WFRL / 后端连接 → 后端连接（高级）**，选择 Replay 或 Interactive，再点“连接 / 重新连接后端”。Item 不可见时先选中一片叶片。启动脚本在握手确认后发送 `scene.load`，自动加载命令指定的 YAML；确认 **后端：已连接 · 就绪**（`CONNECTED / READY`）后，到 **WFRL / 后端运行** 设置参数并按模式点击“开始策略评估（不更新权重）”或“Start Training”。Replay 需兼容 checkpoint，例如项目中的 `results/checkpoints/mappo_fastfarm_Dec_Turb3_Row1_Fastfarm_mappo_s0_level_E128_none.pt`。

切换模式会断开前端，需要重新连接。运行结束先 Stop 并等待后端清理确认，再选择 MAPPO · 60 秒返回离线回放。工作区启动器使用固定运行标识、端点及 PID／创建时间记录进程归属；所属 Bridge 独立写入相邻的 `.bridge.json`，声明当前协议会话与递增代次。前端 bootstrap 不写这些凭据，界面连接到其他 Bridge 不改变启动器归属。启动前和请求停止前核对活进程、运行标识及端点；合法会话轮换只在同一 Bridge 实例内接受。

关闭该命令启动的 Blender 后，启动器使用所属 Bridge 发布的身份恢复会话并请求 `run.stop`。匹配的 Bridge 分别报告任务状态、`cleanup_confirmed` 和 `worker_alive`；只有明确确认清理完成且没有存活任务，才请求清理自己拥有的进程。`FAILED`、父进程退出或进程组变化均不证明全部后代已退出。监管覆盖已知后代与继承运行标识的本机孤儿进程；扫描用 POSIX UID 或 Windows 用户名排除其他用户，无关进程身份或环境不可读不构成运行归属。已记录身份仍无法核实时保留不确定状态，`alive()` 对 `LIVE` 和 `UNKNOWN` 均为真，只有 `EMPTY_CONFIRMED` 才删除两份恢复文件。启动器遇到 `UNKNOWN` 结束前台监管、保留记录并以非零退出；确认仍有所属活进程时，EOF、超时或无法校验的 Bridge 绑定继续重试，同一停止失败状态只提示一次。普通 Blender 窗口不运行此 bootstrap，连接已有 Bridge 后需手动 Load & Validate Scene。

监管未确认清空而退出时，终端打印保留的归属文件、端口和 `stop-session --session-file <路径> --port <端口>` 恢复命令。该命令核对结构化记录的固定端点和活进程身份，拒绝冲突端口或其他实例的凭据；只通过协议请求匹配会话停止，不按磁盘 PID 发信号。协议成功仅确认后端非运行，仍保留恢复文件。Bridge 已退出或无法确认协议停止时，恢复检查用 `known_processes` 和根进程的 PID／创建时间重新核对已观察身份，并扫描继承运行标识的孤儿进程；PID 已复用不认领新进程。全部确认清空时返回成功并删除两份记录，仍有活进程或归属不确定时分别报告 `LIVE`／`UNKNOWN`、保留记录并返回非零；记录中缺失或无效的身份不能证明清空。兼容的纯文本会话文件不提供上述结构化进程归属校验；空文本文件只允许空闲握手。启动器使用所选后端 Python 的 YAML 解析器识别场景后端，拒绝未知名称。

停止确认以握手的当前状态及其 `state_revision` 为边界，覆盖的历史终态不能触发进程清理；带版本握手后的新生命周期版本须有效且递增。清理结束时允许任务结果仍为 `FAILED`，但须发送更高版本的清理证明。没有清理字段的兼容服务仅接受当前握手、或高于握手版本且递增的当前生命周期中的 `READY`／`STOPPED` 作为非运行状态，不能把 `FAILED` 当作停止证明；无版本历史终态也不能代替当前握手。Bridge 接到退出请求后保留停止与同步协议，拒绝新任务，直到清理得到确认。

| 路径 | 前端显示与数据 | 是否启动求解／训练 |
| --- | --- | --- |
| MAPPO · 60 秒 | 随包随机阵风记录，九片独立形变、遥测与 B2 卡片 | 否 |
| 双束净空 / S1、TLS 候选 | 随包旧法或 TLS 结果层、外部可携带包，S2/S3 配对和独立 S1 状态 | 否 |
| 后端 Replay | 兼容权重推理与实时遥测；本机 YAML 为 8 m/s | FAST.Farm 推理，不做 PPO 更新 |
| Interactive | 实时训练状态与遥测 | 是，包含训练更新 |
| Formal Training | 正式训练流程、进度与指标 | 是，不提供逐步实时三维遥测 |
| 独立 normal／close 雷达回放 | 外部 18 秒结果包；前端刚性姿态示意 | 否 |

当前 Demo 使用保存的 MAPPO 数据。Bridge 中仍保留旧 Backend Demo 逻辑，不能将其合成运动当成真实 FAST.Farm 验收；FLORIS 也仅支持该旧后端模式。

## 1. 场景如何搭建

前端采用 Python 程序化建模。默认几何输入来自扩展内的 [nrel5mw_geometry.json](wfrl_blender/assets/nrel5mw_geometry.json)，MAPPO 的可选合成叶片外形来自 [rootkink_geometry.json](wfrl_blender/assets/rootkink_geometry.json)。场景布局由 [scene_model.py](wfrl_blender/scene_model.py) 中的 `SceneDTO` 和 `TurbineDTO` 表达，包含机组编号、平面位置、风速、风向等信息。

scene_builder.py（本地文件：`blender_frontend/wfrl_blender/scene_builder.py`） 的 `build_scene()` 创建 `WFRL_Scene` 集合，按机组生成塔筒和上部装配，再加入基础、编号、地形、来流箭头、尾流与传感器示意，最后配置环境和渲染。当前构建器使用全局对象名；重建前检查集合及对象的场景归属，其他场景仍引用资源时拒绝重建，保留原场景及其回放。需要返回资源所属场景操作，或使用独立 Blender 进程。同场景重建会清除其同名集合及符合条件的无用户引用资源；普通切换镜头不重建场景。

几何计算集中在 [turbine_geometry.py](wfrl_blender/turbine_geometry.py)，它读取打包资源并返回顶点和面，不导入后端求解器。场景装配再使用 Blender 数据 API 创建网格、对象、父级关系和材质。日常打开已有 `.blend` 与重新构建场景是两条不同路径。

### 环境几何预算

工作区源码的 `landscape.build_landscape(collection, detail='balanced')` 使用固定空间预算：风机及生态覆盖区域保留地形采样，外围加大网格间距；远山使用较低采样，保留中心山脊和落地点。`detail='full'` 可构建完整细节供对照或特定输出使用。道路、平台和覆盖斑块继续通过 `terrain_sampler()` 贴合实际展示地面；`height()` 和 `terrain_shader()` 的调用接口保持独立手动场景兼容。

距最近风机 450 m 内的草簇保留完整几何，外围草簇保留原根部、叶尖、材质和位置，简化弯曲段；已有灌木、岩石实例继续复用原型。预算在创建时确定，不注册逐帧扫描或按活动相机隐藏背景，因此 Down、总览、三相机和离线渲染消费相同场景。保存重开保留已建几何；改变预算需要重新构建。地形和远山仅为展示环境，不进入后端地形、柔性运动或雷达测量。面数变化不等于实际视口 FPS 变化。

## 2. 风机如何建模与装配

### 2.1 主要部件

| 部件 | 实现方法 |
| --- | --- |
| 塔筒 | `tower_mesh()` 按高度—直径站点生成圆环并连接侧面，形成沿高度收缩的塔筒 |
| 叶片 | `blade_mesh()` 重采样翼型轮廓，按弦长、扭角、曲线和扫掠偏移生成截面，再沿展向插值连接 |
| 机舱 | `_rounded_nacelle_mesh()` 用纵向截面生成圆角外壳，保留配置中的长、宽、高包络 |
| 主轴与轮毂 | 主轴使用圆柱体并按轴倾角旋转；轮毂用缩放球体构造，整流罩通过环形截面收束到端点 |
| 机械细节 | [mechanical_details.py](wfrl_blender/mechanical_details.py) 补充叶根法兰、密封件、通风口、检修门与连接附件 |

叶片使用 19 个原始站点和配套翼型坐标；当前装配调用 `blade_mesh(subdiv=8, ring_points=96)`。普通截面之间采用保形 Hermite 插值，叶尖末段增加采样并收束到单点，以改善末端外观。这是展示用收尖，不能当作新的气动设计数据。

基础场景中的叶片对象复用名为 `WFRL.SharedBlade.SourceLoft` 的网格，但保留独立的对象变换与装配父级。基础场景因此可分别表达转子相位和变桨。进入 MAPPO 柔性回放后，`farm_flex.py` 改用 `subdiv=4, ring_points=48` 的展示网格，并为九片叶片分别复制 Mesh、逐帧写入独立形变；不能在这条路径继续共享可变网格。

`turbine_geometry.MODELS` 管理 `nrel5mw` 与 `rootkink` 的几何资产；两者共用 19 站径向位置、预弯、后掠和扭角。rootkink 使用较窄的叶根和靠近轮毂的宽肩部，最大弦长为 **4.85 m**，位于半径 **8.3333 m**。除了调整展示截面的弦长及翼型分配，`blade_mesh()` 还按 `ROOT_CANT_DEG` 对 rootkink 顶点施加 5° 迎风倾斜，保留各点的径向坐标。两种外形使用同一套 NREL 保存截面变换、载荷和雷达读数。

场景属性 `wfrl_blade_model` 保存外形选择。每次切换完整校验一次回放包，绑定和失败恢复复用该载荷。叶片、配套叶根展示附件及已验证的重建共享结构引用共同提交或回滚；共享引用完成重绑定后，只回收已无用户且属于相应模块的网格，保留共享、fake-user、shape-key 和无关网格。rootkink 的短颈、法兰和密封圈独立于 NREL 轴承尺寸，二者都只是展示装配。切换保留时刻、所选机组、可见机组、时间轴设置和相机设置。NREL 缺陷编辑或 NREL 重建对照启用时，切换 rootkink 会被拒绝；相机编辑、观察或采集会话也须先结束。相关模板位于 `projects/commercial-rootkink-reference/`，`scripts/blender/make_rootkink_blade.py` 生成叶片站表，`scripts/blender/export_geometry.py` 导出可审计几何资产。

### 2.2 运动层级

下图省略部分附件；对象全名均带 `WFRL.Turbine.<机组编号>` 前缀：

```text
机组根节点                         布局中的 x、y 平移
├── Tower                          固定塔筒
├── YawBearing                     塔顶连接件
└── YawRoot                        位于塔顶，绕局部 Z 轴偏航
    ├── Nacelle / MainShaft         机舱和主轴
    ├── ClearanceRadar...          雷达附件与光束
    └── Rotor                      主轴倾角与转子方位
        ├── Hub / Spinner          轮毂和整流罩
        ├── Blade1.PitchRoot        初始相位与预锥角
        │   └── Blade1             绕叶片局部 Z 轴变桨
        ├── Blade2.PitchRoot
        │   └── Blade2
        └── Blade3.PitchRoot
            └── Blade3
```

`PitchRoot` 分别设置三片叶片的 120° 相位间隔和预锥角，实际 `BladeN` 对象再承担局部变桨。不要把相机的 Pan / Tilt 与这些风机运动量混为一谈，也不要把所有旋转直接堆在叶片网格上。

### 2.3 高度与坐标

长度单位为米。机组根节点位于塔筒地面中心，`YawRoot` 位于塔顶；机舱未偏航时，轮毂在负 X 方向，Z 轴向上。当前塔筒高 **87.6 m**，名义叶轮半径 **63 m**，机舱外壳长宽高为 **8.03 × 3.30 × 3.30 m**。

`hub_position()` 同时使用塔高 `TowerHt`、塔顶到主轴偏移 `Twr2Shft`、悬伸量 `OverHang` 和轴倾角 `ShftTilt`。当前数据计算出的轮毂中心约为 `(-5.00, 0, 90.00) m`，不能直接把塔筒高度当作轮毂高度。

装配时，机舱外壳和部分附件相对塔顶上移 `Twr2Shft`，主轴和转子使用完整的轮毂中心坐标，偏航轴仍保持在塔顶。尺寸和装配明细见 [用户手册附录 A](../docs/blender/用户使用手册.md#附录-a风机模型尺寸与部件装配位置)。机舱、轮毂和部分附件包含展示造型，不是完整工程 CAD。

## 3. 材质与灯光如何实现

[materials.py](wfrl_blender/materials.py) 用 `PALETTE` 定义基础色，`SURFACES` 定义粗糙度范围、凹凸强度、金属度和涂层参数。叶片涂层、机舱、塔筒、金属连接件、橡胶密封件、雷达壳体和镜窗分别使用不同配置。噪声纹理连接粗糙度映射与 Bump 节点，节点按名称复用，避免重复刷新不断堆积节点。

`refresh_turbine_surfaces()` 按 WFRL 对象名称给主轴、轴承、法兰等绑定金属材质，给密封件绑定橡胶材质；雷达自己的材质槽由 `ensure_radar()` 维护。

`_apply_surface_lighting()` 调整主光方向，将曝光设为 0.45，并启用 EEVEE 阴影和局部环境遮蔽。主体材质的自发光强度设为零，以保留机舱、轮毂与叶根之间的明暗层次。以上参数只影响展示，不进入雷达计算。

## 4. 雷达外观如何建模

### 4.1 安装坐标与零件

入口为 [clearance_visual.py](wfrl_blender/clearance_visual.py) 的 `ensure_radar(scene, turbine_id, origin, directions)`。函数找到对应机组的 `YawRoot`，用固定名称查找或创建零件，并把它们挂在这个父节点下，使雷达随机舱偏航。

`origin` 是雷达光束起点在装配局部坐标中的位置，未加载结果时预览默认值为 `(-2, 0, 0)`。每个零件的位置按“光束原点 + 零件偏移”设置。下表列的是代码中的展示几何，不是硬件规格：

| 对象后缀 | 几何与定位方法 |
| --- | --- |
| `ClearanceRadar` 壳体 | 单位立方体缩放，未倒角包络为 0.20 × 0.16 × 0.25 m；中心相对光束起点上移 0.125 m |
| `.Bracket / .MountPlate / .MountPad` | 立方体构造支架、安装板和橡胶垫，沿上方连接到机舱安装区域 |
| `.Bezel / .Window` | 薄立方体构造镜窗边框与深色窗口，围绕光束起点附近布置 |
| `.CoverSeal / .ServiceCover` | 壳体侧面的密封层和盖板 |
| `.CoverScrew0…3 / .CableGland` | 32 边圆柱体，旋转到盖板法向或侧向，分别表示螺钉与线缆接头 |
| `.Cable` | 5 个控制点的三维 Bézier 曲线，自动切线并设置圆形截面厚度 |
| `.Beam1…3` | 每条由两个点组成的三维 POLY 曲线，表示三束方向 |

立方体在局部网格中边长为 2，因此 `scale` 是半尺寸；圆柱体的原始半径为 1、深度为 2。修改零件尺寸时要按这一约定理解参数，不能把缩放值直接当作完整长宽高。方形零件使用命名的 Bevel 修改器柔化边缘，刷新时复用已有修改器。

### 4.2 光束如何显示

每束光线按活动状态选用自发光材质：空闲时为蓝色，最近 0.20 s 仿真时间内有有效观测时为橙色并加粗。提供 `beam_origins` 时各束从自己的起点画出，否则共用 `origin`。以 `beam_origin` 表示该束起点，终点为：

```text
beam_origin + 0.95 × TipRad × normalize(direction)
```

默认预览方向相对向下竖直朝负 X 偏转；加载结果时由包内标定提供原点和方向。上述长度只是视觉示意，既不是理想首交斜距，也不是测距量程；前端不把曲线终点当作真实命中点。

雷达窗口、螺钉、线缆以及 Blender 叶片网格都不参与射线求交。真正的测距计算使用后端 AeroDyn 原生变形表面，具体算法放在 [独立雷达 README](../wfrl/lidar/README.md)。

### 4.3 为什么使用独立 BMesh

`_radar_primitive()` 在独立 BMesh 中生成立方体或圆柱，再写入新 Mesh 并通过数据 API 链接对象。它不调用 `bpy.ops.mesh.primitive_*_add`，因此不会把几何加入用户当前正在编辑的网格，也不需要修改活动对象、选择或编辑模式。

旧场景样式更新由 `refresh_saved_surface_style()` 在加载时触发，以 `wfrl_surface_revision` 防止重复升级；旧三束曲线存在时，使用其原点和方向补建附件。维护这条路径时，应保留原网格、父级、变换、场景与选择状态。不是所有建模函数都适合直接在文件加载回调中调用。

## 5. MAPPO 回放、相机与后端如何连接

### 5.1 三机结果包与九片形变

[__init__.py](wfrl_blender/__init__.py) 的 `load_demo_scene()` 先通过 `farm_flex.preflight()` 完整校验候选包、遥测、挠度对照及场景所需的布局／安装元数据，再停止所属场景播放、创建基础场景并挂载同一已验证对象。候选预检失败保留原回放、reader、时刻、对象和相机；`farm_flex_scene.attach()` 进入替换前还原旧包施加的叶片和支撑形变，替换后的绑定失败撤回就绪状态并显示具体原因，不保证恢复旧会话继续播放。默认来源为 [assets/mappo](wfrl_blender/assets/mappo/manifest.json)。结果包包括：

| 文件 | 作用 |
| --- | --- |
| `manifest.json` | 当前 `wfrl.farm-flex-review.v3`、REVIEW_ONLY、布局、片段范围、参考定义及文件 SHA-256 |
| `geometry.npz` | 时刻、三机姿态和九片叶片沿展向的形变变换 |
| `data.json` | 三台机组各自的运动记录、B2 测距、净空估计／真值与统计输入 |
| `telemetry.json` | 同次 OpenFAST 实际保存的功率与转矩通道，含单位、源通道与文件摘要；当前内置 v3 未保存 `load` 通道 |
| `tower-motion.npz` | 塔筒截面位置/朝向与机舱变换，共享时间轴；用于塔架及挂载运动 |
| `deflection-t1.json` | 同源 T1 结构叶尖分量输出、刚性姿态及来源身份；v3 按保存的结构叶根坐标系 xyz 比较，边界变换取自 `geometry.npz` 的首截面 |
| `source-run.json` | 对应运行的来源、控制器和原始输出摘要 |
| `source-surfaces.json` | 生成形变数据所用的原始表面证据索引 |
| `blade-reference.json`、`reference-surfaces.npz` | v3 独立零载荷静止求解参考及对应表面，用于参考几何与实际形变对照 |

`read_package()` 校验格式、机组列表、文件哈希、数组维度、有限值、时间轴和运动一致性。`farm_flex_package._load_package()` 每次加载完整校验源与结果层文件，解析使用同次已校验的字节；JSON拒绝重复键及非有限数。清单中的文件名拒绝绝对路径、父目录逃逸和反斜杠路径，目标须为存在的普通文件；文件可以是指向包外的符号链接，内容同样按清单摘要校验；双束结果层仍可通过 `source_package` 显式引用同源包，并核对其完整文件清单和摘要。预检要求有限的机组布局及基础三束的安装原点／非零方向；若提供遥测，须匹配几何摘要、时间轴和机组，包含各机组来源摘要，以及每个通道的非空单位、源通道名和有限数值。

解析缓存按解析后的源路径与源manifest摘要寻址，最多保留两个源。基础、双束和TLS入口共享只读几何、运动及塔架数组，各次加载的读取器、结果层和输出样本独立。源身份变化时重新解析，大小／mtime相同不能绕过哈希；构造器、挠度比较及三叶响应分析复用同次已验证源，遥测数组不跨加载共享。分析结果文件仍独立校验，独立调用分析读取器仍检查其五个源文件。`read_package()` 保持五元组接口；校验失败不改用假数据，原始VTP不需要随播放器分发。

场景保存本次已校验结果包的 `manifest.json` 摘要，恢复时即使原目录存在也核对保存摘要；原路径失效时只在同摘要内置包中恢复，匹配失败保持未就绪，换包需显式加载。几何、结构叶尖与遥测共用 `farm_flex_geometry._interpolate_poses()`：偏航跨±180°取最短弧，转子方位保留展开角度。

`FarmFlex` 为九片叶片分配独立 Mesh，根据相邻源时刻和相邻展向站点插值形变，并结合机组偏航与装配变换写回局部顶点。工作区源码按消费方所需的机组工作集计算和上传整叶网格：普通单机视图选择对应机组，全景选择全部九片；缺陷编辑的寻址和几何分析可在同一时刻请求全部机组。切视图保留时钟，并在当前时刻补齐所需网格，不能以时间未变为由复用另一工作集的结果。`deformed_at()` 缓存键包含源帧和机组工作集；`rebind_blade()` 清除缓存，更换结果包或模型按新来源重新绑定。

同刻重复 `update()` 复用一份纯几何计算结果，键包含场景、来源／读取器、仿真时间及相邻源数据、模型、可见／导出工作集和对象／网格绑定。复用写入前读取原生顶点，仅字节一致且非编辑模式时跳过 `foreach_set` 和 `Mesh.update`；原生编辑、重绑和同刻切工作集不能直接沿用旧写入结论。遥测、隐藏 T1 的测量对照、缺陷附件与共享结构仍按各自请求更新，`record_telemetry` 和 `update_comparison` 不因几何命中而被跳过。

隐藏 T1 整叶时，挠度比较仍按同一插值与坐标计算采样三个结构叶尖，保持与可见 T1 的读数一致。普通回放还更新所选机组与 T1 的塔筒及挂载结构，包含仅选择 T2/T3、暂停时首次创建重建共享结构的情况；共享结构在源姿态与塔筒更新后同步。单机视频导出显式限定所选机组，不强制保留 T1 比较或结构。隐藏整叶不等于停止这些数值与结构消费方。这里保留物理变形幅度，展示网格的采样密度不等于求解器网格密度。

本节的校验和恢复细节以当前工作区为准。公开版 0.5.2.5 包含跨加载的源解析缓存、按消费方选择工作集、单次加载内遥测数组复用及计时入口；其他源码行为不自动转记为已发布或已安装。[日常安装](../publication/daily-installation.json)使用发布 ZIP。配置副本的后台回归未覆盖独立点云窗口 GPU／RGB 检查。工作量计数与数值一致性不证明视口FPS。

[tip_tracking.py](wfrl_blender/tip_tracking.py) 从变形网格的叶尖位置记录轨迹，叶片 1／2／3 分别为红／绿／蓝，相邻两圈定格对比 2 个仿真秒后淡出。轨迹不是相机测量；同机切镜头保留轨迹，换机、寻址、重播时按生命周期重置。MAPPO 默认关闭轨迹，需要时主动打开。

轨迹显隐逐一作用于所属场景的 View Layer，允许原生删除的 RNA 在卸载时被跳过。环境预设仅在 World 被另一 Scene 引用时复制 World。合成纹理与独立表面导入失败时恢复显示和属性，释放本次导入拥有的资源；清理未确认的资源保留到重试，不删除共享或用户保留数据。

柔性更新先预检实际消费者工作集的对象、网格拓扑和支撑绑定，再写姿态与几何；几何及关联消费者成功后才提交时刻和遥测。隐藏 T1 测量、共享结构与导出消费者继续参与工作集。中途 Mesh／RNA 失败锁存 `wfrl_flex_frame_valid=False`，撤回该场景 reader，并只暂停所属播放器；已显示几何可能部分改变，必须重新加载结果后才能作为完整帧使用，不通过恢复损坏网格伪造成功。

### 5.1.1 塔架、叶片参考与净空

初始塔筒网格带回放归属标记，绑定提交时只释放无人引用且无保留条件的旧网格；三相机盒体网格使用自有命名空间供场景销毁识别。清理保护共享、fake-user、shape-key 和 linked 数据。装饰修补附件在塔筒和共享结构绑定成功后、逐帧形变开始前重建，结构绑定失败时保留原附件及采样引用。

当前包包含三机塔架同源运动；塔底保持固定，机舱、叶轮及雷达安装随塔顶平移和转动。展示保持真实尺度，未放大摇晃幅度。v3 叶片参考来自独立零载荷静止求解。工作区 `deflection.py` 用保存的首截面刚体变换运输该参考与叶根坐标系；匹配模型的首截面位于受约束叶根，气动中心偏移为零。参考轮毂与叶尖加上叶片绑定的机组布局平移，与可见网格顶点或隐藏结构叶尖在世界坐标系比较。虚影、标记和面板共用这个参考。实际点与参考点之差按随根部变桨的 xyz 表达，`BlPitch` 遥测不替代结构根边界姿态。参考插值同时处理旋转和已运输的轮毂位置；结构输出只用于比较。不能把已经变形的第一帧当作未受载参考。

工作区源码的保存帧 **0.2 mm**、插值帧 **5 mm** 显示门槛通过；完整时间轴、匹配原始输出和适用边界见[集成验收](../outputs/regression-repair/integration/result.json)。正式资产保持；受载 VTP 缺失使原始表面拟合无法重跑，安装载荷、求解器收敛与现场精度仍须独立验证。

`deflection-t1.json` 保留同源输出与参考所需信息。原仿真输出对照按可用通道和实际参考系解释，不能把历史面外／面内标签直接等同于当前根系 xyz；缺少通道时不制造对照值。保存帧和插值帧分别标记，缺少对照资源或摘要／时间轴损坏时必须明确提示。

v3 净空真值定义为叶片末截面表面到同一全局高度移动塔筒截面的最小距离，不是整片叶片到塔筒的最小距离，也不是仅取单个叶尖参考点。遮挡检查使用移动塔架几何；B2 固定标定估计没有补偿塔架弯曲。塔筒尚无专用虚影或位移卡片。

### 5.2 统一侧栏与固定时间轴

工作区的 [panels/home.py](wfrl_blender/panels/home.py) 在 **N → WFRL** 集中提供回放、相机、手动、导出和后端页面，保留 Item／MAPPO／View／风机控制入口；X100 使用独立的 **N → X100** 标签，通过 `home.busy_reason` 共用相机与录制占用判断。顶部按实际读取器与播放归属区分未加载、未就绪、加载失败、就绪和播放，单独显示采集／编辑占用、手动场景运行状态及后端连接／确认状态。加载异常持续显示，成功加载清除；MAPPO 结果包预检或候选校验失败时不替换当前场景，已加载的回放与读数保持不变；数据、相机和后端错误不依赖高级区展开。`LOCAL DEMO / READY` 不作为空场景已就绪的显示依据。

已加载离线读取器时，除手动页外的各页在导航上方共用一次回放栏，内容面板不重复绘制；回放操作继续调用原操作器，占用状态同时禁用按钮和寻址条。仿真时刻与片段相对进度分别标注，切页不写入时间或相机状态。重建对照保持进度条隐藏。相机工程参数在非编辑状态默认折叠，编辑时直接展开，安装警告和参数错误在折叠区外显示。后台 `home_entry_smoke.py` 核对真实 RNA、回放入口唯一性、占用禁用、折叠／编辑状态和切页时刻保持；窗口排版与真实输入分别验证。

普通回放的观察视角／分屏、外形／模型来源及离线后端状态默认折叠；合成外形与测量限制、错误及播放栏保持可见。相机页将单路、GRID、STRIP 与外部观察入口置于安装编辑之前，盒体安装设置默认折叠，活跃安装事务直接展开。盒体动作、草稿动作和采集取消校验所属场景；槽位切换只更新本场景观察会话。[panels/ui_helpers.py](wfrl_blender/panels/ui_helpers.py) 按侧栏宽度与 UI 缩放绘制消息，并通过既有诊断操作器保留完整报告；历史、MP4 和后台动画输出可打开对应目录。

[video_output.py](wfrl_blender/video_output.py) 在导出前记录源文件身份、大小及时间戳，打开文件后和复制完成时核对文件描述符、路径与实际字节数。工作区源码将完整视频先复制到目标文件系统的自有暂存文件，校验、刷新并排他提交后才发布完成路径；取消、冲突或源变化只清理身份匹配的暂存文件，保留外部程序创建的目标。视频面板分别展示 MP4 文件导出与 RTSP 生命周期，文件路径、进度和完整错误独立保留。 工作区导出在 `CANCELLING` 等待 I/O 与自有暂存清理，进入 `COMMITTING` 后等待排他提交结果。RTSP 在后台收尾两个自有进程，`STOPPING` 期间不释放占用；未退出时保留进程句柄及错误。

[panels/farm_replay.py](wfrl_blender/panels/farm_replay.py) 提供复用的 MAPPO 内容，顶部共享播放控制；挠度页放 T1 叶片选择、叶尖/叶轮/Down、虚影/分量和数值表；净空页提供默认双束 / S1、TLS 候选与旧 B2 模式切换、机组 Down 和对应卡片；不平衡页放逐机离线三叶响应统计、可选曲线及两类物理指标的数据状态；工具页放视角、云台、遥测、环境、截图录制和重新加载。该模式隐藏重复 Camera 面板；其他模式保留 [panels/gimbal.py](wfrl_blender/panels/gimbal.py) 与 [panels/clearance.py](wfrl_blender/panels/clearance.py)。

### 离线不平衡分析

[imbalance.py](wfrl_blender/imbalance.py) 读取独立的 `wfrl.blade-response-package.v1` 结果层。`manifest.json` 用 `source_hashes` 绑定原回放的 manifest、geometry、data、telemetry、deflection-t1；`files` 保存 `results.json` 的 SHA-256。原仿真包及其 manifest 不改写。优先读取源目录内的 `blade-response/`；未声明本地分析时，只有与内置来源完全匹配的包才使用 `assets/blade_response/`。B2、双束和 TLS 的同源回放复用该结果。分析加载失败只撤回分析读数，保留其他有效回放功能。

每台机组的 `source.sha256` 必须与回放遥测中该机组的原始输出摘要一致。`source.file` 是可省略的显示文件名，缺少文件名时，“分析口径与来源”显示“未提供檔名”。相位曲线与保存的统计不一致时，不平衡页显示分析错误，并指出机组与分量。

结果 schema 为 `wfrl.blade-response.v1`，方法为 `common-turn-phase-mean.v1`。逐叶实际方位角加 0/120/240°，取三叶都完整覆盖的共同转次，在 5° 中点网格线性插值，按转等权平均。`rms_spread` 为三叶均值曲线相对共同均值曲线的 RMS；`blade_offsets` 为各叶均值相对三叶均值的有符号差。叶尖单位 m；叶根力矩原始单位 N m，界面换算为 kN·m；根部力原始单位 N，界面换算为 kN。已完成转的读取按三叶所需时间窗口的最大结束时刻判断，向后寻址直接重新选择，不累计或保留未来转次。全片段汇总及均值曲线明确标注其离线范围。

工作区导出器为三叶 `B1/B2/B3RootFxr/Fyr/Fzr` 生成 `root_Fx/root_Fy/root_Fz`，与位移／力矩共用相位对齐、全片段和逐转统计。读取器接受六项位移／力矩指标，或这六项加完整三项根部力；不接受缺项的根部力组，各转必须与所属机组的指标集合一致。`panels/farm_replay.py` 的 `draw_blade_mechanics()` 在“叶根力、坐标与扭转定义”中显示三叶均值、偏差、均值曲线差异和最近完整转差异；不含根部力的分析包显示“当前分析包未提供叶根力统计”，不会自动生成或补零。当前工作区 `assets/blade_response/results.json` 的T1／T2／T3均已包含九项：`tip_x/tip_y/tip_z`、`root_Mx/root_My/root_Mz`、`root_Fx/root_Fy/root_Fz`；不据此推定其他来源或既有安装载荷也含九项。

载荷标签标注 **r 系**：固定于运动叶根，随刚体运动和变桨转动，z 从根指向尖。`RootMxr/RootMyr` 为叶根弯矩分量，`RootMzr` 标为**叶根扭矩**，表示绕展向 z 轴的力矩，不是材料应力或扭转应变。`TipRDxr/yr/zr` 是无量纲 Wiener–Milenković 旋转参数，不能将单个分量乘 `180/π` 当成扭角；当前参考叶片具有1 m预弯，局部切线和受载弯曲方向随展向变化；端点通道不能唯一确定沿程截面转动场或分离刚体转动、变桨、预扭与弯曲引起的转动，面板明确显示“弹性扭转：未提供数值”。

导出器的 `read_output()` 保留所有通道单位用于诊断，但不加载单位标为 `INVALID` 的列；`beamdyn_values()` 要求三叶 BeamDyn 通道全部存在、单位准确且样本有限。必需通道无效／缺失时导出失败，不回退 ElastoDyn，也不填有效零值；单位正确的真实零值保留。

**展向内力：待实现。**当前回放对应 BeamDyn 输入的 `NNodeOuts=0`，`OutList` 仅声明根部力／力矩与叶尖位移／旋转参数。生成展向结果需要在独立算例把 `NNodeOuts` 设为所需有效节点数、在 `OutNd` 选择节点、在 `OutList` 明确相应节点内力／力矩通道，并重新求解、保存单位与坐标、验证映射。仅填写 `OutNd` 而保持 `NNodeOuts=0` 不产生节点输出；显示网格截面数也不等于结构载荷输出数。输出配置及独立验证要求见[雷达、风况与载荷方案](../docs/proposal/radar/毫米波雷达与FASTFarm修改建议.md)。

弹性扭转的节点位移／旋转输出、参考坐标运输及独立验证仍待实现，需要设置非零 `NNodeOuts`、有效 `OutNd` 和相应 `OutList` 后重新求解。具体要求与研究用DEL见[叶片响应、弹性扭转与研究用DEL](../docs/development/叶片响应与研究DEL.md)。`scripts/analysis/blade_del.py` 已提供根部Mx／My的四点雨流和研究DEL，默认m=10、不作均值修正；它不自动进入面板，也不构成认证级疲劳评估。

`physical.mass` 与 `physical.aerodynamic` 分别使用 `available`／`unavailable`；不可用记录不携带数值。可用记录要求 `source_kind`（`simulation_reference` 或 `estimate`）和 `provenance`。质量记录使用 `magnitude_kg_m`、可选 `phase_deg` 及对应 `phase_reference`、`blades`；气动记录使用 `parameter`（`aerodynamic_twist_offset` 或 `pitch_zero_offset`）和三叶 `blade_offsets_deg`。当前内置记录均不可用；现有三叶响应差异没有分离风况、转速、变桨等影响，不识别两类物理故障或定义报警阈值。

面板优先显示三叶响应的全片段汇总与最近完整对齐转，两类时间范围直接标注。两类物理指标均不可用时，合并说明其数据状态，并将独立卡片放入默认折叠的物理指标区域；任何可用物理指标仍直接显示。

生产入口为 [export_blade_response.py](../scripts/analysis/export_blade_response.py)，需要 replay 遥测记录所绑定的原始 OpenFAST 输出：

```bash
python3 scripts/analysis/export_blade_response.py \
  --package blender_frontend/wfrl_blender/assets/mappo \
  --output /path/to/new/blade-response
```

导出拒绝覆盖已有目录，并核对原始输出哈希、单位、时间、方位角和 T1 挠度参考。结果可随扩展或放在对应源目录的 `blade-response/` 中携带，播放不依赖原始输出路径。宿主入口为 `blender_frontend/tests/test_imbalance.py`，原生入口为 `blender_frontend/tests/blender/imbalance_regression.py`；后者支持源码或 `WFRL_ADDON_MODULE` 与 `WFRL_EXPECTED_ADDON_ROOT` 指定的安装载荷。可选 `WFRL_TEST_OUTPUT` 必须是新目录。

播放按钮和编辑预览使用 `playback.is_playing(scene)` 判断所属场景，不用 Screen 的全局播放标志推定归属。工作区后端连接绑定明确场景，遥测、来流、姿态、尾流和重绘均使用该归属；重建使用对应场景上下文，显隐操作指定所属 View Layer。切换活动场景不转移数据；每次轮询前检查归属，即使没有新消息，归属被删除或失效时也会断开并保持后端状态未确认，不自动认领其他场景。保留会话且未绑定后端场景时，手动场景继续由主计时器发布环境检查结果。显式重连可绑定当前选中的非手动场景，保留后端会话身份与协议序号，并等待同步后重建。后端场景只配置本场景的主视口，保留其他场景、独立相机观察与重建视口的显示设置。

`panels/presentation.py` 的窗口 PNG 录制绑定发起窗口和场景。场景失效、窗口关闭、切换源场景、文件重载、撤销／重做和功能卸载均结束录制；已生成帧保留，清单标明取消或失败。清理不依赖源 RNA 仍可访问，重复结束不重复移除计时器。采样截止时刻固定在录制起点加整数倍采样间隔的网格上，每次截图后取严格晚于当前事件的下一格点；计时器送达抖动不导致漏采，迟到事件跳过已错过的格点、不补拍，清单保存每帧的实际采样时间。

`animation_render.py` 管理当前进程拥有的后台动画渲染，`animation_render_ui.py` 管理所属场景的状态和取消，`animation_render_worker.py` 在独立 Blender 进程读取冻结场景。输出位于用户选择目录下的唯一子目录，包含 PNG、场景副本、作业配置、清单和诊断输出；源相机、时间轴及渲染设置不被后台任务改写。父进程等待子进程退出后重读进度，联合正常退出、匹配的作业身份、`RENDERED`／`COMPLETE` 状态和完整帧数判定完成，再发布最终清单；取消和失败保留已生成帧。 工作区对分文件多视图逐帧确认每个启用视图的文件；合成立体 PNG 要求左右眼均启用。文件重载或扩展卸载取消当前进程拥有的任务；撤销／重做后按 `session_uid` 重新关联源场景并继续监视，源场景不复存在时取消；重开时可恢复匹配的终态或以RECOVERING只读等待残留进程，不续渲染缺失帧。残留FAILING／RENDERED不会被当作已完成，处理规则见[作业终态与恢复](#作业终态与恢复)。此入口输出当前场景相机的 PNG，不代替冻结变桨试验的 MP4 导出和监管。

后台动画恢复任何 `clearance_replay` 场景后，均须取得该 Scene 的有效读取器；柔性回放还须恢复其场景运行时。独立净空包缺失、不可读或校验失败时，在写入动画帧之前失败，不能把未恢复的数据驱动画面认作完整输出。

快照与输出设置在 `native_camera_views.capture_quality(scene)` 内取得，包含原始阴影、GI 和采样设置，结束后恢复观察窗口的流畅预算。工作区源码的普通 PNG 快照（含手动场景经通用 operator 调用）保留 8 位来源的位深，较高位深来源使用 PNG 支持的 16 位；转换只作用于任务配置，不改写源场景。

受控相机 PNG 输出绕过源场景的 VSE 和合成器，结束或失败后恢复其设置；后台动画仍按 File Output 前置检查执行。手动 Down 与缺陷相机使用各自归属场景，不借用活动场景的后处理结果。子进程使用任务专属配置目录；UI 和后台均递归检查合成器节点组，拒绝含未静音 File Output 节点的作业，防止场景中的额外文件输出绕过任务目录和拒绝覆盖保护。

临时隐藏相机标注只操作目标 View Layer 中实际包含的对象；被排除集合中的对象保持原状。采集完成或异常后恢复各对象原有隐藏状态。

工作区源码的回放和 NREL 缺陷编辑器共用场景绑定的 ReplayReader。`simulation_time()` 从帧和子帧读取仿真时刻，超出片段时取对应端点。`timeline_position()` 将片段内的仿真时刻换算回帧和子帧。[时钟实现](wfrl_blender/clearance_replay.py)

```text
t = reader.start_s
    + (frame_current + frame_subframe - frame_start) / timebase_fps
frame + subframe = frame_start + (t - reader.start_s) * timebase_fps
```

两个方向都优先使用场景的 `wfrl_clearance_timebase_fps`，缺少该属性时使用 `render.fps / render.fps_base`。默认 MAPPO 以 60 Hz 时间轴播放 117–177 s 片段，40 Hz 源数据的 2401 个时刻对应显示帧 1–3601。显式时间基准下，输出 FPS 控制目标播放速度，同一帧对应的仿真时刻保持一致。实际绘制帧率独立测量。

停止保留当前记录，复位跳到起始帧并暂停。单步跳到下一个整数帧，最远到片尾。相邻整数帧相隔 `1 / timebase_fps` 仿真秒。从头重播与片尾重播恢复播放。片尾不会添加零转速或顺桨动画。镜头切换保留时间和播放状态，不改雷达标定。云台交互通过 [cameras.py](wfrl_blender/cameras.py) 实现；MAPPO 的 `farm_flex_view` 会结束活动云台控制并清除局部相机覆盖，避免全景被旧视图锁住。

`WFRL.Camera.<机组>.Gimbal` 是对应机组的 Down 机位。`_down_mount()` 从 YawRoot 坐标 `(−3.5, −1.15, −5)` 沿 +Z 与实际机舱外壳求交，加 `(0, 0, −0.2151)` m 得到光心。yaw/pitch/roll 为 181.2°/−82.5°/175.9°，焦距 8 mm、传感器宽约 16.4224 mm；16:9 下水平／垂直视场约 91.4928°／60°，镜头偏移为零。固定相机随机舱偏航和塔顶姿态运动，保留完整画框，不随叶轮自转或追踪叶片。

`ensure_gimbal()` 对挂载标记小于 5 的相机原位恢复预设，保持对象与镜头身份；有效保存挂载保留手动姿态和光学设置。显式 Down／相机复位恢复对应预设。独立机舱与 C1/C2/C3 的传感器和复位规则分别维护。Down 切换不改回放时刻或叶片外形；有限构图、射线及后台回归不证明全周期无遮挡或现场安装安全。参数与适用范围见 [Down 说明](../docs/blender/T1Down机舱下视.md)。

`frame_change_post` 驱动读取和网格更新。工作区源码保存重开 FarmFlex 时保留保存的帧与子帧、机组、有效仿真时间基准、输出 FPS/base、帧范围与步长、同步方式和预览范围；缺少显式时间基准时保持缺键，按保存的输出 FPS/base 映射。首次载入仍按 60 Hz 时间轴初始化。重开时清除旧对象／场景指针缓存，按保存路径恢复读取器；随包 MAPPO 支持恢复到扩展数据目录。`.blend` 不会自动嵌入外部包，缺失或校验失败必须显示未就绪并清除读数。

### 5.3 遥测与 B2 数据合同

工作区后端快照可携带实际订阅 `channel_table`；通过当前运行身份检查后才发布新表。表必须由完整五字段行组成，启用字段为布尔值；整表校验通过后才替换，畸形表沿无效后端数据路径断开。未携带该字段保留已有表，显式空表或 null 清空；请求意图与控制边界生效后的实际订阅分别处理。实时卡片与安全事件只在后端归属场景显示，不清空其他场景仍需使用的全局连接数据。

安全历史按非空文本规则名计数，其余事件计入 `unknown`。面板列出最近五条事件的消息、严重度和所属机组或风场。含控制字段的事件还显示请求值与应用值。

工作区 FAST.Farm 快照的 `timestamp` 使用求解器时钟：按配套 SC_DLL 的交换合同，由已完成的 MPI 交换序号乘实际输入 `DT_Low` 重建，包含环境初始化和预热。`source=mpi_exchange_index`、`exchange_index`、`interval_seconds` 保留计算来源；这不是 MPI 直接携带的时间测量。`control_elapsed_seconds` 单独保留运行时的相对控制时间，不用它对齐 OpenFAST 输出。每个物理回合有独立原点，并由 `episode` 区分。电功率、发电机转矩的通道时间减去对应机组输入中的结构步长，表示 ServoDyn 上一步输出；功率来源还记录 `power_window_steps`（0 为最新样本，正值表示向前覆盖的交换步数），聚合值以窗口末时刻定位。曲线使用通道时间，未提供时使用帧时间；导出同时保留帧、通道及控制时钟。训练统计继续使用自身的 Unix 时间。

偏航的 `yaw_command` 是控制指令，`yaw_measured` 是 MPI 求解器反馈，单位均为度；前端姿态及 `yaw` 曲线使用 `yaw_measured`，缺测时不以指令补成反馈。Driver 的原 `yaw` 保持策略观测语义，渲染／传感器上下文使用独立测量。逐叶片叶根弯矩以 `m_flap_1..3`（RootMyc1..3）和 `m_edge_1..3`（RootMxc1..3）传输、绘图及导出，单位为 `N m`，来源保留叶片编号；三分量数组 `m_flap`／`m_edge` 同时保留。单分量无效会在对应标量曲线上断开。曲线菜单可选单叶片或三叶片组，组图图例为机组／B1、B2、B3，并支持机组筛选。历史仍为有界观察窗口，不替代高频疲劳原始记录。

工作区的 `wfrl/solver_outputs.py` 为生成算例配置原生文本输出，并在 MPI 控制之外读取完整输出行。共 95 个原生标量通道：转子／发电机转速 2 项、三叶片叶尖平面内／外变形及 c 系 xyz 位移 15 项、塔底和转轴的力／力矩 12 项、三叶片叶根力及 Mz 12 项、三个展向测站的三叶片力／力矩 54 项。叶根挥舞／摆振弯矩仍走 MPI。原生力从 kN 换为 N，力矩从 kN-m 换为 N m，位移为 m；来源保留通道名、文件、原单位、比例、坐标系和叶片编号。展向测站使用 ElastoDyn 第 1、中间、末结构节点，17 节点模型对应 1／9／17，记录实际节点号，不称为等分叶长。塔底载荷输出不意味着塔架柔性自由度已开启，叶根扭矩不等于弹性扭转角；这些曲线也不等于完整柔性叶面动画。

原生输出目标间隔不大于 0.25 s，并按实际结构步长取整，最小为一个结构步；当前文本输出格式保留 10 位有效数字。前端在每次耦合时只取已完整写出的最新历史行，保留 `source=openfast_output` 的实际采样时刻及 `simulation_lag_seconds`，不插值、不冒充当前耦合时刻；落后超过一个耦合间隔加输出间隔时显示 waiting。读取有界，部分行等下一次读取；文件替换／截断、单位不符或非有限值不成为有效测量。每个运行重新绑定实际算例文件前缀。外部 BTS 文件按原字节复制到生成算例的短文件名，输入审计继续保留所选原文件与实际加载文件的身份核对。

**LIVE TELEMETRY** 的曲线按钮打开搜索选择器，显示名称与导出通道标识均可检索。可按 tip、tower、shaft、root、gage 等名称选择单通道或三叶片／xyz 组，配合机组筛选；所选新增读数置于面板前部，并显示自身 Sample 时间。曲线和 JSON 导出保留同一份测量与来源；源文件可有更高采样率，前端控制步历史不声称保留每一个原始样本。


工作区 FarmFlex 载入基础 B2 数据时，按原始测量重算累计读数与统计并核对保存结果；样本身份、时序、有限值和无效状态同时校验。合法空观测保留空累计与未知统计，不套用客户 READY 包的科学验收要求；文件摘要正确不能替代派生结果的一致性。校验结果随已验证源的解析缓存复用，每次载入仍完整检查源与结果摘要，双束／TLS 保留各自结果层合同。

`farm_flex.record_telemetry()` 按已校验的源包机组清单，将各机姿态及实际保存的额外通道交给 [charts.py](wfrl_blender/charts.py)，提供每通道最多 600 点的历史、曲线与 JSON 导出。变桨显示运动记录中三叶片的平均值；当前内置 v3 没有保存 `load` 通道，保持未知，不补造 B1 叶根载荷。关闭采样会冻结读数，奖励未记录。图例与导出的 `fidelity` 取源包的 `source`，例如 OpenFAST 或 FAST.Farm。来源记录单独保留 `status=REVIEW_ONLY`。历史 JSON 在目标目录的独立临时文件中完成序列化、写入与刷新后再原子替换目标；失败保留已有文件并清理自有临时文件，不发布不完整 JSON。导出状态绑定发起操作的场景和作业，切换场景不转移完成或失败提示；场景被删除或文件关闭后不向替代场景写状态。在同一 Blender 进程中重新启用插件会恢复未发布结果的状态轮询。

离线风场功率换算为 MW 后求和。加总溢位时，仅该时刻的风场总功率记为 `value: null`、`validity: invalid`，并附原因和各机组输入来源。单机读数与窗口内其他记录仍可导出。导出线程启动失败时，发起场景显示 `FAILED` 和原因，可立即重试。

历史按所属 Scene 独立保存；实时后端写入连接时绑定的场景，回放写入自身场景，曲线、遥测卡片和 JSON 导出读取当前场景。其他普通场景没有本场景样本时保持空白；一个回放向后寻址只清空自身历史。关闭采样保留最后采样时刻，恢复采样时若已回退，曲线与原始导出历史一起清空。握手或生命周期消息确认运行切换后建立新窗口。带其他 `run_id` 的曲线帧在图表和导出写入前丢弃。同次运行的曲线按 `timestamp.timebase` 分段，各时钟使用独立坐标轴。接收时达到源年龄阈值的有效样本显示为 `stale` 断点，已有的 `waiting`、`unsupported`、`invalid` 保留各自原因。导出保留原始观察记录。文件加载、撤销／重做和卸载释放场景历史。独立 normal／close 净空回放保存重开时恢复帧与子帧。

工作区的曲线数据缓存与 GPU 绘制资源缓存各限制为 8 项。历史追加、同一步替换、清空和训练统计更新通过版本使该场景的数据缓存失效；通道与机组选择、窗口尺寸、界面缩放和显示设置参与绘制缓存键。GPU 资源只在所属窗口绘制回调中创建，窗口／区域／场景身份隔离；关窗、加载、撤销／重做及卸载清理。暂停且状态不变时复用范围、断线分段和批次；600 点上限、未知值、单位／来源／回合分段及导出接口保持。

工作区源码的 `_read_telemetry()` 在每次加载时校验 schema、几何摘要、时间轴、机组、数组形状与有限值，并为该次加载建立 NumPy 浮点通道数组，供逐帧插值复用。FarmFlex 更新几何时传入同一仿真时刻和姿态，遥测通道在该时刻插值并记录。单独刷新遥测时从所属场景的回放时钟取样。插值使用源时间轴和数值，保留单位、源通道及缺失通道语义。

旧 B2 模式的雷达卡片必须使用**同一条 B2 有效测量**的斜距、净空真值、估计和误差，不能把不同时间、叶片或其他光束拼在一起。误差为估计减真值；无效或过期显示缺失，不补零。读数年龄按仿真时钟计算，暂停时不随墙钟增长。

有效率分母是评估网格内预期样本；误差统计截至当前位置，整次漏测在片尾汇总。T1 当前有效率偏低，不能只展示 MAE 而省略缺测情况。数据仍是 REVIEW_ONLY；真值为仿真几何参考值，B2 是理想测距与简化算法估计，不能宣称现场精度、控制收益或数值收敛。算法与合同见 [雷达算法 README](../wfrl/lidar/README.md)。

工作区离线功率汇总显式支持 W／kW／MW，按 `1e-6／1e-3／1` 转为 MW 后求和。机组通道和历史导出保留原值、原单位、源通道及摘要；风场总量保存全部输入来源。未知单位或任一机组缺失功率时总量保持缺失，不补零或只改标签。

### 5.3.1 双束与独立 S1 数据合同

0.5.2.5 安装包包含默认 `hub-axis.v1` 与显式可选 `hub-tls.v1` 两份双束结果层及读取器，共享原 `assets/mappo/` 40 Hz 源几何。`farm_flex.py` 按 `measurement_mode=dual_beam` 接入，`panels/farm_replay.py` 提供“双束净空 / S1”“TLS 候选 / S1”与旧 B2 切换；读取及可携带打包由规范源码 `wfrl/lidar/dual_beam_replay.py`、`dual_beam_package.py` 负责，构建时生成扩展内置副本。

S2/S3 按同一保存时刻、同一叶片的有效命中配对，S1 有效叶片命中独立报警，不能用双束无效来抑制 S1。读数、报警和累计历史共用仿真时钟，寻址不重复累计；无效值保持缺失。可携带包包含自身 `source/` 并校验完整源数据及结果摘要，移走后不依赖开发机绝对路径。损坏或缺包须清空旧状态。

固定 MAPPO 源的双束完整过叶统计：

| 机组 | 完整过叶次数 | 每次是否存在 S2/S3 配对 |
| --- | --- | --- |
| T1 | 33 | 全部存在 |
| T2 | 33 | 全部存在 |
| T3 | 28 | 全部存在 |

合计 **94/94 次完整过叶、400 个有效配对采样点**；每次完整过叶至少有连续 3 个保存采样点配对。该口径基于 40 Hz 保存几何，不要求每帧命中，不包含片段边界的不完整过叶，也不要求 S1 在正常片段保持静默。原包实际安装的双束后台回归通过，覆盖标定、配对、独立 S1、寻址、FPS 映射、换机、保存重开、缺包清除和旧 B2 重载；不是现场或完整片段性能验收。

10°/12°/14° 是当前仿真安装角。TLS 是轮毂约束直线候选，只改变方向估计：在同一开发片段 400 对上，旧法与 TLS 的 MAE 分别为 4.268685 / 0.776096 m；独立单机固定 9 rpm 工况、40/80 Hz 网格的 TLS MAE 约为 0.943/0.970 m。两种方法仍为 REVIEW_ONLY / PENDING_ACCEPTANCE，不据此切换默认，也不构成现场性能验收。诊断、独立工况与评分口径见[候选总报告](../docs/lidar/双束TLS候选实施与验证总报告.md)，0.3.13 当时的安装验证见[0.3.13 发布核对](../docs/blender/releases/0.3.13发布核对.md)。

### 5.4 独立 normal／close 雷达包

独立入口为 [open_clearance_demo.py](../scripts/blender/open_clearance_demo.py)，需要工作区的 `dist/lidar-delivery.json` 清单及其指定的 `normal-v1.1`、`close-v1.1` 两个完整外部包，输入分发见[分发说明](../docs/PUBLICATION.md)。清单或结果包缺失、损坏时清空读数并报错；已有演示 `.blend` 缺失时会重建场景。该入口使用工作区源码，不替换已安装扩展。

`clearance_replay.load(scene, path, demo)` 校验机组、尺寸、标定及片段身份，退出现有柔性回放并建立对应读取器。“正常测量／较小净空”切片后从起点播放；“测量区侧视／风场总览”仅切镜头。这两段画面是刚性姿态示意，后端数值包含柔性形变，不能把这句话套用到三机 MAPPO 网格动画。

此独立路径采用固定全局塔原点与刚性塔假设，现有生产脚本要求零偏航；不是任意父级旋转、缩放或浮式机组的通用坐标变换。三机 MAPPO 使用其独立的偏航与形变数据合同。修改相机方向不会改变任何一条路径的物理标定。

### 5.5 实时连接与控制生命周期

项目侧 [wfrl_launcher.py](../scripts/blender/wfrl_launcher.py) 负责环境预检、所属 Bridge 进程树与 Blender 生命周期；[launcher_state.py](../wfrl/blender_bridge/launcher_state.py) 隔离启动器归属记录与 Bridge 会话声明。[wfrl_blender_bootstrap.py](../scripts/blender/wfrl_blender_bootstrap.py) 导入 `bl_ext.user_default.wfrl_blender`，写入路径配置、加载默认 MAPPO，并在用户主动连接后加载 YAML，不改写进程归属或停止凭据。

扩展 [runtime.py](wfrl_blender/runtime.py) 和 [transport.py](wfrl_blender/transport.py) 维护连接、协议状态与回传。[panels/status.py](wfrl_blender/panels/status.py) 管连接与诊断，[panels/run.py](wfrl_blender/panels/run.py) 是唯一后端运行按钮入口。CONNECTED 表示握手；实际运行还需 READY 后显式 Start，并观察 RUNNING 与不断更新的真实快照。

环境检查通过 `--version` 识别 MPI 启动器，识别到 `mpiexec` 或 `mpirun` 的版本信息时显示 `mpi: READY`。命令成功返回文本但身份无法确认时显示 `mpi: CHECKED`，详情保留版本命令的输出。

工作区规范协议对 snapshot 和 curve 的 `rotor_speed`、`yaw`／`pitch`、`power` 分别要求 `rpm`、`deg`、`MW`，有效或无效记录的单位不匹配均直接拒绝，不原值换标签。尾流保留源年龄与单调接收时间，按协议的 5 秒阈值判定过期；无效、等待、过期、断连及任务切换撤销旧 DisXY 有效显示，携带不匹配 `run_id` 的迟到尾流不覆盖当前数据，无 run 标识的兼容消息不能据此区分旧运行。DisXY `shape` 的每一维须为正整数（接受整数值浮点数），小数、字符串与布尔值直接拒绝，不截断换算；各维乘积须等于 `values` 数量。新有效样本恢复显示时保留用户可见性设置，包括过期期间的 DisXY 显示开关选择及各 View Layer 的原有隐藏状态；切换其他图层开关不改写这些设置，场景侧栏也不能重新显示无效结果。首次创建 DisXY 网格时尾流材质加载失败不阻断显示：网格照常创建并随后续样本更新，错误写入运行状态的 `error`，连接与尾流有效性不变；同一异常类型与消息只打印一次 traceback。

固定来向模式下，非 270° 的 FAST.Farm 算例使用风向对齐坐标。后端快照在方向已应用时携带 `wind_coordinates`（XY 刚体变换），在偏航读数的 provenance 中标出 `frame=wind_aligned_solver` 与 `world_yaw_offset_deg`。场景构建器按配置设置初始来流箭头与机舱朝向。收到快照后，`backend_inflow.record()` 保存坐标变换，取得有效来流样本时更新风速、方向及箭头。`KinematicState.apply_objects()` 把偏移量加到有效的偏航反馈上，得到机舱的世界偏航角。`world_vertices()` 对 DisXY 尾流顶点做 XY 逆变换，保留高度和标量。变换缺失时使用固定坐标，矩阵或平移非有限时拒绝。[来流记录](wfrl_blender/backend_inflow.py)、[机组姿态](wfrl_blender/animation.py)、[尾流坐标](wfrl_blender/wind_coordinates.py)、[场景构建](wfrl_blender/scene_builder.py)

使用 BTS 或收到显式 `farm.wind_speed` 通道时，工作区来流显示要求风速为有效、未过期的 `DIRECT` 或 `EXPORTED` 记录，单位为 m/s，数值有限且非负。通道不可用时撤下风速读数并停用来流示踪，BTS 还会清空旧示踪历史。普通 BTS 快照仅以 `configured_speed` 保留被湍流文件覆盖的 YAML 风速。未使用 BTS 且快照未提供风速通道时，来流显示读取 `scene.inflow.speed`。[快照生产](../wfrl/blender_bridge/snapshot_adapter.py)、[来流合同测试](tests/test_backend_inflow.py)

陆上解析风的 `inflow.live_direction` 使用固定场地坐标。[SnapshotAdapter](../wfrl/blender_bridge/snapshot_adapter.py) 将生效来向写入 `scene.inflow.direction`，前端按该值显示来流箭头，机位与求解坐标在回合内固定。`scene.load` 和支持场景的运行请求可用 `scene_overrides.inflow` 设置初始风况，运行中改风向走后端 Python 接口。见[Bridge 场景配置](../docs/development/BlenderBridge协议.md#场景风况覆盖)。

直叶片 BeamDyn 的叶尖扭角读取第六个输出槽的三向旋转分量。`provenance.beamdyn_node` 从有效输入的 `OutNd` 取得实际站号，49 站配置为 49，`compact24` 为 24。[读数卡](wfrl_blender/panels/telemetry.py) 按 `provenance.value_kind=DERIVED` 增加来源提示，保留已有保真度、有效性和源时刻。离线研究的完整文本表由[后端读取器](../wfrl/solver_outputs.py)分块读取到预期末时刻，前端曲线继续使用控制步快照。见[BeamDyn 遥测](../docs/development/BeamDyn叶片弹性扭转.md#接口与当前限制)。

同一 Blender 进程打开其他 `.blend` 时，已认领的后端会话保留客户端、会话身份及协议序号，连接标为断开且未确认；旧场景的姿态缓存和待确认命令清空。保存的离线回放可以独立恢复几何、读数和位置，不据此认定后端已停止。显式重连使用保留的会话恢复握手，确认前禁用后端运行和配置操作。这些恢复凭据只在当前 Blender 进程内保留，不写入 `.blend`，不保证退出 Blender 后恢复活动后端。

工作区源码的 **连接新后端身份…** 仅在已断开且保留旧身份时可用。用户须在确认框勾选放弃旧连接；此操作只清除本地恢复身份，不停止旧后端或将其状态标为已停止。最近的旧会话、作业与最后状态保存在诊断中，仍标为未确认。“连接 / 重新连接后端”恢复原身份；`UNKNOWN_SESSION`／`RESUME_REQUIRED` 握手拒绝不会自动认领新会话。

0.5.2.5 扩展包含前端连接、协议和运行状态处理；后端服务器、训练启动器和 MPI 环境不随扩展 ZIP 安装。后端 [backend_session.py](../wfrl/blender_bridge/backend_session.py) 只在新的控制步边界处理暂停和单步，预热或重复第 0 步的进度通知不能重复消耗单步许可。[server.py](../wfrl/blender_bridge/server.py) 的 `BridgeServer._accept_client()` 在旧连接仍占用时接收一个新连接到等待槽，不读取其握手或命令；旧连接读到 EOF 或出错断开后，等待连接才能取得归属并开始握手。

等待与握手共用从接收新连接起计算的 `handshake_timeout`，默认5秒，须为有限非负数，非法值在监听前拒绝；取得归属时不重新计时。旧连接一直存活时，到期关闭等待连接，旧连接继续工作。旧连接缓冲中的完整命令仍由 `poll()` 正常读取，并经 `SessionSequenceGuard.accept()` 检查会话与递增序号；恢复握手的 `hello_ack.last_command_sequence` 反映已处理水位，重复命令不能绕过检查。关闭服务器释放活动连接和等待连接，即使会话停止抛错也释放监听套接字。相关合同见 [test_reconnect.py](../tests/blender_bridge/test_reconnect.py)。

[Bridge 启动入口](../wfrl/blender_bridge/__main__.py) 在平台提供时注册 SIGTERM、SIGHUP 和 SIGBREAK；Windows 的 SIGBREAK 进入同一优雅关闭流程：标记关闭、请求停止一次、继续轮询协议及清理状态，直到 `cleanup_confirmed=True` 且 `worker_alive=False` 才关闭服务器，并等待停止线程结束。关闭等待期间只接受 `run.stop` 与 `session.sync`，其他命令明确拒绝；信号合同见 [test_main_signals.py](../tests/blender_bridge/test_main_signals.py)。

当前后端源码的 `BridgeServer.poll()` 即使没有客户端也调用 `BackendSession.tick()`，继续读取训练进度、检测退出与失败并清理已结束会话的临时资源。快照保留最新状态，训练统计可以按类型合并；`lifecycle`、`safety_event` 和 `error` 使用独立有界可靠队列，不被统计挤出。可靠队列已满时先丢弃最旧的 `safety_event`，下次投递前发送非致命 `SAFETY_EVENTS_DROPPED`（`dropped_count` 为丢弃条数），之后是仍保留的最新事件，运行不因此失败；队列中没有可丢弃的安全事件而仍溢出时报告 `EVENT_OVERFLOW`、进入 `FAILED` 并停止会话。重连恢复当前状态、各类最新统计及仍保留的可靠事件，并计入等待期间的数据年龄；不承诺补回每个观察样本或完整观察历史。

可靠事件进入发送队列时，尚未发送的快照让位；尚未发送的训练统计仅在队列字节上限不足时让位。单帧能放入空队列、但剩余空间不足时，观察进入延后槽，重试时保留原等待年龄。若单帧超过协议上限或发送队列总容量，服务器丢弃该帧并尝试发送非致命 `FRAME_TOO_LARGE` 诊断。发送前重算年龄时也按此规则处理。已部分发送的帧继续使用原字节。

工作区 `hello_ack` 与 `lifecycle` 使用可选的非负整数 `state_revision`。`BackendSession.synchronization_state()` 在生命周期锁内取得状态、失败原因、版本、作业、场景与通道元数据；握手版本覆盖的历史生命周期只进入前端最近 256 条 `backend_events` 诊断，不回退当前状态、作业、场景或仪表盘。握手之后的新生命周期必须具有递增版本并遵守状态迁移约束，可靠的安全与错误事件继续单独处理。工作区 Bridge 在命令拒绝中携带原命令序号；前端只用匹配的拒绝结束待确认命令。待确认期间收到无命令序号的拒绝时，前端断开连接并要求重连同步。无版本生产端保持严格迁移校验，不能据此安全识别重连历史；完整恢复语义需要匹配的 Bridge 源码及前端构建，既有公开 ZIP 与日常安装不自动获得这些源码行为。

清理合同使用成对布尔字段 `cleanup_confirmed` 与 `worker_alive`。清理确认要求任务处于 `READY`／`STOPPED`／`FAILED`、没有存活任务、排空线程已结束，且进度读取器和所属资源已释放。停止前或停止中发现后端失败时保持 `FAILED`，清理异常或超时附加到主错误。同步快照回调失败也不能再进入 RUNNING。清理未确认时，前后端禁止重新启动、复位及重配。重试 Stop 会清理隔离 worker 仍持有的目录、算例和 IPC 套接字，或重试关闭 FLORIS driver。每次有效的 Stop 请求都返回当前生命周期，前端收到 `FAILED` 且清理仍未确认时可再次请求。排空期间只接受停止与同步。`BackendSession.stop()` 的超时须为有限非负数且不超过 `threading.TIMEOUT_MAX`。Stop 可以抢占尚未确认的 Pause／Step。迟到的暂停生命周期与快照不解除停止等待。其他动作继续等待对应的后端确认与新控制边界。

工作区 `hello_ack.last_command_sequence` 报告后端已接受的命令序号，未收到命令时为 `-1`。启动器停止重试使用该水位的下一序号；前端恢复时取本地已发送序号与后端水位的较大者，保留序号空间及严格递增校验。无该字段的兼容服务无法提供跨控制器的命令水位同步。

Formal CLI 由 `formal_process.py` 跟踪本机进程身份，包括已观测的后代及继承独立运行标识的脱离父进程；停止按 PID 与创建时间对应的身份发信号，不按进程名清理。主启动器退出后仍有所属进程时，Bridge 在轮询中报告失败并执行收尾，所属进程存活时清理保持未确认。该本机监管路径仍须在目标 MPI／FAST.Farm 环境核验，不据普通 Python 反例宣称真实求解已验收。

实时全场功率要求同一步的全部预期机组都有有限标量读数，且合计有限；任一缺测或无效都使全场值保持 `null / invalid`，通道完全未返回时为 `unsupported`。有效机组自己的功率仍可显示，真实零功率仍有效，不能以部分合计或补零掩盖缺测。Interactive 在 POSIX 平台经 `IsolatedTrainer` 和 `trainer_worker` 进入 Studio Trainer 的共享 actor、集中式 critic 路径；Formal Training 使用独立训练入口。迭代统计完整性与目标定义见[训练入口与合同](../docs/training/MAPPO_SETUP.md)。

工作区源码要求场景控制步长为有限正数、机组坐标为有限数。`scene.load` 在替换会话场景、清空观察或发布 READY 之前，验证候选场景与规范协议的完整序列化；被拒绝的候选保留原场景、观察和连接。未发出首字节的观察消息仅在 socket 可写时更新累计年龄并编码；已部分发送的帧保持不变，可靠事件与观察的队列规则保持。模式切换对动画、隐藏状态和回放历史的清理限定于当前 Scene 及其受管集合，仍拒绝操作被其他 Scene 共享的规范资源。

项目侧 Replay 从 checkpoint 的动作合同读取控制顺序、变换与边界，并校验观测、机组及运行时兼容性。Studio / Interactive 的 `tanh_scale` 与 CLI 高斯 yaw 策略的 `clip` 分别保留；单控制量不作为选择变换的依据。可识别的无版本模型按保存格式校验，元数据缺失或冲突时明确失败。[动作合同与兼容范围](../docs/training/MAPPO_SETUP.md#策略动作与-checkpoint)属于项目 Python 后端，更新后须重启 Bridge，不表示扩展安装包或既有模型的物理控制效果已验收。

Interactive 的 **Episode steps** 对应 `episode_steps`：`0` 保持单长回合，正值指定每回合训练控制步数；每回合独立预热，预热不占 `iters * n_steps` 的训练预算。快照顶层的 `payload.episode` 区分从零编号的回合；全局 `step` 不倒退，但相邻回合的结束与预热记录可以共享同一步号。曲线保留两个回合的边界点，同一回合、同一步号的修正记录替换该点。兼容输入仅在顶层字段缺失时读取 `context.episode`；显式顶层值优先，包括 `0`。仿真时间允许回零，遥测曲线在回合或时间边界断线，训练统计继续保留。[回合与 GAE 规则](../docs/training/MAPPO_SETUP.md#interactive-的采样与更新)由后端实现；配置面板和曲线变更需匹配的扩展安装载荷。

[isolated_trainer.py](../wfrl/blender_bridge/isolated_trainer.py) 的 `launcher_environment()` 移除继承的 OMPI/PMI/PMIX/OPAL/PRTE 作业身份变量，只保留 `OMPI_MCA_btl`、`OMPI_MCA_pml` 及各自以下划线连接的传输配置子项。macOS 未显式设置 BTL 时默认 `self,tcp`；未设置 TCP 接口 include/exclude 时默认 `lo0`，保留调用方的显式传输选择。后端源码需在重启 Bridge 后生效，重新安装扩展 ZIP 不会更新服务器或 MPI 环境。

工作区实时 `rotor_speed`／`generator_speed` 直接读取当前求解算例的 `RotSpeed`／`GenSpeed`，单位 rpm，不通过功率和转矩反算，也不裁剪到固定上限。缺测保留 null 与原因；运行包线监测按有效直接转速报告超速，低转矩不撤销报警。离线 MAPPO 使用保存的转速记录。真实后端场景与随包随机阵风记录属于不同运行。

工作区 G 描述符与正式 RGB 共同使用独立 HFOV／VFOV、整数画幅、K／P 和 evaluated pose；A 原生渲染按同一完整视场临时设置像素比例，并在成功或失败后恢复设置。冻结签名包含完整 `CameraParameters` 与槽位身份；输出记录 K／P、实际姿态和画幅。非自定义相机保留原生 `view_frame()` 分支。曝光子样本只在 render 返回 FINISHED 且本次新建 EXR 可读时累计，取消不会复用旧样本或写成功帧记录。

## 修改、安装与验证

`verify_frontend_completion.py` 在 `WFRL_ACCEPT_OUTPUT` 根目录下创建独立 `run-*` 子目录，并把该绝对路径传给验收脚本。成功只依据该次运行生成的 `report.json` 与前后端退出结果，已有目录中的其他报告与日志保留。POSIX 要求 Bridge 退出码为 0；Windows 停止 Bridge 时退出码可能非零，改为要求启动进程均已退出，且按本次输出路径认领的进程清理状态为 `EMPTY_CONFIRMED`。常规源码回归使用 `scripts/blender/run_regressions.py` 的新目录、源码身份、完成标记和最终结果校验。

测试或检查流程启动的工作区源码 Blender 子进程在加载工作区模块前设置 `sys.dont_write_bytecode = True`，由宿主守卫测试 [test_blender_subprocess_bytecode.py](tests/test_blender_subprocess_bytecode.py) 检查。

名称守卫 [test_static_names.py](tests/test_static_names.py) 依赖 pyflakes，CI 通过 [requirements-ci.txt](../requirements-ci.txt) 安装它，`CI=true` 时缺少该依赖会使测试失败。本地未设置 `CI` 且未安装 pyflakes 时该测试跳过；从 Git 根目录运行 `python -m pip install -r requirements-ci.txt` 安装依赖后，用 `PYTHONPATH=blender_frontend:. PYTHONDONTWRITEBYTECODE=1 python -m pytest blender_frontend/tests/test_static_names.py -q -p no:cacheprovider` 单独运行。

维护修改应作用于规范源；`protocol.py` 来自 `wfrl/blender_bridge/messages.py`，内置 `_vendor/lidar/` 读取器来自 `wfrl/lidar/`。不要手改生成副本或替换冻结模型及正式资产来消除校验失败。

扩展源码（`_vendor/` 与 `assets/` 除外）的文件系统文本读写显式使用 `encoding='utf-8'`，包括 `Path.read_text`、`Path.write_text` 和文本模式 `open`，不依赖平台默认编码；宿主测试 `test_text_io_encoding.py` 以 AST 扫描强制该约定，二进制读写及 `os.open` 不在范围内。产品代码的 `blender_frontend/wfrl_blender/`、`wfrl/` 和 `scripts/` 另由 `test_text_encoding_guard.py::test_product_text_io_has_explicit_encoding` 扫描：文本文件、socket 文本流和启用文本模式的 subprocess 调用须显式指定编码；未指定的调用统一使用 UTF-8，既有明确格式编码保留。本地编码例外在该测试的逐调用白名单中说明原因，并拒绝失效条目；测试目录不纳入产品守卫。JSON 结果与状态文件统一通过 [atomic_json.py](wfrl_blender/atomic_json.py) 的 `write_json(path, value, *, mkdir=False)` 写入：按 UTF-8、`ensure_ascii=False`、`indent=2`、`allow_nan=False` 和末尾换行写出。已编码的姿态 JSON 等文本使用同模块的 `write_text(path, text, *, mkdir=False)`，按 UTF-8 保留原字符串，不追加或转换换行；调用方可将其导入为 `write_atomic_text`，与文件系统文本 API 区分。逐帧记录使用 `write_json_array(path, metadata, key)`，在上下文中逐条追加指定数组的样本，成功退出时完成 JSON 并提交。三个接口共用目标目录内的随机临时文件、`flush`、`fsync`、`os.replace` 与失败清理逻辑；Windows 上目标文件被其他句柄占用而 `os.replace` 抛出 `PermissionError` 时，按 0.05／0.1／0.2／0.4 s 退避最多再试 4 次，仍失败则抛出原异常并删除临时文件，POSIX 不重试；临时文件以 `os.open(..., 0o666)` 创建，新文件权限按进程 umask 确定，与普通文本写入一致，覆盖已有普通文件时保留其权限位，不修改进程 umask；需要保密的作业文件由其所在的 0700 目录限制访问；仅需要创建父目录的调用方传 `mkdir=True`。

```bash
python3 scripts/blender/build_extension.py --output outputs/frontend-extension-build
python3 scripts/blender/validate_frontend_package.py --output outputs/frontend-extension-validation --blender "/Applications/Blender.app/Contents/MacOS/Blender"
```

从仓库根目录按需要选择打包命令或隔离验证命令。验证使用独立的新目录或空目录，并自行构建待检 ZIP。其他平台须将 `--blender` 指向本机的可执行文件。构建生成 ZIP、SHA-256 与逐文件 inventory，默认拒绝任一同名产物已存在的输出，包括断符号链接。使用新目录保留各包身份；明确需要替换时使用 `python3 scripts/blender/build_extension.py --output outputs/frontend-extension-build --overwrite`。文件在同一文件系统的临时目录中完成后逐个发布，ZIP 最后发布；普通发布异常恢复原产物，恢复冲突保留备份并报告位置，不保证断电或进程强制终止时三文件整体原子性。验证工具默认构建、隔离安装并执行后台检查；`--build-only` 仍会构建 ZIP。包验证在所有平台拒绝 inventory 中的绝对路径、`..`、反斜杠、驱动器前缀、`<>:"|?*`、以空格或点结尾的路径分量及 Windows 保留名（`CON`、`PRN`、`AUX`、`NUL`、`COM1`–`COM9`、`LPT1`–`LPT9`，不分大小写与扩展名），并按 `casefold()` 判定重名。纯文档任务仅检查格式、引用、身份与要求一致性。

`build_farm_flex_delivery.py` 的自定义风场交付按源 manifest 身份选择结果载荷：规范源保留匹配的叶片响应、同源纹理及默认双束／TLS；其他来源不继承这些固定源结果。显式提供的双束结果仍须与自定义源完整匹配。同源纹理入口只有在场景源身份匹配且载荷存在时可用，已经激活的纹理仍可退出到几何模式；省略结果不表示其精度通过。

同源纹理首次导入按事务登记新建对象、网格、镜头、材质、图像、动画和文本等资源。失败时恢复场景元数据并回收无外部用户的自有数据，保留预存数据、其他场景引用及用户保留的资源；回收失败保留显式登记供重试，不执行全局孤立数据清理。

ZIP 包括 MAPPO 源、旧法和 TLS 结果层、规范示例、NREL 缺陷编辑器及生成的协议／读取器。公开 0.3.18 源码的复建结论仅属于该版；本地载荷、公开附件和已安装文件必须分别匹配 inventory 与 build-info，不用 Git 提交或版本字符串替代。

按[维护与验证入口](../.agents/skills/windfarm-blender-dev/references/verification.md)选择宿主、后台、窗口与隔离安装检查。源码导入不证明安装版正确，后台通过不证明可见交互或物理精度。每项测试记录实际模块、输入、环境、输出和终止状态。

[自动检查](../docs/development/自动检查.md)说明 GitHub Actions 的触发条件、宿主依赖、后台回归选择及本地复用命令。README 的发布身份摘要由交付与安装记录生成；`scripts/ci/check_release_identity.py` 默认只检查，显式 `--write` 才同步标记内的摘要。

工作区源码的 [performance.py](wfrl_blender/performance.py) 默认关闭，仅在启用后汇总 CPU 回调耗时与工作量。`flex.deformation_cache` 计时位于 `deformed_at()`，包含缓存查询、命中返回及未命中计算；`flex.rebind_blade` 独立计时。`flex.cache_hit` / `flex.cache_miss` 记录源帧形变缓存，`flex.update_cache_hit` / `flex.update_cache_miss` 记录同刻几何缓存；`flex.mesh_writes_skipped` 记录已核对原生坐标而跳过的写入。`flex.participating_turbines`、`flex.blade_updates`、`flex.vertices_written`、`flex.tower_vertices_written` 和 `flex.measurement_points` 分别记录参与机组、实际整叶写入、实际塔筒写入及隐藏叶尖采样工作量。计时可嵌套，不能相加推算总帧耗时，也不能把计数或后台耗时换算成视口 FPS。

`performance` 的 X100／相机入口包括 `x100.validate`、`camera.render_group`、`camera.simulation_state_hash`、`camera.snapshot_readback` 和 `camera.write_png`。通过 `performance.configure(True)` 显式开启，`performance.snapshot()` 读取计数、总量、最大值和均值；不存逐帧历史或声称已有p95／p99。`snapshot_readback` 包含图像快照工作，不能当作GPU硬件专用计时。同步取样校验复用、窗口重绘、RotorClock参数原子性以及相机保留现有架构的依据见[独立优化与测量范围](../docs/blender/发布状态与验证范围.md#独立优化与测量范围)。

播放基准保留原始墙钟观察时长和帧率分母，另列主动暂停、扣暂停后的运行观察和停滞时长；场景与各路推进间隔均扣除经过验证的主动暂停，汇总保留暂停区间。`peak_rss_mib()` 将 Linux 的 KiB 和 Darwin 的 bytes 统一为 MiB。历史峰值之差不代表当前驻留内存增长，也不能证明无泄漏。

`runtime.py` 保持 50 ms 的后端轮询预算，在消息、姿态、连接／控制状态、遥测有效性或异步结果变化时请求刷新对应场景。训练数据年龄按整秒刷新，并保留各通道独立过期边界；过期不依赖新消息到达。原生播放和手动运动负责自身画面，空闲轮询不额外刷新全部视口。

完整播放需要每路推进与终段证据；超时、缺绘制、错误和意外回跳不能判为通过。`POST_PIXEL` 是视口绘制回调，不是显示器扫描输出。近两秒采样、GPU 事务复用、固定 60 Hz 时间轴和暂停时稳定刷新均不能替代完整片段 FPS。

### Windows 支持范围

- 扩展构建产物发布依赖硬链接及相应排他提交语义，目标卷需支持。见 [`_publish_outputs()`](../scripts/blender/build_extension.py)。`test_extension_output.py`、`test_extension_package.py` 中依赖该发布语义的用例在 `os.name == 'nt'` 时跳过；这不表示 Windows 发布链路已验证，其他宿主用例仍运行。手动 Down 视频由 `manual_down_jobs.py` 在私有目录完成 MP4 与逐帧 JSON，经 `video_output.publish_staged()` 暂存至目标文件系统后排他提交；发布合同与失败回滚见[手动 Down 导出](#手动-down-相机与导出)。
- `.command` 和 macOS shell 入口只适用于 macOS。见 [`.command` 入口示例](../scripts/blender/打开净空雷达演示.command#L4)、[`run_wfrl_macos.sh`](../scripts/blender/run_wfrl_macos.sh#L1) 和 [`verify_macos.sh`](../scripts/blender/verify_macos.sh#L1)。
- 已有 MP4 导出在 Windows 上按设备、inode、大小和 mtime 判定源文件身份，不比较 ctime；POSIX 另比较 ctime，以发现保留 mtime 的内容修改。
- Launcher 在 Windows 上以 `CREATE_NEW_PROCESS_GROUP` 启动并发送 `signal.CTRL_BREAK_EVENT` 请求停止，接收进程须与发送者共享控制台。Bridge 的 `__main__` 注册 SIGBREAK 并等待后端清理确认；前后端联合验收仍以进程退出和 `EMPTY_CONFIRMED` 为准，不能仅凭信号发送成功或某个退出码判断清理完成。
- Formal 训练进程在 Windows 上同样以 `CREATE_NEW_PROCESS_GROUP` 启动。停止时先向其根进程组发送 `CTRL_BREAK_EVENT`，超时后结束全部归属进程；Windows 没有 SIGKILL，强制阶段使用 TerminateProcess。该路径只有模拟 Windows 的宿主测试覆盖。
- `wfcrl` 优先检查 `WFCRL_FASTFARM_EXECUTABLE` 指定的文件。Windows 随后依次检查 Python 解释器所在目录、相对进程工作目录的 `simulators/fastfarm/bin/FAST.Farm_x64_OMP_2023.exe`、解释器目录下的 `Library/bin/FAST.Farm.exe` 和 `PATH` 中的候选文件。
- [.gitattributes](../.gitattributes) 对 `wfrl_blender/assets/` 与 `wfrl_blender/_vendor/` 关闭换行转换，保证检出字节与完整性摘要一致。
- 宿主测试的 venv 路径、Python 工具夹具和符号链接辅助位于 [tests/_platform.py](tests/_platform.py)；无法创建符号链接时相关用例跳过并附原因。
- Windows 上的前端宿主测试在 `windows-host` 任务中非阻塞运行。见 [Windows 前端宿主检查](../docs/development/自动检查.md#windows-前端宿主检查)和[工作流任务](../.github/workflows/checks.yml)。

上述为本地实现与测试选择的支持范围，不表示 Windows 原生 Blender、GPU、真实媒体或 FAST.Farm／MPI 已完成联合验收。仓库根测试的统一入口与平台跳过范围见[自动检查](../docs/development/自动检查.md)。

## Blade Recon 与重建对照

外部 `blade_recon` 提供研究算法，扩展只读取已保存结果，不在查看时拟合。材料点候选独立结果为 Patch **2/8**、Crack **7/8**（87.5% < 90%）、跨相机 RGB **0/264**，真实同材料点三维误差 `null`，保持 `FAILED_GATE / NOT_ACCEPTED`。数据与限制见[材料点对应研究](../blade_recon/docs/材料点对应实验报告_2026-10-11.md)；该研究没有替换扩展正式 601 样本资产。

“叶片三维重建”标签与 MAPPO 页共用完整风机几何／同源纹理入口。扩展默认注册只启用共享显示属性和同源重建运行时；独立算法研究导入由显式脚本管理，不自动恢复单独叶片场景。`blade_recon_review.py`、`blade_recon_surface.py` 和 `blade_recon_inspection.py` 保留算法读取、网格、纹理与观察工具。打包仅交付同源重建资产，独立合成样例及其分屏适配器不进入扩展载荷。

独立重建与表面查看器把时间轴第 N 帧映射到第 N 个保存样本。两者在导入和恢复时校验相邻时间差为 `1 / fps` 秒，源帧编号允许跳号。`ReconSequence` 也可供按时间戳寻址的适配器读取非均匀样本。独立重建烘焙的 `Sample0001` 始终保存首个样本的几何。

独立重建场景按所选输入相机的标定宽高设置渲染尺寸，概览视角使用第一台输入相机的画幅。水平焦距由 `fx` 决定，场景的像素纵横比 `pixel_aspect_y / pixel_aspect_x = fx / fy` 使垂直视场与 `fy` 一致。逐样本标定使用当前保存样本的参数。

统一入口 **MAPPO → 打开几何重建示例…** 使用 `assets/examples/mappo_reconstruction_split.blend`，在同一完整风机分屏切换几何／同源纹理。右侧塔筒、机舱、轮毂与机械细节共享源 T1 结构，只有三片叶片属于重建估计。`split_turbine_context.py` 独立管理共享结构的变换与可见性，T2/T3 选择不得隐藏右侧结构。

整机取景使用塔筒、机舱与三叶片的完整范围；退出右侧相机后，绕转枢轴位于对应显示坐标系中的源 T1 转子中心。两侧可用画布宽度计入侧栏占用，手动近景不因播放或侧栏展开而重新对准运动中的材料点。

`split_reconstruction.py` 管理布局生命周期，`split_reconstruction_timing.py` 定义固定映射，`split_reconstruction_ui.py` 提供统一控制与左下角 HUD。601 个保存状态来自 10 Hz 重建，使用固定 60 Hz 时间轴，每个样本保持 6 帧；MAPPO 源为 40 Hz。两侧同步播放、暂停和步进，在末帧停止。点击“重新播放”从起点同步播放。

工作区内附的[同源包](wfrl_blender/assets/blade_recon_mappo_tex/manifest.json)用 `DesignRotor` 还原封装设计截面及随桨距旋转的预弯。贴图输入保留机舱遮挡标注，载入与重开按截面核对半径、周长和前缘弧长比例。解析截面保存场景仍可恢复。求解器和显示端的[几何比较](wfrl_blender/assets/blade_recon_mappo_tex/model_compatibility.json)要求截面参数、面、float32 UV 逐位一致，设计截面允许顶点及轴线最大分量差不超过 1e-9 m。解析截面仍要求逐位一致。

当前源码的 `split_mappo_texture.refresh()` 复用已校验的对象与结构绑定；来源对象、网格、保存清单或摘要变化时完整校验，文件加载、撤销与重做清缓存。只在矩阵、网格或全局可见性变化时写入，不重复激活显示设置或扫描全部场景。研究用 `split_surface_texture.py` 只存在于工作区，不进入安装包；它已被导入时，`split_reconstruction` 的文件加载与撤销／重做处理同样清除其运行时会话，使其从恢复后的 ID 重新读取，未导入时不加载该模块。

中段／叶尖观察点只定位一次，手动缩放、平移、绕转后继续播放保留用户视图。右侧处于相机视图时，窗口或侧栏尺寸变化稳定后自动适配取景；播放期间暂缓，暂停后按最后一次布局执行一次，透视／正交自由视图不受自动适配影响，完整取景等显式操作照常执行。原始／增强显式切换回两侧整机；模式切换保留时刻、播放状态和有效视角。保存重开恢复当前模式、显示、时间与视角，不重放按钮取景动作。侧栏只提供完整风机几何与同源纹理。

独立纹理检查与同源分屏共用 `atlas` 侧面三角形查找。查找读取网格中保存的 UV，在半径对应的截面带内按重心权重定位，跳过 UV 退化面。接缝处同时命中多个面时，独立检查优先选择面序最靠前的三角形，同源分屏优先选择首个匹配的周向偏移（0、+1、−1）。分屏按叶片、半径与周向坐标缓存命中的顶点和权重。

便携场景保存 `__WFRL_BUNDLED_MAPPO__` 与 manifest SHA-256，依据实际安装目录匹配 `assets/mappo/`，含 packed 天空／地表图，无 linked libraries。失效路径只恢复相同来源；不匹配则清空并报错，不改成任意默认包。打开入口保留 Blender 原生未保存确认，验证使用副本，不覆盖规范场景。

同源纹理为 `SAME_SOURCE_SIMULATION`，绑定来源、模型、图集与全部样本绝对时钟。embedded 数据和 packed 图片用于保存恢复。未观测 texel 保持透明；增强和放大不增加分辨率，条带、接缝、叶尖错贴与拖影如实保留。人工观察点不构成自动检测或科学精度通过。
