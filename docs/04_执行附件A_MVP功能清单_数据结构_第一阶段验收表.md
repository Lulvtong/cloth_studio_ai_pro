# 《Cloth Studio AI Pro 开发需求书》执行附件 A
## MVP 功能清单、数据结构与第一阶段验收表

| 项目 | 内容 |
|---|---|
| 附件版本 | V1.0（执行口径） |
| 日期 | 2026-12-31 |
| 适用基线 | 代码仓库 `cloth_studio_ai_pro` v0.2.0（CPU XPBD 可运行；CUDA 仅探测/最小自检 kernel） |
| 依据 | 用户整合方案（AC9 Cloth Sim + Simply Cloth Studio v3.1.0 + Cloth Designer）、原《完整开发需求书与分阶段实施路线图 V1.0》、《通信协议草案 v0.1》与 v0.2.0 实测结果 |
| 用途 | 作为开发需求书的执行附件：锁定 MVP 范围、统一数据契约、给出第一阶段可判定的验收表；开发排期、测试报告和验收记录均引用本附件的编号 |

> 执行口径：本附件与主需求书冲突时，**第一阶段范围与验收标准以本附件为准**；主需求书中的长期目标仍然有效，但不得越过第一阶段出口直接进入大规模功能开发。

---

## 0. 一页结论

1. **三层范围，分开验收**
   - **第一阶段（M0，物理最小闭环）**：Blender 建简单布料 → 序列化配置/固定点/碰撞体/面料参数 → 独立 CUDA 求解进程计算 → 回传顶点、法线、碰撞标记与统计 → Blender 实时显示，支持开始/暂停/单步/继续/停止/重算/烘焙 → 指标可测量 → 求解器脱离 Blender 独立可运行。
   - **MVP（M0 + M1，服装生产最小闭环）**：在 M0 稳定后，补齐“一件服装从版型到穿在角色上并可导出”的最小链路：基础版型导入/绘制 → 缝合/固定 → 面料参数 → 角色碰撞与自碰撞 → 质量诊断 → 动画烘焙 → 网格/版型导出。**AI 不在 MVP 阻塞项内，仅保留接口。**
   - **M2（差异化与规模化）**：AI 版型生成、试穿调整、碰撞修复、面料推荐、代理求解、批量生产与高级导出。
2. **第一阶段只认 GPU 路径的实测结果**：`backend="cuda"` 必须在目标机（Windows + RTX 4060 8GB）真实参与求解并在统计中报告后端与显存；CPU 参考后端保留为正确性基准和回退路径，但**不能用 CPU 结果代替 CUDA 验收**。
3. **已有基线不重复造轮子**：v0.2.0 已具备 CPU XPBD、平面/球体/静态网格碰撞体、自碰撞、抓取摆动、`.cspc` 烘焙缓存和 17 项状态恢复；M0 的开发重点是 **CUDA 后端、法线/碰撞通道回传、独立批处理入口、指标采集与目标机实测**。
4. **数据先冻结，功能后堆叠**：先完成 `GarmentDocument` / `SimJob` / `FrameResult` / `QualityReport` 四份契约（第 3 节），M1 的版型、缝合、诊断只向契约里填数据，不再各自定义格式。

---

## 1. 范围、术语与优先级

### 1.1 术语

| 术语 | 定义 |
|---|---|
| 第一阶段 / M0 | 本附件第 4 节验收表覆盖的物理最小闭环；也是进入 M1 的前置门 |
| MVP | 可发布的最小服装生产闭环（M0 的 P0 项 + M1 的 P0 项）；M1 的 P1 项为应包含但可按第 6 节变更控制延后到 M1.x 补齐，不是完整版产品 |
| 专业模式 | 从 DXF-AAMA / CLO BOM.xml / SVG 等真实版型进入的服装工程流程 |
| 快速模式 | 从内置服装模板/单品库开始，按身高/胸/腰/臀等尺寸自动调整并试穿的流程 |
| 版片（Piece） | 一块 2D 版型及其对应的 3D 初始网格、UV、材质绑定 |
| 缝合（Seam） | 两段边界之间的边对边/多段/局部约束，带强度、段数与吃势信息 |
| 本帧结果（FrameResult） | 引擎每帧回传的顶点位置、法线、碰撞标记、统计与时间信息 |
| 来源标记（provenance） | 面料参数等数据的可信来源：`measured`（实测）/ `estimated`（估算）/ `preset`（工程预设） |

### 1.2 优先级

- **P0（必须）**：M0 表内的 P0 为第一阶段验收必须通过项，未通过不得宣称第一阶段完成；M1 表内的 P0 为 MVP 发布阻塞项。
- **P1（应包含）**：M1 功能应进入 MVP；若因排期延期，须走第 6 节变更控制记录并在 M1.x 补齐，不阻塞第一阶段。
- **P2（可选 / 增强）**：有更好，不阻塞 MVP 发布；接口和数据字段预留。
- **Out（MVP 不做）**：明确不进入 MVP，避免范围蔓延。

### 1.3 产品与平台约束（MVP 统一口径）

| 约束 | 口径 |
|---|---|
| 首发平台 | Windows 10/11 x64 + NVIDIA RTX 4060 8GB；Blender 5.2 LTS 及以上 |
| 开发/CI 平台 | Linux x64 + CPU 参考后端（不替代目标机验收） |
| 计算架构 | Blender 扩展与 `cloth_engine` 独立进程解耦；GPU 首选 CUDA；Warp/Newton 等只能作为可替换后端，不得成为唯一依赖 |
| 求解器 | XPBD 为 MVP 唯一主求解器；神经/代理求解只用于 M2 加速，必须保留传统求解器兜底 |
| 坐标 | 文档/Blender 使用 Z-up、米（m）；引擎协议内部使用 Y-up，映射 `(x,y,z)_Blender → (x,z,-y)_engine` |
| 单位制 | 长度 m、质量 kg、时间 s、力 N、密度 kg/m²、厚度 mm（字段名带单位，统一用 SI 数值存储） |
| 稳定性 | 任何求解发散都必须可恢复：返回明确错误码、保留上一稳定帧、不得导致 Blender 或引擎崩溃 |
| 可解释性 | 面料参数必须带 `provenance`；AI 输出必须经物理求解验证才能写入最终结果 |

---

## 2. MVP 功能清单

> 状态列基于 v0.2.0（2026-12-31 Linux 实测）；“已满足”仅表示 CPU 基线已覆盖该项，不表示 CUDA 目标机验收已通过。验收项编号指第 4 节。

### 2.1 第一阶段（M0，P0）：物理最小闭环

| ID | 模块 | 功能项 | 阶段/优先级 | 验收要点 | v0.2.0 基线状态 |
|---|---|---|---|---|---|
| SOLVE-01 | 求解 | **CUDA XPBD 核心求解**：积分、边拉伸、弯曲、固定点、平面/球体/静态网格碰撞；`backend="cuda"` 真执行并报告设备/显存 | M0 / P0 | AC1-02、AC1-03 | **未实现**（仅 CUDA 探测与向量加法自检 kernel；求解走 CPU） |
| SOLVE-02 | 求解 | **帧回传通道**：位置 + 法线 + 碰撞标记 + 统计（`step_ms/constraint_ms/collision_ms/...`） | M0 / P0 | AC1-07 | **部分**：位置与部分统计已有；法线、碰撞标记、传输字节数缺失 |
| SOLVE-03 | 求解 | **状态机与交互**：开始/暂停/单步/继续/停止/重置/重算/烘焙；暂停帧冻结、单步恰好 1 帧、运行中重新提交自动停旧模拟 | M0 / P0 | AC1-08 | **已满足（CPU）**：17 项状态恢复回归 + E2E + 冒烟通过；CUDA 路径待重跑 |
| SOLVE-04 | 求解 | **独立运行与批处理**：不启动 Blender，用命令行/本地服务读取场景任务、计算并写出帧数据与缓存 | M0 / P0 | AC1-01 | **部分**：Python 客户端可独立驱动引擎；缺少场景文件 CLI 批处理入口 |
| COLL-01 | 碰撞 | **基础碰撞**：地面/球体/静态三角网格碰撞体（碰撞集合）+ 布料自碰撞（厚度、迭代）；角色代理碰撞体 | M0 / P0 | AC1-05 | **已满足（CPU，盒体网格）**：网格碰撞体与自碰撞引擎/Blender 测试通过；角色代理网格与大网格未测 |
| FAB-01 | 面料 | **基础物理参数**：密度、拉伸/弯曲柔量、阻尼、摩擦、厚度进入配置并显著影响结果 | M0 / P0 | AC1-06 | **部分**：字段与预设已有；缺少“参数—结果”配对实验记录 |
| DIAG-01 | 诊断 | **稳定性守门**：NaN/Inf/发散检测，返回 `E_SOLVER_UNSTABLE`、暂停/停止并保留上一稳定帧，不崩溃 | M0 / P0 | AC1-04、AC1-11 | **部分**：求解器返回错误并转 PAUSED；未做 300 帧稳定性统计与统一验收记录 |
| ANIM-01 | 缓存 | **烘焙缓存 `.cspc`**：参数哈希、帧范围、CRC、完成标记、原子写、离线播放/渲染；法线由拓扑+位置重算 | M0 / P0 | AC1-08、AC1-11 | **已满足（CPU）**：10 帧烘焙/离线播放/渲染通过；CUDA 烘焙与法线回传待补 |
| EXP-01 | 导出 | **独立帧数据导出**：`frames.json` / `frames.npz` + `summary.json`（位置、法线、碰撞标记、每帧统计） | M0 / P0 | AC1-01、AC1-09 | **未实现** |
| METR-01 | 可观测 | **指标采集**：每帧求解/约束/碰撞耗时、传输字节数、帧延迟；汇总 p50/p95/峰值 RSS/峰值显存 | M0 / P0 | AC1-09 | **部分**：仅 `step_ms/constraint_ms/collision_ms`；无传输字节、内存与汇总报告 |
| UX-01 | 交互 | **Blender 5.2+ 扩展基础闭环**：连接、提交、模拟控制、烘焙、缓存播放、诊断导出；鼠标抓取/摆动（v0.2.0 新增） | M0 / P0 | AC1-07、AC1-08 | **基本满足（CPU）**：安装包 B1–B8、抓取底层路径通过；鼠标模态需人工走查 |
| PLAT-01 | 平台 | **Windows + RTX 4060 实机集成**：0.3.0 Windows 包安装、CUDA 构建设备枚举、完整验收表实机复跑 | M0 / P0 | AC1-10 | **未验证**：0.2.0 Windows exe 仅交叉编译，未在 Windows 执行 |

### 2.2 MVP 发布范围（M1，P0/P1）：服装生产最小闭环

| ID | 模块 | 功能项 | MVP 级别 | 验收要点（M1） | v0.2.0 基线 |
|---|---|---|---|---|---|
| PAT-01 | 版型 | **DXF-AAMA 导入**：单位/缩放、外轮廓、孔洞、缝份、对位标记（notch）、布纹线、内部线、尺寸数据；失败给出行号/原因 | P0 | 导入 2–3 份样例版型，轮廓/缝份/布纹线/标记与源文件一致；非法单位/自交给出明确错误 | 未实现 |
| PAT-02 | 版型 | **基础 2D 版型编辑**：曲线/折线绘制、控制点移动、对称编辑、局部缝边；版片增删与命名 | P0 | 修改轮廓后 3D 网格同步重建；对称操作左右点数一致；撤销/重做不丢数据 | 未实现 |
| PAT-03 | 快速模式 | **服装库 + 自动量体 + 一键试穿**：至少 1 套完整基础服装模板（含 ≥2 层/多片）、尺寸参数（身高/胸/腰/臀）、一键穿到角色 | P0 | 输入 3 组体型参数生成合身版片；一键穿衣在 5 s 内生成有效网格（开发机目标值，目标机复测）；可重复生成 | 未实现 |
| PAT-04 | 联动 | **2D 版型 ↔ 3D 服装联动**：版型修改后重建对应 3D 网格并保留材质、缝合、固定点绑定 | P0 | 改一条侧缝/下摆后重生 3D 网格，已有缝合引用不丢失或给出可定位断链 | 未实现 |
| SEW-01 | 缝合 | **边对边/多段/局部缝合**：两段边界配对、分段数、缝合强度/柔量；自动检测两侧长度差、吃势与对位标记 | P0 | 两片布缝合后拉伸约束生效，接缝不脱开；长度差 > 阈值（如 5%）给出 warning 与差值；方向相反时正确翻转 | 未实现（引擎无 seam 约束） |
| SEW-02 | 固定 | **固定与软选择固定**：固定点/顶点组、软选择 Pin（半径+衰减+权重）、添加/移除/可视化 | P0 | 固定点位移 ≤ 1e-4 m；软选择权重按半径平滑衰减；模拟中可增删并立即生效 | 部分：仅二值固定点/顶点组（权重 >0.5），无软衰减 |
| SEW-03 | 交互 | **模拟中编辑**：鼠标拖拽（已有）、平滑、按压、冻结位置、解冻并继续计算 | P1 | 拖拽/按压时网格响应平滑，松开后自然回弹；冻结点保持不动，解冻后继续 | 部分：仅抓取/摆动 |
| SEW-04 | 结构 | **服装结构数据**：省道、褶裥、缝份、布纹线、拉链、纽扣、搭扣、帽子、口袋、包边、绗缝；MVP 只支持静态/基础结构，动态拉链 P2 | P1 | 结构字段随 `GarmentDocument` 保存/读回；省道/褶裥至少一种在求解中产生几何效果；其余至少完整保存与渲染占位 | 未实现 |
| SOLVE-05 | 求解 | **角色碰撞与 GPU 自碰撞**：骨骼驱动/蒙皮角色碰撞体逐帧碰撞；GPU 路径支持自碰撞与多层服装碰撞 | P0 | 布料随角色动作（至少手臂/转身）不穿入身体；双层布料自碰撞不穿透；每帧碰撞数可统计 | 部分：CPU 自碰撞与静态网格碰撞已通过；无骨骼驱动碰撞体 |
| FAB-02 | 面料 | **面料预设库 + 每片独立材质 + 来源标记**：棉/丝/羊毛/牛仔/皮革/雪纺/针织/帆布/尼龙；每片绑定独立 `fabric_id` | P0 | 每片可选不同预设；界面显示 `preset/estimated/measured`；修改预设后重新模拟结果有可观测差异 | 部分：有 8 个预设与全局参数；无每片材质、无 provenance 字段 |
| DIAG-02 | 诊断 | **质量诊断与热力图**：穿插、拉伸、压缩、缝线异常、滑肩、掉裆检测；视口热力图（拉伸/压力/间隙/碰撞） | P0 | 构造穿模/过拉伸样例必被检出（含帧号、版片、顶点列表）；热力图颜色范围与 `QualityReport` 一致；导出报告 JSON | 未实现 |
| DIAG-03 | 诊断 | **自动回退与排除区域**：发散/爆炸自动回退到上一稳定帧并可继续；碰撞排除区域/多层服装碰撞排除 | P1 | 注入异常参数/外力后自动回退且可继续；排除区域生效不产生碰撞 | 部分：错误时暂停保留当前状态；无回退栈与排除区域 |
| ANIM-02 | 动画 | **角色动画烘焙**：角色骨骼动画驱动碰撞体，逐帧烘焙布料；分段缓存/长动画 | P0 | 烘焙 ≥120 帧角色动作，布料随动且可脱机播放；帧范围、参数哈希、帧率写入缓存清单 | 未实现（无骨骼/动画碰撞体） |
| ANIM-03 | 批量 | **多件服装模拟与统一控制**：多服装队列、统一播放/暂停/重算/批量渲染 | P1 | 同时提交 ≥2 件服装/单品，状态互不串扰；重算单件不影响其他件缓存 | 未实现 |
| EXP-02 | 导出 | **生产资产导出**：沿布纹方向四边面网格、UV、厚度、材质、权重；DXF/SVG/JSON 版型；烘焙网格、顶点动画或 Alembic/glTF（MVP 至少 1 种动画格式） | P0 | Blender 重新导入导出结果无错面/反法线；UV 与材质槽保留；版型导出后重新导入轮廓一致；动画格式可在 Blender 播放 | 未实现 |
| UX-02 | 交互 | **服装生产界面**：2D 版型视图、缝合选择/高亮、碰撞集合与自碰撞（已有）、诊断热力图面板、面料库面板 | P0 | 全流程不依赖控制台/脚本即可操作；错误均以中文可读提示出现 | 部分：仅基础布料面板 |

### 2.3 MVP 可选增强（P2）与明确不做（Out）

| ID | 功能项 | 阶段/优先级 | 说明 |
|---|---|---|---|
| PAT-05 | CLO BOM.xml、SVG 导入/导出，版型库管理 | M1 / P2 | DXF-AAMA 跑通后再接；字段契约一致 |
| FAB-03 | 衬里、松紧带、强化区域、绗缝、蓬松度、贴图/法线/粗糙度/程序化材质 | M1 / P2 | 数据字段先进入 `GarmentDocument`，实现可后置 |
| EXP-03 | USD/FBX、配色方案、印花、图案对位、多版本保存 | M1 / P2 | 依赖 EXP-02 导出层完成 |
| AI-01 | 本地版型生成、AI 试穿调整、AI 碰撞修复、AI 面料推荐、AI 质检报告 | M2 / P2 | MVP 只落 `AISuggestion` 数据契约与只读占位面板；AI 不得绕过物理验证 |
| SOLVE-06 | 神经/代理求解器、Warp/Newton 可替换后端 | M2 / P2 | CUDA XPBD 稳定后评估，不作为 MVP 依赖 |
| — | 动态拉链/纽扣物理、自动缝纫机级工艺、云端协作、移动端、签名安装器 | Out | 明确不进入 MVP 范围 |

---

## 3. 数据结构

### 3.1 通用约定

| 约定 | 规则 |
|---|---|
| 序列化 | UTF-8 JSON；引擎与 Blender 之间的大数组走二进制通道（小端 float32 / uint32 / uint8），JSON 只放元数据与偏移 |
| 版本化 | 每个根对象带 `schema`（如 `csp.garment/v1`）；新增可选字段不升主版本，删除/改变语义必须升版本并提供迁移器 |
| 标识符 | `piece_id / seam_id / fabric_id / job_id / suggestion_id` 为稳定字符串（同一对象重命名不改 ID） |
| 坐标与单位 | 文档与 Blender 侧 Z-up、米；引擎协议 Y-up、米；字段名带单位（`_m`、`_kg_m2`、`_ms`），所有数值为 SI |
| 拓扑版本 | `topology_version` 由顶点数、三角面数、缝合/版片划分哈希生成；拓扑变化必须重新提交场景与重新烘焙 |
| 参数哈希 | `param_hash` 覆盖全部影响求解结果的配置与面料参数（含自碰撞/碰撞厚度、后端精度模式），不覆盖仅渲染相关字段 |
| 来源可信度 | 每个面料参数块带 `provenance: measured | estimated | preset`；UI 与报告中不得把 `preset/estimated` 标成实测 |
| 向后兼容 | 旧客户端不认识的字段忽略；引擎能力通过 `CAPABILITIES.features` 协商（如 `output.normals`、`physics.cuda`、`physics.seams`、`physics.skinned_collider`） |

### 3.2 DS-01 `GarmentDocument`（`csp.garment/v1`）：服装主文档

用于保存/编辑/导出，Blender 侧生成，作为所有功能的唯一数据源。最小必填字段加粗示意：

```jsonc
{
  "schema": "csp.garment/v1",
  "garment_id": "g_tshirt_001",
  "name": "基础圆领 T 恤",
  "mode": "pro",                       // pro | quick
  "topology_version": 3,
  "units": {"length": "m", "mass": "kg", "time": "s"},
  "body": {
    "body_id": "avatar_f_165",
    "measurements_m": {"height": 1.65, "bust": 0.86, "waist": 0.68, "hip": 0.92},
    "collider_ref": "col_body"         // 指向场景碰撞集合中的角色代理
  },
  "fabrics": [{
    "fabric_id": "fab_cotton_001",
    "name": "棉布-示例",
    "preset": "COTTON",
    "provenance": "preset",            // measured | estimated | preset
    "params": {
      "density_kg_m2": 0.2, "stretch_compliance": 1e-5, "bend_compliance": 1e-4,
      "shear_compliance": 5e-5, "poisson_ratio": 0.3, "damping": 0.01,
      "friction": 0.3, "thickness_m": 0.001
    }
  }],
  "pieces": [{
    "piece_id": "front", "name": "前片", "layer": 0, "fabric_id": "fab_cotton_001",
    "pattern": {
      "outline": [[0.0, 0.0], [0.5, 0.0], [0.5, 0.6], [0.0, 0.6]],
      "holes": [], "seam_allowance_m": 0.01,
      "notches": [{"id": "n0", "xy": [0.25, 0.0]}],
      "grainline": [[0.1, 0.05], [0.1, 0.55]],
      "internal_lines": [], "darts": [], "pleats": []
    },
    "mesh": {
      "vertices_rest": [[0.0, 0.0, 1.2], [0.5, 0.0, 1.2], [0.5, 0.6, 1.2], [0.0, 0.6, 1.2]],
      "triangles": [[0, 1, 2], [0, 2, 3]],
      "boundary_loops": [{"loop_id": "L0", "vertex_indices": [0, 1, 2, 3]}],
      "uv": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]
    }
  }],
  "seams": [{
    "seam_id": "s_left_side", "type": "edge",   // edge | multi_segment | local
    "side_a": {"piece_id": "front", "loop_id": "L0", "vertex_indices": [1, 2], "param_range": [0.0, 1.0]},
    "side_b": {"piece_id": "back",  "loop_id": "L0", "vertex_indices": [2, 1], "param_range": [0.0, 1.0]},
    "segments": 12, "stiffness": 0.8, "compliance": 1e-6,
    "rest_length_m": 0.6, "notch_pairs": [["n0", "m0"]]
  }],
  "pins": [
    {"pin_id": "p_shoulder_l", "piece_id": "front", "vertex_indices": [0, 1],
     "mode": "fixed", "stiffness": 1.0, "radius_m": 0.0}
  ],
  "trims": [],                          // 拉链/纽扣/口袋等 M1/P2 字段，MVP 可空
  "simulation": {
    "backend": "cuda", "dt": 0.0166667, "substeps": 4, "iterations": 8,
    "gravity": [0.0, 0.0, -9.81],       // 文档 Z-up
    "damping": 0.01, "self_collision": true, "self_thickness_m": 0.004,
    "collision_iterations": 1, "collision_thickness_m": 0.001,
    "rollback_on_unstable": true,
    "output": {"positions": true, "normals": true, "velocities": false, "collision_flags": true}
  }
}
```

字段说明（关键约束）：

| 对象 | 关键字段 | 约束 |
|---|---|---|
| `pieces[].pattern` | `outline` 闭合多边形、`holes`、`seam_allowance_m`、`notches`、`grainline`、`internal_lines`、`darts`、`pleats` | 2D 坐标单位 m；`outline` 逆时针为外轮廓，`holes` 顺时针；面积/自交由校验器检查 |
| `pieces[].mesh` | `vertices_rest`、`triangles`、`boundary_loops`、`uv` | 3D 顶点为文档坐标（米）；`boundary_loops[].vertex_indices` 按环顺序指向 `vertices_rest`；无引用不存在的顶点 |
| `fabrics[]` | `preset`、`provenance`、`params` | `provenance=measured` 才允许在报告中写成“实测”；缺省按 `preset` 处理；`shear_compliance`/`poisson_ratio` 在 M1 预留，M0 求解可忽略但必须保存 |
| `seams[]` | `side_a/side_b`、`segments`、`stiffness`、`rest_length_m` | 两侧 `param_range` 在 `[0,1]` 且方向一致（引擎/编译期按 `vertex_indices` 顺序重采样）；`rest_length_m` 缺省由两侧几何均值生成，长度差超过 5% 写入诊断 |
| `pins[]` | `mode: fixed | soft`、`vertex_indices`、`stiffness`、`radius_m` | M0 只消费 `fixed`；`soft` 在 M1 启用，权重由半径/衰减在编译期展开为每顶点权重，避免文档存大数组 |
| `simulation` | 与现有 `SET_SIMULATION` 字段对齐；`gravity` 在文档中为 Z-up | 编译为引擎配置时：`gravity_engine = [g.x, g.z, -g.y]`；`backend` 可被界面覆盖，但 `auto` 必须记录实际后端 |

### 3.3 DS-02 `SimJob` 编译与协议扩展（`csp.sim_job/v1`，协议 v1.1 兼容扩展）

`GarmentDocument` 在提交前编译为 `SimJob`：合并所有版片为全局顶点/三角面缓冲，生成 `pieces` 偏移表、缝合约束对、固定点、碰撞体与输出通道。**保留 v0.2.0 的全部字段语义**，仅追加可选字段，v1.0 客户端可继续工作。

**`CREATE_SCENE` JSON 追加字段：**

| 字段 | 类型 | 说明 |
|---|---|---|
| `schema` | string | `"csp.sim_job/v1"`（可选；缺省按 v1.0 解析） |
| `pieces` | array | `[{piece_id, vertex_offset, vertex_count, triangle_offset, triangle_count, fabric_index, layer}]`，用于按版片输出诊断/材质；单个布料可省略 |
| `seams` | array | `[{seam_id, a: [global_vertex_indices...], b: [global_vertex_indices...], segments, stiffness, compliance, rest_length_m}]`；与 `pins` 一样只传索引，无大数组 |
| `pins` | array | 兼容现有 `{indices, mode:"fixed"}`；M1 追加 `{indices, weights:[float...], mode:"soft"}` |
| `collision_objects` | array | 兼容现有 `plane`/`sphere`；保留 `id` 便于排除区域引用 |
| `mesh_colliders` | array | 兼容现有 `{id, vertex_count, triangle_count}` + 二进制追加；M1 追加 `{id, skinned:true, bone_count, frame_count}` 与对应逐帧顶点缓冲 |
| `exclusion_zones` | array | M1：`[{id, collider_id, cloth_piece_ids:[...], mode:"no_collision"}]`，M0 可忽略 |

**`SET_SIMULATION` 配置追加字段：**

| 字段 | 类型 | 说明 |
|---|---|---|
| `backend` | string | `"cuda" | "cpu" | "auto"`；实际使用后端在 `FRAME_RESULT.stats.backend` 返回 |
| `materials[]` | array | 现有字段（`id`, `density_kg_m2`, `stretch_compliance`, `bend_compliance`, `friction`, `thickness_m`）追加 `shear_compliance`, `poisson_ratio`, `damping`, `provenance` |
| `collision` | object | 现有 `thickness_m`, `iterations`, `self_collision`, `self_thickness_m` |
| `output` | object | `{positions:true, normals:true, velocities:false, collision_flags:true}`；引擎须在 `CAPABILITIES.features` 声明 `output.normals`、`output.velocities`、`output.collision_flags` |
| `rollback` | object | `{on_unstable:true, keep_frames:1}`（M1） |

**`CAPABILITIES.features` 目标集合（M0 完成时）：** 现有 `collision.mesh`、`collision.self`、`interaction.grab` 之外，新增 `physics.cuda`（及 `gpu.device_name`、`gpu.vram_mb`）、`output.normals`、`output.collision_flags`、`job.batch`、`physics.seams`（M1）。

**二进制布局（`CREATE_SCENE`）**：保持 v0.2.0 顺序 `[布料 positions f32×3N][布料 triangles u32×3M][mesh colliders 依次 positions f32×3V + triangles u32×3T]`；新增内容均通过 JSON 描述偏移/数量，不改变既有字节顺序。

### 3.4 DS-03 `FrameResult`（`csp.frame_result/v1_1`）：每帧回传

```jsonc
{
  "schema": "csp.frame_result/v1_1",
  "job_id": "job_0001", "frame_index": 42, "sim_time": 0.7,
  "topology_version": 3, "vertex_count": 256,
  "channels": [
    {"name": "positions", "dtype": "float32", "components": 3, "offset": 0, "length": 768},
    {"name": "normals", "dtype": "float32", "components": 3, "offset": 3072, "length": 768},
    {"name": "collision_flags", "dtype": "uint8", "components": 1, "offset": 6144, "length": 256}
  ],
  "stats": {
    "backend": "cuda", "device": "NVIDIA GeForce RTX 4060",
    "step_ms": 4.2, "constraint_ms": 2.1, "collision_ms": 1.3,
    "transfer_bytes": 6400, "gpu_mem_mb": 182.0,
    "iterations": 8, "constraint_max_error": 0.0004,
    "collisions": 28, "self_collisions": 204,
    "seam_max_error": 0.0, "stable": true, "rolled_back": false
  }
}
```

| 通道 | 编码 | 语义 |
|---|---|---|
| `positions` | `float32` ×3N，引擎 Y-up，米 | 必需；顺序与 `CREATE_SCENE` 顶点索引一致 |
| `normals` | `float32` ×3N，单位向量，引擎 Y-up | M0 必需；由求解器/引擎按顶点面积加权或与 Blender 一致的口径计算；无退化面时 `|n|-1| ≤ 1e-3` |
| `collision_flags` | `uint8` ×N，位掩码：bit0=与碰撞体接触，bit1=自碰撞接触，bit2=固定点，bit3=缝合点，bit4=高于阈值拉伸 | M0 至少填 bit0–bit2；M1 补全 bit3–bit4 |
| `velocities`（可选） | `float32` ×3N | `output.velocities=true` 时追加在最后 |

**二进制排列规则**：按 `channels[]` 中 `offset` 升序连续拼接，`offset` 字节偏移相对 binary 起始；旧客户端收到无 `channels` 字段的 `FRAME_RESULT` 时按 v1.0 规则（仅 positions）解析。统计中的 `step_ms` 为求解器单步耗时（不含 IPC），`transfer_bytes` 为本帧 JSON+binary 负载总字节数。

### 3.5 DS-04 `QualityReport`（`csp.quality_report/v1`）：质量诊断报告

```jsonc
{
  "schema": "csp.quality_report/v1",
  "report_id": "qr_0001", "garment_id": "g_tshirt_001",
  "frame_range": [1, 120], "topology_version": 3,
  "overall": "warn",                    // pass | warn | fail
  "metrics": {
    "max_stretch_ratio": 1.08, "max_compression_ratio": 0.93,
    "max_penetration_m": 0.0012, "seam_length_mismatch_max_m": 0.004,
    "self_intersection_pairs": 0, "flipped_triangles": 0,
    "non_manifold_edges": 0, "uv_overlap_ratio": 0.0, "solver_rollbacks": 0
  },
  "issues": [{
    "code": "W_STRETCH_HIGH", "severity": "warn", "frame": 42,
    "piece_id": "front", "vertex_indices": [12, 13, 14],
    "value": 1.08, "threshold": 1.05,
    "suggestion": "降低该区域拉伸或提高该片面料 stretch_compliance"
  }],
  "heatmaps": {
    "stretch": {"path": "heat_stretch.npz", "range": [0.9, 1.15]},
    "penetration": {"path": "heat_penetration.npz", "range": [0.0, 0.01]}
  },
  "thresholds": {"stretch_warn": 1.05, "stretch_fail": 1.15, "penetration_fail_m": 0.005}
}
```

规则：`overall=fail` 时对应 `issues` 必须有至少一条 `severity=fail`；`issues[].vertex_indices` 用于视口高亮；热力图数组长度必须等于 `vertex_count`（每帧一份或每片一份须在 `heatmaps.*.frames` 中注明）。

### 3.6 DS-05 `BakeManifest`（`csp.bake_manifest/v1`）与缓存

`.cspc` v1 继续保存逐帧位置（小端 float32 ×3N，`CSPC0001` 头 + 每帧 CRC + 完成标记，原子写）。烘焙时生成同名 sidecar `<name>.manifest.json`，用于脱机播放与多版本/分段管理：

```jsonc
{
  "schema": "csp.bake_manifest/v1",
  "garment_id": "g_tshirt_001", "topology_version": 3,
  "param_hash": "sha256:9f2c...", "fps": 60, "frame_range": [1, 300],
  "backend": "cuda", "engine_version": "0.3.0",
  "cache": {"format": "cspc", "version": 1, "path": "g_tshirt.cspc", "bytes": 391168},
  "normals": "recomputed_from_topology",
  "segments": [{"index": 0, "frame_range": [1, 300], "path": "g_tshirt.cspc"}]   // M1 长动画分段时多段
}
```

规则：`param_hash` 不一致的缓存不得静默播放（提示 `E_CACHE_PARAM_MISMATCH` 并引导重烘焙）；`.tmp` 文件必须被拒绝；M0 不要求 `.cspc` 存法线，播放/渲染时由拓扑+位置重算，与 `FrameResult.normals` 使用同一法线函数。

### 3.7 DS-06 `AISuggestion`（`csp.ai_suggestion/v1`）：AI 建议（M2 接口，MVP 仅占位）

```jsonc
{
  "schema": "csp.ai_suggestion/v1",
  "suggestion_id": "ai_0001", "kind": "fit_adjust",   // pattern_generate | fit_adjust | collision_fix | fabric_recommend | qa_report
  "based_on": {"garment_version": 3, "param_hash": "sha256:9f2c...", "quality_report_id": "qr_0001"},
  "confidence": 0.72,
  "changes": [
    {"path": "pieces[front].pattern.seam_allowance_m", "op": "set", "value": 0.012, "reason": "肩部拉伸偏高"}
  ],
  "requires_physical_validation": true,
  "validation": {"job_id": null, "before_report_id": "qr_0001", "after_report_id": null}
}
```

强制规则：`changes[].path` 只能指向 `GarmentDocument` 的可编辑字段（不得直接写最终顶点位置）；应用前必须运行一次物理求解并生成新的 `QualityReport` 对比，`requires_physical_validation` 必须为 `true`；AI 调用失败/超时不得阻塞手动流程。

### 3.8 数据流（冻结后的主链路）

```text
Blender 版型/服装编辑
  → GarmentDocument (csp.garment/v1，保存 .blend 自定义属性或外部 JSON)
  → SimJob 编译器（展开版片/缝合/固定点/碰撞体/输出通道）
  → cloth_engine（CREATE_SCENE + SET_SIMULATION；CUDA 或 CPU）
  → FrameResult (csp.frame_result/v1_1：positions + normals + collision_flags + stats)
  → Blender 预览 / 独立 frames.npz 导出
  → QualityReport (csp.quality_report/v1 + 热力图)
  → BakeManifest + .cspc（脱机播放/渲染/动画导出）
  → AISuggestion（M2，只提议，经物理验证后再改 GarmentDocument）
```

---

## 4. 第一阶段（M0）验收表

### 4.1 验收环境与证据规范

| 项目 | 要求 |
|---|---|
| 主验收机 | Windows 10/11 x64，NVIDIA GeForce RTX 4060 8GB（或更高），Blender 5.2 LTS，CUDA 版 `cloth_engine`（MSVC 构建，`CSP_WITH_CUDA=ON`） |
| 对照环境 | Linux x64 CPU 参考构建（当前云主机），用于数值对照与回归，不作为 GPU 验收替代 |
| 输入场景 | 统一使用随仓库提供的验收场景集：① 16×16 单层自由下摆（固定后缘 16 点）② 256 顶点平面/球体碰撞 ③ 静态角色代理网格（≥1000 三角面）碰撞 ④ 双层布片自碰撞 ⑤ 网格碰撞体盒体 |
| 证据包 | 每次验收产出 `acceptance_phase1_<日期>.json`（引擎版本/构建号、后端、设备、每个 AC 的 `PASS/FAIL/BLOCKED/NOT_RUN`、指标、日志与产物路径）+ `frames.npz`/`summary.json`/`bake.cspc` + Blender 截图或录屏（交互项） |
| 判定规则 | P0 项全部 `PASS` 才算第一阶段通过；任何 `BLOCKED` 视为未通过；数值类标准按第 4.2 节执行，不得用“看起来正常”替代数字 |
| 复验规则 | 修复后重跑对应 AC 及受影响 AC；证据 JSON 带 `git_commit`（或源码树哈希）与 `param_hash`，旧结果不得沿用 |

### 4.2 验收表

| 编号 | 验收项 | 测试方法 / 输入 | 通过标准（可判定） | 证据物 | v0.2.0 基线状态 |
|---|---|---|---|---|---|
| AC1-01 | **独立运行（无 Blender）** | 在关闭 Blender 的前提下，用命令行或本地服务提交导出好的 `SimJob`，运行 120 帧并烘焙 10 帧 | 进程正常退出码 0；输出 `frames.npz`+`summary.json`+`bake.cspc`；日志含 `engine_version`、`backend`、`frame_count`；退出后无残留引擎进程/管道文件 | 命令记录、stdout/stderr、产物清单 | **部分**：Python 客户端可脱离 Blender 驱动引擎（E2E 通过）；缺 `SimJob` 文件 CLI 与帧导出 |
| AC1-02 | **CUDA 真执行** | 目标机执行 `cloth_engine --probe-gpu`、`--cuda-self-test`；提交 `backend="cuda"` 的 256 顶点场景连续 30 帧 | `--probe-gpu` 枚举到 RTX 4060 与显存；连续 30 帧 `stats.backend=="cuda"` 且 `gpu_mem_mb>0`；`backend="cuda"` 不可用时不得静默回退（返回 `E_BACKEND_UNAVAILABLE` 或明确错误）；`auto` 回退时界面/统计必须显示实际后端 | 目标机命令输出、`frames.json` 的 `stats`、诊断导出 | **未实现**：CUDA 仅探测/最小 kernel，求解走 CPU |
| AC1-03 | **求解正确性（解析 + CPU 对照）** | ① 单顶点/自由落体 1.0 m、`g=-9.81`、60 帧与解析解比较；② 256 顶点固定后缘布料+平面+球体，同初值同参数分别跑 CPU 与 CUDA 60 帧 | ① CUDA 与解析解最大绝对误差 ≤ 2×10⁻³ m；② CPU/CUDA 顶点位置平均绝对误差 ≤ 2×10⁻³ m、最大 ≤ 1×10⁻² m；③ 全部坐标有限、无 NaN/Inf；固定点位移 ≤ 1×10⁻⁴ m；④ 边拉伸误差 ≤ 0.5% | `summary.json` 中逐项误差、CPU/CUDA 帧数据、对比脚本输出 | **未实现**：CPU 参考求解通过自检/冒烟；CUDA 对照未做 |
| AC1-04 | **不爆炸与稳定性** | 标准 256 顶点布料 + 地面 + 自碰撞开，默认参数（dt=1/60、substeps=4、iterations=8）连续运行 300 帧；再以非法/极端参数测试错误路径 | 300 帧全程有限值；最大边拉伸比 ≤ 1.05；单帧任意顶点位移 < 1.0 m；状态保持 `RUNNING`、无引擎退出；异常输入返回 `E_SOLVER_UNSTABLE` 或参数校验错误并保持进程存活、保留最后稳定帧 | 300 帧统计汇总、异常路径日志/截图 | **部分**：10 帧烘焙位移 0.1396 m 正常；300 帧与拉伸统计未做；CUDA 未测 |
| AC1-05 | **碰撞稳定** | ① 布料落到地面；② 布料落到静态角色代理网格（≥1000 三角面，经碰撞集合提交）；③ 双层布片自碰撞；各跑 120 帧 | ①② 最大穿透深度 ≤ max(2 mm, 2×`collision_thickness_m`)；最后 60 帧无新增穿透且 `collisions>0`；③ 双层不互穿，层间距 ≥ 0.5×`self_thickness_m` 且 `self_collisions>0`；无顶点飞出视野/发散 | 每帧 `collision_flags`/穿透统计、`QualityReport`/联系表、截图 | **部分**：CPU 盒体网格（内部最低 Z=0.7513 m vs 顶面 0.75 m）与自碰撞通过；角色代理网格未测；CUDA 未测 |
| AC1-06 | **参数敏感性（固定/重力/阻尼）** | 三组配对实验（每对仅改一个参数，其余相同，跑 60 帧）：A 重力 `0` vs `-9.81`；B 有固定点 vs 无固定点；C 阻尼 `0.01` vs `0.20` | A：重力 0 时最大位移 < 1×10⁻⁴ m，重力 -9.81 时自由边下落 ≥ 0.15 m；B：固定点最大漂移 ≤ 1×10⁻⁴ m，无固定时整体下落；C：高阻尼下自由边峰值速度比低阻尼降低 ≥ 20%；三组数据齐全且可复现 | 配对实验 `summary.json`、曲线/数值表 | **部分**：参数与预设存在，冒烟可见下落；未做配对实验与阻尼量化；CUDA 未测 |
| AC1-07 | **回传数据与 Blender 显示一致** | 运行 30 帧，抽取第 1/10/20/30 帧，对比 `FrameResult` 与 Blender 应用后的世界坐标/法线/统计文本 | 位置最大误差 ≤ 1×10⁻⁵ m；`normals` 存在且单位长度误差 ≤ 1×10⁻³、与 Blender 重算法线平均夹角 ≤ 2°；`collision_flags` 长度 = `vertex_count`；Blender 显示帧号 = `frame_index`，无旧帧覆盖新帧 | 对比脚本输出、Blender 截图与帧数据 | **部分**：位置回传一致（B5–B8 通过）；法线/碰撞标记通道未实现 |
| AC1-08 | **实时交互与状态机** | 完整序列：连接→提交→开始→运行 20 帧→暂停（等待 0.5 s 帧号不变）→单步（+1 帧）→继续→停止→修改 dt/重力后重新提交并开始→烘焙 10 帧 | 所有命令 ACK 成功且状态符合预期；暂停期间帧号不变；单步恰好 +1；无 `E_INVALID_STATE`；重新提交后实时预览恢复；烘焙产物完整、无 `.tmp` 残留；CUDA/CPU 均通过 | `state_acceptance.json`、日志、Blender 定时器结果 | **已满足（CPU）**：`STATE_RECOVERY_OK`（17 项）、E2E、B1–B8；CUDA 路径待重跑 |
| AC1-09 | **性能与开销可测量** | 对 256 / 1k / 10k 顶点场景各跑 300 帧（CUDA），输出每帧与汇总指标 | 每帧必含 `step_ms/constraint_ms/collision_ms/transfer_bytes/vertex_count`；汇总必含 p50/p95/max 单步耗时、总墙钟时间、峰值进程 RSS、峰值 GPU 显存（CUDA）、累计收发字节；字段无缺失且两次运行可比较（记录设备/驱动/构建号） | `summary.json`、`metrics.csv`、性能报告 | **部分**：`step_ms/constraint_ms/collision_ms` 有；缺传输字节/内存/GPU 与 300 帧分档报告 |
| AC1-10 | **Windows + RTX 4060 目标机集成** | 在目标机安装 Windows 0.3.0 包（CUDA 版），按使用说明执行首次验证、B1–B8 冒烟、2.1 节碰撞集合与鼠标抓取人工走查，并重跑 AC1-01～09 | 安装/加载/握手成功且引擎信息显示 `0.3.0` 与 `cuda`；B1–B8 全部 PASS；碰撞集合与鼠标拖拽/松开摆动人工确认；AC1-01～09 全部 PASS 并留档 | 目标机 `acceptance_phase1_*.json`、截图/录屏、`dxdiag`/`nvidia-smi` 输出 | **未验证**：Windows 0.2.0 exe 未执行；CUDA 版未构建 |
| AC1-11 | **错误路径与资源清理** | 依次注入：非法网格（无面/越界索引）、无效后端名、`backend="cuda"` 不可用、烘焙中取消/断开、重复开始/暂停/继续/停止 | 每类错误返回明确错误码+中文建议；Blender 不崩溃；引擎在非致命错误后保持可用或干净退出；无残留 `.tmp`/管道/子进程 | 错误路径日志/JSON、进程列表 | **部分**：非法网格、非法后端、状态机错误路径在 CPU 已测；CUDA 错误码与烘焙取消目标机待测 |

### 4.3 第一阶段出口判定

- **出口条件**：AC1-01～AC1-11 全部 `PASS`，且证据包归档到 `docs/`（含 `acceptance_phase1_<日期>.json` 与原始日志）。
- **未通过时的处理**：只记录实际观察结果；不得用 CPU 结果、旧版本结果或“逻辑上应该通过”替代；修复后按 4.1 复验规则重跑。
- **完成后的版本标记**：达到第一阶段出口的构建版本号建议为 **v0.3.0**（CUDA 后端 + 法线/碰撞回传 + 独立批处理 + 指标采集）；v0.2.0 继续作为 CPU 参考基线保留。

---

## 5. 建议执行顺序与工作分解（第一阶段）

| 顺序 | 工作包 | 交付物 | 前置依赖 | 对应验收 |
|---|---|---|---|---|
| 1 | 协议/数据扩展：`FRAME_RESULT` 通道（法线/碰撞标记/velocities 可选）、`CAPABILITIES` 新 feature、`SimJob`/`GarmentDocument` 校验器 | 协议实现 + Python 编解码 + JSON Schema/校验器 + 单元测试 | 本附件第 3 节冻结 | AC1-07、AC1-09 |
| 2 | 独立批处理入口：`cloth_engine run --job job.json --frames N --out out/`，输出 `frames.npz` + `summary.json`；保留服务模式 | CLI 子命令 + 文档 + 无 Blender E2E | 工作包 1 | AC1-01 |
| 3 | CUDA XPBD 后端：积分、拉伸、弯曲、固定点、平面/球体/静态网格碰撞、自碰撞（可分批）；double/float 精度策略确定 | `gpu_cuda` 求解 kernel + `backend="cuda"` 调度 + 设备报告 + CPU/CUDA 对照脚本 | 工作包 1；RTX 4060 目标机 | AC1-02、AC1-03、AC1-04、AC1-05 |
| 4 | 法线/碰撞标记计算与 Blender 应用；统计文本与诊断字段更新 | 引擎输出 + 扩展应用 + 对比测试 | 工作包 1、3 | AC1-07、AC1-08 |
| 5 | 指标采集与汇总报告；参数敏感性矩阵测试 | `metrics.csv`/`summary.json` + 测试脚本 | 工作包 2、3 | AC1-06、AC1-09、AC1-11 |
| 6 | Windows MSVC + CUDA 构建、打包 0.3.0、目标机完整验收与人工 UI 走查 | Windows 0.3.0 包 + 验收证据包 | 工作包 1–5 | AC1-10 |

> 说明：M1（版型/缝合/诊断/动画导出）可在工作包 1 的数据契约冻结后并行开展设计，但**不得在 AC1 全部通过前宣称第一阶段或 MVP 完成**。

---

## 6. 风险、待决策与变更控制

| 编号 | 风险/待决策 | 影响 | 当前处理 |
|---|---|---|---|
| R-01 | RTX 4060 8GB 上的 CUDA 求解性能/显存未实测 | 决定网格规模上限与是否需要分块/共享内存 | 作为 AC1-09 实测输出记录；不在本附件承诺 FPS 或顶点规模上限 |
| R-02 | GPU FP32 与 CPU double 的数值偏差 | 影响 AC1-03 容差与确定性 | 先以 AC1-03 容差为准；若超标由工作包 3 调整精度/迭代并在验收前修订本附件 |
| R-03 | 角色碰撞体采用静态网格代理还是骨骼蒙皮驱动 | M0 仅要求静态代理可碰撞；M1 要求随骨骼动作 | M0 用静态网格代理（≥1000 三角面）验收；骨骼驱动放 M1（SOLVE-05 / ANIM-02） |
| R-04 | 缝合约束的 XPBD 形式（距离/软约束/段数）与吃势 | 影响 SEW-01 验收与面料参数 | M1 设计阶段冻结；本附件只约束“边对边/多段/局部 + 强度 + 长度差检测”的可见行为 |
| R-05 | `.cspc` 是否存储法线/是否升级 v2 | 影响缓存体积与旧缓存兼容 | M0 保持 v1 存位置、法线由拓扑重算，确保旧缓存兼容；若 M1 需要存法线，新增 sidecar 通道，不破坏 v1 |
| R-06 | 面料预设值被误当作实测 | 输出结果可信度 | 全部带 `provenance`；报告与 UI 必须显示来源；`measured` 需独立标定记录 |
| R-07 | AI 输出直接改网格导致不可复现 | 质量与责任边界 | 仅允许通过 `AISuggestion` 改 `GarmentDocument`，经物理求解和 `QualityReport` 对比后才可应用 |

**变更控制**：本附件 V1.0 的 ID 与验收口径（尤其 AC1-02 不静默回退、AC1-03 容差、AC1-07 误差阈值）变更须在文档修订记录中说明原因、影响范围和重新验收计划；新增功能不改变已通过的 AC 编号含义。
