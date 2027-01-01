# 变更日志

按版本倒序记录对外可见的变化。验证证据在 `docs/`，安装与参数说明在 `docs/使用说明.md`。
当前版本：**0.8.0**（阶段 1 可运行原型，Blender 5.2+ 扩展 + 独立 C++20 `cloth_engine`）。

## v0.8.0 — M1 核心稳定化与数据契约

- GPU 数据传输精简：每子步约 9 次 buffer 读写降至 5 次，正常路径不再调用 `download_state` / `upload_motion`。
- 运行时故障注入与测试后端 `FloatCpuGpuBackend`（仅测试用，10 个阶段可注入），回退 CPU 时广播 `W_BACKEND_FALLBACK`，Diagnostics 面板显示最近告警。
- `GarmentDocument` v1 契约冻结：JSON Schema Draft 2020-12、C++ 校验器、`--validate-garment` CLI、样例文档。
- DXF-AAMA 子集 + 约束 Delaunay spike：`LWPOLYLINE` / `POLYLINE` / `LINE` / `POINT`、AAMA 层、孔桥接 + ear clipping + Lawson flips，三个样例面积误差 ≤1e-9。
- 残差控制器设计定稿（归一化残差、迭代优先→子步升档、滞回与冷却），**代码未实现**。
- 验证：统一回归 16 项 PASS，界面 11 面板 `errors=[]`，内存 soak 四阶段斜率 0.0 MB/次。Windows 包为 Zig 交叉编译 + 静态检查，**未在 Windows 实机运行**。

## v0.7.0 — 可运维性三项

- 引擎内存观测（`rss_mb` / `peak_rss_mb`，协议向后兼容）、内存 soak 工具。
- 中文“人话”错误提示层：中文摘要 + 处理动作 + 原始详情。
- `.cspc` 全帧深度校验（帧号 / 大小 / CRC32），只读不改写。

## v0.6.3 — 界面重排 + CPU 底层优化

- 侧边栏重写为 6 个顶层面板 + 5 个 Simulation 子面板，新增 `blender_ui_check.py`。
- 消除每子步约 14.4 MB 的 lambda 清零写流量；自碰撞空间哈希 CSR 化（单层 −11.4%，双层重接触 −16.9%）。

## v0.6.2 — 一键恢复初始状态

- 停止/重置到帧 0、清空预览、关闭缓存回放，并把顶点恢复到提交场景时的快照；多件布料逐对象恢复。

## v0.6.1 — CPU 热循环优化

- 按 h 缓存 `alpha` / `inv_denom`，约束记录 24 → 16 字节；四档规模（10k/50k/150k/300k）中位步耗时下降 16.4%–18.1%。

## v0.6.0 — V2.0 第一轮研发

- `GpuBackend` 统一抽象 + `OpenCLAccel` 实现；移除约束迭代内 `clFinish`，`clEnqueueFillBuffer` 设备端清零。
- 各向异性拉伸原型（经/纬柔量按边方向 cos² 混合）；穿透深度诊断（`collision_max_depth` / `self_collision_max_depth`）。
- 四档规模基准（10k/50k/150k/300k：1.60 / 8.29 / 25.81 / 52.84 ms）+ 统一回归脚本。

## v0.5.0 — 剪切约束 / 质量诊断 / 资产包导出

- 从四边形非三角边对角线自动生成 XPBD 剪切约束。
- 面料预设新增剪切柔量与雪纺 / 帆布 / 尼龙（估算起步值，非实测）。
- 每步回传拉伸比、缝线误差、约束数、稳定性，面板实时告警。
- 资产包导出：`pattern.json` + 可选 `obj_sequence/frame_*.obj` + `bundle_report.json`。

## v0.4.0 — MD 风格缝线

- 缝线为零静止长度距离约束，并入 stretch 缓冲，CPU 与 OpenCL 共用。
- Blender 面板支持选择两块布料、KD-Tree 自动配对开放边界最近顶点。

## v0.3.1 — 碰撞热路径提速

- 碰撞投影只在每子步最后一次约束迭代执行；静态网格碰撞改为 BVH 最近三角面查询，遍历栈改固定数组。
- 合成 8100 顶点 + 50 万三角面场景：35.5 s/步 → 约 7.2 s/步（Linux CPU 单线程）。

## v0.3.0 — OpenCL 解算与逆向拟合

- 动态加载 `OpenCL.dll` / `libOpenCL.so.1`，兼容 NVIDIA / AMD / Intel；GPU 负责预测 + 拉伸/弯曲迭代，碰撞仍在 CPU；探测不到或出错自动回退 CPU。
- 逆向拟合：指定同顶点数目标形状，多轮正演 + 反修静置形状（headless 实测 4 轮 73.2 → 9.1 mm）。

## v0.2.x — 可用的预览体验

- 0.2.5 实时优先自动调速（1–5 档）+ 输入先行处理 + 60 Hz 预览定时器；重场景完整质量 126 ms/步 → 实时档约 14 ms/步。
- 0.2.4 主线程不等待引擎（后台同步线程、播放期跳过重型网格提取）、抓取模式视口事件透传。
- 0.2.3 修复抓取按钮 `modal_handler_add` 报错与厚度 0.1 越界。
- 0.2.2 MD 式持续抓取模式、移动碰撞体只发刚体矩阵、布料集合多件一起模拟。
- 0.2.1 自碰撞提速、Pin 开关、布料集合、移动碰撞体。
- 0.2.0 自碰撞、碰撞集合、鼠标抓取摆动。

## v0.1.x — 阶段 0/1 最小闭环

- 独立 C++20 引擎、JSON + 二进制 IPC（Windows 命名管道 / Linux UDS）、32 字节帧头 + CRC32、`.cspc` v1 缓存、状态机与命令幂等、确定性求解与稳定性检查。
