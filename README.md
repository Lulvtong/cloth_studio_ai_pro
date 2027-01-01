# Cloth Studio AI Pro · 阶段 1 可运行原型（v0.8.0）

面向 **Blender 5.2+** 的布料模拟插件：Blender 纯 Python 扩展负责界面/呈现，独立 **C++20 `cloth_engine`** 负责布料 XPBD 求解、碰撞、烘焙与 `.cspc` 缓存。**不调用 Blender 自带 Cloth 求解器。**

## 已实现（v0.2.0）

- **独立引擎**（`engine/`）：C++20，无第三方运行时依赖；自研 JSON 解析、32 字节帧头协议 + CRC32、CPU XPBD（边距离拉伸、弯曲、固定点、平面/球体碰撞与摩擦、子步/迭代、确定性、稳定性检查）；**v0.2.0 新增**：空间哈希 + 顶点-三角面布料自碰撞（厚度可调、上一子步判侧防穿透）、BVH 静态三角网格碰撞体（`mesh_colliders`）、`GRAB` 抓取控制（释放后保留速度继续摆动）；`.cspc` v1 缓存（SHA-256 参数哈希、CRC、完成标记、tmp + 原子替换）；Windows 命名管道 / Linux UDS；状态机与命令幂等；可选 CUDA 设备探测与最小误差自检 kernel（未接入求解器，默认关闭）。
- **Blender 扩展**（`blender_addon/`）：`blender_manifest.toml`（Blender ≥ 5.2.0、GPL-3.0-or-later、按平台分包）、6 个顶层面板（含 5 个高级子面板，共 11 个面板类）、实时预览定时器、时间轴缓存播放与渲染前 handler、诊断导出、中英文材质的物理预设与渲染材质分离；**v0.2.0 新增**：自碰撞开关/厚度/碰撞迭代、碰撞集合 `ClothStudio_Colliders`（新建/加入选中/移出选中）、鼠标抓取布料模态操作符（左键拖动、松开摆动、右键/Esc 取消）与抓取半径。
- **构建/打包/测试脚本**：`scripts/build_linux.sh`、`scripts/build_windows.ps1`（MSVC + 可选 CUDA）、`scripts/build_windows_cross_linux.sh`（mingw-w64）、`scripts/package_addon.py`、`tools/blender_smoke_test.py`、`tools/blender_state_recovery_test.py`、`tools/blender_physics_v2_test.py`。

## v0.8.0 新增（M1 核心稳定化 + 数据契约；仍为 Blender 5.2+ 插件 + C++20 引擎）

- **产品形态不变**：唯一前端为 Blender 5.2+ 扩展，求解器为独立 C++20 `cloth_engine`；**不做 Qt6/独立软件**。
- **GPU 数据传输精简**：`GpuBackend` 新增可选快速同步接口（`download_collision_state` / `download_velocities` / `upload_velocities`），OpenCL 后端实现；`Solver::run_gpu_step` 碰撞阶段只同步位置+上一位置，子步末只同步速度，子步间只上传速度，旧版 `download_state`/`upload_motion` 不再在正常路径调用（每子步约 9 次 buffer 读写降至 5 次；`--self-test` 的 `gpu-transfer` 断言 `DownloadState=0`、`UploadMotion=0`）。旧后端未实现快速方法且不报错时回退旧接口；报错则直接传播。
- **运行时故障注入与测试后端**：新增仅测试用 `FloatCpuGpuBackend`（float32 顺序模拟 OpenCL 预测+距离约束，**不是真实 OpenCL 实现**），支持 10 个阶段故障注入、调用计数和快速路径开关；环境变量 `CSP_TEST_GPU_SIM=1` / `CSP_TEST_GPU_FAULT=<stage>:<after_steps>[:<call>]` 仅用于回归。服务器在初始化失败与运行时失败回退 CPU 时广播 `WARNING`（`code=W_BACKEND_FALLBACK`）；插件 Diagnostics 面板新增“最近告警”显示，`props.last_warning` 与诊断导出 JSON 同步记录。新增 `test_runtime_fallback_warning.py` 验证：故障步由 CPU 完成、后续步继续、告警只发一次、初始化失败也告警。
- **GarmentDocument v1 最小契约冻结**：新增 `schemas/garment_document_v1.schema.json`（JSON Schema Draft 2020-12）、样例 `examples/garment/rect_two_piece_v1.json`、C++ 校验接口 `engine/garment/include/csp/garment.h` / `garment.cpp`、CLI `cloth_engine --validate-garment <document.json>`；文档 `docs/M1_GarmentDocument_v1契约.md`。样例通过 jsonschema（0 错误）与 C++ 校验（1 面料/2 版片/1 缝线/1 Pin，`errors=[]`、`warnings=[]`）。
- **DXF-AAMA 子集与约束 Delaunay spike**：新增 `engine/garment/include/csp/dxf_spike.h` / `dxf_spike.cpp`、CLI `--dxf-spike`、样例 `examples/garment/dxf/*.dxf`、回归 `test_dxf_cdt_spike.py` 与结果 `docs/DXF_CDT_Spike_0.8.0.json`。支持扁平 ENTITIES 的 `LWPOLYLINE`/`POLYLINE+VERTEX+SEQEND`/`LINE`/`POINT`、`$INSUNITS`、AAMA 层 1/11/7/8/14/4/80–83；自研孔桥接 + ear clipping + Lawson flips。三个样例（带孔矩形 0.84 m²/8 三角形/最小角 21.80°、凹 L 形 0.64 m²/4 三角形/1 次翻转、毫米制旧式 POLYLINE 0.02 m²/2 三角形）全部 `triangulation_ok=true`、面积误差 ≤1e-9。第三方许可评估与 M3 选型建议见 `docs/DXF_CDT_技术选型Spike.md`（首选评估 CDT/MPL-2.0 或 poly2tri/BSD-3-Clause；否决 Triangle 商业许可与 CGAL）。
- **残差控制器设计定稿**：`docs/残差控制器设计_M1.md` 定义归一化残差 `residual_normalized=max(普通拉伸/剪切/弯曲 |len-rest|/rest)`、迭代优先→子步的升档规则、低残差持续 `n_down` 帧才降档、滞回+冷却、预算控制器优先（仅实时 RUNNING 生效；烘焙/手动 STEP/逆向拟合固定精确质量）、协议可选字段与 M2 验证/标定计划。**本版仅设计定稿，未实现控制器代码，默认行为不变**。
- **验证（Linux x64 云主机 + Blender 5.2.6 LTS headless）**：统一回归 16 项全 PASS（引擎 `--self-test` + 14 个 Python 回归 + Blender source smoke，`docs/物理回归_0.8.0.json`）；界面结构检查 11 面板 `errors=[]`、Diagnostics 显示“最近告警”（`docs/界面结构检查_0.8.0.json`）；内存 soak 四阶段斜率均 `0.0 MB/次`（`docs/内存Soak_0.8.0.json`）；Linux 安装包冒烟通过（见 `docs/验证_Blender安装包冒烟测试_0.8.0.json`）；Windows 为 Zig 0.17.1 交叉编译并通过 PE/版本/无 AVX 静态检查（`docs/Windows交叉编译静态检查_0.8.0.json`），**未在 Windows 实机运行**。
- **未验证/边界**：本机无 OpenCL 设备/运行时，真实 OpenCL/CPU 语义对照工具 `tools/opencl_semantic_compare.py` 已运行并输出 `status=skipped`（`docs/OpenCL语义对照_0.8.0.json`）；FloatCpuGpuBackend 仅验证测试管线与故障注入，不冒充真实 OpenCL 结果。M1 未实现版片编译/2D 编辑/DXF→GarmentDocument 导入；M2–M5（残差控制器代码、FEM、2D 版片工作区、真实多厂商 GPU 验收等）未实施；`docs/v0.7.0_实现与验证报告.md` 仅代表 v0.7.0 历史交付。

## v0.7.0 新增（P0 可运维性三项：内存观测 / 中文错误提示 / 缓存深度校验）

- **引擎内存观测（协议向后兼容）**：`STATE`、`CAPABILITIES` 与 `FRAME_RESULT.stats` 新增 `engine_memory: {rss_mb, peak_rss_mb}`；引擎进程内最多每 0.5 秒采样一次（Linux 读取 `/proc/self/status` 的 `VmRSS`/`VmHWM`；Windows 动态解析 `GetProcessMemoryInfo`，不新增 DLL 导入依赖），读取失败返回 `null`，不影响模拟。Blender `6 · Diagnostics 诊断` 面板显示“引擎内存：当前 xx MB / 峰值 xx MB（进程 RSS，不含 Blender）”；旧引擎不返回或读取失败时显示“未知”，不当作错误。诊断导出 JSON 新增 `engine_memory` 字段。
- **内存生命周期 soak**：新增 `tools/bench_memory_soak.py`，四阶段覆盖同规模场景重建、大/小场景切换、碰撞体网格更新、高频碰撞体变换。Linux 基线（`docs/内存Soak_0.7.0.json`）：同规模 8 次重建（预热后 6 点）RSS 斜率 `0.0 MB/次`，碰撞体网格更新 10 次 `0.0 MB/次`，200 次变换 `0.0 MB/次`，阶段峰值 6.5 MB；大/小场景切换后小场景 RSS 保持 6.375 MB 属高水位保留，不当作泄漏。阈值按首次基线校准为 `0.01 MB/次`（RSS 采样分辨率 0.001 MB），不是性能指标承诺。
- **中文“人话”错误提示层**：新增纯 Python `blender_addon/errors.py`，`humanize_error(code, message, suggestion)` 返回 `summary/action/detail`，覆盖求解发散/NaN、网格/拓扑错误、200 万三角预算、自碰撞厚度为 0、状态错误、缓存损坏/不完整/缺帧、引擎未找到/连接失败等；`format_error` 输出“中文摘要 + 处理动作 + 原始详情”。原始 `[code] message | 建议: suggestion` 保留在 `props.last_error_detail` 与诊断导出 JSON（`last_error` + `last_error_detail`），未知错误回退原信息。新增 `blender_addon/tests/test_error_hints.py`。
- **缓存全帧深度校验**：`CspcReader.verify_all(progress=None)` 顺序逐帧核对帧号、数据大小与 CRC32，只读且不保留帧数据；`5 · Cache` 新增“校验缓存”按钮（`cloth_studio_ai_pro.verify_cache`），成功显示“缓存完整：N 帧校验通过”，损坏显示“校验失败：首个损坏帧 X（E_CACHE_CRC）”并给出中文处理动作；校验只报告、不删除也不改写缓存，`.cspc` v1 格式不变。
- **验证**：统一回归 13 项 PASS（`docs/物理回归_0.7.0.json`，新增错误提示单测）；Blender 5.2.6 界面结构检查 11 个面板 `errors=[]`（`docs/界面结构检查_0.7.0.json`）；headless 冒烟包含引擎内存、校验缓存与中文错误提示并通过；Linux 安装包冒烟通过（见 `docs/验证_Blender安装包冒烟测试_0.7.0.json`）。
- **未验证/边界**：Windows 0.7.0 为 Linux 上 Zig 交叉编译并通过 PE 导入表/指令集静态检查，**未在 Windows 实机运行**；OpenCL 未改动、未做 GPU 实机复测；内存读取不支持的平台显示“未知”；缓存校验为同步读取，缓存很大时 Blender 界面可能短暂停顿；P1（逆向拟合多起点、压力基准矩阵）与 P2（Solver 特征钩子、`.cspc` v2 分块）未实施。

## v0.6.3 新增（界面重排 + CPU 底层性能优化）

- **侧边栏界面重写**：6 个顶层面板（`1 · Engine 引擎`、`2 · Cloth 布料与场景`、`3 · Simulation 模拟`、`4 · Collision 碰撞`、`5 · Cache 缓存与导出`、`6 · Diagnostics 诊断`）+ 5 个 Simulation 高级子面板（Physics / Material / Seams / Inverse 默认折叠 / Quality 默认展开）。快速开始框集中到布料面板；数值对齐、中文按显示宽度换行、大按钮加高、说明文案精简。
- **界面结构检查**：新增 `tools/blender_ui_check.py`，在 Blender 5.2.6 headless 中真实执行 11 个面板的 `draw()`，`ok=True / panel_count=11 / errors=[]`（`docs/界面结构检查_0.6.3.json`）。
- **CPU 引擎 ①：消除每子步 lambda 清零**：模板化 `solve_stretch` / `solve_bend`（首迭代按 0 读、末迭代不写回）+ 端点位置快照，删除每子步约 14.4 MB 的 `std::fill` 写流量。
- **CPU 引擎 ②：自碰撞空间哈希 CSR 化**：两遍构建连续 cell 三角形数组，逆序遍历保持旧链表候选顺序；典型 5476 顶点场景 3 轮交替 A/B：单层步耗时 `22.25 → 19.70 ms（-11.4%）`，双层重接触 `36.57 → 30.39 ms（-16.9%）`，碰撞耗时分别 `-19.7% / -22.4%`，自碰撞接触数峰值 10615 一致；25 帧结果与 0.6.2 最大位置差 0.0 m。
- **四档规模 A/B**（Linux CPU 单线程、无碰撞、3 轮交替）：10k `-3.18%`、50k `-3.88%`、150k `-2.24%`、300k `-2.81%`。
- **验证**：全量回归 12 项 PASS（`docs/物理回归_0.6.3.json`），详见 `docs/性能与界面优化报告_0.6.3.md`、`docs/性能优化_对比_0.6.2_vs_0.6.3.json`、`docs/性能验证_自碰撞_0.6.2_vs_0.6.3.json`。
- **未验证**：Windows 0.6.3 为 Zig 交叉编译（已检查版本/导入表/无 AVX，但未在 Windows 实机运行）；GPU/OpenCL 未改动未实测；界面未做带窗口的视觉走查。

## v0.6.2 新增（一键恢复初始状态）

- `2 · Cloth 布料` 面板新增 **“一键恢复初始状态（最开始的样子）”**（模拟面板“恢复初始”同功能）：停止/重置引擎到帧 0、清空预览、关闭缓存回放，并把每件布料网格顶点恢复到提交场景时保存的初始快照；视口布料会真正变回最开始的样子。
- 无引擎连接时也可从本地快照恢复；支持多件布料（逐对象恢复）；诊断摘要同步复位。
- Blender 5.2.6 headless smoke 新增 B9 重置/重启测试：恢复后顶点最大差异 0，重启后可再次模拟，再次恢复仍为 0；全量回归 12 项通过（`docs/物理回归_0.6.2.json`）。
- 详见 `docs/使用说明.md` v0.6.2 段与 `docs/验证_恢复初始状态_0.6.2.json`。

## v0.6.1 新增（CPU 性能优化）

- 四档规模（10k/50k/150k/300k 顶点）Linux CPU 单线程 3 轮交替 A/B 中位步耗时分别下降 **18.0% / 18.1% / 16.4% / 17.2%**；原始数据 `docs/性能优化_对比_0.6.0_vs_0.6.1.json`。
- 约束求解热循环：按 h 缓存 `alpha`/`inv_denom`，去掉每约束每迭代 2 次除法；约束记录从 24 字节缩为 16 字节（冷/热分离）。
- 质量诊断：拆分普通边/剪切循环、预计算 `1/rest`；固定点索引表；最终迭代跳过 λ 回写；预测常量外提；`-fno-math-errno`。
- 全量物理回归 12 项通过（含新增诊断精确性/确定性测试）；详见 `docs/性能优化报告_0.6.1.md`。

## v0.6.0 新增（V2.0 第一轮研发）

- **P0-03**：`GpuBackend` 统一 GPU 抽象接口，`OpenCLAccel` 实现，Solver 通过接口调用；CPU 参考/回退保留。
- **P0-04**：移除约束迭代内 `clFinish`；`reset_lambdas` 优先 `clEnqueueFillBuffer` 设备端清零（无入口回退主机写零）。Linux 无 OpenCL 平台，GPU 收益待 Windows 实机复测。
- **P0-05**：每步新增 `collision_max_depth` / `self_collision_max_depth` 穿透深度诊断并在 Blender 面板显示。
- **P0-06**：各向异性拉伸原型：`anisotropic` + 经/纬柔量 + 经向轴，按边方向 cos² 混合；Blender 面板可开关配置。
- **P0-07**：`tools/bench_engine_scales.py` 四档基准（10k/50k/150k/300k）与原始 JSON；Linux CPU 中位步耗时 1.60/8.29/25.81/52.84 ms（1 子步 2 迭代，无碰撞）。
- **P0-08**：`tools/run_physics_regression.py` 统一回归（含 9 个 Python 测试 + Blender smoke）全 PASS。
- **P0-01/P0-02**：`docs/V2_0_第一轮研发审计.md` 模块依赖图、XPBD 数学/单位审计与风险清单。
- 详见 `docs/使用说明.md` v0.6.0 段与 `docs/验证_第一轮V2_0_0.6.0.json`。

## v0.5.0 新增（剪切约束 / 质量诊断 / 资产包导出）

- **剪切约束**：从 Blender 四边形的非三角边对角线自动生成 XPBD 剪切约束（`CREATE_SCENE.shears`，`SCENE_CREATED.shear_count`），并入 stretch 约束缓冲，CPU/OpenCL 共用内核。
- **面料预设扩展**：新增 `剪切柔量`；新增雪纺/帆布/尼龙预设（全为估算起步值，非实测）；泊松比、经纬异性、迟滞仍待后续。
- **质量诊断**：每步回传拉伸最大/最小/平均比、缝线最大/平均误差、拉伸/剪切/缝线约束数、稳定性；Simulation 面板实时显示并给出过度拉伸/压缩/缝线未闭合告警。
- **资产包导出**：`pattern.json`（版型/缝线/剪切/固定点/材质/质检快照）+ 可选 `obj_sequence/frame_*.obj`（来自烘焙缓存）+ `bundle_report.json`。
- **测试**：`test_shear_diagnostics.py` 通过（25 条剪切约束，平均拉伸比 1.001，缝线误差 0，稳定）；Blender 5.2.6 headless smoke 通过（225 条剪切约束 + 正常模拟/烘焙）；资产包导出测试通过（4 帧 OBJ）。Windows GTX 970 实机待桌面在线复测。
- 详见 `docs/使用说明.md` v0.5.0 段与 `docs/验证_剪切诊断导出_0.5.0.json`。

## v0.4.0 新增（MD 风格缝线 Seams）

- **缝线约束**：XPBD 零静止长度距离约束（通用距离约束 rest=0），直接并入 stretch 约束列表，CPU 参考求解器与 OpenCL 共用同一约束缓冲。引擎 `CREATE_SCENE` 新增 `seams: [{a,b,compliance}]`，`SCENE_CREATED` 返回 `seam_count`；越界/自连接非法索引拒绝。
- **Blender 面板**：`3 · Simulation 模拟` 新增 `Seams 缝线`：选择布料 A/B + 自动配对最大距离 + 缝线柔度 → `自动生成缝线（边界最近配对）`（KD-Tree 匹配两块布料开放边界最近顶点）→ 重新一键准备并开始。场景信息显示 `缝线 N`。
- **测试**：`blender_addon/tests/test_seams.py` 通过（8 对缝线 47 帧后平均距离 0.000000 m；越界索引 E_INVALID_MESH）；Blender 5.2.6 headless 自动配对 + 预览通过（8 对，30 帧后约 5.8e-12 m）。Windows 实机与 OpenCL 缝线路径待桌面在线复测（Linux 无 OpenCL 平台），标记为实验性待实测。
- 详见 `docs/使用说明.md` v0.4.0 段与 `docs/验证_缝线_0.4.0.json`。

## v0.2.0 新增（自碰撞 / 碰撞集合 / 鼠标抓取摆动）

- **自碰撞**：碰撞面板“启用自碰撞”（默认开）、“自碰撞厚度”（默认 0.004 m）、“碰撞迭代”（1–16，默认 1）；实时预览与烘焙缓存均生效，统计栏显示 `自碰撞 N`。
- **碰撞集合**：参考 Blender Physics 的碰撞与集合交互；新建 `ClothStudio_Colliders` 集合，选中任意网格物体→“加入选中到碰撞集合”，引擎按修改器后的世界网格构建 BVH 做静态点-三角面碰撞；“移出选中”可移除。
- **鼠标抓取**：Simulation 面板点“鼠标抓取布料（点击视口）”，左键点击布料并拖动，抓取半径内顶点跟随鼠标；松开左键后带速度释放并继续摆动；右键/Esc/失焦取消。
- 详见 `docs/使用说明.md` 第 2.1 节与 v0.2.0 修订记录。

## v0.2.1 新增（性能 / Pin 开关 / 布料集合 / 移动碰撞体 / 抓取修复）

- **自碰撞提速**：自碰撞用扁平开放寻址哈希网格 + 查询 AABB 早删，仅在每个子步最后一次约束迭代执行（每帧 32 次 → 4 次）；Linux 2 核基准 5476 顶点、开自碰撞：单层 74×74 中位 27.6 ms/步（优化前约 375–393 ms），双层 37×74 重接触中位 45.3 ms/步。统计栏的 `步耗时/碰撞/自碰撞` 为引擎真实值。
- **Pin 固定开关**：Simulation 面板新增“解除固定（自由下落）/ 恢复固定（Pin）”按钮；自动固定点会存快照，重提交不会误把落地后的顶点当新固定点；`enable_pins` 默认开。
- **布料集合**：Scene 设置新增“布料集合”（`ClothStudio_Cloth`），支持“新建布料集合 / 加入选中 / 移出选中”；集合内多个网格合并为一块布料一起解算并开启自碰撞，预览会分别写回各自对象（`布料 N 件`）。
- **移动碰撞体**：引擎新增 `UPDATE_COLLIDERS` 协议与 BVH 重建；扩展定时器检测碰撞集合对象的位移/旋转（以及帧变化时的动画对象）并增量推送新网格，无需重建场景、不丢布料状态。碰撞采用扫掠 AABB 查询 + 上一帧碰撞面判侧，快速运动不易穿透；接触法向速度按非弹性处理避免被移动碰撞体弹飞。
- **鼠标抓取修复**：之前从侧栏按钮启动时误用侧栏 UI 区域导致拾取失败/坐标错误；现在定位 3D 视口的 WINDOW 区域，按钮启动后先在视口按住布料再拖动（Esc/右键取消），并支持多件布料集合拾取。
- **已知限制**：求解器目前仍为 CPU 单线程，CUDA 仅设备探测未接入求解，任务管理器里 GPU 占用低是预期现象；穿模若发生在极薄单面碰撞体/极快运动下，可减小 `dt`、增加子步或增大碰撞厚度。

## v0.2.2 新增（多布料集合自动同步 / 移动碰撞体不再卡死 / MD 式抓取）

- **移动碰撞体不再卡死**：引擎新增 `UPDATE_COLLIDER_TRANSFORMS`（协议号 16/17），碰撞对象仅做刚体移动/旋转时只发送 16 个浮点矩阵，**不重建 BVH、不重传 50 万三角面网格**；引擎用局部空间扫掠 + 上一帧姿态判侧，保持推动/防穿透效果。4 件测试布料之外，Linux 2 核实测 405,000 三角面碰撞体连续移动 20 次：扩展同步中位 **2.74 ms**、最大 13.69 ms（旧版每次重传网格并重建 BVH 会阻塞主线程数秒导致“未响应”）。只有骨架/形态键真正改网格的动画对象才走完整网格更新，且 0.35 秒节流。
- **布料集合真正多件一起模拟**：新增“新建布料集合（自动加入选中网格）”，集合内所有网格重新合并为一个场景并分别写回；“加入选中/移出选中”后，若模拟正在运行，下一次定时器自动重新提交并继续模拟（无需手动停止再开始）。面板摘要列出参与模拟的集合名与对象名；诊断 JSON 新增 `cloth_collection`、`cloth_objects`、`active_cloth_parts`。
- **鼠标抓取改为 Marvelous Designer 式抓取模式**：点“进入鼠标抓取模式”后进入持续抓取状态（手型光标），**左键按住布料任意位置直接拖动**（实际射线命中三角面，不再要求点中顶点），松开左键布料带速度摆动并可立即再次抓取；**右键或 Esc 退出**。Interaction 框上移到 Simulation 面板顶部；引擎忙时不会把用户踢出抓取模式。
- **版本**：0.2.2。Windows 引擎仍为 Linux 上 Zig 交叉编译（未在 Windows 实机验证）；CUDA 仍未接入求解。

## v0.2.3 修复（抓取点击报错 / 厚度 0.1 边界）

- **修复抓取按钮报错 `AttributeError: 'Window' object has no attribute 'modal_handler_add'`**：Blender 5.2 的模态处理器注册在 `context.window_manager.modal_handler_add(self)`，不是 `Window`；已修正并加失败回滚（不会卡在 `grab_active`）。
- **修复碰撞厚度/自碰撞厚度/布料厚度设为 0.1 时报 `thickness_m out of range [0, 0.1]`**：Blender 浮点属性把 0.1 存成 `0.10000000149`，超过引擎上限；扩展提交前统一钳制到 `[0, 0.1]`，0.1 现在可以正常开始模拟。
- **版本**：0.2.3。

## v0.2.4 优化（不影响 Blender 播放帧率）

- **主线程不再等待引擎**：碰撞体变换/网格更新、鼠标抓取（GRAB/释放）全部交给后台同步线程，主线程只入队（实测主线程入队 0.02–0.2 ms）；引擎单步 300 ms 时也不会把 Blender UI/时间轴播放拖慢。
- **时间轴播放期间跳过重型碰撞体网格提取**：骨架/形态键变形的碰撞体在播放时不再每帧抽取/上传 50 万三角面，停止播放并静止 0.6 秒后自动补一次更新；仅位置/旋转/缩放动画（如整体移动人物对象）改走异步刚体矩阵，播放中仍持续同步。
- **抓取模式下视口操作不受影响**：中键旋转视角、Shift+中键平移、Ctrl+中键缩放、滚轮缩放、小键盘视角切换以及点击面板/时间轴等事件全部透传给 Blender；按住左键抓取时按中键会先松开布料再转视角；抓取模式下依然可以正常播放时间轴。
- **基准**：`tools/blender_fps_guard_test.py`（18 万三角面碰撞体 + 播放模拟）：`_timer_tick` 主线程最大 1.86 ms / 中位 0.03 ms，30 次刚体移动同步最大 0.18 ms，异步抓取入队 0.023 ms、引擎跟随误差 0.0。405k 三角面压力测试主线程同步中位 0.03 ms / 最大 2.2 ms（v0.2.3 为 2.7–20 ms 且含引擎等待）。
- **版本**：0.2.4。

## v0.3.1 优化（碰撞热路径提速）

- **碰撞投影只在每个子步最后一次约束迭代执行**（保留配置的碰撞迭代次数），把全质量模式下的 BVH 网格碰撞查询从每帧 128 遍降到 16 遍。
- **静态网格碰撞改为 BVH 最近三角面查询**（最佳优先剪枝），不再枚举碰撞厚度球内的全部三角面；50 万三角面高密度网格尤其受益。
- **BVH 遍历栈改为固定数组**，消除每顶点查询的堆分配。
- Linux 全量自动化测试通过；合成 8100 顶点 + 50 万三角面压力场景：旧版 35.5 秒/步 → 新版约 7.2 秒/步（Linux CPU 单线程）；Windows GTX 970 实机回归待桌面在线补测。

## v0.3.0 新增（无 CUDA 也能用显卡 / MD 风格逆向拟合）

- **OpenCL GPU 解算（无需 CUDA）**：动态加载 `OpenCL.dll` / `libOpenCL.so.1`，兼容 NVIDIA / AMD / Intel 显卡；无需 CUDA SDK 或 GPU 头文件。GPU 负责每个子步的预测 + 拉伸/弯曲约束迭代，CPU 负责自碰撞与网格碰撞。后端默认 `自动（GPU 优先）`，探测不到 OpenCL 或运行出错时自动回退 CPU。GTX 970 实机 `--opencl-self-test` 通过（30 帧，约束误差 0.00205）；Linux 无 OpenCL 平台验证了 CPU 回退。
- **MD 风格流程与逆向拟合**：保留 XPBD 拉伸/弯曲、自碰撞、抓取、移动碰撞体等 MD 风格交互；Simulation 面板新增 `Inverse 逆向拟合`：指定同顶点数/同顺序的目标形状网格，多轮“正向模拟 → 计算顶点 RMS 误差 → 反向修正静置形状”，自适应回退/减半步长，最后把反求静置形状写回布料，可直接撤销。Blender headless 实测 4 轮误差 73.2 → 9.1 mm；Linux CPU 6 轮 89.9 → 2.8 mm。
- **说明**：Marvelous Designer 是闭源软件，本版本没有复制其源码；未包含 2D 纸样、缝纫线 seams 和充气压力等模块，属于自研 MD 风格流程，不是“MD 原版算法移植”。
- **版本/交付**：`dist/ClothStudioAIPro_0.3.0_windows-x64.zip`、`dist/ClothStudioAIPro_0.3.0_linux-x64.zip`。

## v0.2.5 优化（实时响应 / 模拟不再慢半拍）

- **根因**：① 自碰撞被放进“碰撞迭代”内层循环，当 `collision.iterations=4` 时自碰撞每帧被执行 16 次（应为每子步 1 次），把单步耗时放大 3–4 倍；② 单步数百毫秒意味着模拟只有几帧/秒，既像慢动作又有明显输入延迟；③ IPC 主循环每轮只读一条消息且要等一步算完，连续输入会排队滞后；④ Blender 预览/同步定时器只有 20 Hz（50 ms 一次），即使引擎算完也要等下一拍才显示。
- **自碰撞次数修正**：每个子步只在最后一次约束迭代后执行 1 次自碰撞；碰撞迭代只负责碰撞体遍数。
- **实时优先（默认开启）**：Simulation → Physics 新增“实时优先（自动调速）”开关。引擎按实测单步耗时自动选择 1–5 档内部预览质量：1 档子步/迭代/碰撞遍数减半；2 档单子步 + 最多 4 迭代 + 1 碰撞遍数；3/4/5 档单子步 + 最多 3 次约束迭代 + 碰撞只在最后一遍计算，并且每帧只轮转处理 1/2、1/3、1/4 的顶点，让重碰撞场景也能保持 30–60 帧/秒。**dt 时间步长和布料物理参数不变**，位置/速度跨档连续；性能足够时自动回到你设置的完整质量；烘焙和手动单步始终使用完整质量。关闭开关则严格按面板参数逐帧计算。
- **输入先处理、ACK 立即返回**：引擎在每步物理之前排空所有待处理消息，并在处理输入后留 1 ms 宽限窗口吸收紧随其后的最新拖动目标，使抓取/移动人物在本步就能生效。
- **预览定时器 50 ms → 16.7 ms（60 Hz）**：`_timer_tick` 更频繁读取引擎最新帧并同步移动碰撞体/抓取状态，主线程单次耗时代价极小（fps guard 实测中位 0.03 ms、最大 1.7 ms）。
- **实测（Linux 2 核）**：4 件布料 10,000 顶点/19,208 三角面 + 500,000 三角面网格碰撞体，自碰撞开，4 子步/8 迭代/4 碰撞迭代：完整质量中位约 **126–128 ms/步**；实时优先自动进入 3 档后中位约 **13.9–14.0 ms/步、帧周期约 14.7–15.1 ms（约 66–68 帧/秒），提速约 8.4–8.7×**；抓取到画面出现目标位移由约 **212–260 ms 降至 18–100 ms**。脚本：`tools/bench_realtime_response.py`。
- **实测（Windows 实机，用户 测试.blend 场景重建：4 件布料 8063 顶点/15555 三角面 + 500,016 三角面碰撞体，4 子步/8 迭代/4 碰撞迭代、碰撞厚度 0.1、自碰撞 0.05）**：完整质量前几帧中位约 **2.5–3.1 s/步**（初始互相穿插瞬间）；实时优先自动进入 4–5 档后中位约 **21–25 ms/步、帧周期约 30 ms（约 33 帧/秒）**，抓取到画面出现目标位移约 **45–75 ms**（分片轮转前为 82 ms/步、100–147 ms）。脚本：`tools/blender_realtime_scene_test.py`。
- **面板反馈**：统计栏会显示 `实时5档(子步1/迭代3/碰撞1)` 这样的当前有效质量；关闭开关后不显示。
- **版本**：0.2.5。

## 交付包（`dist/`）

| 文件 | 说明 |
|---|---|
| `ClothStudioAIPro_0.8.0_windows-x64.zip` | Windows x64 扩展包（含 Zig 交叉编译的 0.8.0 `cloth_engine.exe`，PE 静态检查通过，未在 Windows 实机运行） |
| `ClothStudioAIPro_0.8.0_linux-x64.zip` | Linux x64 扩展包（含 Linux 0.8.0 引擎；Blender 5.2.6 headless 回归与安装包冒烟通过） |
| `ClothStudioAIPro_0.7.0_windows-x64.zip` | 上一版 Windows 扩展包（保留作回滚） |
| `ClothStudioAIPro_0.7.0_linux-x64.zip` | 上一版 Linux 扩展包（保留作回滚） |
| `ClothStudioAIPro_0.6.3_*.zip`（历史） | 上一版 0.6.3 包，保留作回滚 |
| `ClothStudioAIPro_0.6.2_*.zip`（历史） | 0.6.2 包，保留作回滚 |
| `ClothStudioAIPro_0.6.1_*.zip`（历史） | 0.6.1 性能优化版，保留作回滚 |

每个压缩包根目录即扩展根目录（`blender_manifest.toml`、`__init__.py`、`bin/<platform>/cloth_engine(.exe)`、`使用说明.md`、`LICENSE`）。

## 文档

- `docs/使用说明.md`：安装、快速开始、v0.2.0 新功能上手、参数、缓存格式、Windows/Linux 构建、自动测试、限制与排查。
- `docs/03_阶段1实现与验证报告.md`：代码结构、验证结果、未验证项与目标机（RTX 4060 / Windows）验收清单。
- `docs/04_执行附件A_MVP功能清单_数据结构_第一阶段验收表.md`：面向完整 AI 服装生产系统的执行附件（MVP 范围、核心数据结构、第一阶段验收表与当前差距）。
- `docs/01_第一阶段技术可行性报告与实施方案.md`、`docs/02_通信协议草案_v0.1.md`、`docs/架构图.png/.svg`、`schemas/protocol_envelope_v1.json`：阶段 0/1 前期方案（历史交付）。

## 验证摘要（Linux x64 云主机 + Blender 5.2.6 LTS 无界面）

- `engine/build-linux/bin/cloth_engine --self-test`：通过（`cloth_engine 0.8.0`，含 GPU 传输/故障注入、GarmentDocument、DXF/CDT spike 自检）。
- `python3 blender_addon/tests/test_protocol_cache.py`、`test_windows_pipe_transport_mock.py`、`test_backend_fallback.py`、`test_bridge_e2e.py`：全部通过。
- `python3 blender_addon/tests/test_physics_v2.py`：通过（网格碰撞体/自碰撞对照/抓取摆动，`PHYSICS_V2_TESTS_OK`）。
- Blender 5.2.6 source/installed：`tools/blender_state_recovery_test.py`（17 项）`STATE_RECOVERY_OK`；`tools/blender_physics_v2_test.py` `PHYSICS_V2_BLENDER_OK`；`tools/blender_smoke_test.py` B1–B8 通过（见 `docs/03_阶段1实现与验证报告.md` 与 `docs/验证_*`）。
- Windows 0.8.0 包内 `.exe` 为 Linux 下 Zig 交叉编译产物（PE32+；导入表仅 `KERNEL32.dll` + Windows 内置 `api-ms-win-crt-*`，无额外运行时 DLL，静态检查无 AVX，版本字符串 `0.8.0` / `0.8.0-zig`），**未在 Windows 上执行**；需按使用说明在目标机验证。

## 已知限制

- CUDA 求解未接入；无 GPU 性能数据；RTX 4060 8GB 目标机尚未实测。
- 物理为单块布料 + 平面/球体 + 静态三角网格碰撞体 + 自碰撞；无两块独立布料间碰撞、运动网格碰撞体、撕裂、缝纫、风场；材质预设为工程起步常数。
- 鼠标模态操作符 `grab_cloth` 的屏幕拾取/拖动事件无法在无界面模式模拟，需要在带窗口的 Blender 中实测；底层抓取/释放路径已通过 Blender 定时器测试。
- AI 本地模块（`ai_local/`）为占位，无联网/上传逻辑。
