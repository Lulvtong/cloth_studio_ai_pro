"""Command-line entry point for Cloth Studio AI Pro dev environment workflows.

Used by VS Code tasks and usable directly:
  .venv\\Scripts\\python.exe dev_env\\cli.py build
  .venv\\Scripts\\python.exe dev_env\\cli.py test
  .venv\\Scripts\\python.exe dev_env\\cli.py blender-smoke
  .venv\\Scripts\\python.exe dev_env\\cli.py gpu
  .venv\\Scripts\\python.exe dev_env\\cli.py clang-tidy
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MCP_DIR = ROOT / "dev_env" / "mcp"
if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

import blender_control_mcp as blender_mcp  # noqa: E402
import build_test_mcp as build_mcp  # noqa: E402
import gpu_diagnostics_mcp as gpu_mcp  # noqa: E402


def run_benchmark() -> dict:
    """配置/编译并运行 dev_env/benchmarks 下的 Google Benchmark 微基准。"""
    cmake = build_mcp.find_cmake()
    if not cmake:
        return {"ok": False, "message": "未找到 cmake"}
    src = ROOT / "dev_env" / "benchmarks"
    build_dir = src / "build"
    exe = build_dir / "Release" / "bench_json.exe"
    steps = {}
    cfg = build_mcp.run_command(
        [cmake, "-S", str(src), "-B", str(build_dir), "-G", "Visual Studio 17 2022", "-A", "x64"],
        timeout=300, log_name="benchmark_configure",
    )
    steps["configure"] = cfg
    if not cfg["ok"]:
        return {"ok": False, "stage": "configure", "steps": steps}
    bld = build_mcp.run_command([cmake, "--build", str(build_dir), "--config", "Release"], timeout=600, log_name="benchmark_build")
    steps["build"] = bld
    if not bld["ok"] or not exe.is_file():
        return {"ok": False, "stage": "build", "steps": steps}
    run = build_mcp.run_command(
        [str(exe), "--benchmark_min_time=0.05s", "--benchmark_repetitions=3"],
        timeout=180, log_name="benchmark_json_run",
    )
    steps["run"] = run
    report = build_mcp.REPORT_DIR / "benchmark_json.txt"
    report.write_text(run["stdout_tail"], encoding="utf-8")
    return {"ok": bool(run["ok"]), "executable": str(exe), "benchmark_version": "v1.10.0", "report": build_mcp.rel_path(report), "steps": steps}


def main() -> int:
    ap = argparse.ArgumentParser(description="Cloth Studio AI Pro dev environment CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("env", help="环境版本与分支报告")
    p_build = sub.add_parser("build", help="CMake + MSVC 构建并自检")
    p_build.add_argument("--asan", action="store_true")
    p_build.add_argument("--no-self-test", action="store_true")
    sub.add_parser("pytest", help="运行 dev_env/tests")
    sub.add_parser("test", help="pytest + 15 个项目 Python 回归")
    sub.add_parser("physics", help="运行统一物理回归")
    p_bl = sub.add_parser("blender-smoke", help="Blender 5.2 headless 冒烟")
    p_bl.add_argument("--mode", choices=["source", "installed"], default="source")
    p_bl.add_argument("--skip-render", action="store_true")
    sub.add_parser("ui-check", help="Blender UI 结构检查")
    sub.add_parser("gpu", help="GPU 诊断汇总")
    p_ct = sub.add_parser("clang-tidy", help="clang-tidy 静态检查")
    p_ct.add_argument("--paths", nargs="*", default=None)
    sub.add_parser("benchmark", help="Google Benchmark JSON 微基准")
    args = ap.parse_args()

    if args.cmd == "env":
        out = build_mcp.environment_report()
        ok = True
    elif args.cmd == "build":
        out = build_mcp.build_engine(asan=args.asan, run_self_test=not args.no_self_test)
        ok = bool(out.get("ok"))
    elif args.cmd == "pytest":
        out = build_mcp.run_python_tests(suite="pytest")
        ok = bool(out.get("ok"))
    elif args.cmd == "test":
        out = build_mcp.run_python_tests(suite="all")
        ok = bool(out.get("ok"))
    elif args.cmd == "physics":
        out = build_mcp.run_physics_regression()
        ok = bool(out.get("ok"))
    elif args.cmd == "blender-smoke":
        out = blender_mcp.run_smoke(mode=args.mode, skip_render=args.skip_render)
        ok = bool(out.get("ok"))
    elif args.cmd == "ui-check":
        out = blender_mcp.run_ui_check()
        ok = bool(out.get("ok"))
    elif args.cmd == "gpu":
        out = gpu_mcp.runtime_metrics()
        ok = bool(out.get("ok", out.get("hardware_verified")))
    elif args.cmd == "clang-tidy":
        out = build_mcp.run_clang_tidy(paths=args.paths)
        ok = bool(out.get("ok"))
    elif args.cmd == "benchmark":
        out = run_benchmark()
        ok = bool(out.get("ok"))
    else:
        raise SystemExit(2)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
