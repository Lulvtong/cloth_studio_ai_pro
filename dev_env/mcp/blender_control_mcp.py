"""Blender Control MCP for Cloth Studio AI Pro.

Controls Blender 5.2 in background mode, runs the project's real add-on smoke test
and UI structure check, and returns structured pass/fail summaries.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from common import MCPServer, REPORT_DIR, ROOT, find_blender, rel_path, run_command, safe_project_path  # noqa: E402

mcp = MCPServer("cloth-blender-control", "1.0.0")


def _blender() -> str:
    b = find_blender()
    if not b:
        raise RuntimeError("未找到 Blender 5.2.6；设置 CSP_BLENDER_EXE 后重试。")
    return b


def _read_json(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return {"parse_error": str(exc)}


@mcp.tool("blender_info", "检查 Blender 版本、可执行路径与当前启用的插件（后台运行，不打开界面）。")
def blender_info() -> Dict[str, Any]:
    blender = _blender()
    expr = (
        "import bpy, json; "
        "print('CSP_BLENDER_INFO=' + json.dumps({"
        "'version': bpy.app.version_string, "
        "'binary': bpy.app.binary_path, "
        "'background': bpy.app.background, "
        "'addons': list(bpy.context.preferences.addons.keys()), "
        "'scene': bpy.context.scene.name, "
        "'objects': len(bpy.data.objects)}, ensure_ascii=False))"
    )
    r = run_command(
        [blender, "--background", "--factory-startup", "--python-expr", expr],
        timeout=60,
        log_name="blender_info",
    )
    info: Dict[str, Any] = {}
    for line in (r["stdout_tail"] + "\n" + r["stderr_tail"]).splitlines():
        if "CSP_BLENDER_INFO=" in line:
            try:
                info = json.loads(line.split("CSP_BLENDER_INFO=", 1)[1])
            except Exception:  # noqa: BLE001
                pass
    return {"ok": r["ok"], "log": r["log"], "info": info, "tail": r["stdout_tail"][-600:]}


@mcp.tool(
    "run_smoke",
    "运行 Blender 5.2 headless 真实插件冒烟/验收：创建测试布料、启动引擎、运行/暂停/烘焙/回放等，返回每步结果。",
    {
        "type": "object",
        "properties": {
            "mode": {"type": "string", "enum": ["source", "installed"], "default": "source"},
            "skip_render": {"type": "boolean", "default": False},
            "timeout": {"type": "number", "default": 300},
        },
    },
)
def run_smoke(mode: str = "source", skip_render: bool = False, timeout: float = 300) -> Dict[str, Any]:
    if mode not in ("source", "installed"):
        raise ValueError("mode 必须是 source 或 installed")
    blender = _blender()
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    out = REPORT_DIR / "blender_smoke.json"
    cmd = [
        blender, "--background", "--factory-startup", "--python",
        str(ROOT / "dev_env" / "scripts" / "blender_v011_smoke.py"),
        "--", "--mode", mode, "--out", str(out),
    ]
    if skip_render:
        # Kept for CLI compatibility; the v0.11 smoke script focuses on real simulation + cache.
        pass
    r = run_command(cmd, timeout=timeout, log_name=f"blender_smoke_{mode}")
    report = _read_json(out)
    steps = report.get("steps", {})
    passed = sum(1 for v in steps.values() if isinstance(v, dict) and v.get("ok"))
    total = len(steps) if isinstance(steps, dict) else 0
    smoke_ok = r["ok"] and "SMOKE_OK=True" in (r["stdout_tail"] + "\n" + r["stderr_tail"])
    return {
        "ok": smoke_ok,
        "mode": mode,
        "passed_steps": passed,
        "total_steps": total,
        "log": r["log"],
        "report": rel_path(out) if out.is_file() else "",
        "blender_version": report.get("blender_version"),
        "addon_name": report.get("addon_name"),
        "engine_path": report.get("engine_path"),
        "errors": report.get("errors", []),
        "failed_steps": [k for k, v in steps.items() if isinstance(v, dict) and not v.get("ok")],
        "tail": r["stdout_tail"],
        "stderr_tail": r["stderr_tail"][-1200:],
    }


@mcp.tool(
    "run_ui_check",
    "运行 Blender headless UI 结构检查 tools/blender_ui_check.py，校验面板、操作符、图标与属性绑定。",
    {"type": "object", "properties": {"timeout": {"type": "number", "default": 180}}},
)
def run_ui_check(timeout: float = 180) -> Dict[str, Any]:
    blender = _blender()
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    out = REPORT_DIR / "blender_ui_check.json"
    cmd = [
        blender, "--background", "--factory-startup", "--python",
        str(ROOT / "dev_env" / "scripts" / "blender_ui_smoke.py"), "--", "--out", str(out),
    ]
    r = run_command(cmd, timeout=timeout, log_name="blender_ui_check")
    report = _read_json(out)
    ok = r["ok"] and report.get("ok") is True and "Traceback" not in (r["stderr_tail"] + r["stdout_tail"])
    return {
        "ok": ok,
        "log": r["log"],
        "report": rel_path(out) if out.is_file() else "",
        "report_keys": sorted(report.keys()),
        "steps": report.get("steps", {}),
        "errors": report.get("errors", []),
        "tail": r["stdout_tail"],
        "stderr_tail": r["stderr_tail"][-1000:],
    }


@mcp.tool(
    "run_script",
    "在 Blender 后台运行项目内允许的测试脚本（仅 tools/blender_*.py 或 dev_env/scripts/blender_*.py），可传参。",
    {
        "type": "object",
        "properties": {
            "script": {"type": "string", "description": "项目内相对脚本路径"},
            "args": {"type": "array", "items": {"type": "string"}, "default": []},
            "timeout": {"type": "number", "default": 300},
        },
        "required": ["script"],
    },
)
def run_script(script: str, args: List[str] = None, timeout: float = 300) -> Dict[str, Any]:
    args = args or []
    p = safe_project_path(script, must_exist=True).resolve()
    rel = rel_path(p)
    allowed = (
        rel.startswith("tools/blender_") or rel.startswith("dev_env/scripts/blender_")
    ) and p.suffix == ".py"
    if not allowed:
        raise PermissionError("仅允许运行 tools/blender_*.py 或 dev_env/scripts/blender_*.py 脚本")
    for a in args:
        if not isinstance(a, str) or len(a) > 500 or any(ch in a for ch in "\r\n\x00"):
            raise ValueError("参数必须是合理长度的单行字符串")
    blender = _blender()
    cmd = [blender, "--background", "--factory-startup", "--python", str(p), "--"] + list(args)
    r = run_command(cmd, timeout=timeout, log_name=f"blender_script_{p.stem}", env_extra={"PYTHONIOENCODING": "utf-8"})
    return {"ok": r["ok"], "script": rel, "log": r["log"], "tail": r["stdout_tail"], "stderr_tail": r["stderr_tail"][-1200:]}


@mcp.tool("latest_blender_report", "读取最近一次 Blender 冒烟/UI 检查报告。")
def latest_blender_report() -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for name in ("blender_smoke.json", "blender_ui_check.json"):
        p = REPORT_DIR / name
        if p.is_file():
            data = _read_json(p)
            result[name] = {
                "path": rel_path(p),
                "ok": data.get("ok"),
                "errors": data.get("errors", []),
                "step_count": len(data.get("steps", {})) if isinstance(data.get("steps"), dict) else 0,
                "blender_version": data.get("blender_version"),
            }
    return result or {"message": "暂无 Blender 报告，请先调用 run_smoke 或 run_ui_check。"}


if __name__ == "__main__":
    mcp.serve()
