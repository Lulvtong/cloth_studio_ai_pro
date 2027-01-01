"""Shared helpers for Cloth Studio AI Pro project MCP servers.

All servers use newline-delimited JSON-RPC 2.0 over stdio (MCP stdio transport).
No third-party dependency is required: the project Python 3.13 venv is enough.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(os.environ.get("CSP_PROJECT_ROOT", Path(__file__).resolve().parents[2])).resolve()
LOG_DIR = ROOT / "dev_env" / "logs"
REPORT_DIR = ROOT / "dev_env" / "reports"
LOG_DIR.mkdir(parents=True, exist_ok=True)
REPORT_DIR.mkdir(parents=True, exist_ok=True)


def _decode(data: bytes) -> str:
    for enc in ("utf-8", "gb18030", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def tail_text(text: str, lines: int = 25) -> str:
    return "\n".join(text.splitlines()[-lines:])


def safe_project_path(rel: str, must_exist: bool = False) -> Path:
    if Path(rel).is_absolute():
        raise ValueError(f"只允许项目内相对路径: {rel}")
    p = (ROOT / rel).resolve()
    try:
        p.relative_to(ROOT)
    except ValueError as exc:
        raise ValueError(f"路径越界: {rel}") from exc
    if must_exist and not p.exists():
        raise FileNotFoundError(f"文件不存在: {rel}")
    return p


def rel_path(p: Path) -> str:
    try:
        return p.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(p)


def ensure_dir_for(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)


def write_report(name: str, data: Dict[str, Any]) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", name)
    path = REPORT_DIR / f"{safe}_{stamp}.json"
    ensure_dir_for(path)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def find_git() -> Optional[str]:
    for candidate in (
        os.environ.get("CSP_GIT"),
        shutil.which("git"),
        r"C:\Program Files\Git\cmd\git.exe",
        r"C:\Program Files\Git\bin\git.exe",
    ):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def find_cmake() -> Optional[str]:
    for candidate in (
        os.environ.get("CSP_CMAKE"),
        shutil.which("cmake"),
        r"C:\Program Files\CMake\bin\cmake.exe",
    ):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def find_clang_tidy() -> Optional[str]:
    for candidate in (
        os.environ.get("CSP_CLANG_TIDY"),
        shutil.which("clang-tidy"),
        r"C:\Program Files\LLVM\bin\clang-tidy.exe",
    ):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def find_blender() -> Optional[str]:
    for candidate in (
        os.environ.get("CSP_BLENDER_EXE"),
        shutil.which("blender"),
        r"D:\Qprogram Files\Blender\blender.exe",
        r"C:\Program Files\Blender Foundation\Blender 5.2\blender.exe",
    ):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def find_python() -> str:
    venv = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if venv.is_file():
        return str(venv)
    return sys.executable


def find_engine(variant: str = "release") -> Optional[Path]:
    if variant == "asan":
        candidates = [
            ROOT / "engine" / "build-windows-asan" / "bin" / "RelWithDebInfo" / "cloth_engine.exe",
        ]
    else:
        candidates = [
            ROOT / "engine" / "build-windows" / "bin" / "Release" / "cloth_engine.exe",
            ROOT / "engine" / "build-windows" / "bin" / "cloth_engine.exe",
            ROOT / "engine" / "build-windows" / "bin" / "RelWithDebInfo" / "cloth_engine.exe",
            ROOT / "engine" / "build-linux" / "bin" / "cloth_engine",
            ROOT / "blender_addon" / "bin" / "windows-x64" / "cloth_engine.exe",
        ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def find_asan_runtime_dir() -> Optional[Path]:
    roots = [
        Path(r"C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Tools\MSVC"),
        Path(r"C:\Program Files\Microsoft Visual Studio\2022\Community\VC\Tools\MSVC"),
    ]
    for root in roots:
        if not root.exists():
            continue
        for dll in root.rglob("clang_rt.asan_dynamic-x86_64.dll"):
            return dll.parent
    return None


def run_command(
    cmd: List[str],
    cwd: Optional[Path] = None,
    timeout: float = 600.0,
    log_name: Optional[str] = None,
    env_extra: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Run a command without a shell, capture output, and always preserve a log."""
    cwd = (cwd or ROOT).resolve()
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    if env_extra:
        env.update({k: str(v) for k, v in env_extra.items()})
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", log_name or "command")
    log_path = LOG_DIR / f"{stamp}_{safe}.log"
    idx = 1
    while log_path.exists():
        log_path = LOG_DIR / f"{stamp}_{safe}_{idx}.log"
        idx += 1
    t0 = time.perf_counter()
    timed_out = False
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            shell=False,
        )
        rc: Optional[int] = proc.returncode
        stdout_text = _decode(proc.stdout or b"")
        stderr_text = _decode(proc.stderr or b"")
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        rc = None
        stdout_text = _decode(exc.stdout or b"")
        stderr_text = _decode(exc.stderr or b"") + f"\nTIMEOUT after {timeout}s\n"
    except Exception as exc:  # noqa: BLE001
        rc = None
        stdout_text = ""
        stderr_text = f"SPAWN_ERROR: {type(exc).__name__}: {exc}\n"
    duration = round(time.perf_counter() - t0, 3)
    with log_path.open("w", encoding="utf-8") as fh:
        fh.write(f"$ {' '.join(str(x) for x in cmd)}\n")
        fh.write(f"cwd: {cwd}\n")
        fh.write(f"exit_code: {rc}  timeout: {timed_out}  duration_s: {duration}\n")
        fh.write("\n--- stdout ---\n")
        fh.write(stdout_text)
        fh.write("\n--- stderr ---\n")
        fh.write(stderr_text)
    return {
        "ok": rc == 0 and not timed_out,
        "exit_code": rc,
        "timeout": timed_out,
        "duration_s": duration,
        "cmd": cmd,
        "log": rel_path(log_path),
        "stdout_tail": tail_text(stdout_text),
        "stderr_tail": tail_text(stderr_text),
    }


def git_info() -> Dict[str, Any]:
    git = find_git()
    info: Dict[str, Any] = {"available": bool(git), "branch": None, "head": None, "dirty": []}
    if not git:
        return info
    branch = subprocess.run(
        [git, "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(ROOT), capture_output=True, text=True
    )
    head = subprocess.run(
        [git, "rev-parse", "--short=12", "HEAD"], cwd=str(ROOT), capture_output=True, text=True
    )
    status = subprocess.run(
        [git, "status", "--porcelain"], cwd=str(ROOT), capture_output=True, text=True
    )
    info["branch"] = branch.stdout.strip() if branch.returncode == 0 else None
    info["head"] = head.stdout.strip() if head.returncode == 0 else None
    if status.returncode == 0:
        info["dirty"] = [line for line in status.stdout.splitlines() if line.strip()]
    info["on_protected_branch"] = info["branch"] in ("main", "master")
    info["safe_for_source_edits"] = bool(info["branch"]) and not info["on_protected_branch"]
    return info


class MCPServer:
    """Minimal MCP stdio server with tool registration and JSON-RPC handling."""

    def __init__(self, name: str, version: str = "1.0.0"):
        self.name = name
        self.version = version
        self._tools: Dict[str, Dict[str, Any]] = {}

    def tool(self, name: str, description: str, input_schema: Optional[Dict[str, Any]] = None):
        def deco(fn: Callable[..., Any]):
            self._tools[name] = {
                "name": name,
                "description": description,
                "inputSchema": input_schema or {"type": "object", "properties": {}},
                "handler": fn,
            }
            return fn

        return deco

    def _send(self, obj: Dict[str, Any]) -> None:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()

    def _handle(self, msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        method = msg.get("method")
        req_id = msg.get("id")
        if method == "initialize":
            client_ver = (msg.get("params") or {}).get("protocolVersion") or "2024-11-05"
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": client_ver,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": self.name, "version": self.version},
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "tools/list":
            tools = [
                {k: v for k, v in t.items() if k != "handler"} for t in self._tools.values()
            ]
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools}}
        if method == "tools/call":
            params = msg.get("params") or {}
            name = params.get("name")
            args = params.get("arguments") or {}
            spec = self._tools.get(name)
            if not spec:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": f"未知工具: {name}"}],
                        "isError": True,
                    },
                }
            required = spec["inputSchema"].get("required", [])
            missing = [k for k in required if k not in args]
            if missing:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": f"缺少参数: {', '.join(missing)}"}],
                        "isError": True,
                    },
                }
            try:
                result = spec["handler"](**args)
                text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, indent=2)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": text}], "isError": False},
                }
            except Exception as exc:  # noqa: BLE001
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": f"ERROR: {type(exc).__name__}: {exc}"}],
                        "isError": True,
                    },
                }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve(self) -> None:
        if hasattr(sys.stdin, "reconfigure"):
            sys.stdin.reconfigure(encoding="utf-8")
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                self._send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
                continue
            if "id" not in msg:
                # Notifications (initialized, cancelled, ...) require no response.
                continue
            try:
                response = self._handle(msg)
            except Exception as exc:  # noqa: BLE001
                response = {
                    "jsonrpc": "2.0",
                    "id": msg.get("id"),
                    "error": {"code": -32603, "message": f"Internal error: {type(exc).__name__}: {exc}"},
                }
            if response is not None:
                self._send(response)
