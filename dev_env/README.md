# Cloth Studio AI Pro 专业 AI 辅助研发环境

生成日期：2027-01-01（Asia/Shanghai）  
项目根目录：`D:\Bledner\Plugin\addons\cloth_studio_ai_pro`  
Git 远端：`https://github.com/Lulvtong/cloth_studio_ai_pro.git`  
工作分支：`feature/ai-dev-environment`（基线 `main` = `e6768dec296e`，未覆盖主分支）

本环境按“先检查、后安装”的顺序配置，所有改动都位于独立分支；自动化入口为 `dev_env/cli.py`、VS Code 任务和 5 个项目专属 MCP 服务。运行日志写入 `dev_env/logs/`，结构化报告写入 `dev_env/reports/`（两者均被 `.gitignore` 忽略）。

---

## 1. 已安装 / 已配置工具清单

### 1.1 主机与基础软件

| 组件 | 版本 | 位置 / 状态 | 验证方式 |
|---|---|---|---|
| 操作系统 | Windows 11 专业版 10.0.26300 x64 | 本机 | `dev_env\cli.py env` |
| CPU / 内存 | Intel Core i5-12400F（6C/12T） / 31.9 GB | 本机 | 系统信息 |
| GPU | NVIDIA GeForce GTX 970（4095 MB，驱动 572.70，Compute Capability 5.2） | `C:\Windows\System32\nvidia-smi.exe` | `cli.py gpu`、`cloth_engine --probe-gpu` |
| Git | 2.56.1.windows.2 | `C:\Program Files\Git\cmd\git.exe` | 分支、提交、克隆正常 |
| CMake | 4.5.2 | `C:\Program Files\CMake\bin\cmake.exe`（CMake Tools 同步配置） | 引擎与 Benchmark 配置/编译成功 |
| Visual Studio 2022 Build Tools | 17.14.47；MSVC 19.44.35230.0；Windows SDK 10.0.26100.0 | `C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools` | Release 与 ASan 构建均成功 |
| VS Code | 1.151.1（用户级） | `C:\Users\14709\AppData\Local\Programs\Microsoft VS Code` | 已加载工作区配置和任务 |
| Python | 3.13.17（用户级） | `C:\Users\14709\AppData\Local\Programs\Python\Python313\python.exe` | `python --version` |
| 项目虚拟环境 | Python 3.13.17 + pip 26.3.1 | `D:\Bledner\Plugin\addons\cloth_studio_ai_pro\.venv\Scripts\python.exe` | `dev_env\tests` 5/5 通过 |
| Blender | 5.2.6 LTS，内置 Python 3.13.13 | `D:\Qprogram Files\Blender\blender.exe` | headless 冒烟与 UI 检查通过 |
| LLVM / clang-tidy | LLVM 23.1.7，clang-tidy 23.1.7 | `C:\Program Files\LLVM\bin\clang-tidy.exe` | `json.cpp` 试跑成功 |
| AddressSanitizer | MSVC `/fsanitize=address` 运行库 `clang_rt.asan_dynamic-x86_64.dll` | VS BuildTools：`C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Tools\MSVC\14.44.35207\bin\Hostx64\x64` | ASan 版引擎 `--self-test` 通过 |
| Google Benchmark | v1.10.0（CMake FetchContent 获取到 `dev_env/benchmarks/build/_deps`） | `dev_env\benchmarks\build\Release\bench_json.exe` | `cli.py benchmark` 通过 |

### 1.2 VS Code 扩展

| 扩展 | 版本 | 用途 |
|---|---|---|
| `ms-vscode.cpptools` | 1.35.6 | C/C++ IntelliSense、clang-tidy 集成 |
| `ms-vscode.cmake-tools` | 1.25.10 | CMake 配置、构建、目标选择 |
| `ms-python.python` | 2026.14.0 | Python 语言支持、测试/调试入口 |
| `ms-python.vscode-pylance` | 2026.4.1 | Python 静态分析与补全 |
| `ms-python.debugpy` | 2026.6.0 | Python 调试 |
| `ms-python.vscode-python-envs` | 1.46.0 | 虚拟环境管理 |

工作区配置位于 `.vscode/settings.json`、`.vscode/tasks.json`、`.vscode/extensions.json`、`.vscode/mcp.json`、`.clang-tidy`。

### 1.3 项目 Python 依赖（`.venv`）

| 包 | 版本 |
|---|---|
| pytest | 9.2.0 |
| jsonschema | 4.26.0 |
| numpy | 2.6.0 |
| pillow | 13.0.0 |
| pip | 26.3.1 |

另含 pytest 传递依赖：`attrs 26.2.0`、`colorama 0.4.6`、`iniconfig 2.3.1`、`packaging 26.4`、`pluggy 1.7.0`、`Pygments 2.21.1` 等。

### 1.4 引擎构建产物

| 变体 | 路径 | 状态 |
|---|---|---|
| Release 引擎 0.9.5 | `engine\build-windows\bin\cloth_engine.exe` | `--self-test` 输出 `SELF_TEST_OK` |
| ASan 引擎 | `engine\build-windows-asan\bin\RelWithDebInfo\cloth_engine.exe` | `--self-test` 通过；运行时需将上述 MSVC `bin\Hostx64\x64` 目录加入 `PATH` |
| 插件内置引擎 | `blender_addon\bin\windows-x64\cloth_engine.exe` | 仓库跟踪版本（已还原构建脚本覆盖的差异），Blender 冒烟 8/8 通过 |
| Google Benchmark | `dev_env\benchmarks\build\Release\bench_json.exe` | 2 个 JSON 微基准运行成功（3 次重复） |

---

## 2. 版本兼容性报告

### 2.1 已验证兼容组合

| 组合 | 结果 | 证据 |
|---|---|---|
| Windows 11 x64 + CMake 4.5.2 + VS 2022 Build Tools（MSVC 19.44）+ C++20 | 通过 | Release 引擎、ASan 引擎、Benchmark 均编译成功 |
| Blender 5.2.6 LTS + 引擎 0.9.5 + 协议 1.0 + 插件源码 | 通过 | `dev_env\reports\blender_smoke.json` 8/8；UI 检查 `blender_ui_check.json` 通过 |
| NVIDIA GTX 970（Maxwell CC 5.2）+ OpenCL 3.0 CUDA 运行时 | 通过（真实硬件） | `--probe-gpu` 返回 `available=true`、`cuda_compiled=false`；`--opencl-self-test` 成功，30 帧平均 step ≈ 3.38 ms，约束最大误差 ≈ 0.00205 |
| Blender 内置 Python 3.13 + 独立 venv 3.13.17 + pytest 9.2.0 | 通过 | `dev_env\tests` 5/5 通过；项目 Python 回归在 venv 中运行 |
| clang-tidy 23.1.7 + `.clang-tidy` | 通过（有告警） | `engine/core/src/json.cpp` 试跑成功（退出码 0），发现 8 条 `bugprone-signed-bitwise` 告警 |
| MSVC ASan + `clang_rt.asan_dynamic-x86_64.dll` | 通过（需补 PATH） | ASan 版 `--self-test` 通过；MCP 的 `_engine_env` 会自动注入该目录 |
| Google Benchmark v1.10.0 + MSVC 19.44 + CMake 4.5.2 | 通过 | `BM_JsonParseFrameResult` 约 3.93 µs/op；`BM_JsonDumpFrameResult` 约 4.78 µs/op（3 次重复中位数，报告 `dev_env/reports/benchmark_json.txt`） |

### 2.2 不兼容 / 受限项

| 项目 | 结论 | 原因与处理 |
|---|---|---|
| NVIDIA Nsight Systems | 未安装 | 当前 `winget` 源未找到对应包；未私自下载安装器 |
| NVIDIA Nsight Compute | 未安装 | 新版 Nsight Compute（2026.4.1）仅支持 Turing 及以上架构；GTX 970 为 Maxwell CC 5.2，不在支持范围 |
| NVIDIA CUDA Toolkit 13.5 | 未安装 | CUDA 13.5 已移除 Maxwell/Pascal/Volta 支持；`cloth_engine --cuda-self-test` 返回退出码 3；当前 `CSP_WITH_CUDA=OFF`，使用 OpenCL/CPU 路径 |
| GPU kernel 与 H2D/D2H 传输拆分计时 | 暂无数据（`null`） | 引擎协议当前只输出聚合 `step_ms`（以及 `constraint_ms`/`collision_ms`），没有独立 OpenCL kernel 与传输计时；GPU 诊断 MCP 已显式返回 `null` 并说明限制 |
| `tools/blender_smoke_test.py`、`tools/blender_ui_check.py` | 已过时，不使用 | 旧脚本分别引用已移除的 `obj["csp_pin_indices"]` 与不存在的 `panels._char_width`；新增 `dev_env/scripts/blender_v011_smoke.py`、`dev_env/scripts/blender_ui_smoke.py` 作为当前入口 |
| `test_bridge_e2e` 默认引擎路径 | Windows 需传参 | 测试默认指向 Linux 路径 `blender_addon/bin/linux-x64/cloth_engine`；`BuildTestMCP` 运行器对 Windows 自动传入 Release 引擎路径，单独验证 `E2E_OK` |
| `test_moving_collider` | 失败（项目已知问题） | 开放面片高速穿透，`min_y=-4.7249`；见 `docs/已知问题清单_0.11.0.md`，非本次环境改造引入 |
| `test_physics_v2` 的 `grab_and_swing` 子项 | 在 OpenCL `auto` 后端偶发时序失败 | 公开测试用 `time.sleep(0.018)` 采样并断言 `max_follow_err < 0.02`；OpenCL 异步帧时抖动时偶发（如 `max_err=0.3167`），CPU 后端连续 3/3 通过（`follow_err=0.00000`/`0.01356`）。属于测试时序敏感问题；已记录日志，不掩盖失败 |

### 2.3 环境检查结论

初始检查时本机缺少 Git、CMake、VS Code、独立 Python、LLVM、Visual Studio、CUDA Toolkit 与项目 venv；已按兼容性选择安装上述工具。未安装 CUDA/Nsight 的原因是硬件架构与软件支持范围不匹配，而不是网络或权限失败。

---

## 3. MCP 配置清单

5 个服务均为纯 Python 标准库实现，采用 MCP stdio 传输（newline-delimited JSON-RPC 2.0），不依赖第三方 MCP 包。

### 3.1 服务与工具列表

| 服务名 | 启动脚本 | 工具列表 | 主要用途 |
|---|---|---|---|
| `cloth-source-analysis` | `dev_env\mcp\source_analysis_mcp.py` | `project_overview`、`list_symbols`、`find_symbol`、`find_references`、`dependency_graph`、`outline_file`、`changed_scope` | 项目结构、Python/C++ 符号、引用、依赖图、修改范围 |
| `cloth-build-test` | `dev_env\mcp\build_test_mcp.py` | `environment_report`、`build_engine`、`run_python_tests`、`run_physics_regression`、`run_clang_tidy`、`list_reports` | 环境报告、Release/ASan 构建、pytest/项目回归、物理回归、静态检查、报告清单 |
| `cloth-blender-control` | `dev_env\mcp\blender_control_mcp.py` | `blender_info`、`run_smoke`、`run_ui_check`、`run_script`、`latest_blender_report` | 检查 Blender、运行 0.11 冒烟/UI 结构检查、受限脚本执行、读取最新报告 |
| `cloth-physics-diagnostics` | `dev_env\mcp\physics_diagnostics_mcp.py` | `metric_reference`、`engine_self_test`、`opencl_self_test`、`latest_metrics`、`parse_telemetry` | 引擎自检、OpenCL 自检、解析残差/穿透/求解时间/碰撞候选等物理指标 |
| `cloth-gpu-diagnostics` | `dev_env\mcp\gpu_diagnostics_mcp.py` | `gpu_inventory`、`engine_gpu_probe`、`opencl_self_test`、`gpu_fault_drill`、`runtime_metrics`、`profiler_status` | 真实 GPU 设备、OpenCL 自检、故障注入演练（标注模拟）、显存/耗时、Profiler 可用性 |

### 3.2 配置文件

- VS Code 直接使用：`.vscode\mcp.json`，其中 5 个服务均为 `type: "stdio"`，command 为 `${workspaceFolder}/.venv/Scripts/python.exe`，args 为对应 MCP 脚本。
- 通用客户端模板：`dev_env\config\mcp_config.json`，使用 `${CSP_PROJECT_ROOT}` 占位符；其他 MCP 客户端使用前请将 `${CSP_PROJECT_ROOT}` 替换为实际项目根目录。
- 协议与环境自检：`dev_env\tests\test_mcp_protocol.py`，5 项测试全部通过（`initialize` + `tools/list`、源码总览与依赖图、物理最新遥测、真实 GPU 清单、VS Code MCP 配置及文件存在性）。

### 3.3 启动示例

```powershell
# 在项目根目录下，任一服务可独立启动（stdin/stdout JSON-RPC）
.\.venv\Scripts\python.exe dev_env\mcp\source_analysis_mcp.py
.\.venv\Scripts\python.exe dev_env\mcp\build_test_mcp.py
.\.venv\Scripts\python.exe dev_env\mcp\blender_control_mcp.py
.\.venv\Scripts\python.exe dev_env\mcp\physics_diagnostics_mcp.py
.\.venv\Scripts\python.exe dev_env\mcp\gpu_diagnostics_mcp.py
```

---

## 4. 项目自动构建流程

### 4.1 标准命令

```powershell
cd D:\Bledner\Plugin\addons\cloth_studio_ai_pro

# 1) 环境版本、分支与工具路径检查
.\.venv\Scripts\python.exe dev_env\cli.py env

# 2) Release 构建 + 自检（使用 CMake 4.5.2 + VS 17 2022 + MSVC）
.\.venv\Scripts\python.exe dev_env\cli.py build

# 3) ASan 构建 + 自检（RelWithDebInfo，自动注入 ASan DLL 路径）
.\.venv\Scripts\python.exe dev_env\cli.py build --asan
```

也可在 VS Code 的“任务”中运行 `Cloth: Build Windows Engine`。底层脚本为 `scripts\build_windows.ps1`（需保证 `cmake` 在 PATH 中，例如从 VS Developer PowerShell 运行或先 `$env:Path = 'C:\Program Files\CMake\bin;' + $env:Path`）：

```powershell
.\scripts\build_windows.ps1
```

### 4.2 构建产物与日志

- Release：`engine\build-windows\bin\cloth_engine.exe`
- ASan：`engine\build-windows-asan\bin\RelWithDebInfo\cloth_engine.exe`
- 构建脚本会把 Release 引擎复制到 `blender_addon\bin\windows-x64\cloth_engine.exe`；该文件是 Git 跟踪文件，提交前请确认是否要还原该二进制差异（本次交付已还原，保持环境分支干净）。
- `BuildTestMCP.build_engine` 每次配置/编译/自检都会写入 `dev_env\logs\`；配置或编译失败时 `ok=false`、`merge_allowed=false` 并保留日志。
- `scripts\build_windows.ps1` 的 `-DCSP_WITH_CUDA=` 参数数组拼接问题已修复，当前构建不再出现 `Ignoring extra path from command line: "OFF"` 警告。

---

## 5. 自动测试流程

### 5.1 测试入口

```powershell
# 环境/MCP 协议自检（5 项）
.\.venv\Scripts\python.exe dev_env\cli.py pytest

# pytest + 15 个项目 Python 回归（JSON 报告 + 日志）
.\.venv\Scripts\python.exe dev_env\cli.py test

# 物理回归包装（engine self-test + 15 个项目回归 = 16 项）
.\.venv\Scripts\python.exe dev_env\cli.py physics

# clang-tidy 静态检查（可指定路径；默认扫描项目 C++）
.\.venv\Scripts\python.exe dev_env\cli.py clang-tidy --paths engine/core/src/json.cpp

# Google Benchmark JSON 微基准（自动配置、编译、运行）
.\.venv\Scripts\python.exe dev_env\cli.py benchmark
```

VS Code 任务已包含对应入口：`Cloth: Run Dev Env Tests (pytest)`、`Cloth: Run Python Regression (15 tests)`、`Cloth: Run Physics Regression`、`Cloth: Blender Headless Smoke`、`Cloth: Blender UI Structure Check`、`Cloth: GPU Diagnostics`、`Cloth: Clang-Tidy`、`Cloth: Google Benchmark (JSON)`。

### 5.2 测试结果（2027-01-01 实测）

| 测试套件 | 结果 | 报告 / 说明 |
|---|---|---|
| `dev_env/tests`（MCP 协议 + VS Code 配置） | **5 passed** | 约 11 s；`merge_allowed=true` |
| `build_engine` Release + 自检 | **通过** | `cloth_engine 0.9.5`；`SELF_TEST_OK` |
| ASan 版本 `--self-test` | **通过** | 已将 MSVC ASan DLL 目录加入 PATH |
| 项目 Python 回归（15 项） | 13/15 至 14/15（视 `test_physics_v2` 时序） | 最新报告 `dev_env/reports/python_regression.json`；失败项：`test_moving_collider`（已知物理问题）、`test_physics_v2`（OpenCL 时序偶发，CPU 3/3 通过）；`test_bridge_e2e` 已通过（Windows 引擎传参） |
| 物理回归包装（16 项 = 自检 + 15 项） | 14/16（最近一次） | 报告 `dev_env/reports/physics_regression.json`；`merge_allowed=false`，日志逐项保留 |
| clang-tidy（`json.cpp`） | 退出码 0，8 条 `bugprone-signed-bitwise` 告警 | 告警来自现有代码，未自动修改业务逻辑 |
| Google Benchmark | 通过 | 报告 `dev_env/reports/benchmark_json.txt` |

### 5.3 失败处理约定

- 任一测试失败时 `BuildTestMCP.run_python_tests` / `run_physics_regression` 返回 `merge_allowed=false`，并保留每个用例的 stdout/stderr 日志到 `dev_env/logs/`。
- 不自动修改或跳过失败用例；`test_moving_collider` 属于项目已知问题，`test_physics_v2` 属于 OpenCL 自动后端的时序敏感测试，需在合并前人工确认或重跑。
- 合并前建议在特性分支上执行完整套件，禁止直接推送到 `main`。

---

## 6. Blender 实际测试流程

### 6.1 入口

```powershell
# 从项目源码加载插件并执行真实 headless 冒烟（默认 source 模式）
.\.venv\Scripts\python.exe dev_env\cli.py blender-smoke --mode source

# 仅结构检查（不启动完整模拟）
.\.venv\Scripts\python.exe dev_env\cli.py ui-check
```

对应脚本：
- `dev_env\scripts\blender_v011_smoke.py`
- `dev_env\scripts\blender_ui_smoke.py`

### 6.2 最新实测结果

冒烟报告：`dev_env/reports/blender_smoke.json` — **8/8 步骤通过**，`errors=[]`：

1. 原生固定点顶点组：`ClothStudio_Pin`，256 顶点，加权 80 个；
2. 引擎路径与 v0.11 属性检查通过（`blender_addon/bin/windows-x64/cloth_engine.exe`）；
3. 引擎握手：`引擎 0.9.5 | 协议 1.0 | windows-x64 | 请求 auto / 实际 opencl | 设备 NVIDIA GeForce GTX 970 (OpenCL 3.0 CUDA)`；
4. 场景提交：256 顶点 / 450 三角面 / 80 固定点 / 225 剪切约束 / 1 碰撞体；
5. 真实 OpenCL 模拟：4 帧，`step_ms=3.2073`，`constraint_max_error=0.0007977`，`backend=opencl`，`gpu_used=true`，`rss=19.75 MB`，`peak_rss=20.531 MB`，`free_z` 由 1.2 降至 1.1799；
6. 暂停 / 单步 / 恢复 / 停止：`PAUSED -> step -> RUNNING -> STOPPED`；
7. 重置初始状态：`state=READY`，`max_delta=0`；
8. 烘焙并校验 CSPC：6 帧、18752 字节，`缓存完整：6 帧校验通过`。

UI 结构检查报告：`dev_env/reports/blender_ui_check.json` — `ok=true`：

- 6 个页签全部存在：`CACHE`、`CLOTH`、`DIAGNOSTICS`、`EXPORT`、`PHYSICS`、`SIMULATION`；
- 12 个关键属性存在；
- 44 个操作符；
- 1 个面板；
- 插件 Python 文件全部可编译。

### 6.3 说明

- 原仓库 `tools/blender_smoke_test.py` 与 `tools/blender_ui_check.py` 已过时，不再作为入口；新脚本保持对当前 0.11.0 插件状态/属性的适配。
- `cloth-blender-control` MCP 的 `run_script` 仅允许执行 `tools/blender_*.py` 或 `dev_env/scripts/blender_*.py`，避免任意脚本执行。
- Blender 实际测试使用插件内置的仓库跟踪引擎二进制；如果先用构建脚本重新构建并覆盖该文件，请先确认是否需要还原。

---

## 7. GPU 诊断流程

### 7.1 入口

```powershell
# 一次性 GPU 诊断汇总（真实设备 + 显存 + 真实 OpenCL 自检）
.\.venv\Scripts\python.exe dev_env\cli.py gpu
```

MCP 工具（`cloth-gpu-diagnostics`）：
- `gpu_inventory` — 通过 `nvidia-smi` 读取真实 NVIDIA 设备、驱动、显存、利用率、温度、Compute Capability；
- `engine_gpu_probe` — 运行 `cloth_engine --probe-gpu`，识别 OpenCL 设备与 `cuda_compiled` 状态；
- `opencl_self_test` — 运行真实 OpenCL 自检，标记 `backend_kind=hardware_opencl`；
- `gpu_fault_drill` — 故障注入自检，明确标记 `simulated_fault_injection`（不代表真实 GPU 性能）；
- `runtime_metrics` — 汇总设备、显存与真实 OpenCL 步耗时；kernel/transfer 拆分不可得时返回 `null`；
- `profiler_status` — 检查 Nsight Systems / Nsight Compute / CUDA 工具是否存在及兼容性结论。

### 7.2 最新实测结果（`dev_env/reports/gpu_report.json`）

| 指标 | 结果 |
|---|---|
| `hardware_verified` | `true` |
| `backend_kind` | `hardware_opencl` |
| 设备 | NVIDIA GeForce GTX 970 — OpenCL 3.0 CUDA，驱动 572.70，CU 13（Compute Capability 5.2），VRAM 4095 MB |
| 显存（整卡快照） | 总 4096 MB，已用约 1006 MB，空闲约 3026 MB（`nvidia-smi` 快照，非引擎独占） |
| 真实 OpenCL 自检 | 30 帧，`step_time_ms≈3.38`，`residual≈0.00205203` |
| `cloth_engine --probe-gpu` | `available=true`、`cuda_compiled=false`，OpenCL 设备 GTX 970 |
| 故障演练 | `gpu_fault_drill` 标记 `simulated_fault_injection`，不当作真实硬件结果 |
| kernel / transfer 拆分 | `null`（引擎协议未暴露独立计时） |
| Nsight / CUDA | `profiler_status` 返回不可用及原因；`--cuda-self-test` 退出码 3 |

### 7.3 真实硬件与模拟后端区分

- 真实硬件结果只认 `hardware_opencl` / `hardware_verified=true`，且由 `--opencl-self-test` 和 `--probe-gpu` 产生；
- `gpu_fault_drill` 与 `--gpu-fault-self-test` 属于故障注入演练，输出必须带 `simulated_fault_injection` 标记；
- CPU 回退、CUDA 未编译、GPU 自检失败不会伪装成硬件通过；诊断结果会保留日志路径。

---

## 8. 尚未配置的功能及原因

| 功能 | 状态 | 原因 / 替代方案 |
|---|---|---|
| NVIDIA Nsight Systems | 未配置 | `winget` 未找到可用包；不盲目下载第三方安装器。当前用引擎 `opencl_self_test`、`--probe-gpu` 与 `runtime_metrics` 做设备/步耗时诊断 |
| NVIDIA Nsight Compute | 未配置 | 2026.4.1 版本仅支持 Turing 及以上，GTX 970（Maxwell CC 5.2）不受支持 |
| NVIDIA CUDA Toolkit 13.5 / CUDA 后端 | 未配置 | 已移除 Maxwell/Pascal/Volta 支持；当前构建 `CSP_WITH_CUDA=OFF`，`--cuda-self-test` 返回 exit 3；OpenCL/CPU 路径已验证可用 |
| GPU kernel / H2D-D2H 传输拆分计时 | 未实现 | 需要扩展引擎协议与遥测字段；当前 GPU 诊断工具诚实返回 `null` 并提示限制 |
| 第三方通用 BlenderMCP（界面控制类） | 未安装 | 已用项目专属的 `cloth-blender-control` MCP 覆盖 headless 冒烟、UI 结构检查、受限脚本和报告读取；避免安装无关第三方插件引入额外依赖。若后续需要 GUI 交互式控制，可在确认版本兼容后单独评估 |
| `test_physics_v2` 在 OpenCL 自动后端的稳定复现 | 未修改测试代码 | 该测试的 18 ms 采样与异步帧时序存在竞态；CPU 后端 3/3 通过，未擅自改动项目测试以掩盖问题 |
| 旧 `tools/blender_smoke_test.py` / `tools/blender_ui_check.py` | 未修复原脚本 | 原脚本引用了已移除字段/函数；项目已新增 `dev_env/scripts/blender_*.py` 作为兼容入口，避免扩大改动范围 |

---

## 9. 安全约束落实情况

- **分支保护**：改动前已创建并切换到 `feature/ai-dev-environment`；`main` 未被覆盖或直接推送。
- **禁止自动删除功能**：未删除现有插件、引擎或测试功能；新增文件集中在 `dev_env/`、`.vscode/`、`.clang-tidy`，仅修复 `scripts/build_windows.ps1` 一处参数拼接问题。
- **危险命令控制**：MCP 不提供任意 shell、递归删除或系统配置写入工具；`BlenderControl.run_script` 有脚本路径白名单。
- **日志保留**：`common.run_command` 对所有配置、编译、测试、诊断命令写入 `dev_env/logs/`；编译失败和测试超时都会保留日志。
- **失败停止合并**：`build_engine` 或测试失败时 `merge_allowed=false`；MCP 不会自动提交或推送。
- **GPU 真实/模拟区分**：`hardware_opencl` 与 `simulated_fault_injection` 在字段、描述和报告中明确区分。

---

## 10. 报告索引

| 文件 | 内容 |
|---|---|
| `dev_env/reports/env_report.json` | 环境版本、分支、工具路径与安全状态 |
| `dev_env/reports/blender_smoke.json` | Blender 5.2.6 实际冒烟 8/8 步骤及指标 |
| `dev_env/reports/blender_ui_check.json` | UI 页签、属性、操作符、面板与 Python 编译检查 |
| `dev_env/reports/python_regression.json` | 15 项项目 Python 回归逐项结果、失败日志尾部与已知说明 |
| `dev_env/reports/physics_regression.json` | 物理回归 16 项（自检 + 15 项）逐项结果 |
| `dev_env/reports/gpu_report.json` | GPU 设备、显存、真实 OpenCL 自检与限制 |
| `dev_env/reports/benchmark_json.txt` | Google Benchmark 输出 |
| `dev_env/reports/cli_test_output.txt` | 最近一次 `cli.py test` 完整输出 |
| `dev_env/logs/*.log` | 每次构建、测试、Blender、GPU、clang-tidy 的完整日志（被 `.gitignore` 忽略） |
