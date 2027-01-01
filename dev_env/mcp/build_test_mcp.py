"""Build & Test MCP for Cloth Studio AI Pro.

Automates CMake Configure/Build, engine self-test, pytest, Python regression and report generation.
Every build/test run preserves logs under dev_env/logs/; failures set merge_allowed=false.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from common import (  # noqa: E402
    MCPServer,
    REPORT_DIR,
    ROOT,
    find_asan_runtime_dir,
    find_blender,
    find_clang_tidy,
    find_cmake,
    find_engine,
    find_git,
    git_info,
    rel_path,
    run_command,
)

mcp = MCPServer("cloth-build-test", "1.0.0")

CI_TESTS = [
    "test_error_hints",
    "test_protocol_cache",
    "test_windows_pipe_transport_mock",
    "test_backend_fallback",
    "test_runtime_fallback_warning",
    "test_garment_schema",
    "test_dxf_cdt_spike",
    "test_bridge_e2e",
    "test_physics_v2",
    "test_diagnostics_exact",
    "test_moving_collider",
    "test_anisotropy",
    "test_shear_diagnostics",
    "test_seams",
    "test_inverse_fit",
]
KNOWN_FAILURE_NOTES = {
    "test_moving_collider": "已知边界：开放面片高速穿透（min_y 超阈值），见 docs/已知问题清单_0.11.0.md。",
    "test_physics_v2": "如仅在 Windows/OpenCL 自动后端失败，请记录日志并区分硬件 OpenCL 与 CPU 复现。",
}


def _write_report(name: str, data: Dict[str, Any]) -> Path:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    path = REPORT_DIR / name
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _engine_env(engine: Path, asan: bool = False) -> Dict[str, str]:
    env = {
        "CSP_ENGINE": str(engine),
        "CSP_ENGINE_BIN": str(engine),
        "PYTHONIOENCODING": "utf-8",
    }
    if asan:
        rt = find_asan_runtime_dir()
        if rt:
            env["PATH"] = str(rt) + os.pathsep + os.environ.get("PATH", "")
    return env


def _ensure_windows_engine_compat_link(engine: Path) -> str:
    """Several project tests hardcode engine/build-linux/bin/cloth_engine.

    On Windows, create a hard link inside the ignored build-linux directory so the
    existing tests exercise the Windows-built engine without modifying test sources.
    """
    if os.name != "nt":
        return "not-needed"
    link_dir = ROOT / "engine" / "build-linux" / "bin"
    link_dir.mkdir(parents=True, exist_ok=True)
    link = link_dir / "cloth_engine"
    try:
        if link.exists() and link.stat().st_size == engine.stat().st_size:
            return "existing"
        if link.exists():
            link.unlink()
        os.link(engine, link)
        return "created"
    except OSError:
        # Hard links may fail on some filesystems; copy is an acceptable fallback.
        import shutil

        shutil.copy2(engine, link)
        return "copied"


@mcp.tool("environment_report", "汇总当前开发环境版本、编译器和 Git 分支状态（不改动文件）。")
def environment_report() -> Dict[str, Any]:
    def ver(cmd: List[str]) -> str:
        try:
            r = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=15)
            out = (r.stdout or r.stderr or "").strip().splitlines()
            return out[0] if out else ""
        except Exception as exc:  # noqa: BLE001
            return f"unavailable: {exc}"

    git = find_git()
    cmake = find_cmake()
    ct = find_clang_tidy()
    blender = find_blender()
    vs = Path(r"C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe")
    vs_out = ""
    if vs.is_file():
        r = subprocess.run(
            [str(vs), "-latest", "-products", "*", "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath"],
            capture_output=True, text=True, timeout=15,
        )
        vs_out = r.stdout.strip()
    return {
        "os": f"{platform_name()} {platform_version()}",
        "git": git_info(),
        "git_version": ver([git, "--version"]) if git else "missing",
        "cmake": cmake or "missing",
        "cmake_version": ver([cmake, "--version"]) if cmake else "missing",
        "clang_tidy": ct or "missing",
        "clang_tidy_version": ver([ct, "--version"]) if ct else "missing",
        "python": sys.executable,
        "python_version": sys.version.split()[0],
        "blender": blender or "missing",
        "blender_version": ver([blender, "--version"]) if blender else "missing",
        "msvc_install": vs_out or "missing",
        "engine_release": str(find_engine("release") or ""),
        "engine_asan": str(find_engine("asan") or ""),
        "safety": {
            "on_protected_branch": git_info().get("on_protected_branch"),
            "merge_requires_tests_pass": True,
            "no_auto_commit_or_push": True,
            "logs_preserved": True,
        },
    }


def platform_name() -> str:
    import platform

    return platform.system()


def platform_version() -> str:
    import platform

    return platform.version()


@mcp.tool(
    "build_engine",
    "使用 CMake + Visual Studio 2022 Build Tools 编译 cloth_engine；保留日志并运行 --version / --self-test。可选 asan=true 构建 AddressSanitizer 版本。",
    {
        "type": "object",
        "properties": {
            "configuration": {"type": "string", "enum": ["Release", "Debug", "RelWithDebInfo"], "default": "Release"},
            "asan": {"type": "boolean", "default": False},
            "run_self_test": {"type": "boolean", "default": True},
            "timeout": {"type": "number", "default": 600},
        },
    },
)
def build_engine(
    configuration: str = "Release",
    asan: bool = False,
    run_self_test: bool = True,
    timeout: float = 600,
) -> Dict[str, Any]:
    if configuration not in ("Release", "Debug", "RelWithDebInfo"):
        raise ValueError("configuration 必须是 Release/Debug/RelWithDebInfo")
    cmake = find_cmake()
    if not cmake:
        raise RuntimeError("未找到 cmake，请安装 CMake 或设置 CSP_CMAKE")
    build_dir = ROOT / "engine" / ("build-windows-asan" if asan else "build-windows")
    config = "RelWithDebInfo" if asan else configuration
    configure = [
        cmake, "-S", "engine", "-B", str(build_dir),
        "-G", "Visual Studio 17 2022", "-A", "x64", "-DCSP_WITH_CUDA=OFF",
    ]
    if asan:
        configure += [
            "-DCMAKE_CXX_FLAGS=/fsanitize=address /Zi /EHsc",
            "-DCMAKE_EXE_LINKER_FLAGS=/INCREMENTAL:NO",
        ]
    cfg_res = run_command(configure, timeout=timeout, log_name="build_configure_asan" if asan else "build_configure")
    if not cfg_res["ok"]:
        return {
            "ok": False,
            "stage": "configure",
            "branch": git_info(),
            "configure": cfg_res,
            "message": "CMake 配置失败，日志已保留。",
        }
    build = [cmake, "--build", str(build_dir), "--config", config]
    bld_res = run_command(build, timeout=timeout, log_name="build_compile_asan" if asan else "build_compile")
    result: Dict[str, Any] = {
        "ok": bld_res["ok"],
        "stage": "build",
        "configuration": config,
        "asan": asan,
        "branch": git_info(),
        "configure_log": cfg_res["log"],
        "build_log": bld_res["log"],
        "build": bld_res,
    }
    if not bld_res["ok"]:
        result["message"] = "编译失败，保留日志；未执行后续测试，禁止合并。"
        result["merge_allowed"] = False
        return result
    exe = build_dir / "bin" / config / "cloth_engine.exe"
    if not exe.is_file():
        exe = build_dir / "bin" / "cloth_engine.exe"
    if not exe.is_file():
        result["ok"] = False
        result["message"] = f"构建成功但未找到可执行文件: {exe}"
        result["merge_allowed"] = False
        return result
    result["executable"] = str(exe)
    if run_self_test:
        env_extra = _engine_env(exe, asan=asan)
        v_res = run_command([str(exe), "--version"], timeout=30, log_name="engine_version", env_extra=env_extra)
        s_res = run_command([str(exe), "--self-test"], timeout=120, log_name="engine_self_test", env_extra=env_extra)
        result["version"] = v_res["stdout_tail"]
        result["self_test"] = s_res
        result["self_test_ok"] = s_res["ok"] and "SELF_TEST_OK" in (s_res["stdout_tail"] + s_res["stderr_tail"])
        result["ok"] = bool(result["self_test_ok"])
        result["merge_allowed"] = bool(result["self_test_ok"])
    else:
        result["merge_allowed"] = True
    return result


def _run_ci_tests(engine: Path, timeout_per_test: float) -> tuple[str, List[Dict[str, Any]]]:
    link_status = _ensure_windows_engine_compat_link(engine)
    env_extra = _engine_env(engine)
    checks: List[Dict[str, Any]] = []
    for name in CI_TESTS:
        test_path = ROOT / "blender_addon" / "tests" / f"{name}.py"
        if not test_path.is_file():
            checks.append({"name": name, "ok": False, "error": "test file missing"})
            continue
        test_cmd = [sys.executable, str(test_path)]
        if name == "test_bridge_e2e":
            # This test accepts an explicit engine path as argv[1] (its default is a Linux path).
            test_cmd.append(str(engine))
        r = run_command(
            test_cmd,
            timeout=timeout_per_test,
            log_name=f"regression_{name}",
            env_extra=env_extra,
        )
        checks.append({
            "name": name,
            "ok": r["ok"],
            "duration_s": r["duration_s"],
            "exit_code": r["exit_code"],
            "log": r["log"],
            "tail": r["stdout_tail"] if r["ok"] else (r["stderr_tail"] or r["stdout_tail"]),
            "known_note": KNOWN_FAILURE_NOTES.get(name, "") if not r["ok"] else "",
        })
    return link_status, checks


@mcp.tool(
    "run_python_tests",
    "运行 pytest 环境自检和/或项目 Python 回归（15 个 CI 脚本）。失败时 merge_allowed=false 并保存每个用例日志。",
    {
        "type": "object",
        "properties": {
            "suite": {"type": "string", "enum": ["pytest", "engine_regression", "all"], "default": "all"},
            "timeout_per_test": {"type": "number", "default": 120},
        },
    },
)
def run_python_tests(suite: str = "all", timeout_per_test: float = 120) -> Dict[str, Any]:
    if suite not in ("pytest", "engine_regression", "all"):
        raise ValueError("suite 必须是 pytest/engine_regression/all")
    result: Dict[str, Any] = {"ok": False, "suite": suite, "branch": git_info(), "merge_allowed": False}
    pytest_ok: bool | None = None
    regression_ok: bool | None = None
    if suite in ("pytest", "all"):
        p_res = run_command(
            [sys.executable, "-m", "pytest", "dev_env/tests", "-q"],
            timeout=180,
            log_name="pytest_dev_env",
            env_extra={"PYTHONIOENCODING": "utf-8"},
        )
        result["pytest"] = p_res
        pytest_ok = bool(p_res["ok"])
        if not pytest_ok:
            result["ok"] = False
            result["merge_allowed"] = False
            result["message"] = "pytest 失败，停止合并。"
            if suite == "pytest":
                return result
    if suite in ("engine_regression", "all"):
        engine = find_engine("release")
        if not engine:
            result["engine_regression"] = {"ok": False, "message": "未找到 Windows 引擎，请先运行 build_engine。"}
            result["ok"] = False
            result["merge_allowed"] = False
            return result
        link_status, checks = _run_ci_tests(engine, timeout_per_test)
        all_ok = all(c["ok"] for c in checks)
        regression_ok = all_ok
        report = {
            "engine": str(engine),
            "windows_compat_link": link_status,
            "all_ok": all_ok,
            "passed": sum(1 for c in checks if c["ok"]),
            "failed": sum(1 for c in checks if not c["ok"]),
            "total": len(checks),
            "checks": checks,
        }
        report_path = _write_report("python_regression.json", report)
        result["engine_regression"] = {
            "ok": all_ok,
            "passed": report["passed"],
            "failed": report["failed"],
            "total": report["total"],
            "report": rel_path(report_path),
            "failed_checks": [c for c in checks if not c["ok"]],
            "checks": checks,
        }
        if not all_ok:
            result["merge_allowed"] = False
            result["message"] = "存在失败用例，已保留日志并停止合并。"
            result["ok"] = False
            return result
    result["ok"] = True
    result["merge_allowed"] = (pytest_ok is not False) and (regression_ok is not False)
    return result


@mcp.tool(
    "run_physics_regression",
    "运行物理回归（Windows 兼容包装：engine self-test + 15 个项目回归），生成 dev_env/reports/physics_regression.json 并保留每项日志。",
    {"type": "object", "properties": {"timeout": {"type": "number", "default": 600}}},
)
def run_physics_regression(timeout: float = 600) -> Dict[str, Any]:
    engine = find_engine("release")
    if not engine:
        raise RuntimeError("未找到引擎可执行文件，请先运行 build_engine")
    link_status, checks = _run_ci_tests(engine, timeout)
    st = run_command([str(engine), "--self-test"], timeout=120, log_name="physics_self_test", env_extra=_engine_env(engine))
    engine_check = {
        "name": "cloth_engine_self_test",
        "ok": st["ok"] and "SELF_TEST_OK" in (st["stdout_tail"] + st["stderr_tail"]),
        "duration_s": st["duration_s"],
        "exit_code": st["exit_code"],
        "log": st["log"],
        "tail": st["stdout_tail"] if st["ok"] else (st["stderr_tail"] or st["stdout_tail"]),
        "known_note": "",
    }
    all_checks = [engine_check] + checks
    all_ok = all(c["ok"] for c in all_checks)
    failed = [c for c in all_checks if not c.get("ok")]
    report = {
        "engine": str(engine),
        "all_ok": all_ok,
        "windows_compat_link": link_status,
        "passed": sum(1 for c in all_checks if c.get("ok")),
        "failed": len(failed),
        "total": len(all_checks),
        "checks": all_checks,
        "note": "Windows 兼容运行器：与 tools/run_physics_regression.py 相同的 self-test + 15 项回归，并为 test_bridge_e2e 传入 Windows 引擎路径。",
    }
    out_path = _write_report("physics_regression.json", report)
    return {
        "ok": all_ok,
        "merge_allowed": all_ok,
        "windows_compat_link": link_status,
        "report": rel_path(out_path),
        "engine": str(engine),
        "all_ok": all_ok,
        "passed": report["passed"],
        "failed_count": len(failed),
        "total": len(all_checks),
        "failed": failed,
        "known_notes": {f.get("name"): KNOWN_FAILURE_NOTES.get(f.get("name"), "") for f in failed},
    }


@mcp.tool(
    "run_clang_tidy",
    "使用 LLVM clang-tidy 与项目 .clang-tidy 规则做 C++20 静态检查（每次检查源码并保留日志）。",
    {
        "type": "object",
        "properties": {
            "paths": {"type": "array", "items": {"type": "string"}, "description": "可选，项目内源文件相对路径；默认检查 core/physics/cache/ipc 主要翻译单元"},
            "timeout": {"type": "number", "default": 300},
        },
    },
)
def run_clang_tidy(paths: List[str] | None = None, timeout: float = 300) -> Dict[str, Any]:
    ct = find_clang_tidy()
    if not ct:
        raise RuntimeError("未找到 clang-tidy；安装 LLVM 或设置 CSP_CLANG_TIDY")
    defaults = [
        "engine/core/src/json.cpp",
        "engine/core/src/protocol.cpp",
        "engine/physics/src/solver.cpp",
        "engine/cache/src/cache.cpp",
        "engine/ipc/src/server.cpp",
    ]
    targets = paths or defaults
    include_dirs = sorted(str(p) for p in (ROOT / "engine").rglob("include") if p.is_dir())
    checks: List[Dict[str, Any]] = []
    for rel in targets:
        p = (ROOT / rel).resolve()
        try:
            p.relative_to(ROOT)
        except ValueError as exc:
            raise ValueError(f"路径越界: {rel}") from exc
        if not p.is_file() or p.suffix.lower() not in (".c", ".cc", ".cpp", ".cxx", ".cu", ".h", ".hpp"):
            checks.append({"file": rel, "ok": False, "error": "不是受支持的 C/C++ 源文件"})
            continue
        cmd = [ct, str(p), "--", "-std=c++20", "-DNOMINMAX"]
        for inc in include_dirs:
            cmd.append(f"-I{inc}")
        r = run_command(cmd, timeout=timeout, log_name=f"clang_tidy_{p.stem}")
        text = r["stdout_tail"] + "\n" + r["stderr_tail"]
        warning_lines = [ln for ln in text.splitlines() if " warning:" in ln or " error:" in ln]
        checks.append({
            "file": rel,
            "ok": r["ok"],
            "diagnostic_count": len(warning_lines),
            "sample": warning_lines[:12],
            "log": r["log"],
            "tail": r["stdout_tail"][-800:],
        })
    return {"ok": all(c.get("ok") for c in checks), "checks": checks, "note": "clang-tidy 仅报告，不自动改源码；告警需人工评估，不阻断构建。"}


@mcp.tool("list_reports", "列出 dev_env/reports 下的最新报告文件。")
def list_reports() -> Dict[str, Any]:
    files = sorted(REPORT_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    return {
        "report_dir": rel_path(REPORT_DIR),
        "reports": [
            {"name": p.name, "path": rel_path(p), "bytes": p.stat().st_size, "mtime": int(p.stat().st_mtime)}
            for p in files[:30]
        ],
    }


if __name__ == "__main__":
    mcp.serve()
