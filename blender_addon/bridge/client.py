"""Threaded Python client for cloth_engine (used by the Blender add-on and tests)."""
from __future__ import annotations

import array
import os
import platform as _platform
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .protocol import (
    FLAG_ERROR,
    PROTOCOL_VERSION,
    Frame,
    ProtocolError,
    encode_frame,
)
from .transport import BaseTransport, TransportClosed, connect_transport


class EngineError(RuntimeError):
    def __init__(self, code: str, message: str, suggestion: str = "", details: Optional[Dict[str, Any]] = None):
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.suggestion = suggestion
        self.details = details or {}


@dataclass
class FramePacket:
    sequence: int
    frame_index: int
    sim_time: float
    topology_version: int
    vertex_count: int
    positions: array.array
    stats: Dict[str, Any] = field(default_factory=dict)
    received_at: float = field(default_factory=time.monotonic)


@dataclass
class _Pending:
    event: threading.Event = field(default_factory=threading.Event)
    frame: Optional[Frame] = None
    closed: bool = False


def platform_tag() -> str:
    if sys.platform.startswith("win"):
        return "windows-x64"
    if sys.platform == "darwin":
        return "macos-x64"
    return "linux-x64"


def _array_le(values: Sequence[float], typecode: str) -> bytes:
    # numpy fast path: large animated collider buffers arrive as float32 arrays.
    if typecode == "f" and hasattr(values, "astype") and hasattr(values, "tobytes"):
        try:
            return values.astype("<f4", copy=False).tobytes()
        except Exception:
            pass
    arr = array.array(typecode, values)
    if sys.byteorder != "little":
        arr.byteswap()
    return arr.tobytes()


class EngineClient:
    def __init__(
        self,
        engine_path: str,
        log_dir: Optional[str] = None,
        backend: str = "auto",
        *,
        blender_version: str = "unknown",
    ) -> None:
        self.engine_path = str(engine_path)
        self.log_dir = str(log_dir or (Path(tempfile.gettempdir()) / "cloth_studio_ai_pro" / "logs"))
        self.backend = backend
        self.blender_version = blender_version

        self.capabilities: Dict[str, Any] = {}
        self.state: str = "DISCONNECTED"
        self.job_id: str = ""
        self.scene_id: str = ""
        self.last_progress: Dict[str, Any] = {}
        self.warnings: List[str] = []
        self.warning_events: List[Dict[str, Any]] = []
        self.last_error: Optional[Dict[str, Any]] = None
        self.engine_memory: Optional[Dict[str, Any]] = None
        self.log_path: Optional[str] = None

        self._transport: Optional[BaseTransport] = None
        self._proc: Optional[subprocess.Popen] = None
        self._reader: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._connected = False
        self._channel = ""
        self._token = ""
        self._stderr_file = None

        self._send_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._pending: Dict[int, _Pending] = {}
        self._next_request_id = 1
        self._send_sequence = 0
        self._command_seq = 0

        self._frame_cond = threading.Condition()
        self._latest_frame: Optional[FramePacket] = None
        self._frame_version = 0

    # ------------------------------------------------------------------ lifecycle
    @property
    def connected(self) -> bool:
        return self._connected

    def _make_channel(self) -> str:
        token = uuid.uuid4().hex
        if sys.platform.startswith("win"):
            return f"\\\\.\\pipe\\cloth_studio_ai_pro.{token}"
        # Keep Unix socket path well under sun_path limit (108 bytes).
        tmp = tempfile.gettempdir()
        if len(tmp) > 60:
            tmp = "/tmp"
        return os.path.join(tmp, f"csp_{token[:12]}.sock")

    def launch(self, timeout: float = 20.0) -> Dict[str, Any]:
        """Spawn cloth_engine, connect IPC and perform HELLO/CAPABILITIES handshake."""
        if self._connected:
            return self.capabilities
        if not os.path.isfile(self.engine_path):
            raise EngineError(
                "E_ENGINE_NOT_FOUND",
                f"engine executable not found: {self.engine_path}",
                "reinstall the add-on or build cloth_engine for this platform",
            )
        os.makedirs(self.log_dir, exist_ok=True)
        self._channel = self._make_channel()
        self._token = secrets.token_hex(16)
        stderr_path = os.path.join(self.log_dir, "engine_stderr.log")
        self._stderr_file = open(stderr_path, "a", encoding="utf-8", errors="replace")
        args = [
            self.engine_path,
            "--ipc",
            self._channel,
            "--token",
            self._token,
            "--log-dir",
            self.log_dir,
            "--backend",
            self.backend,
        ]
        kwargs: Dict[str, Any] = {}
        if sys.platform.startswith("win"):
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self._proc = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=self._stderr_file,
                cwd=self.log_dir,
                **kwargs,
            )
        except OSError as exc:
            self._stderr_file.close()
            self._stderr_file = None
            raise EngineError(
                "E_ENGINE_SPAWN",
                f"failed to start cloth_engine: {exc}",
                "check executable permissions and antivirus quarantine",
            ) from exc

        deadline = time.monotonic() + timeout
        transport = None
        last_exc: Optional[Exception] = None
        while True:
            remain = deadline - time.monotonic()
            if remain <= 0:
                break
            try:
                transport = connect_transport(self._channel, timeout=min(0.1, remain))
                break
            except TimeoutError as exc:
                last_exc = exc
            except Exception as exc:  # Windows/Linux connect failures before the pipe/socket appears
                last_exc = exc
            # Fail fast with the real stderr/log when the engine process exits early
            # (for example an invalid --backend value or a missing runtime DLL).
            code = self._proc.poll() if self._proc is not None else None
            if code is not None:
                tail = self.log_tail()
                self._cleanup_process()
                raise EngineError(
                    "E_ENGINE_EXIT",
                    f"engine exited with code {code} before accepting connection. Last log: {tail}",
                    "check the engine --backend setting, executable integrity and engine log",
                )
        if transport is None:
            tail = self.log_tail()
            self._cleanup_process()
            raise EngineError(
                "E_ENGINE_CONNECT",
                f"engine did not accept connection: {last_exc}. Last log: {tail}",
                "check the engine log and ensure the executable matches this platform",
            )
        self._transport = transport

        self._stop.clear()
        self._connected = True
        self._reader = threading.Thread(target=self._reader_loop, name="cloth_engine_reader", daemon=True)
        self._reader.start()

        try:
            caps = self.call(
                "HELLO",
                {
                    "client": "blender_addon",
                    "client_version": "0.11.0",
                    "blender_version": self.blender_version,
                    "session_token": self._token,
                    "platform": platform_tag(),
                },
                timeout=10.0,
            )
        except Exception:
            self.close(graceful=False)
            raise
        self.capabilities = caps
        mem = caps.get("engine_memory") if isinstance(caps, dict) else None
        if isinstance(mem, dict):
            self.engine_memory = dict(mem)
        return caps

    def _cleanup_process(self) -> None:
        proc = self._proc
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2.0)
            except Exception:
                pass
        self._proc = None
        if self._stderr_file is not None:
            try:
                self._stderr_file.close()
            except Exception:
                pass
            self._stderr_file = None

    def close(self, graceful: bool = True) -> None:
        if graceful and self._connected:
            try:
                self.call("SHUTDOWN", {}, timeout=3.0)
            except Exception:
                pass
        self._stop.set()
        self._connected = False
        self._fail_pending()
        transport = self._transport
        self._transport = None
        if transport is not None:
            try:
                transport.close()
            except Exception:
                pass
        if self._reader is not None and self._reader is not threading.current_thread():
            self._reader.join(timeout=2.0)
        self._reader = None
        proc = self._proc
        if proc is not None:
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=1.0)
            except Exception:
                pass
        self._proc = None
        if self._stderr_file is not None:
            try:
                self._stderr_file.close()
            except Exception:
                pass
            self._stderr_file = None
        if sys.platform != "win32" and self._channel:
            try:
                if os.path.exists(self._channel):
                    os.unlink(self._channel)
            except OSError:
                pass
        with self._frame_cond:
            self.state = "DISCONNECTED"
            self._frame_cond.notify_all()

    def __enter__(self) -> "EngineClient":
        self.launch()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def log_tail(self, lines: int = 20) -> str:
        """Tail of the newest engine log AND stderr log (a crashed child may only write stderr)."""
        candidates: List[Path] = []
        try:
            logs = sorted(Path(self.log_dir).glob("cloth_engine_*.log"),
                          key=lambda p: p.stat().st_mtime, reverse=True)
            if logs:
                candidates.append(logs[0])
            candidates.append(Path(self.log_dir) / "engine_stderr.log")
        except OSError:
            pass
        parts: List[str] = []
        for path in candidates:
            try:
                text = path.read_text(encoding="utf-8", errors="replace").splitlines()
                if text:
                    parts.append(f"{path.name}: " + " | ".join(text[-lines:]))
            except OSError:
                continue
        return " || ".join(parts) if parts else "(no engine log available)"

    # ------------------------------------------------------------------ I/O thread
    def _reader_loop(self) -> None:
        transport = self._transport
        while not self._stop.is_set() and transport is not None:
            try:
                frame = transport.recv_frame(timeout=0.5)
            except TransportClosed as exc:
                if not self._stop.is_set():
                    self._on_disconnected(f"engine connection closed: {exc}")
                return
            except ProtocolError as exc:
                if not self._stop.is_set():
                    self._on_disconnected(f"protocol error: {exc}")
                return
            except OSError as exc:
                if not self._stop.is_set():
                    self._on_disconnected(f"transport error: {exc}")
                return
            except Exception as exc:  # never let a reader-thread race leak a traceback
                if not self._stop.is_set():
                    self._on_disconnected(f"reader error: {exc}")
                return
            if frame is None:
                continue
            try:
                self._dispatch(frame)
            except Exception as exc:  # keep reader alive but surface fatal dispatch errors
                self._on_disconnected(f"dispatch error: {exc}")
                return

    def _dispatch(self, frame: Frame) -> None:
        ftype = frame.type
        payload = frame.payload
        if ftype == "FRAME_RESULT":
            n = int(payload.get("vertex_count", 0))
            if n <= 0 or len(frame.binary) < n * 12:
                raise ProtocolError("FRAME_RESULT binary length mismatch")
            arr = array.array("f")
            arr.frombytes(frame.binary[: n * 12])
            if sys.byteorder != "little":
                arr.byteswap()
            packet = FramePacket(
                sequence=frame.header.sequence,
                frame_index=int(payload.get("frame_index", 0)),
                sim_time=float(payload.get("sim_time", 0.0)),
                topology_version=int(payload.get("topology_version", 0)),
                vertex_count=n,
                positions=arr,
                stats=dict(payload.get("stats") or {}),
            )
            mem = packet.stats.get("engine_memory") if isinstance(packet.stats, dict) else None
            with self._frame_cond:
                self._latest_frame = packet
                if isinstance(mem, dict):
                    self.engine_memory = dict(mem)
                self._frame_version += 1
                self._frame_cond.notify_all()
            return
        if ftype == "STATE":
            mem = payload.get("engine_memory")
            with self._frame_cond:
                self.state = str(payload.get("state", self.state))
                jid = payload.get("job_id")
                if isinstance(jid, str) and jid:
                    self.job_id = jid
                if isinstance(mem, dict):
                    self.engine_memory = dict(mem)
                self._frame_cond.notify_all()
            return
        if ftype == "PROGRESS":
            with self._frame_cond:
                self.last_progress = dict(payload)
                self._frame_cond.notify_all()
            return
        if ftype == "WARNING":
            message = str(payload.get("message", payload))
            with self._frame_cond:
                self.warnings.append(message)
                self.warning_events.append(dict(payload))
                self._frame_cond.notify_all()
            return
        req_id = frame.header.request_id or int(frame.envelope.get("request_id", 0) or 0)
        with self._pending_lock:
            pending = self._pending.pop(req_id, None)
        if pending is not None:
            pending.frame = frame
            pending.event.set()
            return
        if ftype == "ERROR":
            with self._frame_cond:
                self.last_error = dict(payload)
                self._frame_cond.notify_all()
        # Otherwise an unsolicited push; ignore.

    def _on_disconnected(self, reason: str) -> None:
        self._connected = False
        with self._frame_cond:
            self.state = "DISCONNECTED"
            self.last_error = {"code": "E_IPC_CLOSED", "message": reason}
            self._frame_cond.notify_all()
        self._fail_pending()

    def _fail_pending(self) -> None:
        with self._pending_lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for p in pending:
            p.closed = True
            p.event.set()

    # ------------------------------------------------------------------ request/response
    def _alloc_request_id(self) -> int:
        with self._pending_lock:
            rid = self._next_request_id
            self._next_request_id += 1
            if self._next_request_id > 0xFFFFFFFF:
                self._next_request_id = 1
            return rid

    def call(
        self,
        type_name: str,
        payload: Optional[Dict[str, Any]] = None,
        *,
        binary: bytes = b"",
        timeout: float = 30.0,
        return_frame: bool = False,
    ) -> Any:
        if not self._connected or self._transport is None:
            raise EngineError("E_IPC_CLOSED", "engine is not connected", "start the engine first")
        req_id = self._alloc_request_id()
        pending = _Pending()
        with self._pending_lock:
            self._pending[req_id] = pending
        with self._send_lock:
            seq = self._send_sequence
            self._send_sequence = (self._send_sequence + 1) & 0xFFFFFFFF
            try:
                data = encode_frame(
                    type_name,
                    payload or {},
                    request_id=req_id,
                    job_id=self.job_id,
                    binary=binary,
                    sequence=seq,
                )
                self._transport.sendall(data)
            except (TransportClosed, OSError, ProtocolError) as exc:
                with self._pending_lock:
                    self._pending.pop(req_id, None)
                self._on_disconnected(f"send failed: {exc}")
                raise EngineError("E_IPC_CLOSED", f"failed to send {type_name}: {exc}", "restart the engine") from exc
        if not pending.event.wait(timeout):
            with self._pending_lock:
                self._pending.pop(req_id, None)
            raise EngineError(
                "E_TIMEOUT",
                f"{type_name} timed out after {timeout:.1f}s",
                "check engine log; the operation may still be running",
            )
        if pending.closed or pending.frame is None:
            raise EngineError("E_IPC_CLOSED", "engine disconnected while waiting for response", "check engine log")
        frame = pending.frame
        env = frame.envelope
        if (frame.header.flags & FLAG_ERROR) or frame.type == "ERROR":
            err = env.get("payload") if isinstance(env.get("payload"), dict) else {}
            raise EngineError(
                str(err.get("code", "E_INTERNAL")),
                str(err.get("message", "engine returned an error")),
                str(err.get("suggestion", "")),
                err.get("details") if isinstance(err.get("details"), dict) else None,
            )
        if return_frame:
            return frame
        result = env.get("payload")
        return result if isinstance(result, dict) else {}

    # ------------------------------------------------------------------ high-level API
    def create_scene(
        self,
        scene_id: str,
        positions: Sequence[float],
        triangles: Sequence[int],
        *,
        pins: Optional[List[Dict[str, Any]]] = None,
        seams: Optional[List[Dict[str, Any]]] = None,
        shears: Optional[List[Dict[str, Any]]] = None,
        collision_objects: Optional[List[Dict[str, Any]]] = None,
        mesh_colliders: Optional[List[Dict[str, Any]]] = None,
        topology_version: int = 1,
        unit: str = "m",
    ) -> Dict[str, Any]:
        pos_values = list(positions)
        tri_values = list(triangles)
        if len(pos_values) % 3 != 0 or len(tri_values) % 3 != 0:
            raise ValueError("positions must be 3*N and triangles must be 3*M")
        vertex_count = len(pos_values) // 3
        triangle_count = len(tri_values) // 3
        binary = _array_le(pos_values, "f") + _array_le(tri_values, "I")
        mesh_meta = []
        for mc in mesh_colliders or []:
            mp = list(mc.get("positions", []))
            mt = list(mc.get("triangles", []))
            if len(mp) % 3 != 0 or len(mt) % 3 != 0 or not mp or not mt:
                raise ValueError("mesh collider must contain positions[3*N] and triangles[3*M]")
            mesh_meta.append({
                "id": str(mc.get("id", "mesh_collider")),
                "vertex_count": len(mp) // 3,
                "triangle_count": len(mt) // 3,
            })
            binary += _array_le(mp, "f") + _array_le(mt, "I")
        payload = {
            "scene_id": scene_id,
            "unit": unit,
            "up_axis": "Y",
            "topology_version": int(topology_version),
            "vertex_count": vertex_count,
            "triangle_count": triangle_count,
            "pins": pins or [],
            "seams": seams or [],
            "shears": shears or [],
            "collision_objects": collision_objects or [],
            "mesh_colliders": mesh_meta,
        }
        resp = self.call("CREATE_SCENE", payload, binary=binary, timeout=30.0)
        self.scene_id = scene_id
        self.clear_preview()
        # The STATE("SCENE_READY") push follows SCENE_CREATED; wait for it so
        # callers never observe a stale local state (v0.2.0).
        self._wait_or_current(("SCENE_READY", "READY"), timeout=5.0)
        return resp

    def update_mesh_colliders(self, mesh_colliders: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
        """Replace the geometry of existing mesh colliders while keeping cloth state.

        Each entry: {"id": str, "positions": float32[3*N], "triangles": uint32[3*M]}.
        Used for moving / animated collision objects (e.g. body pushed through clothes).
        """
        mesh_meta = []
        binary = b""
        for mc in mesh_colliders:
            mp = list(mc.get("positions", []))
            mt = list(mc.get("triangles", []))
            if len(mp) % 3 != 0 or len(mt) % 3 != 0 or not mp or not mt:
                raise ValueError("mesh collider must contain positions[3*N] and triangles[3*M]")
            mesh_meta.append({
                "id": str(mc.get("id", "mesh_collider")),
                "vertex_count": len(mp) // 3,
                "triangle_count": len(mt) // 3,
            })
            binary += _array_le(mp, "f") + _array_le(mt, "I")
        if not mesh_meta:
            return {"updated": 0, "status": "skipped"}
        return self.call("UPDATE_COLLIDERS", {"mesh_colliders": mesh_meta}, binary=binary, timeout=30.0)

    def update_collider_deform(
        self,
        colliders: Sequence[Dict[str, Any]],
        pin_targets: Optional[Sequence[float]] = None,
    ) -> Dict[str, Any]:
        """Update world-space vertices of animated mesh colliders (topology unchanged).

        BVH bounds are refit in place instead of rebuilding triangles. Optional
        pin_targets float32[3*P] atomically move fixed pins that follow the mesh.
        """
        entries = []
        binary = b""
        for mc in colliders:
            mp = mc.get("positions")
            if mp is None:
                raise ValueError("deform collider needs positions")
            # runtime passes a float32 ndarray shaped (N, 3); len() would give N
            # (and vertex_count N//3) instead of 3*N floats / N vertices.
            n_float = int(mp.size) if hasattr(mp, "size") else len(mp)
            if n_float % 3 != 0 or n_float == 0:
                raise ValueError("deform collider positions must be float32[3*N]")
            cid = str(mc.get("id", ""))
            if not cid:
                raise ValueError("deform collider needs id")
            entries.append({"id": cid, "vertex_count": n_float // 3})
            binary += _array_le(mp, "f")
        pin_count = 0
        if pin_targets is not None:
            # runtime passes a float32 ndarray shaped (P, 3); len() would give P
            # instead of 3*P, so use .size when available (also accepts flat arrays/lists).
            np_float = int(pin_targets.size) if hasattr(pin_targets, "size") else len(pin_targets)
            if np_float % 3 != 0 or np_float == 0:
                raise ValueError("pin_targets must be float32[3*P] and non-empty")
            pin_count = np_float // 3
            binary += _array_le(pin_targets, "f")
        if not entries and pin_count == 0:
            return {"updated": 0, "pin_count": 0, "status": "skipped"}
        payload = {"colliders": entries, "pin_count": pin_count}
        return self.call("UPDATE_COLLIDER_DEFORM", payload, binary=binary, timeout=15.0)

    def update_pin_targets(self, pin_targets: Sequence[float]) -> Dict[str, Any]:
        """Move existing fixed pins to new world-space targets (no collider geometry change)."""
        # Accept both flat float32[3*P] sequences and (P, 3) ndarrays from runtime.
        n_float = int(pin_targets.size) if hasattr(pin_targets, "size") else len(pin_targets)
        if n_float % 3 != 0 or n_float == 0:
            raise ValueError("pin_targets must be float32[3*P] and non-empty")
        payload = {"pin_count": n_float // 3}
        return self.call("UPDATE_PIN_TARGETS", payload, binary=_array_le(pin_targets, "f"), timeout=15.0)

    def update_collider_transforms(self, colliders: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
        """Update rigid transforms of existing mesh colliders without rebuilding their BVH.

        Each entry: {"id": str, "matrix": row-major 4x4 delta in engine coordinates}.
        Fast path used while dragging/moving a character or collider object.
        """
        payload = {"colliders": [
            {"id": str(c.get("id", "")), "matrix": [float(v) for v in c.get("matrix", [])]}
            for c in colliders
        ]}
        if not payload["colliders"]:
            return {"updated": 0, "status": "skipped"}
        return self.call("UPDATE_COLLIDER_TRANSFORMS", payload, timeout=15.0)

    def set_simulation(self, scene_id: str, config: Dict[str, Any]) -> Dict[str, Any]:
        payload = dict(config)
        payload["scene_id"] = scene_id
        resp = self.call("SET_SIMULATION", payload, timeout=10.0)
        # CONFIG_APPLIED is followed by STATE("READY"); keep local state in sync.
        self._wait_or_current(("READY",), timeout=5.0)
        return resp

    def _control(self, name: str, extra: Optional[Dict[str, Any]] = None, timeout: float = 15.0) -> Dict[str, Any]:
        self._command_seq += 1
        payload: Dict[str, Any] = {"job_id": self.job_id, "command_seq": self._command_seq}
        if extra:
            payload.update(extra)
        resp = self.call(name, payload, timeout=timeout)
        if isinstance(resp.get("job_id"), str) and resp["job_id"]:
            self.job_id = resp["job_id"]
        return resp

    def _wait_or_current(self, expected: Sequence[str], timeout: float = 5.0) -> str:
        """Wait for the STATE push that follows an ACK; tolerate already-current state."""
        state = self.wait_for_state(expected, timeout=timeout)
        return state

    def start(self, job_id: str = "") -> Dict[str, Any]:
        payload: Dict[str, Any] = {}
        if job_id:
            payload["job_id"] = job_id
        resp = self.call("START", payload, timeout=15.0)
        if isinstance(resp.get("job_id"), str) and resp["job_id"]:
            self.job_id = resp["job_id"]
        self._wait_or_current(("RUNNING",))
        return resp

    def pause(self) -> Dict[str, Any]:
        resp = self._control("PAUSE")
        self._wait_or_current(("PAUSED",))
        return resp

    def resume(self) -> Dict[str, Any]:
        resp = self._control("RESUME")
        self._wait_or_current(("RUNNING",))
        return resp

    def step(self, steps: int = 1) -> Dict[str, Any]:
        resp = self._control("STEP", {"steps": int(steps)}, timeout=30.0)
        self._wait_or_current(("PAUSED",))
        return resp

    def stop(self) -> Dict[str, Any]:
        resp = self._control("STOP")
        if self.state in ("STOPPED", "READY", "SCENE_READY", "CONNECTED"):
            return resp
        self._wait_or_current(("STOPPED",))
        return resp

    def reset(self) -> Dict[str, Any]:
        resp = self._control("RESET")
        self._wait_or_current(("READY",))
        self.job_id = ""
        return resp

    def grab(self, indices: Sequence[int], target: Sequence[float],
             offsets: Optional[Sequence[float]] = None) -> Dict[str, Any]:
        """Pin a patch of cloth vertices to an engine-space target (mouse drag)."""
        extra: Dict[str, Any] = {
            "active": True,
            "indices": [int(i) for i in indices],
            "target": [float(target[0]), float(target[1]), float(target[2])],
        }
        if offsets is not None:
            extra["offsets"] = [float(v) for v in offsets]
        return self._control("GRAB", extra)

    def release_grab(self) -> Dict[str, Any]:
        """Release the grabbed patch; vertices keep their last drag velocity."""
        return self._control("GRAB", {"active": False})

    def bake(
        self,
        cache_path: str,
        frame_start: int,
        frame_end: int,
        *,
        overwrite: bool = False,
        reset: bool = True,
        fps_num: int = 30,
        fps_den: int = 1,
        timeout: float = 600.0,
    ) -> Dict[str, Any]:
        payload = {
            "job_id": self.job_id,
            "cache_path": str(cache_path),
            "frame_start": int(frame_start),
            "frame_end": int(frame_end),
            "overwrite": bool(overwrite),
            "reset": bool(reset),
            "fps_num": int(fps_num),
            "fps_den": int(fps_den),
        }
        resp = self.call("BAKE", payload, timeout=timeout)
        # BAKE_DONE is followed by a STATE("bake_done") push setting state READY.
        self.wait_for_state(("READY",), timeout=5.0)
        return resp

    def bake_cancel(self) -> Dict[str, Any]:
        return self.call("BAKE_CANCEL", {"job_id": self.job_id}, timeout=10.0)

    def inverse_fit(
        self,
        target_positions: Sequence[float],
        *,
        iterations: int = 6,
        steps: int = 8,
        learning_rate: float = 0.5,
        timeout: float = 300.0,
    ) -> Tuple[Dict[str, Any], array.array, array.array]:
        """Run iterative inverse fitting toward engine-space target positions.

        Returns (payload, best_simulated_positions, best_rest_positions).
        """
        vals = list(target_positions)
        if len(vals) % 3 != 0 or not vals:
            raise ValueError("target_positions must be 3*N floats")
        arr = array.array("f", vals)
        if sys.byteorder != "little":
            arr.byteswap()
        frame = self.call(
            "INVERSE_FIT",
            {
                "iterations": int(iterations),
                "steps": int(steps),
                "learning_rate": float(learning_rate),
            },
            binary=arr.tobytes(),
            timeout=timeout,
            return_frame=True,
        )
        n3 = len(vals)
        need = n3 * 2 * 4
        if len(frame.binary) < need:
            raise ProtocolError("INVERSE_FIT binary length mismatch")
        out = array.array("f")
        out.frombytes(frame.binary[:need])
        if sys.byteorder != "little":
            out.byteswap()
        sim = array.array("f", out[:n3])
        rest = array.array("f", out[n3:need])
        payload = frame.envelope.get("payload")
        return (payload if isinstance(payload, dict) else {}), sim, rest

    # ------------------------------------------------------------------ frame access
    def frame_snapshot(self) -> Tuple[int, Optional[FramePacket]]:
        with self._frame_cond:
            return self._frame_version, self._latest_frame

    def take_warnings(self) -> List[str]:
        """Return and clear queued WARNING messages for plugin UI display."""
        with self._frame_cond:
            items = list(self.warnings)
            self.warnings.clear()
            self.warning_events.clear()
            return items

    def warning_snapshot(self) -> List[Dict[str, Any]]:
        """Copy of structured WARNING payloads received so far (not cleared)."""
        with self._frame_cond:
            return [dict(item) for item in self.warning_events]

    def latest_frame(self) -> Optional[FramePacket]:
        with self._frame_cond:
            return self._latest_frame

    def clear_preview(self) -> None:
        """Drop any stale preview frame (called on scene replacement / reset)."""
        with self._frame_cond:
            self._latest_frame = None
            self._frame_version += 1
            self._frame_cond.notify_all()

    def wait_frame_after(self, version: int, timeout: float = 1.0) -> Optional[FramePacket]:
        deadline = time.monotonic() + timeout
        with self._frame_cond:
            while self._frame_version <= version:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._frame_cond.wait(timeout=remaining)
            return self._latest_frame

    def wait_for_state(self, states: Sequence[str], timeout: float = 5.0) -> str:
        deadline = time.monotonic() + timeout
        with self._frame_cond:
            while self.state not in states:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return self.state
                self._frame_cond.wait(timeout=remaining)
            return self.state
