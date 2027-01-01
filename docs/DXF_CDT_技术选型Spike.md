# DXF-AAMA 子集与约束 Delaunay 技术选型 Spike（M1）

**状态：v0.8.0 spike 已完成并有可复现输出；仅作为技术选型证据，不是生产 CAD 内核。**

## 1. 代码与产物

- 接口：`engine/garment/include/csp/dxf_spike.h`
- 实现：`engine/garment/src/dxf_spike.cpp`（纯 C++20，无第三方几何库）
- CLI：`cloth_engine --dxf-spike <file.dxf> [--out <result.json>] [--include-geometry]`
- 样例：`examples/garment/dxf/rect_with_hole.dxf`、`concave_piece.dxf`、`legacy_polyline_mm.dxf`
- 可复现结果：`docs/DXF_CDT_Spike_0.8.0.json`
- 回归：`blender_addon/tests/test_dxf_cdt_spike.py`（自检 `--self-test` 也包含 DXF/CDT spike 项）

## 2. 支持的 DXF 子集

| 项目 | 支持 | 说明 |
|---|---|---|
| 文件形态 | ASCII DXF，扁平 `ENTITIES` 段 | 不解析 BLOCK/INSERT、不解析完整 HEADER 其它变量 |
| 单位 | `$INSUNITS`：1 inch、2 foot、4 mm、5 cm、6 m | 缺失/0/未知时按 AAMA 惯例假定毫米，并写入 warning |
| 实体 | `LWPOLYLINE`、`POLYLINE`+`VERTEX`+`SEQEND`、`LINE`、`POINT` | bulge（弧段）给出 warning 并按直线段处理；不支持 SPLINE/ARC/CIRCLE/ELLIPSE 等（计数 `ignored_entities` 并提示） |
| 纸样层 | 1 外轮廓（闭合）、11 挖孔（闭合）、7 布纹线、8 内线、14 缝线 | 层 1 必须闭合且 ≥3 点；层 11 必须闭合 |
| 对位标记 | 层 4、80、81、82、83 的 `POINT` | 归入所属外轮廓的 notches |
| 分片 | 每个闭合层 1 轮廓一片 | 其余层按“点位于哪片外轮廓”归属，最近/最小面积包含者优先 |
| 方向 | 外轮廓强制 CCW，孔强制 CW | 解析后自动纠正方向 |

**不支持/未承诺**：弧/样条精确离散、嵌套块、缝份偏置计算、内线裁剪、多轮廓带孔归并的工业级容错、单位缺失时的可靠恢复。

## 3. 三角化算法（spike 自研）

1. 孔洞按“最右顶点 + 最大 x/y”找可见桥接点，把每个孔桥接到外轮廓，形成单一简单多边形（允许重复桥接顶点）；
2. Ear clipping 生成初始三角剖分；更新耳朵判断使用当前多边形顶点，处理共线/退化顶点；
3. Lawson 边翻转（flip）直到满足无约束 Delaunay 空圆性质；提取邻接三角形对时按共享边方向判断；
4. 输出面积（与“外轮廓面积 − 孔面积”对比）、最小内角、翻转次数（flips）、三角形数、`unconstrained_delaunay_ok` 与 `triangulation_ok` 汇总。

### 3.1 可复现样例结果

| 样例 | 单位 | 面积 (m²) | 三角形 | 最小内角 | flips | Delaunay | 结果 |
|---|---|---:|---:|---:|---:|---|---|
| `rect_with_hole.dxf`（1×1 外框 + 0.4×0.4 CW 孔 + 布纹/内线/缝线/对位点） | m | 0.84 | 8 | 21.80° | 0 | true | 通过 |
| `concave_piece.dxf`（凹 L 形 6 顶点） | m | 0.64 | 4 | 33.69° | 1 | true | 通过 |
| `legacy_polyline_mm.dxf`（POLYLINE+VERTEX，200×100 mm） | mm→m | 0.02 | 2 | 26.57° | 0 | true | 通过 |

三个样例 `area_error_m2 <= 1e-9`、`ok=true`、`triangulation_ok=true`；同输入连续运行输出完全一致，`--out` 文件与 stdout JSON 一致。自检使用另一组矩形+孔样例（面积 0.75 m²、8 三角形、最小角 18.4349°、flips=0）作为独立复核。

### 3.2 失败与警告路径

- 层 1 开放轮廓：退出码 2，`ok=false`，`error` 明确提示 `layer 1 piece boundary must be a closed polyline with >= 3 points`；
- 不支持实体（如 CIRCLE）：忽略并计入 `ignored_entities` 与 `warnings`，不中断解析；
- 无层 1 闭合轮廓：失败退出；
- 孔桥接不可见/三角化失败：返回 `ok=false` 与 `error`（由调用方决定回退/提示）。

## 4. 自研瓶颈与局限（诚实边界）

- 自研实现使用 double + 绝对 epsilon（1e-11/1e-12），**没有** Shewchuk 式精确几何谓词；近共线/极近点/大坐标跨度可能误判。
- Ear clipping 为 O(n²) 级别；样例规模（<100 顶点）足够，M3 真实版型（千级顶点 + 多孔）需要基准与优化。
- 没有 Steiner 点、最小角/最大面积 refinement，无法保证服装仿真友好的网格质量（样例最小角 18–33° 只是当前输入结果，不是质量下界）。
- 没有自相交修复、曲线离散、缝份偏置、版片边界段配对/等参数采样；这些属于 M3，不是本 spike 的完成项。
- 结论：**spike 足以验证“DXF-AAMA 子集 → 约束三角化 → 可校验输出”的可行性，但不应直接作为 M3 生产几何内核上线。**

## 5. 第三方库许可与能力对比

| 候选 | 许可（据项目公开页面） | 能力 | 对本项目的结论 |
|---|---|---|---|
| 自研 spike（本仓库） | 项目自有代码 | 简单多边形+孔、Delaunay flip；无精确谓词/refinement | 保留为 M1 证据与调试/回归对照；不作为生产承诺 |
| **CDT**（artem-ogre/CDT，C++） | **MPL-2.0**；内嵌 `predicates.h` 为 BSD-3-Clause | 约束/一致 Delaunay、鲁棒谓词、支持孔/约束边、可 header-only、支持 refinement API | **M3 首选候选**（若通过法务对 MPL-2.0 文件级义务的确认）；必须保留许可证与版权声明，修改其文件需公开对应修改 |
| **poly2tri**（C++） | **BSD-3-Clause** | 扫掠线 CDT、支持孔洞；对输入有效性/退化点较敏感 | 许可最宽松的备选；M3 需用真实 AAMA 样例验证鲁棒性与维护状态 |
| Triangle（Shewchuk） | 非商业免费；**商业系统分发需与作者另行安排许可** | 高质量 CDT + refinement，工业经典 | **否决**：商业产品许可不闭合（除非单独购买许可） |
| CGAL | GPLv3+ / 商业许可 | 完整几何算法与精确谓词，体积/集成成本高 | 不选：引入成本与许可约束不符合当前轻量引擎目标 |
| Clipper2（若选） | Boost Software License 1.0 | 多边形布尔/偏置，不做 CDT | 仅可作 M3 缝份偏置的候选辅助，不作为三角化选型 |

> 许可信息来自项目主页/公开文档（CDT：`https://artem-ogre.github.io/CDT/`；poly2tri：`https://www.npmjs.com/package/poly2tri` 及 BSD-3-Clause 文本；Triangle：`https://github.com/libigl/triangle` 与原作者 README）。上述为技术预研记录，不构成法律意见；M3 引入任何第三方代码前需再次核对锁定版本的 LICENSE 并由项目方确认。

## 6. 选型决定（M1 定稿）

1. **M1 不引入第三方库**：保留无依赖的自研 spike，保证引擎仍为 C++20 无第三方运行时依赖，spike 输出可复现。
2. **M3 生产路径**：优先评估 **CDT（MPL-2.0）**（需要鲁棒谓词/约束边/refinement 时）与 **poly2tri（BSD-3-Clause）**（许可更简单、需求较简单时）二选一；在 M3 开始前用 2–3 份真实 AAMA 版型做几何正确性/耗时/包体基准，并完成许可确认。
3. **明确否决**：Triangle（商业许可不闭合）、CGAL（依赖/许可成本过高）；不把 spike 直接宣称为生产级 CDT。

## 7. 复现命令

```bash
engine/build-linux/bin/cloth_engine --dxf-spike examples/garment/dxf/rect_with_hole.dxf
engine/build-linux/bin/cloth_engine --dxf-spike examples/garment/dxf/concave_piece.dxf
engine/build-linux/bin/cloth_engine --dxf-spike examples/garment/dxf/legacy_polyline_mm.dxf
python3 blender_addon/tests/test_dxf_cdt_spike.py blender_addon/bin/linux-x64/cloth_engine
```
