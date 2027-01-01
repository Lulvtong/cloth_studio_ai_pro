# M1 GarmentDocument v1 最小契约（冻结）

**状态：v0.8.0 冻结最小契约；本版只提供 schema、样例与 C++ 校验器，未实现版片编译/2D 编辑（属 M3）。**

**权威文件**

| 文件 | 作用 |
|---|---|
| `schemas/garment_document_v1.schema.json` | JSON Schema Draft 2020-12 结构/类型/范围约束（便于编辑器与第三方工具校验） |
| `examples/garment/rect_two_piece_v1.json` | 最小可校验样例：两片矩形 + 侧缝 + 固定点 + 面料参数 |
| `engine/garment/include/csp/garment.h` | C++ 校验接口：`validate_document` / `validate_document_text` / `validation_result_to_json` |
| `engine/garment/src/garment.cpp` | C++ 几何/交叉引用校验实现 |
| `blender_addon/tests/test_garment_schema.py` | 双校验器回归（schema + C++，含负例） |

## 1. 定位与边界

GarmentDocument v1 是后续 M2/M3（版片领域模型、DXF 导入、约束 Delaunay、3D 缝合、每片材质）的最小公共数据契约：

- **已冻结**：顶层版本标识 `schema = "csp.garment/v1"`、单位与坐标系、面料/版片/缝线/固定点/trims 的最小字段、校验规则、错误/警告输出结构。
- **不在本版**：C++ 版片编译到 `Scene` + `SimConfig`、边界段自动配对与等参数采样、DXF→GarmentDocument 导入、2D 编辑 UI、拉链/纽扣/松紧带动态物理、UV/贴图映射、缓存格式变更。
- **前向兼容**：校验器忽略未识别字段（不报错、不删除原文件）；消费方做读取-修改-写回时应保留未知字段。破坏性变更必须提升 `schema` 版本（例如 `csp.garment/v2`），v1 只做向后兼容的可选新增。

## 2. 单位与几何约定

- 单位固定：`units = {"length":"m", "mass":"kg", "time":"s"}`；所有长度、厚度、缝份均为米，质量面密度为 kg/m²。
- 文档为 **Z-up**（与引擎 `Scene` 一致；`gravity` 为 `[gx, gy, gz]`）。
- 2D 纸样坐标在 XY 平面，单位为米：
  - `pattern.outline` 必须为 **逆时针（CCW）** 简单多边形（正有向面积）；
  - `pattern.holes[]` 每个孔必须为 **顺时针（CW）** 简单多边形（负有向面积），位于外轮廓内部、不接触/不穿过外轮廓、孔彼此不相交不嵌套；
  - 允许输入首尾点显式闭合（首尾相同会被去掉后再校验），不允许连续重复点、自交、少于 3 个不同点。
- `mesh.vertices_rest` 是三维静置坐标 `[x, y, z]`（米）；`mesh.triangles` 是扁平顶点索引三元组数组；索引必须落在 `vertices_rest` 范围内且每个三角形三个索引互不相同。
- `mesh.boundary_loops[].vertex_indices` 指向本片 `mesh.vertices_rest` 的索引环，至少 3 个索引，`loop_id` 在片内唯一。
- `seams[].side_a/side_b.loop_id` 引用对应片 `mesh.boundary_loops` 中存在的 `loop_id`（当片带 `mesh.boundary_loops` 时校验）；若提供 `rest_length_m` 且两侧边界环可计算长度，与两侧平均长度偏差 > 5% 时产生 warning（仍为合法文档）。

## 3. 顶层字段

| 字段 | 必填 | 说明 / 校验 |
|---|---|---|
| `schema` | 是 | 必须等于 `csp.garment/v1` |
| `garment_id` | 是 | 非空字符串；样例 `rect_two_piece_demo` |
| `name` | 是 | 非空显示名 |
| `mode` | 是 | `pro` \| `quick` |
| `topology_version` | 是 | 非负整数；网格拓扑变化时由写方单调递增 |
| `units` | 是 | 三字段固定为 `m`/`kg`/`s` |
| `body` | 是 | `body_id` 必填非空；可选 `measurements_m`（每项为正有限数）、`collider_ref`（字符串） |
| `fabrics` | 是 | 非空数组；`fabric_id` 唯一；`params` 必填 |
| `pieces` | 是 | 非空数组；`piece_id` 唯一；`fabric_id` 必须引用已定义面料 |
| `seams` | 否 | 数组；`seam_id` 唯一；`side_a/side_b` 必填 |
| `pins` | 否 | 数组；`pin_id` 唯一；`piece_id` 必须存在；顶点索引合法 |
| `trims` | 否 | 数组；`trim_id` 唯一；`type` 必填非空字符串（M1 为静态占位） |
| `simulation` | 是 | 仿真最小配置，字段见下表 |

### 3.1 面料 `fabrics[]`

| 字段 | 必填 | 约束 |
|---|---|---|
| `fabric_id` | 是 | 非空且文档内唯一 |
| `name` | 否 | 字符串 |
| `provenance` | 否 | `preset` \| `estimated` \| `measured` |
| `params.density_kg_m2` | 是 | `[1e-9, 1e6]` |
| `params.stretch_compliance` | 是 | `[0, 1]` |
| `params.bend_compliance` | 是 | `[0, 1]` |
| `params.shear_compliance` | 否 | `[0, 1]` |
| `params.poisson_ratio` | 否 | `[-1, 0.5]` |
| `params.damping` | 否 | `[0, 0.999999]` |
| `params.friction` | 是 | `[0, 1]` |
| `params.thickness_m` | 是 | `[0, 0.1]` |

### 3.2 版片 `pieces[]`

必填 `piece_id`、`fabric_id`、`pattern`；可选 `name`、`layer`（整数，片层/叠放顺序）、`mesh`。

`pattern` 必填 `outline`、`seam_allowance_m`（`[0,10]`）；可选：
- `holes[]`：CW 孔多边形；
- `notches[]`：`{id, xy}`，`id` 片内唯一，`xy` 为有限 `[x,y]`；
- `grainline`：恰好两个 `[x,y]` 点；
- `internal_lines[]`：每条至少 2 个 `[x,y]` 点的折线；
- `darts` / `pleats`：数组（M1 只做类型占位，不解释内容）。

`mesh` 必填 `vertices_rest`（非空，最多 5,000,000 点）与 `triangles`（长度 % 3 == 0 的非空数组，最多 10,000,000 个三角形）；可选 `boundary_loops[]`（`loop_id` 唯一、`vertex_indices` 至少 3 个合法索引）与 `uv`（可选；若提供，长度必须等于 `vertices_rest` 点数，每项为有限 `[u,v]`）。

### 3.3 缝线 `seams[]`

必填 `seam_id`、`type`（`edge` \| `multi_segment` \| `local`）、`segments`（整数 `[1,100000]`）、`side_a`、`side_b`。
每侧必填 `piece_id`（必须存在）、`loop_id`（非空；若片有 `boundary_loops` 必须在其中）；可选 `param_range = [start,end]`（满足 `0 <= start < end <= 1`）、`vertex_indices`（至少 2 个合法顶点索引，若片有 mesh 则校验范围）。
其它可选：`stiffness` `[0,1]`、`compliance` `[0,1]`、`rest_length_m` `[1e-9,1e6]`、`notch_pairs`（每项两个字符串 `[id_a,id_b]`）。

### 3.4 固定点 `pins[]`

必填 `pin_id`、`piece_id`（必须存在）、`mode`（`fixed` \| `soft`）、`vertex_indices`（非空合法索引数组，若片有 mesh 则校验范围）。
可选：`weights`（`soft` 时若提供，长度必须等于 `vertex_indices`，每项 `[0,1]`）、`stiffness` `[0,1]`、`radius_m` `[0,10]`。

### 3.5 仿真 `simulation`

必填：`backend`（`auto|cpu|opencl|cuda`）、`dt` `[1e-6,0.1]`、`substeps` `[1,64]`、`iterations` `[1,64]`、`gravity`（3 个有限数）、`damping` `[0,0.999999]`、`self_collision`（bool）、`self_thickness_m` `[0,0.1]`、`collision_iterations` `[1,16]`、`collision_thickness_m` `[0,0.1]`、`rollback_on_unstable`（bool）。
可选 `output`：`positions`/`normals`/`velocities`/`collision_flags` 布尔开关（仅声明需求，不影响校验成功）。

## 4. 校验分工

| 校验器 | 负责 | 不负责 |
|---|---|---|
| JSON Schema | 结构、必填字段、类型、数值范围、枚举、数组最小长度/维度、点维度 | 多边形方向/自交、孔洞关系、`fabric_id`/`piece_id`/`loop_id` 交叉引用、顶点索引上界、`uv` 与顶点数相等、`weights` 与索引数相等、`param_range` 大小、`rest_length_m` 与环长一致性 |
| C++ 校验器（`--validate-garment`） | 上述所有结构校验 + 几何/交叉引用/闭包规则；输出 `ok`、`errors[]`、`warnings[]` 与计数 | 网格是否三角化了 pattern（M1 不强制）、材质物理正确性、模拟稳定性、DXF 到文档的导入 |

C++ 返回 JSON 结构（`validation_result_to_json`）：
```json
{
  "ok": true,
  "schema": "csp.garment/v1",
  "garment_id": "rect_two_piece_demo",
  "counts": {"fabrics": 1, "pieces": 2, "seams": 1, "pins": 1},
  "errors": [],
  "warnings": []
}
```
每条 issue 为 `{"path": "$.pieces[0].pattern.outline", "message": "..."}`。`--validate-garment <file>` 合法时退出码 0，校验失败时退出码 2。

## 5. 样例与验证结果（v0.8.0）

样例 `examples/garment/rect_two_piece_v1.json` 同时通过：
- `jsonschema` 4.26.0 Draft 2020-12：0 个错误；
- `cloth_engine --validate-garment`：`ok=true`，`counts={fabrics:1, pieces:2, seams:1, pins:1}`，`errors=[]`，`warnings=[]`。

`test_garment_schema.py` 还验证：
- 错误 `schema`：schema 与 C++ 均拒绝（退出码 2）；
- `fabric_id` 不存在：JSON Schema 允许、C++ 拒绝；
- 外轮廓 CW：JSON Schema 允许、C++ 以 `counter-clockwise` 拒绝；
- Pin 顶点索引越界：JSON Schema 允许、C++ 拒绝；
- `rest_length_m=3.0`（样例行长约 4.0 m）：C++ `ok=true` 且给出 `rest_length_m` warning；
- 未知扩展字段：两者均忽略并保持合法。

复现命令：
```bash
python3 blender_addon/tests/test_garment_schema.py blender_addon/bin/linux-x64/cloth_engine
cloth_engine --validate-garment examples/garment/rect_two_piece_v1.json
```

## 6. 兼容性、版本与回滚

- **协议兼容**：GarmentDocument 是独立 JSON 文档，不改变现有 IPC 协议 1.0；引擎/插件无需迁移旧场景或 `.cspc` 缓存。
- **版本规则**：任何删除字段、改变语义/单位/方向约定、收紧既有合法取值都视为破坏性变更，必须升级 `schema`；v1 内只能新增可选字段，旧消费方忽略未知字段。
- **回滚**：v0.8.0 之前无 GarmentDocument 消费者，回退不会遗留持久状态；样例与 schema 为独立文件，回退代码无需数据迁移。
- **未决项（M3 前需确认）**：`darts`/`pleats` 的具体结构、`trims` 类型枚举与几何、`uv` 的归一化约定、pattern 与 mesh 的强制一致性级别。
