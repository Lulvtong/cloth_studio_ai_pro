# Cloth Studio AI Pro · 六页专业工作台版（v0.11.0）

面向 **Blender 5.2+** 的布料模拟插件：Blender 纯 Python 扩展负责界面/呈现，独立 **C++20 `cloth_engine`** 负责布料 XPBD 求解、碰撞、烘焙与 `.cspc` 缓存。**不调用 Blender 自带 Cloth 求解器。**

> 本文档顶部为 v0.11.0 当前说明；下方「v0.10.1 新增」及更早章节为历史版本记录，其中旧面板名称/版本号仅用于追溯。

## v0.11.0 新增（六页实时工作台：模拟 / 布料 / 物理 / 缓存 / 导出 / 诊断）

本轮把工作台升级为六页参考设计对应的**真实可操作界面**：只改 Python UI/绑定与必要的引脚接口，**未重写求解器**；全部控件绑定真实 `PropertyGroup`、`Operator`、`bpy.data` 与 C++ 引擎，无假按钮、无假进度条、无固定 FPS。

- **统一顶栏与左侧导航**：始终显示 `Cloth Studio AI Pro` 品牌（`MOD_CLOTH` 图标，v0.11.0 已修复原截断）、`v0.11.0`、真实引擎状态（未启动/运行中/已暂停/已停止/烘焙中）、`GPU (OpenCL)`/`CPU` 后端、「设置」入口与返回布局；左侧六个入口：模拟/布料/物理/缓存/导出/诊断，当前页原生蓝色高亮。六页共用同一个 `scene.cloth_studio`、同一个 `runtime` 客户端与同一套遥测缓存，无重复状态源。
- **模拟页**：传输控制（未启动「开始模拟」；运行中「暂停/停止」；已暂停「继续/单步/停止」；无重复开始按钮）；常用工具 2×2 大按钮「Grab 抓取 / 固定区域编辑 / 退出抓取 / 恢复初始」+ 抓取半径滑块；**固定设置（原生顶点组）**：默认 `ClothStudio_Pin`、上方 30%、权重 1.0，支持选组/创建/重新生成/编辑固定区域（Weight Paint）/同步到引擎/解除，按真实世界向上方向自动识别，不依赖顶点索引或假定世界 Z 轴；场景信息实时读取对象/集合/顶点/面/帧。
- **顶点组 Pin 与 XPBD 同步**：Python 读取 Blender 原生顶点组逐顶点权重，经场景 payload `pins[].weights` 送入 C++ 引擎 0.9.5；引擎支持部分权重逆质量缩放与每子步混合，GPU 部分固定可用；`active_pin_weights` 回传诊断。用户权重不被 `pin_create_group`/开始模拟/`prepare_scene`/同步覆盖，仅「重新生成固定组」重置为 1.0；换组立即同步到引擎。对象无 Cloth 修改器时创建真实但默认禁用的 `ClothStudio_PinLink` 并同步 `vertex_group_mass`/`pin_stiffness`（避免与 XPBD 双重求解）；已有修改器则只同步。
- **布料页**：棉布/丝绸/牛仔布/皮革/羊毛/自定义六预设在真实写物理参数（密度、拉伸/弯曲/剪切、摩擦、厚度等），手改转 `CUSTOM`；主参数滑块 + 高级折叠（XPBD、约束、各向异性等现有字段）；保留布料对象/集合管理。
- **物理页**：标准/快速/精确模式写真实 `substeps`/`iterations`/`realtime_priority`；自碰撞、碰撞厚度、碰撞迭代、碰撞集合、碰撞对象 UIList 增删；地面碰撞开关/高度/地面材质；Seams 缝线区（布料 A/B、最大距离、柔量、自动生成、删除全部、当前对数）。
- **缓存页**：路径输入 + Blender 目录浏览器；异步 Modal `bake` 与工作线程**真实进度**（`bake_progress_*`，实测 0/30→6/30→29/30→30/30）；同行三按钮「开始烘焙 / 停止烘焙 / 回放缓存」，开始/停止按 `bake_running` 互斥；时间轴回放复选框；校验缓存、清理缓存、刷新信息；真实大小/帧数/起止帧。**`.cspc v1` 结构未改**。
- **导出页**：只显示实际支持的 `OBJ` 与 `BUNDLE`（不显示未实现 Alembic）；全部/当前帧/指定帧范围、起止帧、动画/法线/应用修改器选项；Blender 目录选择器；真实 `export_cloth` / `export_bundle` 调用和可读错误（缺缓存动画返回 `E_EXPORT_NO_CACHE`）；支持当前帧 OBJ、缓存动画 OBJ 序列、资产包（pattern.json + OBJ + 报告）。报告与迁移表见 `docs/功能测试报告_0.11.0.md`、`docs/旧版功能迁移清单_0.11.0.md`、`docs/已知问题清单_0.11.0.md`。
- **诊断页**：6 项实时指标（FPS/单步耗时/碰撞对/自碰撞对/当前帧/引擎内存 RSS）、1 秒/10 秒/1 分钟真实采样曲线（无样本显示等待），查看日志/运行诊断/导出诊断报告/重置统计四工具，引擎连接状态/后端/GPU/CPU 信息/协议/错误日志均来自真实引擎/设备，不写死硬件；逆向拟合与质量诊断折叠保留在「专业工具」。
- **保留原有功能**：旧 30 个操作符全部保留，新增 14 个页面操作符共 44 个；Grab、XPBD、Seams、Inverse、Quality、布料/碰撞对象管理、显示平滑、视角透传均保留；`inverse_fit` 与质量诊断入口保留但本轮未单独实机跑数值用例（见已知问题清单）。
- **Windows 实机验收（Blender 5.2.6 LTS + GTX 970 OpenCL）**：最终包 SHA-256 `2bdbcd706d08059be5b2a98f24778bae3dfbd358c4cdc80d41f7e3d273fbca8d`；六页切换截图 6/6；核心功能 35/35；缓存/导出 14/14；全新布料 Pin/XPBD 9/9；独立进程重启持久化 5/5 + 6/6；Linux UI stub 139/139、加权 Pin 16/16。六页安装态截图在 `docs/screenshots/ui_011_installed_*.png`，原始 JSON 证据在 `docs/evidence/v011_*_windows.json`。
- **已知边界**：原生 Blender UI 不能绘制网页式圆角卡片，采用原生深色布局；旧 `.cspc v1` 格式未改但未用 v0.10.1 时期旧文件样本回归；碰撞/Seams 未做数值 A/B；停止烘焙中途取消未实机验证；历史物理回归中 `test_moving_collider.py` 开放面片穿透为既有失败。完整清单见 `docs/已知问题清单_0.11.0.md`。

## v0.10.1 新增（引擎 0.9.4 性能优化：单网格碰撞体查询缓存 + 自碰撞热路径整理）

本轮按《执行摘要.pdf》与真实 Konark 场景基线，针对“碰撞查询占单步耗时 90% 以上”的瓶颈完成优化；**界面、操作符、协议 1.0、`.cspc` v1 缓存格式与场景文件保持不变**，只改 C++ 引擎碰撞/自碰撞热路径、测试与版本号。

- **单网格碰撞体最近点查询跳过缓存（主要收益）**：仅当场景恰有 1 个网格碰撞体且网格闭合、朝向一致（`closed_consistent`）时启用；缓存最近点、平方距离与伪法向有符号距离，只有保守距离下界乘以全网格伪法向最小对齐余弦（`pseudonormal_cos_min`）仍大于碰撞厚度才跳过查询。跳过时保守更新 `last_body_dist2_` 供穿透预筛；不跳过/不遮蔽同一场景中的平面与球体碰撞体。开放、非流形、朝向不一致或多网格碰撞体自动退回完整查询。
- **自碰撞热路径整理（逐顶点等价）**：复用 `self_applied_/self_cell_* / self_edge_*` 临时缓冲、`self_tri_min_/max_` 按需 resize；`apply_self` 用平方长度比较减少开方；循环内指针提升；整数网格索引 `floor_div_i64` 替代 `std::floor` 并保持位级一致。**不宣称自碰撞显著提速**。
- **实测收益（同机 A/B，完整证据与限制见 `docs/属性测试与实证_0.10.1.md`）**：
  - Linux 合成密集水密碰撞体（14146 顶点 / 28288 三角）+ 裙子（704 顶点 / 1280 三角），3 轮原始样本：步耗时中位 9.5937 → 5.2749 ms（**-45.02%**），碰撞阶段中位 8.0656 → 3.7647 ms（**-53.32%**），碰撞数 211 → 210.5，约束阶段基本不变（`docs/evidence/v0101_dense_collider_ab_linux.json`）。
  - Windows QXS 实机 Blender 5.2.6 + GTX 970，真实 Konark 场景 16 次实时采样：**CPU** 步耗时中位 14.865 → 8.679 ms（**-41.61%**）、碰撞中位 13.671 → 7.506 ms（**-45.09%**）；**OpenCL**（请求/实际均为 opencl、`gpu_used=true`）步耗时中位 19.872 → 12.742 ms（**-35.88%**）、碰撞中位 15.357 → 9.077 ms（**-40.89%**）；两侧采样 16/16 `stable=true`。原始 4 份 JSON 与汇总 `v0101_konark_windows_ab.json` 在 `docs/evidence/`。
  - Linux 自碰撞 3 轮 A/B：two-layer 37×74 步耗时 -0.91% / 碰撞 -2.36%，single-sheet 74×74 为 +2.43% / +4.2% 噪声级波动（不宣称收益）；自碰撞接触峰值 11643 不变（`docs/evidence/v0101_self_collision_ab_linux.json`）。
- **语义等价**：3 个确定性场景（密集体、密集体 + y=0.80 平面、双层自碰撞）25–70 帧后逐顶点最大位置差均为 **0.0 m**，碰撞数（251/170/0）、自碰撞数（0/0/591）与最大穿透深度一致（`docs/evidence/v0101_semantic_equivalence_linux.json`）。关键回退修复：最初 `continue` 会跳过后续平面碰撞体，无符号距离跳过会改变“网格 + 平面”物理结果；最终以有符号距离 + 闭合/朝向 + 伪法向余弦门控通过验证。
- **自动测试**：新增 `test_perf_caches.py` 3/3 PASS（闭合碰撞体 + 平面防遮蔽、朝向不一致网格关闭缓存、自碰撞 scratch 复用），已加入 `tools/run_physics_regression.py`；`test_diagnostics_exact.py` 改为手动 `c.step(frames)` 避免优化后超帧误报（不涉求解器改动）；Linux 统一物理回归 15/16 PASS，唯一失败为既有 `test_moving_collider.py`（开放双三角面片高速穿透，0.10.0 基线已失败，不在缓存路径内）；`test_ui_workbench_v010.py` 7/7 PASS。
- **Windows 安装态验证**：最终 Windows 包经官方扩展 API 安装到 QXS `user_default`；版本 `0.10.1` / 30 操作符 / 1 面板；`Cloth Studio` 工作区 680×836；真实 Konark 裙子 `quick_start` 后 `RUNNING` /「运行中」/ `GPU (OpenCL)` / 138 帧 / FPS 42.89 / 步耗时 12.16 ms，引擎信息 `引擎 0.9.4`；暂停、返回布局、停止、禁用/重启用、最终禁用全部通过。证据 `docs/evidence/v0101_windows_installed_gui.json` 与 4 张安装态截图。
- **未实现/边界**：残差控制器、弯曲/稳定性改造、缓存 I/O 分块与 CUDA 求解未在本轮实现；单网格缓存仅在闭合一致网格启用；Windows 真实场景为实时采样（优化版同 Blender 帧推进更多引擎步，不作逐顶点等价依据）；既有 `test_moving_collider.py` 失败未修复。

## v0.10.0 新增（混合式专业工作台 UI/UX 重构）

针对“v0.9.3 只是把旧灰色纵向参数面板重新排列”的反馈，本轮把插件界面从单个超长 N 面板重构为 **N 面板轻量快捷操作 + 独立 Blender 工作区完整工作台** 两种形态，只改 Python 展示层与工作区入口，**未改 C++ 求解器、协议、缓存格式或旧操作符调用逻辑**。

- **轻量快捷面板（普通布局 N 面板）**：在真实 220px 最窄侧栏也能完整显示——品牌 `Cloth Studio AI Pro`、真实状态 + 版本、短后端 + 锁定徽标、按引擎状态变化的传输按钮（开始/暂停/继续/单步/停止）、布料预览摘要与空状态、打开完整工作台按钮、一行实时性能；不再把所有参数堆在 N 面板。
- **独立宽侧栏工作台（`Cloth Studio` 工作区）**：通过 `cloth_studio_ai_pro.open_workbench` / 快捷面板底部按钮进入，自动追加并切换到 680px 宽侧栏的 `Cloth Studio` 工作区（3D 视口保留实时预览），`cloth_studio_ai_pro.leave_workbench` 返回进入前的工作区。顶部为品牌栏（品牌、版本、状态图标、后端芯片、活动会话「参数已锁定」徽标），底部为实时性能监控（FPS / 步耗时 / 帧 / 碰撞·自碰撞或后端摘要）。
- **六个产品标签**（`workbench_tab` 持久保存）：`模拟 SIMULATION`（模拟操作中心、布料预览、模拟参数）、`布料 CLOTH`（快速开始、固定 Pin、布料对象与集合、场景同步、测试布料参数折叠区）、`物理 PHYSICS`（材质库预设、碰撞求解、碰撞集合、基础碰撞体）、`缓存 CACHE`（烘焙缓存、缓存回放与校验）、`导出 EXPORT`（导出设置、导出检查）、`诊断 DIAGNOSTICS`（引擎与连接、错误与日志、性能诊断、高级工具：鼠标抓取 / XPBD / Seams 缝线 / 逆向拟合 / 质量诊断，各自独立折叠）。宽侧栏下为两列原生卡片布局，窄于 520px 时自动降级单列。
- **真实状态与锁定**：按钮启用/禁用、状态图标、错误横幅和性能数值全部来自真实 `state_text` / `client_state` / `perf_*`；运行、暂停、烘焙期间禁用求解器/材质/碰撞/测试布料等需重新提交场景的参数并显示 `LOCKED` 徽标，切标签不改物理参数。`runtime.tag_workbench_redraw()` 以 10Hz 限频给 VIEW_3D 打重绘标记。
- **完整保留原有功能**：`operators/__init__.py` 共 30 个操作符 = 旧 28 个 + 新增 `open_workbench` / `leave_workbench` 2 个；旧 55 个属性全部保留，另新增 `workbench_tab`（6 项 Enum，持久）、`ui_previous_workspace`（`SKIP_SAVE`）、`ui_show_grab`（会话内）并将旧 5 个折叠 bool 改为持久。所有控件绑定真实属性/操作符，不造假按钮、不伪造后端不存在的「双面碰撞」字段。
- **新增文件**：`blender_addon/ui/design.py`、`modules.py`、`quick_panel.py`、`full_workbench.py`、`workspace.py` 与工作区模板 `ui/assets/workbench_layout_wide.blend`（99,671 bytes）；`panels/__init__.py` 为单一原生面板 `CLOTHSTUDIO_PT_wb_root`（category `布料`），按工作区名/侧栏宽度分派快捷或完整工作台；`operators/workspace.py` 提供工作区入口操作符；`errors.py`、`runtime.py`、`operators/main.py` 中旧面板名提示同步改为新工作台页面/卡片名。
- **验证**：Linux 属性测试 `blender_addon/tests/test_ui_workbench_v010.py` **7/7 PASS**（P25–P31，证据 `docs/evidence/v0100_ui_workbench_linux.json`）；全量 20 个 Python 测试脚本中 19 个通过，既有 `test_moving_collider.py` 仍失败（`fast cloth tunneled through mesh collider: min_y=-5.6328`，不经过 UI，本轮未改引擎）。Windows 5.2.6 真机：官方扩展 API 安装最终包后，`Cloth Studio` 工作区 680×836 侧栏、真实 OpenCL 模拟运行中 138 帧 / FPS 40.7 / 步耗时 12.38 ms（多次运行 40.7–44.6 FPS、约 12 ms），暂停/单步/停止/返回 Layout/禁用重启用全部成功；220px 快捷面板品牌、后端与「已锁定」徽标不截断。详见 `docs/属性测试与实证_0.10.0.md`。
- **已知限制**：原生 Blender 主题不能任意绘制卡片底色/圆角，使用原生 box、图标、间距、`scale_y` 与 split 实现层级；模板缺失回退与窄宽单列降级仅 fake 属性测试覆盖，未在真机人为触发；XPBD/Seams/Inverse/Pin/Grab 控件绑定真实后端但未逐项真机点击，鼠标模态抓取仍需人工验证；真机验证统一加 `--factory-startup` 以绕开用户配置中另一个旧 legacy 插件 `bl_info` 导致的普通启动崩溃（与 v0.10.0 无关）。

## v0.8.2 新增（拖拽显示流畅度：60 Hz 显示平滑 + 边网格自碰撞保留）

- **插件新增 60 Hz 显示平滑层**（`blender_addon/display_smoothing.py`，`runtime.py` 的定时器每 tick 采样）：引擎快照仍按求解器节奏到达（Linux CPU 实时抓取约 30 包/秒、单步约 27 ms），插件在相邻包之间按有限提前量预测并指数平滑显示姿态；无新包超时后衰减收敛到末帧，换场景/重置/缓存回放自动重置，环境变量 `CLOTH_STUDIO_DISPLAY_SMOOTHING=0/false` 可关闭并回退旧行为。
- **真实引擎实时抓取包流实测（Linux CPU，真实裙子 4645 顶点）**：拖动期间显示刷新占比 55.9% → **100%**，冻结帧 44.1% → **0%**，显示质心 jerk 0.01352 → **0.00339 m/帧²（-74.9%）**；平滑显示相对最新引擎包的平均/最大位置差 1.29 cm / 2.74 cm（拖动路径约 2.35 m）。这是显示层连续性提升，**不是求解器变成 100 倍快**；引擎单步仍约 26.4–27.0 ms。
- **引擎**：保留专用边-边自碰撞边网格（edge-grid）改动，清理所有实验残余；固定全质量拖拽残余非邻接相交 10 → **0 对**，单步 26.89 → **26.41 ms（-1.8%）**，实时抓取残余 10 → 11 对、单步 26.23 → 26.49 ms（基本持平）。仅子步 2/4 自碰撞、降迭代 8→6 等换速度方案因 P1 穿模不变量失败已回退。
- **属性测试与实证**：9 类属性 / 27 组生成用例（P1–P9，新增 P9 显示平滑），最终 v0.8.2 Linux 二进制 **27/27 PASS**；含新旧性能基准、实时包流 60 Hz 回放对比视频、并排截图、四联性能图与完整说明，见 `docs/属性测试与实证_0.8.2.md` 与 `docs/evidence/v082_*`。Windows 0.8.2 引擎为 Zig 交叉编译，**本轮未在 Windows/GTX970 实机复测**；对比视频是真实引擎包流软件渲染回放，不是 Blender 视口录屏。

## v0.8.1 新增（抓取穿模与拖动卡顿修复）

- 抓取改为运动学约束 + 子步目标插值；自碰撞网格改为稠密三维格 + 邻域戳记跳步，并在每帧最后子步加入 5 cm 边-边自碰撞，解决单点悬挂拖拽时的远层穿模与 X 形交叉。
- `realtime_priority` 下按 `config.dt` 限帧并在等待期间继续轮询 IPC；抓取中锁定全质量（4 子步 / 8 迭代），松手后恢复自适应；插件 `MOUSEMOVE` 重绘节流到 60Hz。
- Windows GTX 970 OpenCL 实测：真实 `裙子碰撞.blend` 拖动后残余非相邻相交 144 → 1 对（松手 0 对），固定抓取点 0/0 对；详细验证与已知边界见 `docs/修复说明_0.8.1.md`，下一阶段路线见 `docs/下一阶段研究路线.md`。
- **属性测试与实证**：8 类属性 / 24 组生成用例（P1–P8），Linux CPU 新版 24/24 PASS、旧版 v0.8.0 11/24；含新旧性能对照、截图、MP4 录屏与 Windows GTX970 实测数据，详见 `docs/属性测试与实证_0.8.1.md`（证据在 `docs/evidence/`）。
- 完整实现与历史版本记录仍见下文 v0.8.0 及更早章节。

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
| `ClothStudioAIPro_0.10.1_windows-x64.zip` | **当前版 Windows x64 扩展包**：插件 0.10.1 + 引擎 0.9.4；已在 Blender 5.2.6 实机安装并验证完整工作台/快捷面板/真实 Konark 模拟控制链路（SHA-256 `9e4c9c4e021472332fc95c443a98f8c30989b7c769326f62db19e896e9b78a41`） |
| `ClothStudioAIPro_0.10.1_linux-x64.zip` | **当前版 Linux x64 扩展包**：插件 0.10.1 + 引擎 0.9.4；Linux 回归、语义等价与打包通过（SHA-256 `1949c124735c109b23fb8abea238d10f2a7d2d7ba58912cdc201e59e01985906`） |
| `ClothStudioAIPro_0.10.0_*.zip`（历史） | 上一版混合式工作台包，保留作回滚 |
| `ClothStudioAIPro_0.9.3_*.zip`（历史） | 0.9.3 紧凑工作台包，保留作回滚 |
| `ClothStudioAIPro_0.8.0_*.zip` 及更早 | 历史版本包，保留作回滚 |

每个压缩包根目录即扩展根目录（`blender_manifest.toml`、`__init__.py`、`ui/`、`bin/<platform>/cloth_engine(.exe)`、`使用说明.md`、`LICENSE`）。完整源码包 `ClothStudioAIPro_0.10.1_full_source.zip` 位于项目上级目录。

## 文档

- `docs/属性测试与实证_0.10.1.md`：v0.10.1 性能瓶颈分析、查询缓存门控与自碰撞整理、Linux A/B 原始样本、Windows 真实 Konark CPU/OpenCL A/B、语义等价、守卫测试、安装态验证与限制。
- `docs/属性测试与实证_0.10.0.md`：v0.10.0 混合式工作台架构、六标签映射、P25–P31 属性测试、Linux 回归、Windows 实机安装态验证、截图与已知限制（历史）。
- `docs/属性测试与实证_0.9.3.md`：上一版单标签紧凑工作台报告（历史）。
- `docs/使用说明.md`：安装、快速开始、**v0.10.1 性能优化说明与 v0.10.0 混合式界面使用**、参数、缓存格式、Windows/Linux 构建、自动测试、限制与排查。
- `docs/03_阶段1实现与验证报告.md`：代码结构、验证结果、未验证项与目标机（RTX 4060 / Windows）验收清单。
- `docs/04_执行附件A_MVP功能清单_数据结构_第一阶段验收表.md`：面向完整 AI 服装生产系统的执行附件（MVP 范围、核心数据结构、第一阶段验收表与当前差距）。
- `docs/01_第一阶段技术可行性报告与实施方案.md`、`docs/02_通信协议草案_v0.1.md`、`docs/架构图.png/.svg`、`schemas/protocol_envelope_v1.json`：阶段 0/1 前期方案（历史交付）。

## 验证摘要（v0.10.1，Linux x64 云主机 + Windows QXS 实机 Blender 5.2.6 LTS）

- 引擎：Linux / Windows 均为 `cloth_engine 0.9.4`；Linux SHA-256 `0524525fafd994a00c96b23c722db1e4c076cf7319ed588aeaf8b8c624455c91`，Windows SHA-256 `ce670ed8eb958e74ae226fb61efb5195c702ce4f34a1255c5a99bb37c9837ed7`。
- Linux A/B（3 轮原始样本）：密集水密碰撞体 + 裙子步耗时中位 9.5937 → 5.2749 ms（-45.02%），碰撞阶段 8.0656 → 3.7647 ms（-53.32%）；自碰撞 two-layer -0.91% / -2.36%，single-sheet 为噪声级波动；语义对照 3 场景逐顶点最大差 0.0 m。证据 `docs/evidence/v0101_dense_collider_ab_linux.json`、`v0101_self_collision_ab_linux.json`、`v0101_semantic_equivalence_linux.json`。
- Windows 真实 Konark A/B（16 次实时采样）：CPU 步耗时中位 14.865 → 8.679 ms（-41.61%）、碰撞中位 13.671 → 7.506 ms（-45.09%）；OpenCL 实际 `opencl`、`gpu_used=true`，步耗时中位 19.872 → 12.742 ms（-35.88%）、碰撞中位 15.357 → 9.077 ms（-40.89%）；两侧 16/16 稳定。证据 `docs/evidence/v0101_konark_windows_ab.json` 与 4 份原始 JSON。
- 自动测试：`test_perf_caches.py` 3/3 PASS；`test_ui_workbench_v010.py` 7/7 PASS；Linux 统一物理回归 15/16 PASS，唯一失败为既有 `test_moving_collider.py`（开放面片高速穿透，非本轮引入）。证据 `docs/evidence/v0101_physics_regression_linux.json`。
- `python3 scripts/package_addon.py --version 0.10.1 --out dist --platform all`：生成 Windows / Linux 两个安装包；Windows SHA-256 `9e4c9c4e021472332fc95c443a98f8c30989b7c769326f62db19e896e9b78a41`，Linux SHA-256 `1949c124735c109b23fb8abea238d10f2a7d2d7ba58912cdc201e59e01985906`。
- Windows 0.10.1 安装态（Blender 5.2.6 LTS，`--factory-startup`）：官方扩展 API 安装最终 Windows 包；插件 `0.10.1`、30 Operator / 1 Panel；`Cloth Studio` 工作区 VIEW_3D 1916×888、UI 680×836、category「布料」；真实 Konark 裙子 `quick_start` 后 `RUNNING` /「运行中」/ `GPU (OpenCL)` / 138 帧 / FPS 42.89 / 步耗时 12.16 ms，引擎信息 `引擎 0.9.4 | 协议 1.0 | 请求 auto / 实际 opencl`；暂停帧 156；返回 Layout 后快捷面板「已暂停」；停止「已停止」；禁用/重启用/最终禁用通过；5 张截图生成成功（4 张归档）。证据 `docs/evidence/v0101_windows_installed_gui.json`。
- 说明：用户机器普通启动会被另一个旧 legacy 插件的 `bl_info` 解析错误打断，与 v0.10.1 无关；验证均在 `--factory-startup` 下进行，扩展仍从 `user_default` 正式安装目录加载。

## 已知限制（v0.10.1）

- 性能收益仅覆盖已验证工作负载：单网格碰撞体查询跳过只在**恰有一个闭合且朝向一致的网格碰撞体**时启用；开放/非流形/朝向不一致/多网格碰撞体自动退回完整查询；自碰撞仅小幅/噪声级收益，不宣称显著提速。
- Windows 真实 Konark 数据为实时采样，同一 Blender 帧下优化版推进更多引擎步，耗时对比不等同于逐顶点等价；严格语义等价以 Linux 确定性对照为准。
- 本轮未实现残差控制器、弯曲/稳定性改造、缓存 I/O 分块、CUDA 求解器与 GPU 碰撞；既有 `test_moving_collider.py` 开放面片穿透失败未修复。
- 原生 Blender 主题不允许插件绘制任意卡片底色、圆角或自定义字体，本轮以原生 box、图标、间距、`scale_y` 与两列 split 构造层级；未使用位图截图伪造界面。
- 原生面板不能嵌入实时位图，「布料预览」为实时数据摘要 + 「在视口查看」，真实 3D 视口承担实时预览。
- 后端没有「双面碰撞」字段，界面不放无效开关；导出仍只有后端真实支持的资产包格式；材质库位于「物理」页。
- 工作区模板缺失/加载失败时的 `_duplicate_workspace` 回退与窄于 520px 的单列降级仅由 fake 属性测试验证，未在真机人为触发；10Hz 重绘限频只有 P31 纯测试与真机观察，未做真机 FPS A/B 基准。
- XPBD / Seams / Inverse / Pin / Grab / Quality 控件均绑定既有真实操作符与属性（P25/P29 覆盖），真机自动化实际点击的是模拟开始/暂停/单步/停止/返回/开关插件；其余专业工具未逐项真机点击，鼠标模态抓取仍需人工在视口验证。
- 历史版本 / 旧功能边界仍适用于对应模块：CUDA 求解未接入（CUDA 仅设备探测与自检）、物理范围（无布料-布料碰撞、撕裂、风场等）、材质预设为工程起步常数而非实测标定、`ai_local/` 为占位。
