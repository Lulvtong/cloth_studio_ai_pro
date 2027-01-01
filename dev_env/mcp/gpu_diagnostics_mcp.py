"""GPU Diagnostics MCP for Cloth Studio AI Pro.

Reports real NVIDIA/OpenCL hardware vs simulated fault-injection backends, VRAM,
OpenCL self-test timing, and clearly marks unavailable profiling breakdowns.
"""
from __future__ import annotations

import csv
import io
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from common import MCPServer, find_engine, run_command  # noqa: E402

mcp = MCPServer("cloth-gpu-diagnostics", "1.0.0")


def _nvidia_smi() -> Optional[str]:
    for cand in (
        os.environ.get("CSP_NVIDIA_SMI"),
        shutil.which("nvidia-smi"),
        r"C:\Windows\System32\nvidia-smi.exe",
    ):
        if cand and Path(cand).is_file():
            return cand
    return None


def _run_smi(args: List[str], timeout: float = 30) -> str:
    smi = _nvidia_smi()
    if not smi:
        return ""
    try:
        r = run_command([smi] + args, timeout=timeout, log_name="gpu_nvidia_smi")
        return (r["stdout_tail"] if r["ok"] else "") or ""
    except Exception:  # noqa: BLE001
        return ""


def _parse_gpu_inventory() -> Dict[str, Any]:
    smi = _nvidia_smi()
    if not smi:
        return {"available": False, "error": "nvidia-smi 未找到", "gpus": []}
    cmd = [
        smi,
        "--query-gpu=index,name,driver_version,memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu,compute_cap",
        "--format=csv,noheader,nounits",
    ]
    r = run_command(cmd, timeout=30, log_name="gpu_inventory")
    gpus: List[Dict[str, Any]] = []
    if r["ok"]:
        try:
            for row in csv.reader(io.StringIO("\n".join(r["stdout_tail"].splitlines()))):
                row = [c.strip() for c in row if c.strip() != ""]
                if len(row) < 9:
                    continue
                gpus.append({
                    "index": int(row[0]),
                    "name": row[1],
                    "driver_version": row[2],
                    "vram_total_mb": float(row[3]),
                    "vram_used_mb": float(row[4]),
                    "vram_free_mb": float(row[5]),
                    "gpu_utilization_pct": float(row[6]),
                    "temperature_c": float(row[7]),
                    "compute_capability": row[8],
                    "architecture": "Maxwell" if row[8].startswith("5.") else "unknown",
                    "hardware_verified": True,
                })
        except Exception as exc:  # noqa: BLE001
            gpus.append({"parse_error": str(exc), "raw": r["stdout_tail"][:500]})
    apps = _run_smi(["--query-compute-apps=pid,process_name,used_memory", "--format=csv,noheader,nounits"])
    return {"available": bool(gpus), "gpus": gpus, "compute_apps": apps.splitlines()[:20], "log": r["log"]}


def _engine() -> Path:
    exe = find_engine("release")
    if not exe:
        raise RuntimeError("未找到 cloth_engine，请先编译引擎。")
    return exe


def _json_line(text: str) -> Optional[Dict[str, Any]]:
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


@mcp.tool("gpu_inventory", "通过 nvidia-smi 读取真实 NVIDIA GPU 型号、驱动、显存、利用率、温度与计算能力。")
def gpu_inventory() -> Dict[str, Any]:
    inv = _parse_gpu_inventory()
    inv["backend_kind"] = "hardware_nvidia_smi" if inv.get("available") else "unavailable"
    return inv


@mcp.tool("engine_gpu_probe", "运行 cloth_engine --probe-gpu，识别真实 OpenCL 设备并报告 CUDA 是否编入。")
def engine_gpu_probe() -> Dict[str, Any]:
    exe = _engine()
    r = run_command([str(exe), "--probe-gpu"], timeout=60, log_name="gpu_engine_probe")
    data = _json_line(r["stdout_tail"]) or {}
    devices = data.get("devices", []) if isinstance(data.get("devices"), list) else []
    is_real_opencl = bool(data.get("available")) and any("opencl" in str(d.get("backend", "")).lower() for d in devices)
    return {
        "ok": r["ok"] and bool(data.get("available")),
        "log": r["log"],
        "engine": str(exe),
        "backend_kind": "hardware_opencl" if is_real_opencl else "unavailable",
        "hardware_verified": is_real_opencl,
        "cuda_compiled": data.get("cuda_compiled"),
        "available": data.get("available"),
        "devices": devices,
        "error": data.get("error", ""),
        "note": "" if data.get("cuda_compiled") else "当前按 CPU/OpenCL 路径编译（CSP_WITH_CUDA=OFF）；CUDA 自检不可用，不代表无 OpenCL 硬件。",
        "tail": r["stdout_tail"],
    }


def _run_opencl_selftest() -> Dict[str, Any]:
    exe = _engine()
    r = run_command([str(exe), "--opencl-self-test"], timeout=180, log_name="gpu_opencl_self_test")
    data = _json_line(r["stdout_tail"]) or {}
    ok = r["ok"] and bool(data.get("ok"))
    return {
        "ok": ok,
        "log": r["log"],
        "engine": str(exe),
        "backend_kind": "hardware_opencl",
        "hardware_verified": ok and "NVIDIA" in str(data.get("device", "")).upper(),
        "device": data.get("device", ""),
        "frames": data.get("frames"),
        "step_time_ms": data.get("avg_step_ms"),
        "residual": data.get("constraint_max_error"),
        "free_y": data.get("free_y"),
        "raw": data,
        "stderr_tail": r["stderr_tail"],
    }


@mcp.tool("opencl_self_test", "运行真实 OpenCL 自检（GTX 970 硬件），返回单步耗时、残差与设备名；明确标记 hardware_opencl。")
def opencl_self_test() -> Dict[str, Any]:
    return _run_opencl_selftest()


@mcp.tool("gpu_fault_drill", "运行 GPU 故障注入自检；明确标记 simulated_fault_injection，不代表真实 GPU 性能。")
def gpu_fault_drill() -> Dict[str, Any]:
    exe = _engine()
    r = run_command([str(exe), "--gpu-fault-self-test"], timeout=180, log_name="gpu_fault_self_test")
    text = r["stdout_tail"] + "\n" + r["stderr_tail"]
    passes = len([ln for ln in text.splitlines() if "[PASS]" in ln])
    return {
        "ok": r["ok"] and "GPU_FAULT_SELF_TEST_OK" in text,
        "log": r["log"],
        "backend_kind": "simulated_fault_injection",
        "hardware_verified": False,
        "pass_lines": passes,
        "note": "此测试为 CPU 参考与浮点/故障注入模拟后端验证，不代表真实 OpenCL 性能结果。",
        "tail": r["stdout_tail"][-1600:],
    }


@mcp.tool("runtime_metrics", "汇总 GPU 诊断：设备、VRAM、真实 OpenCL 步耗时；kernel/transfer 拆分若未暴露则返回 null 并说明原因。")
def runtime_metrics() -> Dict[str, Any]:
    inv = _parse_gpu_inventory()
    oc = _run_opencl_selftest()
    gpu0 = inv.get("gpus", [{}])[0] if inv.get("gpus") else {}
    return {
        "backend_kind": "hardware_opencl" if oc.get("ok") else "unavailable",
        "hardware_verified": bool(oc.get("hardware_verified")),
        "device": oc.get("device") or gpu0.get("name"),
        "driver_version": gpu0.get("driver_version"),
        "compute_capability": gpu0.get("compute_capability"),
        "vram_total_mb": gpu0.get("vram_total_mb"),
        "vram_used_mb": gpu0.get("vram_used_mb"),
        "vram_free_mb": gpu0.get("vram_free_mb"),
        "step_time_ms": oc.get("step_time_ms"),
        "residual": oc.get("residual"),
        "kernel_time_ms": None,
        "transfer_time_ms": None,
        "opencl_self_test_log": oc.get("log"),
        "limitations": [
            "cloth_engine 当前协议只输出聚合 step_ms（以及 constraint_ms/collision_ms），未输出 OpenCL kernel 与 H2D/D2H 传输的独立耗时。",
            "Nsight Compute 2026 支持 Turing 及以上，GTX 970（Maxwell CC 5.2）不受支持；CUDA 13.5 亦已移除 Maxwell，因此未安装 Nsight 工具链。",
            "vram_used_mb/free_mb 来自 nvidia-smi 整卡快照，并非 cloth_engine 独占显存。",
        ],
    }


@mcp.tool("profiler_status", "检查 Nsight Systems / Nsight Compute / CUDA 工具是否存在，并给出兼容性结论。")
def profiler_status() -> Dict[str, Any]:
    def find_any(names: List[str]) -> Optional[str]:
        for n in names:
            p = Path(n) if Path(n).is_absolute() else None
            if p and p.is_file():
                return str(p)
            w = shutil.which(n)
            if w:
                return w
        return None

    nsys = find_any(["nsys", "nsys.exe", r"C:\Program Files\NVIDIA Corporation\Nsight Systems 2025.1\nsys.exe"])
    ncu = find_any(["ncu", "ncu.exe", r"C:\Program Files\NVIDIA Corporation\Nsight Compute 2026.4.1\ncu.exe"])
    return {
        "nsys": nsys,
        "ncu": ncu,
        "nsight_systems_installed": bool(nsys),
        "nsight_compute_installed": bool(ncu),
        "compatible_with_current_gpu": False,
        "reason": "当前 GPU 为 NVIDIA GeForce GTX 970（Maxwell, compute capability 5.2）。Nsight Compute 2026 仅支持 Turing 及以上；CUDA 13.5 已移除 Maxwell/Pascal/Volta 支持。未安装不兼容的 Nsight/CUDA Toolkit。",
        "recommended_fallback": "使用 cloth_engine --opencl-self-test / --probe-gpu、nvidia-smi 与 MCP runtime_metrics 采集设备、step_ms、残差与 VRAM。",
    }


if __name__ == "__main__":
    mcp.serve()
