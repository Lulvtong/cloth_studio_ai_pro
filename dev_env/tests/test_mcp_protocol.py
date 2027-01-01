"""Protocol-level tests for the five project MCP servers and VS Code configuration."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MCP_DIR = ROOT / "dev_env" / "mcp"
SERVERS = {
    "source_analysis_mcp.py": ("cloth-source-analysis", {"project_overview", "list_symbols", "dependency_graph", "changed_scope"}),
    "build_test_mcp.py": ("cloth-build-test", {"build_engine", "run_python_tests", "run_physics_regression", "list_reports"}),
    "blender_control_mcp.py": ("cloth-blender-control", {"blender_info", "run_smoke", "run_ui_check", "run_script"}),
    "physics_diagnostics_mcp.py": ("cloth-physics-diagnostics", {"engine_self_test", "latest_metrics", "parse_telemetry"}),
    "gpu_diagnostics_mcp.py": ("cloth-gpu-diagnostics", {"gpu_inventory", "engine_gpu_probe", "opencl_self_test", "runtime_metrics"}),
}


def rpc_session(server: str, calls: list[tuple[str, dict]] | None = None, timeout: int = 30) -> dict:
    """Run one server over stdio and return responses keyed by id."""
    lines = [
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "pytest", "version": "1"}}}),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
    ]
    for i, (name, args) in enumerate(calls or [], start=10):
        lines.append(json.dumps({"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": args}}))
    payload = "\n".join(lines) + "\n"
    proc = subprocess.run(
        [sys.executable, str(MCP_DIR / server)],
        cwd=str(ROOT),
        input=payload,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
    )
    out = {}
    for line in proc.stdout.splitlines():
        line = line.strip()
        if line.startswith("{"):
            msg = json.loads(line)
            if "id" in msg:
                out[msg["id"]] = msg
    return {"responses": out, "stderr": proc.stderr, "returncode": proc.returncode}


def test_all_mcp_servers_initialize_and_list_tools():
    for server, (expected_name, expected_tools) in SERVERS.items():
        result = rpc_session(server, timeout=30)
        resp = result["responses"]
        assert 1 in resp, f"{server} did not answer initialize: stderr={result['stderr']}"
        info = resp[1]["result"]["serverInfo"]
        assert expected_name == info["name"], (server, info)
        assert 2 in resp, f"{server} did not answer tools/list"
        tools = {t["name"] for t in resp[2]["result"]["tools"]}
        missing = expected_tools - tools
        assert not missing, f"{server} missing tools: {missing}"


def test_source_analysis_project_overview_and_dependency_graph():
    result = rpc_session(
        "source_analysis_mcp.py",
        [("project_overview", {}), ("dependency_graph", {"path": "engine/core/src/json.cpp", "limit": 20})],
        timeout=60,
    )
    resp = result["responses"]
    overview = json.loads(resp[10]["result"]["content"][0]["text"])
    assert overview["file_count"] > 40, overview
    assert len(overview["mcp_servers"]) == 5, overview["mcp_servers"]
    graph = json.loads(resp[11]["result"]["content"][0]["text"])
    assert graph["nodes"] > 20, graph


def test_physics_latest_metrics_reads_real_telemetry():
    result = rpc_session("physics_diagnostics_mcp.py", [("latest_metrics", {})], timeout=30)
    payload = json.loads(result["responses"][10]["result"]["content"][0]["text"])
    assert payload["source_file"], payload
    assert isinstance(payload["metrics"], dict), payload


def test_gpu_inventory_reports_real_hardware():
    result = rpc_session("gpu_diagnostics_mcp.py", [("gpu_inventory", {})], timeout=60)
    payload = json.loads(result["responses"][10]["result"]["content"][0]["text"])
    if not payload.get("available"):
        import pytest

        pytest.skip("nvidia-smi unavailable on this host")
    gpu = payload["gpus"][0]
    assert "NVIDIA" in gpu["name"].upper(), gpu
    assert gpu["vram_total_mb"] > 0, gpu


def test_vscode_mcp_config_lists_five_servers():
    cfg_path = ROOT / ".vscode" / "mcp.json"
    assert cfg_path.is_file(), "缺少 .vscode/mcp.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    servers = cfg.get("servers", {})
    assert len(servers) == 5, servers.keys()
    for name, spec in servers.items():
        for arg in spec.get("args", []):
            if arg.endswith(".py"):
                rel = arg.replace("${workspaceFolder}/", "").replace("${workspaceFolder}\\", "")
                assert (ROOT / rel).is_file(), (name, arg)
