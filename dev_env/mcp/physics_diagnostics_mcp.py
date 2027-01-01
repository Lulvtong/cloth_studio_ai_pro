"""Physics Diagnostics MCP for Cloth Studio AI Pro.

Reads solver metrics (residual/constraint error, penetration depth, solve time,
collision candidates) from engine CLI output and project telemetry JSON files.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from common import MCPServer, REPORT_DIR, ROOT, find_engine, rel_path, run_command, safe_project_path  # noqa: E402

mcp = MCPServer("cloth-physics-diagnostics", "1.0.0")

ALIASES = {
    "residual": ("constraint_max_error", "constraint_error"),
    "penetration_depth_m": ("collision_max_depth",),
    "self_penetration_depth_m": ("self_collision_max_depth",),
    "solve_time_ms": ("step_ms", "avg_step_ms", "perf_step_ms"),
    "collision_candidates": ("collisions", "collision_candidates"),
    "self_collision_candidates": ("self_collisions",),
    "fps": ("fps", "perf_fps"),
    "backend": ("backend", "perf_backend", "active_backend"),
    "gpu_used": ("gpu_used",),
    "host_rss_mb": ("rss_mb",),
    "peak_rss_mb": ("peak_mb", "peak_rss_mb"),
    "frame": ("frame",),
}


def _parse_json_from_text(text: str) -> Optional[Dict[str, Any]]:
    for line in reversed(text.splitlines()):
        s = line.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                v = json.loads(s)
                if isinstance(v, dict):
                    return v
            except json.JSONDecodeError:
                continue
    return None


def _extract_blocks(obj: Any, blocks: List[Dict[str, Any]], depth: int = 0) -> None:
    if depth > 12:
        return
    if isinstance(obj, dict):
        normalized: Dict[str, Any] = {}
        for out_key, aliases in ALIASES.items():
            for alias in aliases:
                if alias in obj and not isinstance(obj[alias], (dict, list)):
                    normalized[out_key] = obj[alias]
                    break
        # engine_info contains a human-readable backend; keep if present.
        if "engine_info" in obj and isinstance(obj["engine_info"], str):
            normalized["engine_info"] = obj["engine_info"][:400]
        if len(normalized) >= 2 and any(k in normalized for k in ("solve_time_ms", "residual", "penetration_depth_m")):
            blocks.append(normalized)
        for v in obj.values():
            _extract_blocks(v, blocks, depth + 1)
    elif isinstance(obj, list):
        for v in obj[:80]:
            _extract_blocks(v, blocks, depth + 1)


def _score(block: Dict[str, Any]) -> int:
    return sum(1 for k in ("residual", "penetration_depth_m", "self_penetration_depth_m", "solve_time_ms", "collision_candidates", "gpu_used", "host_rss_mb") if k in block)


def normalize_telemetry(obj: Any) -> Dict[str, Any]:
    blocks: List[Dict[str, Any]] = []
    _extract_blocks(obj, blocks)
    unique: List[Dict[str, Any]] = []
    seen = set()
    for b in blocks:
        key = json.dumps(b, sort_keys=True, ensure_ascii=False)
        if key not in seen:
            seen.add(key)
            unique.append(b)
    best = max(unique, key=_score) if unique else {}
    return {
        "metrics": best,
        "telemetry_candidates": len(unique),
        "field_coverage": sorted(best.keys()),
    }


def _pick_default_telemetry() -> Path:
    candidates = [
        REPORT_DIR / "blender_smoke.json",
        ROOT / "docs" / "evidence" / "v011_func_core_windows.json",
        ROOT / "docs" / "evidence" / "v0101_physics_regression_linux.json",
    ]
    for p in candidates:
        if p.is_file():
            return p
    raise FileNotFoundError("未找到可解析的物理遥测报告")


def _engine() -> Path:
    exe = find_engine("release")
    if not exe:
        raise RuntimeError("未找到 cloth_engine，请先通过 Build & Test MCP 编译。")
    return exe


@mcp.tool("metric_reference", "说明物理诊断字段、单位和数据来源。")
def metric_reference() -> Dict[str, Any]:
    return {
        "residual": "constraint_max_error，XPBD 一步内约束最大残差（米/无量纲，引擎定义）",
        "penetration_depth_m": "collision_max_depth，校正前布料-碰撞体最大穿透深度（米）",
        "self_penetration_depth_m": "self_collision_max_depth，校正前布料自碰撞最大穿透深度（米）",
        "solve_time_ms": "step_ms / avg_step_ms，单步求解耗时（毫秒）",
        "collision_candidates": "collisions，本步布料-碰撞体接触计数/候选数",
        "self_collision_candidates": "self_collisions，本步布料自碰撞接触计数",
        "backend": "cpu / opencl / cuda；gpu_used 表示本步是否真实走 GPU 后端",
        "sources": [
            "cloth_engine --self-test",
            "cloth_engine --opencl-self-test",
            "FRAME_RESULT.stats（引擎 IPC 协议）",
            "Blender 冒烟报告与 docs/evidence/*.json",
        ],
        "warning": "碰撞候选数在引擎中统计的是本步实际接触/候选计数；不同求解路径下不等同于布料三角形总数。",
    }


@mcp.tool("engine_self_test", "运行 cloth_engine --self-test，解析约束残差并返回完整日志路径。")
def engine_self_test() -> Dict[str, Any]:
    exe = _engine()
    r = run_command([str(exe), "--self-test"], timeout=120, log_name="physics_engine_self_test")
    text = r["stdout_tail"] + "\n" + r["stderr_tail"]
    m = re.search(r"max constraint error\s+([0-9.eE+-]+)", text)
    residual = float(m.group(1)) if m else None
    return {
        "ok": r["ok"] and "SELF_TEST_OK" in text,
        "log": r["log"],
        "engine": str(exe),
        "residual": residual,
        "units": {"residual": "engine constraint_max_error"},
        "tail": r["stdout_tail"][-1400:],
    }


@mcp.tool("opencl_self_test", "运行 cloth_engine --opencl-self-test，读取真实 OpenCL 后端的步耗时、约束残差与稳定性。")
def opencl_self_test() -> Dict[str, Any]:
    exe = _engine()
    r = run_command([str(exe), "--opencl-self-test"], timeout=180, log_name="physics_opencl_self_test")
    data = _parse_json_from_text(r["stdout_tail"]) or {}
    return {
        "ok": r["ok"] and bool(data.get("ok")),
        "log": r["log"],
        "engine": str(exe),
        "backend_kind": "hardware_opencl" if data.get("ok") else "unavailable_or_failed",
        "metrics": {
            "residual": data.get("constraint_max_error"),
            "solve_time_ms": data.get("avg_step_ms"),
            "frames": data.get("frames"),
            "device": data.get("device"),
            "penetration_depth_m": None,
            "collision_candidates": None,
        },
        "raw": data,
        "note": "OpenCL 自检不输出穿透深度/碰撞计数；请用 latest_metrics 读取完整 FRAME_RESULT/Blender 遥测。",
        "tail": r["stdout_tail"],
    }


@mcp.tool("latest_metrics", "读取并归一化最新物理遥测：残差、穿透深度、求解时间、碰撞候选、后端与内存。")
def latest_metrics() -> Dict[str, Any]:
    return parse_telemetry()


@mcp.tool(
    "parse_telemetry",
    "解析指定项目内 JSON 报告或证据文件中的物理指标；不传 file 时自动选择最新报告。",
    {"type": "object", "properties": {"file": {"type": "string", "default": ""}}},
)
def parse_telemetry(file: str = "") -> Dict[str, Any]:
    p = safe_project_path(file, must_exist=True) if file else _pick_default_telemetry()
    if p.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("文件超过 8MB，拒绝载入；请传入精简后的报告。")
    data = json.loads(p.read_text(encoding="utf-8"))
    norm = normalize_telemetry(data)
    return {
        "source_file": rel_path(p),
        **norm,
        "units": {
            "penetration_depth_m": "m",
            "self_penetration_depth_m": "m",
            "solve_time_ms": "ms",
            "host_rss_mb": "MiB",
        },
        "missing_fields": [
            k for k in ("residual", "penetration_depth_m", "solve_time_ms", "collision_candidates")
            if k not in norm["metrics"]
        ],
    }


if __name__ == "__main__":
    mcp.serve()
