"""Runtime state shared by operators, panels, timers and cache playback."""
from __future__ import annotations

import json
import math
import os
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import bpy

from .bridge import EngineClient, EngineError, FramePacket
from .cache import CspcError, CspcReader
from .errors import humanize_error
from .display_smoothing import DisplaySmoother

active_client: Optional[EngineClient] = None
# Decouple the 60 Hz viewport refresh from the solver's packet rate.  While a
# real garment is dragged the engine can deliver frames at 30-50 Hz; the
# smoother predicts/heads each packet slightly and applies interpolated poses
# on every timer tick so the mesh never freezes between packets.
_display_smoother = DisplaySmoother()
_display_parts: List[Dict[str, Any]] = []
_display_smoothing_enabled = os.environ.get("CLOTH_STUDIO_DISPLAY_SMOOTHING", "1") not in ("0", "false", "False")
last_applied_frame_version: int = 0
_cache_reader: Optional[CspcReader] = None
_cache_reader_path: str = ""
_active_cloth_parts: List[Dict[str, Any]] = []
# Local-space vertex coordinates of every cloth object at scene submission
# ("frame 0 / 最开始的样子"). Used by the one-click reset operator to restore
# the visible Blender mesh as well as the engine solver.
_initial_cloth_vertices: Dict[str, Tuple[int, Any]] = {}
_collider_move_sig: Dict[str, tuple] = {}
_collider_base_world: Dict[str, list] = {}
_pending_geom_updates: set = set()
_collider_deform_sigs: Dict[str, tuple] = {}
_last_geom_update: float = 0.0
_last_deform_change_time: float = 0.0
_was_playing: bool = False
_last_seen_frame: int = -1
_active_cloth_sig: tuple = ()
# Animated collider follow state (v0.9.0). Colliders are streamed as world-space
# vertex arrays on an unchanged topology, and pins can follow their local skin
# displacement so garment waistbands stay on a moving character.
_collider_topology: Dict[str, int] = {}
_collider_rest_positions: Dict[str, Any] = {}
_collider_current_positions: Dict[str, Any] = {}
_scene_rest_positions: Any = None
_pin_indices: List[int] = []
_pin_rest_targets: Any = None
_pin_bindings: Optional[List[List[Tuple[str, int, float]]]] = None
_pin_bound_names: set = set()
_PIN_FOLLOW_MAX_DISTANCE = 0.35
_active_pin_indices: List[int] = []
_active_pin_weights: List[float] = []
_pin_sync_busy: bool = False

# Background collider/grab transport: Blender's main thread only enqueues tiny tasks
# and never waits for engine round-trips, so playback/drag FPS stays unaffected.
_sync_cond = threading.Condition()
_sync_tasks: List[list] = []
_sync_generation: int = 0
_sync_busy: bool = False
_sync_worker: Optional[threading.Thread] = None
# Preview/input polling cadence: 60 Hz so engine frames and mouse grabs are
# picked up on the very next redraw instead of waiting up to 50ms (20 Hz).
# _timer_tick itself costs ~0.04-1.3ms on the main thread (see fps guard test).
_TIMER_INTERVAL = 1.0 / 60.0
# The sidebar buttons and live monitor read props.state_text / perf_* every
# draw.  Tagging VIEW_3D areas at a bounded 10 Hz keeps those controls in sync
# with the real engine state without adding per-frame redraw pressure.
_UI_REDRAW_INTERVAL = 0.10
_last_ui_redraw: float = 0.0
_sync_error: str = ""
GEOM_IDLE_DELAY = 0.6
# Workbench performance monitor state (live preview FPS is measured over a
# short wall-clock window of accepted preview packets; step_ms comes from the
# engine FRAME_RESULT stats).
_PERF_WINDOW_SECONDS = 0.5
_PERF_HISTORY_SIZE = 16
_perf_window_start: float = time.perf_counter()
_perf_packet_count: int = 0
_perf_last_packet_time: float = 0.0
_perf_step_history: List[float] = []
# Real timestamped telemetry samples for the 1s / 10s / 60s Diagnostics curves.
_PERF_SAMPLE_LIMIT = 6000
_perf_samples: List[Dict[str, float]] = []
_perf_series_cache: Dict[tuple, Dict[str, Any]] = {}

STATE_LABELS = {
    "DISCONNECTED": "未连接",
    "CONNECTED": "已连接",
    "SCENE_READY": "场景已就绪",
    "READY": "就绪",
    "RUNNING": "运行中",
    "PAUSED": "已暂停",
    "STOPPED": "已停止",
    "BAKING": "烘焙中",
    "ERROR": "错误",
}


def platform_dir_name() -> str:
    if sys.platform.startswith("win"):
        return "windows-x64"
    if sys.platform == "darwin":
        return "macos-x64"
    return "linux-x64"


def engine_binary_name() -> str:
    return "cloth_engine.exe" if sys.platform.startswith("win") else "cloth_engine"


def find_engine_path(props) -> str:
    explicit = bpy.path.abspath(props.engine_path) if props.engine_path else ""
    if explicit and os.path.isfile(explicit):
        return explicit
    addon_dir = Path(__file__).resolve().parent
    bundled = addon_dir / "bin" / platform_dir_name() / engine_binary_name()
    if bundled.is_file():
        return str(bundled)
    # Development fallback when running from the source tree.
    root = addon_dir.parent
    for candidate in (
        root / "engine" / "build-linux" / "bin" / "cloth_engine",
        root / "engine" / "build-windows" / "bin" / "Release" / "cloth_engine.exe",
        root / "engine" / "build-windows" / "bin" / "cloth_engine.exe",
    ):
        if candidate.is_file():
            return str(candidate)
    return str(bundled)


def default_cache_path(scene) -> str:
    if bpy.data.filepath:
        base = Path(bpy.data.filepath).with_suffix("")
        return str(base) + "_cloth_cache.cspc"
    return str(Path(tempfile.gettempdir()) / "cloth_studio_ai_pro" / "cloth_cache.cspc")


def default_log_dir() -> str:
    return str(Path(tempfile.gettempdir()) / "cloth_studio_ai_pro" / "logs")


def error_record(exc: Exception) -> Dict[str, str]:
    """Return {summary, action, detail} for any exception (raw detail retained)."""
    if isinstance(exc, EngineError):
        return humanize_error(exc.code, exc.message, exc.suggestion)
    if isinstance(exc, CspcError):
        return humanize_error(exc.code, exc.message)
    raw = f"{type(exc).__name__}: {exc}"
    record = humanize_error("", raw)
    record["detail"] = raw
    return record


def format_error(exc: Exception) -> str:
    """Chinese human-readable message + action + original technical detail."""
    record = error_record(exc)
    return f"{record['summary']}\n处理：{record['action']}\n详情：{record['detail']}"


def _memory_number(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    val = float(value)
    if not math.isfinite(val) or val < 0.0:
        return 0.0
    return val


def apply_engine_memory(props, client_or_memory) -> None:
    """Update Diagnostics memory fields from client.engine_memory or a payload."""
    memory = getattr(client_or_memory, "engine_memory", client_or_memory)
    if not isinstance(memory, dict):
        return
    props.diag_engine_rss_mb = _memory_number(memory.get("rss_mb"))
    props.diag_engine_peak_mb = _memory_number(memory.get("peak_rss_mb"))


def apply_client_warnings(props, client) -> list:
    """Drain queued engine WARNING messages into the user-visible property."""
    try:
        items = client.take_warnings()
    except Exception:
        return []
    if items:
        props.last_warning = "；".join(str(item) for item in items)
    return items


def reset_engine_memory_props(props) -> None:
    props.diag_engine_rss_mb = 0.0
    props.diag_engine_peak_mb = 0.0


def reset_perf_runtime(now: Optional[float] = None) -> None:
    """Reset only the in-memory performance monitor accumulators."""
    global _perf_window_start, _perf_packet_count, _perf_last_packet_time
    _perf_window_start = time.perf_counter() if now is None else float(now)
    _perf_packet_count = 0
    _perf_last_packet_time = 0.0
    _perf_step_history.clear()
    _perf_samples.clear()
    _perf_series_cache.clear()


def reset_perf_props(props) -> None:
    """Clear live performance fields shown in the workbench footer."""
    reset_perf_runtime()
    values = {
        "perf_frame": 0,
        "perf_step_ms": 0.0,
        "perf_fps": 0.0,
        "perf_collisions": 0,
        "perf_self_collisions": 0,
        "perf_constraint_error": 0.0,
        "perf_backend": "",
        "perf_gpu_used": False,
        "perf_quality_level": 0,
        "perf_substeps": 0,
        "perf_iterations": 0,
        "perf_sparkline": "",
    }
    for name, value in values.items():
        if hasattr(props, name):
            setattr(props, name, value)


def _perf_sparkline(values: List[float]) -> str:
    if not values:
        return ""
    blocks = "▁▂▃▄▅▆▇█"
    peak = max(values)
    if peak <= 0.0:
        return blocks[0] * len(values)
    return "".join(blocks[min(7, max(0, int(round(7.0 * v / peak))))] for v in values)


def update_perf_props(props, stats: dict, frame_index: int, now: Optional[float] = None) -> None:
    """Write real engine telemetry into workbench performance properties."""
    global _perf_window_start, _perf_packet_count, _perf_last_packet_time
    if not hasattr(props, "perf_step_ms"):
        return
    st = stats or {}
    current = time.perf_counter() if now is None else float(now)
    step_ms = float(st.get("step_ms", 0.0) or 0.0)
    props.perf_frame = int(frame_index)
    props.perf_step_ms = max(0.0, step_ms)
    props.perf_collisions = int(st.get("collisions", 0) or 0)
    props.perf_self_collisions = int(st.get("self_collisions", 0) or 0)
    props.perf_constraint_error = max(0.0, float(st.get("constraint_max_error", 0.0) or 0.0))
    gpu_used = bool(st.get("gpu_used", False)) and str(st.get("backend", "")).lower() == "opencl"
    props.perf_gpu_used = gpu_used
    props.perf_backend = "GPU (OpenCL)" if gpu_used else "CPU"
    props.perf_quality_level = int(st.get("quality_level", 0) or 0)
    if "substeps" in st:
        props.perf_substeps = int(st.get("substeps", 0) or 0)
    if "iterations" in st:
        props.perf_iterations = int(st.get("iterations", 0) or 0)
    _perf_step_history.append(max(0.0, step_ms))
    while len(_perf_step_history) > _PERF_HISTORY_SIZE:
        _perf_step_history.pop(0)
    props.perf_sparkline = _perf_sparkline(_perf_step_history)
    _perf_packet_count += 1
    elapsed = current - _perf_window_start
    if elapsed >= _PERF_WINDOW_SECONDS and elapsed > 0.0:
        props.perf_fps = _perf_packet_count / elapsed
        _perf_window_start = current
        _perf_packet_count = 0
    prev_packet_time = _perf_last_packet_time
    inst_fps = 0.0
    if prev_packet_time > 0.0:
        dt_packet = current - prev_packet_time
        if 1e-5 < dt_packet < 2.0:
            inst_fps = 1.0 / dt_packet
    if inst_fps <= 0.0:
        inst_fps = float(getattr(props, "perf_fps", 0.0) or 0.0)
    _perf_samples.append({
        "t": float(current),
        "step_ms": max(0.0, step_ms),
        "fps": float(inst_fps),
        "collisions": float(props.perf_collisions),
        "self_collisions": float(props.perf_self_collisions),
        "frame": float(frame_index),
        "rss_mb": float(getattr(props, "diag_engine_rss_mb", 0.0) or 0.0),
    })
    if len(_perf_samples) > _PERF_SAMPLE_LIMIT:
        del _perf_samples[: len(_perf_samples) - _PERF_SAMPLE_LIMIT]
    _perf_series_cache.clear()
    _perf_last_packet_time = current


def _sparkline_values(values: List[float]) -> str:
    if not values:
        return ""
    blocks = "▁▂▃▄▅▆▇█"
    lo = min(values)
    hi = max(values)
    if hi - lo <= 1e-9:
        return blocks[3] * len(values)
    return "".join(blocks[min(7, max(0, int(round(7.0 * (v - lo) / (hi - lo)))))] for v in values)


def perf_series(window_key: str = "10S", metric: str = "step_ms",
                max_points: int = 48, now: Optional[float] = None) -> Dict[str, Any]:
    """Return a real sampled curve for the Diagnostics page.

    Samples are appended only when FRAME_RESULT packets arrive, so an idle
    engine yields an empty/insufficient series instead of fabricated motion.
    """
    seconds = {"1S": 1.0, "10S": 10.0, "60S": 60.0}.get(str(window_key), 10.0)
    current = time.perf_counter() if now is None else float(now)
    key = (str(window_key), str(metric), int(max_points), len(_perf_samples),
           round(_perf_samples[-1]["t"], 4) if _perf_samples else 0.0)
    cached = _perf_series_cache.get(key)
    if cached is not None:
        return cached
    start_t = current - seconds
    rows = [row for row in _perf_samples if row.get("t", 0.0) >= start_t]
    result: Dict[str, Any] = {
        "window": str(window_key), "window_seconds": seconds, "metric": metric,
        "ready": False, "sample_count": len(rows), "text": "", "buckets": 0,
        "min": 0.0, "max": 0.0, "avg": 0.0, "current": 0.0,
    }
    if len(rows) < 2:
        _perf_series_cache[key] = result
        return result
    values = [float(row.get(metric, 0.0) or 0.0) for row in rows]
    # Bucket by real time so a 60s window at 60Hz remains readable (<=48 chars).
    buckets = min(int(max_points), len(values))
    result["buckets"] = buckets
    bvals: List[float] = []
    for b in range(buckets):
        a = (b * len(values)) // buckets
        c = ((b + 1) * len(values)) // buckets
        seg = values[a:max(a + 1, c)]
        bvals.append(sum(seg) / max(1, len(seg)) if str(metric) != "step_ms" else max(seg))
    result.update({
        "ready": True,
        "text": _sparkline_values(bvals),
        "min": min(values), "max": max(values),
        "avg": sum(values) / len(values), "current": values[-1],
        "duration": max(rows[0].get("t", 0.0), rows[-1].get("t", 0.0)) - min(rows[0].get("t", 0.0), rows[-1].get("t", 0.0)),
    })
    _perf_series_cache[key] = result
    return result


def get_client() -> Optional[EngineClient]:
    global active_client
    return active_client


def set_client(client: Optional[EngineClient]) -> None:
    global active_client
    active_client = client


def ensure_client(context, props) -> EngineClient:
    """Return a connected EngineClient, launching the engine if needed."""
    global active_client, last_applied_frame_version
    if active_client is not None and active_client.connected:
        return active_client
    if active_client is not None:
        # Previous engine died or handshake failed; clean up its process/log first.
        close_client()
    engine_path = find_engine_path(props)
    if not os.path.isfile(engine_path):
        raise EngineError(
            "E_ENGINE_NOT_FOUND",
            f"找不到引擎可执行文件: {engine_path}",
            "请重新安装扩展包，或在「诊断」页的「引擎与连接」卡片中指定正确路径",
        )
    # Extension zips may not preserve the executable bit on Linux/macOS after
    # Blender extracts them; restore it for the bundled engine when needed.
    if not sys.platform.startswith("win") and not os.access(engine_path, os.X_OK):
        try:
            os.chmod(engine_path, os.stat(engine_path).st_mode | 0o111)
        except OSError:
            pass
    client = EngineClient(
        engine_path,
        log_dir=default_log_dir(),
        backend=props.backend,
        blender_version=".".join(str(v) for v in bpy.app.version),
    )
    client.launch(timeout=20.0)
    active_client = client
    reset_display_smoothing()
    last_applied_frame_version = 0
    props.last_warning = ""
    props.log_path = default_log_dir()
    ensure_timer()
    return client


def reset_display_smoothing() -> None:
    _display_smoother.reset()
    _display_parts.clear()


def close_client() -> None:
    global active_client
    client = active_client
    active_client = None
    reset_display_smoothing()
    reset_perf_runtime()
    if client is not None:
        try:
            client.close(graceful=True)
        except Exception:
            pass


def ensure_timer() -> None:
    try:
        if not bpy.app.timers.is_registered(_timer_tick):
            bpy.app.timers.register(_timer_tick, first_interval=_TIMER_INTERVAL)
    except Exception:
        pass


def tag_workbench_redraw(now: Optional[float] = None) -> bool:
    """Bounded-rate redraw so workbench controls track the live engine state.

    Returns True when a redraw tag was actually issued this call.  Safe to call
    from tests and background contexts without windows.
    """
    global _last_ui_redraw
    current = time.perf_counter() if now is None else float(now)
    if (current - _last_ui_redraw) < _UI_REDRAW_INTERVAL:
        return False
    _last_ui_redraw = current
    tagged = False
    try:
        wm = getattr(bpy.context, "window_manager", None)
        for win in (getattr(wm, "windows", None) or ()):
            try:
                screen = getattr(win, "screen", None)
                for area in (getattr(screen, "areas", None) or ()):
                    if getattr(area, "type", "") == "VIEW_3D":
                        area.tag_redraw()
                        tagged = True
            except Exception:
                continue
    except Exception:
        pass
    return tagged


def _animation_playing(context=None) -> bool:
    try:
        context = context or bpy.context
        screen = getattr(context, "screen", None)
        return bool(getattr(screen, "is_animation_playing", False))
    except Exception:
        return False


def _sync_worker_loop() -> None:
    global _sync_busy, _sync_error
    while True:
        with _sync_cond:
            while not _sync_tasks:
                _sync_cond.wait(timeout=0.5)
            kind, client, gen, payload = _sync_tasks.pop(0)
            _sync_busy = True
        try:
            if gen == _sync_generation and getattr(client, "connected", False):
                if kind == "transforms":
                    client.update_collider_transforms(list(payload.values()))
                elif kind == "mesh":
                    client.update_mesh_colliders(payload)
                elif kind == "deform":
                    client.update_collider_deform(
                        list(payload["colliders"].values()), payload.get("pin_targets"))
                elif kind == "pins":
                    client.update_pin_targets(payload)
                elif kind == "grab":
                    client.grab(payload["indices"], payload["target"], payload["offsets"])
                elif kind == "release_grab":
                    client.release_grab()
        except Exception as exc:
            with _sync_cond:
                _sync_error = f"碰撞体/抓取后台同步失败: {format_error(exc)}"
        finally:
            with _sync_cond:
                _sync_busy = False
                _sync_cond.notify_all()


def _enqueue_sync(kind: str, client, payload) -> None:
    global _sync_worker
    with _sync_cond:
        gen = _sync_generation
        if kind == "transforms":
            entries = {str(e.get("id", "")): e for e in payload}
            if (_sync_tasks and _sync_tasks[-1][0] == "transforms"
                    and _sync_tasks[-1][1] is client and _sync_tasks[-1][2] == gen):
                _sync_tasks[-1][3].update(entries)
            else:
                _sync_tasks.append(["transforms", client, gen, entries])
        elif kind == "deform":
            entries = {str(e.get("id", "")): e for e in payload.get("colliders", [])}
            pins = payload.get("pin_targets")
            if (_sync_tasks and _sync_tasks[-1][0] == "deform"
                    and _sync_tasks[-1][1] is client and _sync_tasks[-1][2] == gen):
                last_payload = _sync_tasks[-1][3]
                last_payload["colliders"].update(entries)
                if pins is not None:
                    last_payload["pin_targets"] = pins
            else:
                _sync_tasks.append(["deform", client, gen, {"colliders": entries, "pin_targets": pins}])
        elif kind == "pins":
            if (_sync_tasks and _sync_tasks[-1][0] == "pins"
                    and _sync_tasks[-1][1] is client and _sync_tasks[-1][2] == gen):
                _sync_tasks[-1][3] = payload
            else:
                _sync_tasks.append(["pins", client, gen, payload])
        elif kind == "grab":
            if (_sync_tasks and _sync_tasks[-1][0] == "grab"
                    and _sync_tasks[-1][1] is client and _sync_tasks[-1][2] == gen):
                _sync_tasks[-1][3] = payload
            else:
                _sync_tasks.append(["grab", client, gen, payload])
        elif kind == "release_grab":
            while (_sync_tasks and _sync_tasks[-1][0] == "grab"
                   and _sync_tasks[-1][1] is client and _sync_tasks[-1][2] == gen):
                _sync_tasks.pop()
            _sync_tasks.append(["release_grab", client, gen, None])
        else:
            _sync_tasks.append([kind, client, gen, payload])
        if _sync_worker is None or not _sync_worker.is_alive():
            _sync_worker = threading.Thread(target=_sync_worker_loop, name="cloth_engine_sync", daemon=True)
            _sync_worker.start()
        _sync_cond.notify()


def enqueue_grab(client, indices, target, offsets=None) -> None:
    _enqueue_sync("grab", client, {
        "indices": [int(i) for i in indices],
        "target": [float(target[0]), float(target[1]), float(target[2])],
        "offsets": [float(v) for v in offsets] if offsets is not None else None,
    })


def enqueue_release_grab(client) -> None:
    _enqueue_sync("release_grab", client, None)


def _clear_sync_tasks() -> None:
    global _sync_generation
    with _sync_cond:
        _sync_generation += 1
        _sync_tasks.clear()
        _sync_cond.notify_all()


def _drain_sync_tasks(timeout: float = 2.0) -> None:
    """Invalidate queued sync tasks and wait (briefly) for an in-flight request."""
    global _sync_generation
    deadline = time.monotonic() + float(timeout)
    with _sync_cond:
        _sync_generation += 1
        _sync_tasks.clear()
        _sync_cond.notify_all()
        while _sync_busy:
            remain = deadline - time.monotonic()
            if remain <= 0.0:
                break
            _sync_cond.wait(remain)


def _take_sync_error() -> str:
    global _sync_error
    with _sync_cond:
        err = _sync_error
        _sync_error = ""
    return err


def _timer_tick():
    global last_applied_frame_version
    client = active_client
    if client is None:
        return None
    scene = getattr(bpy.context, "scene", None)
    if scene is None:
        return 0.1 if client.connected else None
    props = getattr(scene, "cloth_studio", None)
    if props is None:
        return None
    try:
        props.state_text = STATE_LABELS.get(client.state, client.state)
        try:
            if (hasattr(props, "perf_fps") and float(props.perf_fps) > 0.0
                    and _perf_last_packet_time > 0.0
                    and time.perf_counter() - _perf_last_packet_time > 1.0):
                props.perf_fps = 0.0
        except Exception:
            pass
        apply_engine_memory(props, client)
        apply_client_warnings(props, client)
        if client.last_error:
            err_exc = EngineError(
                str(client.last_error.get("code", "E_INTERNAL")),
                str(client.last_error.get("message", "")),
                str(client.last_error.get("suggestion", "")),
            )
            props.last_error = format_error(err_exc)
            props.last_error_detail = error_record(err_exc)["detail"]
        progress = client.last_progress
        if progress:
            phase = progress.get("phase", "")
            cur = progress.get("current", 0)
            total = progress.get("total", 0)
            if phase == "bake":
                props.progress_text = f"烘焙 {cur}/{total} 帧"
        try:
            context_now = bpy.context
            cur_objs = collect_cloth_objects(context_now, props)
            cur_sig = tuple(o.name for o in cur_objs)
            if cur_objs and cur_sig != _active_cloth_sig and client.state in ("RUNNING", "PAUSED", "READY"):
                props.use_cache_playback = False
                prepare_scene(context_now, props, client)
                client.start()
                props.last_error = ""
        except Exception as part_exc:
            props.last_error = f"布料集合自动更新失败: {format_error(part_exc)}"
            props.last_error_detail = error_record(part_exc)["detail"]
        sync_err = _take_sync_error()
        if sync_err:
            props.last_error = sync_err
            props.last_error_detail = sync_err
        try:
            sync_moving_colliders(bpy.context, props, client)
        except Exception as sync_exc:
            props.last_error = f"移动碰撞体同步失败: {format_error(sync_exc)}"
            props.last_error_detail = error_record(sync_exc)["detail"]
        version, packet = client.frame_snapshot()
        if props.use_cache_playback:
            reset_display_smoothing()
        # While timeline cache playback is enabled, the frame_change handler owns
        # the mesh; applying a live preview packet here would fight the cache.
        if packet is not None and version != last_applied_frame_version and not props.use_cache_playback:
            parts = active_cloth_parts(props)
            total_verts = sum(int(p.get("vertex_count", 0)) for p in parts)
            if parts and total_verts * 3 == len(packet.positions):
                now_disp = time.perf_counter()
                if _display_smoothing_enabled:
                    # Register the new target; the sample below (and every
                    # subsequent 60 Hz tick) renders smoothed display poses.
                    _display_smoother.push(packet.positions, packet.frame_index, now_disp)
                    _display_parts[:] = parts
                else:
                    reset_display_smoothing()
                    apply_engine_positions_parts(parts, packet.positions)
                last_applied_frame_version = version
                st = packet.stats or {}
                update_perf_props(props, st, packet.frame_index, now_disp)
                quality = int(st.get("quality_level", 0) or 0)
                quality_note = ""
                if quality > 0:
                    quality_note = (
                        f" | 实时{quality}档(子步{int(st.get('substeps', 0))}/迭代{int(st.get('iterations', 0))}"
                        f"/碰撞{int(st.get('collision_iterations', 0))})"
                    )
                backend_note = " | GPU(OpenCL)" if (st.get("gpu_used") and st.get("backend") == "opencl") else " | CPU"
                # Newlines keep the live summary readable in the narrow default
                # Blender sidebar (~180 px) without clipping any metric.
                props.stats_text = (
                    f"帧 {packet.frame_index} | 步耗时 {float(st.get('step_ms', 0.0)):.2f} ms\n"
                    f"碰撞 {int(st.get('collisions', 0))} | 自碰撞 {int(st.get('self_collisions', 0))}\n"
                    f"约束误差 {float(st.get('constraint_max_error', 0.0)):.5f}{quality_note}{backend_note}"
                )
                try:
                    s_max = float(st.get("stretch_max_ratio", 1.0))
                    s_min = float(st.get("stretch_min_ratio", 1.0))
                    s_mean = float(st.get("stretch_mean_ratio", 1.0))
                    seam_max = float(st.get("seam_max_error", 0.0))
                    seam_mean = float(st.get("seam_mean_error", 0.0))
                    props.diag_stretch_max = s_max
                    props.diag_stretch_min = s_min
                    props.diag_stretch_mean = s_mean
                    props.diag_seam_max = seam_max
                    props.diag_seam_mean = seam_mean
                    props.diag_seam_count = int(st.get("seam_constraint_count", 0) or 0)
                    props.diag_shear_count = int(st.get("shear_constraint_count", 0) or 0)
                    props.diag_stretch_count = int(st.get("stretch_constraint_count", 0) or 0)
                    props.diag_collision_depth = float(st.get("collision_max_depth", 0.0) or 0.0)
                    props.diag_self_depth = float(st.get("self_collision_max_depth", 0.0) or 0.0)
                    stable = bool(st.get("stable", True))
                    props.diag_stable = stable
                    issues = []
                    if not stable:
                        issues.append("数值不稳定（发散/NaN）")
                    if s_max > 1.25:
                        issues.append(f"局部过度拉伸 {s_max:.0%}")
                    if s_min < 0.75:
                        issues.append(f"局部过度压缩 {s_min:.0%}")
                    if seam_max > 0.01:
                        issues.append(f"缝线未闭合 {seam_max * 1000:.1f} mm")
                    if issues:
                        props.diag_status = "；".join(issues)
                    else:
                        props.diag_status = "正常：无明显拉伸/压缩/缝线异常"
                except Exception:
                    pass
        if _display_smoothing_enabled and _display_parts and not props.use_cache_playback:
            display_positions = _display_smoother.sample(time.perf_counter())
            if display_positions is not None:
                apply_engine_positions_parts(_display_parts, display_positions)
    except Exception as exc:  # timer must never raise into Blender
        props.last_error = f"预览更新失败: {format_error(exc)}"
        props.last_error_detail = f"{type(exc).__name__}: {exc}"
    try:
        tag_workbench_redraw()
    except Exception:
        pass
    return _TIMER_INTERVAL if client.connected else None


# --------------------------------------------------------------------------- geometry
def _numpy():
    try:
        import numpy as np  # type: ignore
        return np
    except Exception:
        return None


def engine_to_blender_array(engine_positions) -> list:
    np = _numpy()
    if np is not None:
        arr = np.asarray(engine_positions, dtype=np.float32).reshape(-1, 3)
        out = np.empty_like(arr)
        out[:, 0] = arr[:, 0]
        out[:, 1] = -arr[:, 2]
        out[:, 2] = arr[:, 1]
        return out
    out = []
    for i in range(0, len(engine_positions), 3):
        x, y, z = engine_positions[i], engine_positions[i + 1], engine_positions[i + 2]
        out.extend((x, -z, y))
    return out


def apply_engine_positions(obj, engine_positions) -> None:
    """Apply engine Y-up positions (float buffer) to a Blender mesh in world space."""
    mesh = obj.data
    n = len(mesh.vertices)
    if len(engine_positions) != n * 3:
        raise ValueError(f"顶点数不匹配: mesh={n}, frame={len(engine_positions) // 3}")
    np = _numpy()
    if np is not None:
        arr = np.asarray(engine_positions, dtype=np.float32).reshape(n, 3)
        world_bl = np.empty((n, 3), dtype=np.float64)
        world_bl[:, 0] = arr[:, 0]
        world_bl[:, 1] = -arr[:, 2]
        world_bl[:, 2] = arr[:, 1]
        mat = np.array(obj.matrix_world, dtype=np.float64)
        ident = np.allclose(mat[:3, :3], np.eye(3), atol=1e-7) and np.allclose(mat[:3, 3], 0.0, atol=1e-7)
        if ident:
            local = world_bl.astype(np.float32)
        else:
            inv = np.array(obj.matrix_world.inverted(), dtype=np.float64)
            local = ((inv[:3, :3] @ world_bl.T).T + inv[:3, 3]).astype(np.float32)
        mesh.vertices.foreach_set("co", local.ravel())
    else:
        from mathutils import Vector

        inv = obj.matrix_world.inverted()
        for i in range(n):
            x = engine_positions[i * 3]
            y = engine_positions[i * 3 + 1]
            z = engine_positions[i * 3 + 2]
            local = inv @ Vector((x, -z, y))
            mesh.vertices[i].co = local
    mesh.update()
    obj.update_tag()


def world_to_engine_point(x: float, y: float, z: float) -> Tuple[float, float, float]:
    """Blender world (Z-up) -> engine (Y-up): (x, y, z) -> (x, z, -y)."""
    return (float(x), float(z), -float(y))


def engine_to_world_point(x: float, y: float, z: float) -> Tuple[float, float, float]:
    """Engine (Y-up) -> Blender world (Z-up): (x, y, z) -> (x, -z, y)."""
    return (float(x), -float(z), float(y))


def collision_collection_summary(props) -> str:
    coll = getattr(props, "collision_collection", None)
    if coll is None:
        return "未设置碰撞集合（可在下方新建并加入碰撞体）"
    objs = list(coll.all_objects)
    cloth_names = {o.name for o in collect_cloth_objects(getattr(bpy, "context", None), props)}
    meshes = [o for o in objs if o.type == "MESH" and o.name not in cloth_names]
    return f"{len(meshes)} 个网格碰撞体 / 集合共 {len(objs)} 个对象"


def collect_collision_collection(context, props, only_names: Optional[set] = None) -> List[Dict[str, Any]]:
    """Read mesh objects in props.collision_collection as engine mesh colliders.

    Each entry: {"id", "name", "positions": [x,y,z,... engine coords], "triangles": [...]}.
    Cloth objects are skipped; evaluated meshes include modifiers and world transforms.
    only_names limits collection to specific object names (used for incremental moving-collider sync).
    """
    coll = getattr(props, "collision_collection", None)
    cloth_names = {o.name for o in collect_cloth_objects(context, props)}
    if coll is None:
        return []
    try:
        context.view_layer.update()
    except Exception:
        pass
    try:
        depsgraph = context.evaluated_depsgraph_get()
    except Exception:
        depsgraph = None
    result: List[Dict[str, Any]] = []
    total_tris = 0
    for obj in list(coll.all_objects):
        if obj.type != "MESH" or obj.name in cloth_names:
            continue
        if only_names is not None and obj.name not in only_names:
            continue
        eval_obj = None
        mesh = None
        try:
            eval_obj = obj.evaluated_get(depsgraph) if depsgraph is not None else obj
            mesh = eval_obj.to_mesh()
            n = len(mesh.vertices)
            if n == 0:
                continue
            np = _numpy()
            if np is not None:
                co = np.empty(n * 3, dtype=np.float32)
                mesh.vertices.foreach_get("co", co)
                co = co.reshape(n, 3).astype(np.float64)
                mat = np.array(eval_obj.matrix_world, dtype=np.float64)
                world = (mat[:3, :3] @ co.T).T + mat[:3, 3]
                eng = np.empty((n, 3), dtype=np.float32)
                eng[:, 0] = world[:, 0]
                eng[:, 1] = world[:, 2]
                eng[:, 2] = -world[:, 1]
                pos_values = eng.ravel().tolist()
            else:
                pos_values = []
                for v in mesh.vertices:
                    w = eval_obj.matrix_world @ v.co
                    pos_values.extend((float(w.x), float(w.z), -float(w.y)))
            mesh.calc_loop_triangles()
            triangles: List[int] = []
            ntri = len(mesh.loop_triangles)
            if np is not None and ntri > 0:
                tri_arr = np.empty(ntri * 3, dtype=np.int32)
                mesh.loop_triangles.foreach_get("vertices", tri_arr)
                tri3 = tri_arr.reshape(ntri, 3)
                good = (tri3[:, 0] != tri3[:, 1]) & (tri3[:, 1] != tri3[:, 2]) & (tri3[:, 2] != tri3[:, 0])
                triangles = tri3[good].ravel().tolist()
            else:
                for lt in mesh.loop_triangles:
                    a, b, c = int(lt.vertices[0]), int(lt.vertices[1]), int(lt.vertices[2])
                    if a == b or b == c or c == a:
                        continue
                    triangles.extend((a, b, c))
            if not triangles:
                continue
            total_tris += len(triangles) // 3
            if total_tris > 2000000:
                raise EngineError("E_INVALID_MESH", "碰撞集合三角面超过 2,000,000 上限", "简化碰撞网格或拆分集合")
            result.append({
                "id": f"collection:{obj.name}",
                "name": obj.name,
                "positions": pos_values,
                "triangles": triangles,
            })
        except EngineError:
            raise
        except Exception:
            continue
        finally:
            if eval_obj is not None:
                try:
                    eval_obj.to_mesh_clear()
                except Exception:
                    pass
    return result


def _cloth_collection(props):
    coll = getattr(props, "cloth_collection", None)
    if coll is None:
        auto = bpy.data.collections.get("ClothStudio_Cloth")
        if auto is not None:
            meshes = [o for o in auto.all_objects if o.type == "MESH"]
            if len(meshes) > 1 or (len(meshes) == 1 and getattr(props, "cloth_object", None) is None):
                coll = auto
    return coll


def cloth_collection_summary(props) -> str:
    coll = _cloth_collection(props)
    if coll is None:
        return "未设置布料集合（单布料对象模式：只模拟“布料对象”）"
    collision_coll = getattr(props, "collision_collection", None)
    blocked = {o.name for o in collision_coll.all_objects} if collision_coll is not None else set()
    objs = [o for o in coll.all_objects
            if o.type == "MESH" and o.name not in blocked
            and o.name not in ("ClothStudio_Ground", "ClothStudio_Sphere")
            and len(o.data.vertices) > 0 and len(o.data.polygons) > 0]
    names = "、".join(sorted(o.name for o in objs)[:4])
    if len(objs) > 4:
        names += " …"
    return f"集合 {coll.name}：{len(objs)} 件布料参与模拟" + (f"（{names}）" if names else "")


def collect_cloth_objects(context, props) -> List[Any]:
    """Return the mesh objects that make up the simulated cloth (collection or single object)."""
    coll = _cloth_collection(props)
    if coll is not None:
        collision_coll = getattr(props, "collision_collection", None)
        blocked = {o.name for o in collision_coll.all_objects} if collision_coll is not None else set()
        objs = []
        for o in coll.all_objects:
            if o.type != "MESH" or o.name in blocked or o.name in ("ClothStudio_Ground", "ClothStudio_Sphere"):
                continue
            if len(o.data.vertices) == 0 or len(o.data.polygons) == 0:
                continue
            objs.append(o)
        if objs:
            return sorted(objs, key=lambda o: o.name)
    obj = getattr(props, "cloth_object", None)
    if obj is not None and obj.type == "MESH":
        return [obj]
    return []


# ---------------------------------------------------------------------------
# v0.11 native vertex-group pin system
# ---------------------------------------------------------------------------
DEFAULT_PIN_GROUP_NAME = "ClothStudio_Pin"


def compute_pin_region_indices(local_coords, world_matrix=None, ratio: float = 0.30,
                               gravity_z: float = -9.81) -> List[int]:
    """Select the top ``ratio`` fraction of a mesh using geometry, not indices.

    The primary direction is world "up" opposite gravity (so the cloth can be
    rotated/transformed arbitrarily and local Z is never assumed to be up).
    If the cloth is nearly horizontal to gravity, the fallback is the mesh's
    own longest bounding-box axis, with ties resolved toward local -Y so a
    flat generated sheet pins its back edge.  Vertices are selected by their
    projected coordinate; vertex order/index has no effect on the result.
    """
    coords = [(float(c[0]), float(c[1]), float(c[2])) for c in local_coords]
    n = len(coords)
    if n == 0:
        return []
    r = max(0.01, min(1.0, float(ratio)))
    # Row-major 4x4 (identity if omitted) without requiring mathutils at import.
    R = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    t = (0.0, 0.0, 0.0)
    if world_matrix is not None:
        try:
            R = tuple(tuple(float(world_matrix[i][j]) for j in range(3)) for i in range(3))
            t = tuple(float(world_matrix[i][3]) for i in range(3))
        except Exception:
            try:
                R = tuple(tuple(float(world_matrix[i][j]) for j in range(3)) for i in range(3))
                t = (float(world_matrix[0][3]), float(world_matrix[1][3]), float(world_matrix[2][3]))
            except Exception:
                R = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
                t = (0.0, 0.0, 0.0)
    world = []
    for x, y, z in coords:
        wx = R[0][0] * x + R[0][1] * y + R[0][2] * z + t[0]
        wy = R[1][0] * x + R[1][1] * y + R[1][2] * z + t[1]
        wz = R[2][0] * x + R[2][1] * y + R[2][2] * z + t[2]
        world.append((wx, wy, wz))
    xs = [p[0] for p in world]; ys = [p[1] for p in world]; zs = [p[2] for p in world]
    diag = math.sqrt((max(xs) - min(xs)) ** 2 + (max(ys) - min(ys)) ** 2 + (max(zs) - min(zs)) ** 2)
    up = (0.0, 0.0, 1.0) if float(gravity_z) <= 0.0 else (0.0, 0.0, -1.0)
    proj = [p[0] * up[0] + p[1] * up[1] + p[2] * up[2] for p in world]
    span_up = max(proj) - min(proj)
    if diag > 1e-9 and span_up >= 0.25 * diag:
        pass  # gravity-aligned top band
    else:
        # Geometric fallback: longest local bounding-box axis; deterministic
        # tie preference Y > X > Z.  Orient the axis upward when gravity has
        # a component along it, otherwise use the negative local axis (back edge).
        ext = [
            max(c[0] for c in coords) - min(c[0] for c in coords),
            max(c[1] for c in coords) - min(c[1] for c in coords),
            max(c[2] for c in coords) - min(c[2] for c in coords),
        ]
        order = sorted((1, 0, 2), key=lambda a: (-ext[a], {1: 0, 0: 1, 2: 2}[a]))
        axis = order[0]
        e = [0.0, 0.0, 0.0]
        e[axis] = 1.0
        wax = (R[0][0] * e[0] + R[0][1] * e[1] + R[0][2] * e[2],
               R[1][0] * e[0] + R[1][1] * e[1] + R[1][2] * e[2],
               R[2][0] * e[0] + R[2][1] * e[1] + R[2][2] * e[2])
        dot_up = wax[0] * up[0] + wax[1] * up[1] + wax[2] * up[2]
        sign = 1.0 if abs(dot_up) > 0.2 and dot_up > 0.0 else (-1.0 if abs(dot_up) > 0.2 else -1.0)
        proj = [sign * c[axis] for c in coords]
    lo = min(proj); hi = max(proj)
    span = hi - lo
    if span <= 1e-9:
        return list(range(n))
    threshold = hi - r * span
    eps = 1e-6 * max(1.0, abs(hi), abs(lo))
    picked = [i for i, val in enumerate(proj) if val >= threshold - eps]
    if not picked:
        top = max(range(n), key=lambda i: proj[i])
        picked = [top]
    return sorted(picked)


def _clamp_unit_weight(value) -> float:
    try:
        return max(0.0, min(1.0, float(value)))
    except Exception:
        return 1.0


def _mesh_world_matrix(obj):
    mw = getattr(obj, "matrix_world", None)
    if mw is None:
        return None
    try:
        return [[float(mw[i][j]) for j in range(4)] for i in range(4)]
    except Exception:
        return None


def read_pin_vertex_group(obj, group_name: str = DEFAULT_PIN_GROUP_NAME) -> Tuple[List[int], List[float]]:
    """Read (indices, weights) from a native Blender vertex group."""
    try:
        vg = obj.vertex_groups.get(str(group_name))
    except Exception:
        vg = None
    if vg is None:
        return [], []
    indices: List[int] = []
    weights: List[float] = []
    try:
        for v in obj.data.vertices:
            w = 0.0
            for g in v.groups:
                if int(g.group) == int(vg.index):
                    w = float(g.weight)
                    break
            if w > 1e-4:
                indices.append(int(v.index))
                weights.append(_clamp_unit_weight(w))
    except Exception:
        return [], []
    return indices, weights


def write_pin_vertex_group(obj, group_name: str, indices: List[int], weights: List[float] = None,
                           overwrite: bool = True) -> Dict[str, Any]:
    """Create or update a native vertex group and return real stats."""
    name = str(group_name or DEFAULT_PIN_GROUP_NAME).strip() or DEFAULT_PIN_GROUP_NAME
    try:
        mesh = obj.data
        vg = obj.vertex_groups.get(name)
        created = False
        if vg is None:
            vg = obj.vertex_groups.new(name=name)
            created = True
        elif not overwrite:
            idx, w = read_pin_vertex_group(obj, name)
            return {"group": name, "created": False, "modified": False,
                    "pinned": len(idx), "vertices": len(mesh.vertices),
                    "weights": w}
        if overwrite:
            try:
                vg.remove([int(v.index) for v in mesh.vertices])
            except Exception:
                pass
        # weights is parallel to indices; default 1.0
        if weights is None or len(weights) != len(indices):
            weights = [1.0] * len(indices)
        for i, w in zip(indices, weights):
            vg.add([int(i)], _clamp_unit_weight(w), 'REPLACE')
        try:
            obj.vertex_groups.active_index = vg.index
        except Exception:
            pass
        return {"group": name, "created": created, "modified": True,
                "pinned": len(indices), "vertices": len(mesh.vertices),
                "weights": [float(w) for w in weights]}
    except Exception as exc:
        raise EngineError("E_PIN_GROUP", f"创建/写入顶点组失败: {exc}", "确认布料对象为可编辑网格") from exc


def associate_pin_group_with_blender_cloth(obj, group_name: str = DEFAULT_PIN_GROUP_NAME,
                                            strength: float = 1.0,
                                            create_if_missing: bool = True) -> Dict[str, Any]:
    """Mirror the native pin vertex group onto a real Blender Cloth modifier.

    If the object already owns Cloth modifier(s), their Pin Group
    (``settings.vertex_group_mass``) and Pin Stiffness are synchronised.  When
    none exists, a real Blender Cloth modifier named ``ClothStudio_PinLink`` is
    created with viewport/render evaluation disabled: the C++ XPBD engine stays
    the single solver (enabling Blender's own cloth would double-simulate the
    mesh), while users/other tools can still see and inspect the native
    vertex-group ↔ Cloth association in Blender's modifier panel.
    """
    name = str(group_name or DEFAULT_PIN_GROUP_NAME).strip() or DEFAULT_PIN_GROUP_NAME
    out: Dict[str, Any] = {"group": name, "modifiers": [], "created": False, "enabled_existing": []}
    if obj is None or getattr(obj, "type", None) != "MESH":
        return out
    try:
        cloth_mods = [m for m in obj.modifiers if getattr(m, "type", "") == "CLOTH"]
    except Exception:
        cloth_mods = []
    if not cloth_mods and create_if_missing:
        try:
            mod = obj.modifiers.new("ClothStudio_PinLink", "CLOTH")
            mod.show_viewport = False
            mod.show_render = False
            cloth_mods = [mod]
            out["created"] = True
        except Exception:
            cloth_mods = []
    for mod in cloth_mods:
        try:
            settings = getattr(mod, "settings", None)
            if settings is None:
                continue
            settings.vertex_group_mass = name
            try:
                settings.pin_stiffness = max(0.0, min(1.0, float(strength)))
            except Exception:
                pass
            out["modifiers"].append(mod.name)
            if bool(getattr(mod, "show_viewport", False)) or bool(getattr(mod, "show_render", False)):
                out["enabled_existing"].append(mod.name)
        except Exception:
            continue
    return out


def ensure_pin_vertex_group(obj, props, group_name: Optional[str] = None,
                            overwrite: bool = False, ratio: Optional[float] = None,
                            strength: Optional[float] = None) -> Dict[str, Any]:
    """Ensure one cloth object has the selected native pin vertex group.

    When the group is missing it is created from the geometric top region
    (default upper 30%).  Existing groups are never overwritten unless the
    caller explicitly requests it (the "重新生成固定组" operator).
    """
    name = str(group_name if group_name is not None else getattr(props, "pin_vertex_group", DEFAULT_PIN_GROUP_NAME))
    name = name.strip() or DEFAULT_PIN_GROUP_NAME
    r = float(getattr(props, "pin_region_ratio", 0.30) if ratio is None else ratio)
    w = _clamp_unit_weight(getattr(props, "pin_strength", 1.0) if strength is None else strength)
    try:
        existing = obj.vertex_groups.get(name) is not None
    except Exception:
        existing = False
    if existing and not overwrite:
        idx, weights = read_pin_vertex_group(obj, name)
        assoc = associate_pin_group_with_blender_cloth(obj, name, w, create_if_missing=True)
        return {"group": name, "created": False, "modified": False,
                "pinned": len(idx), "vertices": len(getattr(obj.data, "vertices", [])),
                "weights": weights, "cloth_modifier": assoc}
    coords = []
    try:
        for v in obj.data.vertices:
            co = v.co
            coords.append((float(co.x), float(co.y), float(co.z)))
    except Exception as exc:
        raise EngineError("E_PIN_GROUP", f"读取网格顶点失败: {exc}", "选择有效的布料网格") from exc
    picked = compute_pin_region_indices(coords, _mesh_world_matrix(obj), r, float(getattr(props, "gravity_z", -9.81)))
    weights = [w] * len(picked)
    info = write_pin_vertex_group(obj, name, picked, weights, overwrite=True)
    info["cloth_modifier"] = associate_pin_group_with_blender_cloth(obj, name, w, create_if_missing=True)
    return info


def ensure_pin_groups_for_context(context, props, overwrite: bool = False,
                                  group_name: Optional[str] = None) -> Dict[str, Any]:
    objs = collect_cloth_objects(context, props)
    if not objs:
        raise EngineError("E_NO_CLOTH_OBJECT", "请先选择或创建布料对象/集合", "在布料页选择布料对象或创建测试布料")
    name = str(group_name if group_name is not None else getattr(props, "pin_vertex_group", DEFAULT_PIN_GROUP_NAME))
    name = name.strip() or DEFAULT_PIN_GROUP_NAME
    total = 0; created = 0; modified = 0; per_obj = []
    modifier_names = []
    for obj in objs:
        info = ensure_pin_vertex_group(obj, props, name, overwrite=overwrite)
        total += int(info.get("pinned", 0))
        created += 1 if info.get("created") else 0
        modified += 1 if info.get("modified") else 0
        cm = info.get("cloth_modifier") or {}
        for mname in cm.get("modifiers", []):
            if mname not in modifier_names:
                modifier_names.append(mname)
        per_obj.append({"object": obj.name, **{k: info.get(k) for k in ("group", "pinned", "created", "modified")}})
    props.pin_vertex_group = name
    action = "重新生成" if overwrite else ("创建" if created else "读取")
    second_infos = [ensure_pin_vertex_group(o, props, name, overwrite=False) for o in objs]
    weights = [float(w) for info_obj in second_infos for w in info_obj.get("weights", [])]
    w_min = min(weights) if weights else 0.0
    w_max = max(weights) if weights else 0.0
    mod_note = ""
    if modifier_names:
        mod_note = f"；关联 Blender Cloth 修改器 {'、'.join(modifier_names)}（Pin Group={name}）"
    props.pin_status = (
        f"固定组 {name} 已{action}：{len(objs)} 件布料，固定 {total} 个顶点，"
        f"权重 {w_min:.2f}–{w_max:.2f}，上方区域 {float(getattr(props, 'pin_region_ratio', 0.30))*100:.0f}%{mod_note}"
    )
    return {"group": name, "objects": per_obj, "pinned": total, "created": created, "modified": modified,
            "weight_min": w_min, "weight_max": w_max, "cloth_modifiers": modifier_names}


def _resolve_part_pin_weights(obj, n: int, props) -> Tuple[List[int], List[float], str]:
    """Resolve one cloth part's native vertex-group pins (weights included)."""
    name = str(getattr(props, "pin_vertex_group", DEFAULT_PIN_GROUP_NAME) or DEFAULT_PIN_GROUP_NAME).strip()
    name = name or DEFAULT_PIN_GROUP_NAME
    try:
        existing = obj.vertex_groups.get(name) is not None
    except Exception:
        existing = False
    if not existing:
        migrated = False
        if name == DEFAULT_PIN_GROUP_NAME:
            # Backward compatibility: old projects stored a hard-pin index list
            # as object custom property "csp_pin_indices".  Migrate it once into
            # a native vertex group (weight 1.0) instead of silently losing the
            # user's old boundary pins; new cloth/top-30% behavior is untouched.
            try:
                raw = obj.get("csp_pin_indices")
            except Exception:
                raw = None
            if raw:
                try:
                    inds = []
                    for tok in str(raw).replace(" ", "").split(","):
                        if tok:
                            iv = int(tok)
                            if 0 <= iv < n and iv not in inds:
                                inds.append(iv)
                    if inds:
                        write_pin_vertex_group(obj, name, inds, [1.0] * len(inds), overwrite=True)
                        migrated = True
                        props.pin_status = (
                            f"已将旧工程 csp_pin_indices 迁移为原生顶点组 {name}：{len(inds)} 个顶点（权重 1.0）"
                        )
                except Exception:
                    migrated = False
        if not migrated:
            ensure_pin_vertex_group(obj, props, name, overwrite=False)
    idx, weights = read_pin_vertex_group(obj, name)
    idx2, w2 = [], []
    for i, w in zip(idx, weights):
        if 0 <= int(i) < n:
            idx2.append(int(i)); w2.append(_clamp_unit_weight(w))
    associate_pin_group_with_blender_cloth(
        obj, name, float(getattr(props, "pin_strength", 1.0)), create_if_missing=True)
    return idx2, w2, name


def sync_pin_group_if_active(context, props, preserve_running: bool = True) -> bool:
    """Re-submit the current scene so engine pins match the selected vertex group.

    Called when the user picks another vertex group.  When no engine is active
    this only updates the status; the next prepare/start reads the same group.
    """
    global _pin_sync_busy
    if _pin_sync_busy:
        return False
    name = str(getattr(props, "pin_vertex_group", DEFAULT_PIN_GROUP_NAME) or DEFAULT_PIN_GROUP_NAME).strip()
    name = name or DEFAULT_PIN_GROUP_NAME
    if not bool(getattr(props, "enable_pins", True)):
        props.pin_status = f"固定已关闭；已选择顶点组 {name}（开启固定后生效）"
        return False
    client = active_client
    objs = []
    try:
        objs = collect_cloth_objects(context, props)
    except Exception:
        objs = []
    if not objs:
        props.pin_status = f"已选择固定顶点组：{name}（尚未选择布料对象）"
        return False
    if client is None or not client.connected:
        props.pin_status = f"已选择固定顶点组：{name}；开始模拟/提交场景时读取原生顶点组权重"
        return False
    if client.state == "BAKING":
        props.pin_status = "烘焙进行中：请停止或等待完成后再切换固定顶点组"
        return False
    was_state = client.state
    was_running = was_state == "RUNNING"
    was_paused = was_state == "PAUSED"
    _pin_sync_busy = True
    try:
        prepare_scene(context, props, client)
        if preserve_running and was_running:
            client.start()
        elif preserve_running and was_paused:
            client.start()
            client.pause()
        props.state_text = STATE_LABELS.get(client.state, client.state)
        apply_engine_memory(props, client)
        pinned = 0
        try:
            pins = active_pin_weights(props)
            pinned = len(pins.get("indices", []))
        except Exception:
            pinned = 0
        props.pin_status = f"已同步固定顶点组 {name} 到引擎：{pinned} 个顶点（权重 0–1 生效）"
        props.last_error = ""
        return True
    except Exception as exc:
        props.last_error = format_error(exc)
        props.last_error_detail = error_record(exc)["detail"]
        props.pin_status = f"固定顶点组 {name} 同步失败"
        return False
    finally:
        _pin_sync_busy = False


def active_pin_weights(props) -> Dict[str, Any]:
    """Return the last submitted pin indices/weights (for diagnostics/tests)."""
    return {
        "group": str(getattr(props, "pin_vertex_group", DEFAULT_PIN_GROUP_NAME) or DEFAULT_PIN_GROUP_NAME),
        "indices": list(_active_pin_indices),
        "weights": list(_active_pin_weights),
    }


def cache_file_info(path: str) -> Optional[Dict[str, Any]]:
    if not path or not os.path.isfile(path):
        return None
    reader = CspcReader(path)
    try:
        hdr = dict(reader.header)
        start, end = reader.frame_range
        return {
            "path": str(path),
            "file_size": int(os.path.getsize(path)),
            "frame_start": int(start), "frame_end": int(end),
            "frame_count": int(len(reader.index)),
            "vertex_count": int(hdr.get("vertex_count", 0) or 0),
            "triangle_count": int(hdr.get("triangle_count", 0) or 0),
            "engine_version": str(hdr.get("engine_version", "") or ""),
            "cache_version": int(hdr.get("cache_version", 0) or 0),
        }
    finally:
        try:
            reader.close()
        except Exception:
            pass


def update_cache_info_props(props) -> Optional[Dict[str, Any]]:
    path = bpy.path.abspath(props.cache_path) if getattr(props, "cache_path", "") else ""
    props.cache_file_size = 0
    props.cache_frame_start = 0
    props.cache_frame_end = 0
    props.cache_frame_count = 0
    if not path or not os.path.isfile(path):
        props.cache_info_text = "未找到缓存文件（烘焙成功后自动刷新，或点击“刷新缓存信息”）"
        return None
    try:
        info = cache_file_info(path)
    except Exception as exc:
        props.cache_info_text = f"读取缓存信息失败：{format_error(exc)}"
        return None
    if info is None:
        props.cache_info_text = "未找到缓存文件"
        return None
    props.cache_file_size = int(info["file_size"])
    props.cache_frame_start = int(info["frame_start"])
    props.cache_frame_end = int(info["frame_end"])
    props.cache_frame_count = int(info["frame_count"])
    props.cache_info_text = (
        f"{info['frame_count']} 帧（{info['frame_start']}–{info['frame_end']}） · "
        f"{info['file_size'] / 1024.0:.1f} KiB · {info['vertex_count']} 顶点 / "
        f"{info['triangle_count']} 三角面 · 引擎 {info['engine_version']} · .cspc v{info['cache_version']}"
    )
    return info


def engine_diag_info(props) -> Dict[str, Any]:
    """Real connection/capability view for the Diagnostics page (no invented hardware)."""
    client = active_client
    connected = bool(client is not None and getattr(client, "connected", False))
    caps = getattr(client, "capabilities", {}) if (client is not None and isinstance(getattr(client, "capabilities", None), dict)) else {}
    raw_info = str(getattr(props, "engine_info", "") or "")
    devices = caps.get("devices") if isinstance(caps.get("devices"), list) else []
    gpu_text = ", ".join(
        str(d.get("name") or "GPU") + (f" ({d.get('vram_total_mb')} MB)" if d.get("vram_total_mb") else "")
        for d in devices if isinstance(d, dict)
    ) or ""
    protocol = str(caps.get("protocol_version", "") or "")
    platform = str(caps.get("platform", "") or "")
    version = str(caps.get("engine_version", "") or "")
    active_backend = str(caps.get("active_backend", "") or "")
    if not protocol and "协议" in raw_info:
        # Fall back to the saved real engine_info string.
        import re
        m = re.search(r"协议\s*([0-9.]+)", raw_info)
        if m:
            protocol = m.group(1)
    return {
        "connected": connected,
        "state_text": str(getattr(props, "state_text", "") or ""),
        "active_backend": active_backend,
        "backend_chip": "GPU (OpenCL)" if active_backend == "opencl" else (
            "CUDA" if active_backend == "cuda" else ("CPU" if active_backend == "cpu" else "未连接")),
        "protocol": protocol or "—",
        "engine_version": version or "—",
        "platform": platform or "—",
        "gpu_text": gpu_text or "无已探测 GPU 设备（仅显示引擎真实上报）",
        "raw_info": raw_info,
        "log_dir": str(getattr(client, "log_dir", "") or str(getattr(props, "log_path", "") or "")),
        "last_error": str(getattr(props, "last_error", "") or ""),
        "last_warning": str(getattr(props, "last_warning", "") or ""),
    }


def _top_boundary_pin_indices(obj, world_z, zmax: float, zmin: float) -> Optional[List[int]]:
    """Return the open top boundary loop (waistband/collar) vertices, if identifiable.

    A flat cloth sheet's boundary is a single loop that runs all the way down the
    sides (large z span), so it is rejected here and falls back to the top band.
    An open skirt/shirt waistband is a separate loop near zmax with small z span,
    even when the waistband is sloped or curved.
    """
    height = zmax - zmin
    if height <= 1e-4:
        return None
    try:
        mesh = getattr(obj, "data", None)
        polys = getattr(mesh, "polygons", None)
        if polys is None:
            return None
        edge_counts: Dict[Tuple[int, int], int] = {}
        for poly in polys:
            vs = [int(v) for v in poly.vertices]
            m = len(vs)
            if m < 3:
                continue
            for k in range(m):
                a, b = vs[k], vs[(k + 1) % m]
                if a == b:
                    continue
                key = (a, b) if a < b else (b, a)
                edge_counts[key] = edge_counts.get(key, 0) + 1
        boundary = [e for e, c in edge_counts.items() if c == 1]
        if not boundary:
            return None
        adj: Dict[int, List[int]] = {}
        for a, b in boundary:
            adj.setdefault(a, []).append(b)
            adj.setdefault(b, []).append(a)
        seen = set()
        picked: List[int] = []
        n_z = len(world_z)
        for start in adj.keys():
            if start in seen:
                continue
            stack = [start]
            seen.add(start)
            comp = []
            while stack:
                v = stack.pop()
                if 0 <= v < n_z:
                    comp.append(v)
                for nb in adj.get(v, ()):
                    if nb not in seen:
                        seen.add(nb)
                        stack.append(nb)
            if len(comp) < 4:
                continue
            zs = [world_z[i] for i in comp]
            czmax = max(zs)
            czmin = min(zs)
            cmean = sum(zs) / len(zs)
            if (czmax >= zmax - 0.08 * height and
                    (czmax - czmin) <= 0.30 * height and
                    cmean >= zmax - 0.15 * height):
                picked.extend(comp)
        if picked:
            return sorted(set(picked))
    except Exception:
        return None
    return None


def _resolve_part_pins(obj, n: int, world_z) -> List[int]:
    """Resolve pin indices for one cloth object, preserving auto pins across re-submits."""
    raw_pins = obj.get("csp_pin_indices")
    if isinstance(raw_pins, str) and raw_pins.strip():
        return sorted({int(x) for x in raw_pins.split(",") if x.strip().isdigit() and 0 <= int(x) < n})
    pin_indices: List[int] = []
    vg = obj.vertex_groups.get("ClothStudio_Pin")
    if vg is not None:
        for v in obj.data.vertices:
            for g in v.groups:
                if g.group == vg.index and g.weight > 0.5:
                    pin_indices.append(v.index)
                    break
        if pin_indices:
            return sorted({i for i in pin_indices if 0 <= i < n})
    snap = obj.get("csp_pin_snapshot")
    rule_ver = obj.get("csp_pin_rule_version")
    try:
        rule_ver = int(rule_ver) if rule_ver is not None else 0
    except Exception:
        rule_ver = 0
    if isinstance(snap, str) and snap.strip() and rule_ver >= 2:
        cached = sorted({int(x) for x in snap.split(",") if x.strip().isdigit() and 0 <= int(x) < n})
        if cached:
            return cached
    if len(world_z) > 0:
        zmax = max(world_z)
        zmin = min(world_z)
        height = zmax - zmin
        if height > 1e-4:
            # v0.9.0: pin the whole top waistband instead of only vertices within
            # 1 mm of the single highest vertex. Sloped/curved waistbands (e.g.
            # the Konark skirt) only have 4 vertices within 1 mm of zmax, which
            # left the rest of the waistband unpinned and made the skirt stay
            # behind/collapse. Prefer the open top boundary loop; otherwise use a
            # 3%-of-height top band (keeps a regular 16-row grid pinned to one row).
            boundary_pins = _top_boundary_pin_indices(obj, world_z, zmax, zmin)
            if boundary_pins:
                pin_indices = boundary_pins
            else:
                band = max(1e-3, 0.03 * height)
                pin_indices = [i for i, z in enumerate(world_z) if z >= zmax - band]
        obj["csp_pin_snapshot"] = ",".join(str(i) for i in pin_indices)
        obj["csp_pin_rule_version"] = 2
    return sorted({i for i in pin_indices if 0 <= i < n})


def active_cloth_parts(props=None) -> List[Dict[str, Any]]:
    if _active_cloth_parts:
        return list(_active_cloth_parts)
    if props is None:
        return []
    context = getattr(bpy, "context", None)
    if context is None:
        return []
    objs = collect_cloth_objects(context, props)
    parts = []
    offset = 0
    for obj in objs:
        count = len(obj.data.vertices)
        parts.append({"name": obj.name, "vertex_count": count, "vertex_offset": offset})
        offset += count
    return parts


def apply_engine_positions_parts(parts: List[Dict[str, Any]], engine_positions) -> None:
    for part in parts:
        obj = bpy.data.objects.get(part["name"])
        if obj is None or obj.type != "MESH":
            continue
        n = len(obj.data.vertices)
        off = int(part.get("vertex_offset", 0))
        seg = engine_positions[off * 3:(off + n) * 3]
        if len(seg) != n * 3:
            continue
        apply_engine_positions(obj, seg)


def _clamp_engine_thickness(value, hi: float = 0.1) -> float:
    """Blender float32 0.1 becomes 0.10000000149; clamp to the engine's inclusive [0, 0.1] range."""
    try:
        v = float(value)
    except Exception:
        v = 0.0
    if v >= hi:
        return hi
    if v < 0.0:
        return 0.0
    return v


def build_scene_data(context, props) -> Tuple[Dict[str, Any], List[float], List[int], Dict[str, Any], Dict[str, Any]]:
    """Return (scene fields, positions, triangles, extra payload, config) for one or more cloth objects."""
    objs = collect_cloth_objects(context, props)
    if not objs:
        raise EngineError("E_NO_CLOTH_OBJECT", "请先选择或创建布料对象/布料集合", "点击“创建测试布料”或选择已有网格，或新建布料集合并加入网格")
    np = _numpy()
    pos_values: List[float] = []
    triangles: List[int] = []
    pin_indices: List[int] = []
    pin_weights: List[float] = []
    pin_group_used = ""
    shear_local_pairs: List[Tuple[int, int]] = []
    parts: List[Dict[str, Any]] = []
    offset = 0
    total_tris = 0
    pins_enabled = bool(getattr(props, "enable_pins", True))
    for obj in objs:
        mesh = obj.data
        mesh.calc_loop_triangles()
        n = len(mesh.vertices)
        if np is not None:
            co = np.empty(n * 3, dtype=np.float32)
            mesh.vertices.foreach_get("co", co)
            co = co.reshape(n, 3).astype(np.float64)
            mat = np.array(obj.matrix_world, dtype=np.float64)
            world = (mat[:3, :3] @ co.T).T + mat[:3, 3]
            gen = np.empty((n, 3), dtype=np.float32)
            gen[:, 0] = world[:, 0]
            gen[:, 1] = world[:, 2]
            gen[:, 2] = -world[:, 1]
            pos_values.extend(gen.ravel().tolist())
            world_z = world[:, 2]
        else:
            world_z = []
            for v in mesh.vertices:
                w = obj.matrix_world @ v.co
                pos_values.extend((w.x, w.z, -w.y))
                world_z.append(w.z)
        part_tris = 0
        quad_indices = {pi for pi, poly in enumerate(mesh.polygons) if len(poly.vertices) == 4}
        poly_tri_verts: Dict[int, List[Tuple[int, int, int]]] = {}
        for lt in mesh.loop_triangles:
            a, b, c = int(lt.vertices[0]), int(lt.vertices[1]), int(lt.vertices[2])
            if lt.polygon_index in quad_indices:
                poly_tri_verts.setdefault(int(lt.polygon_index), []).append((a, b, c))
            if a == b or b == c or c == a:
                continue
            triangles.extend((offset + a, offset + b, offset + c))
            part_tris += 1
        # Quad shear diagonals: the opposite-vertex diagonal that is NOT a triangle
        # edge (each quad is split by one diagonal into two triangles; the other
        # diagonal resists shear independently from edge stretch).
        for tri_pair in poly_tri_verts.values():
            if len(tri_pair) != 2:
                continue
            set_a = set(tri_pair[0])
            set_b = set(tri_pair[1])
            common = set_a & set_b
            diff = set_a ^ set_b
            if len(common) == 2 and len(diff) == 2:
                u, v = sorted(int(x) for x in diff)
                if u != v:
                    shear_local_pairs.append((offset + u, offset + v))
        if pins_enabled:
            part_pins, part_pin_weights, pin_group_used = _resolve_part_pin_weights(obj, n, props)
            pin_indices.extend(offset + i for i in part_pins)
            pin_weights.extend(float(w) for w in part_pin_weights)
        parts.append({
            "name": obj.name,
            "vertex_count": n,
            "vertex_offset": offset,
            "triangle_count": part_tris,
        })
        offset += n
        total_tris += part_tris
        if total_tris > 2000000:
            raise EngineError("E_INVALID_MESH", "布料总三角面超过 2,000,000 上限", "简化布料网格或拆分布料集合")
    if not triangles:
        raise EngineError("E_INVALID_MESH", "布料网格没有三角面", "检查网格面或重新三角化")
    if len(pin_weights) != len(pin_indices):
        pin_weights = [1.0] * len(pin_indices)
    order = sorted(range(len(pin_indices)), key=lambda k: pin_indices[k])
    pin_indices = [int(pin_indices[k]) for k in order if 0 <= pin_indices[k] < offset]
    pin_weights = [_clamp_unit_weight(pin_weights[k]) for k in order if 0 <= pin_indices[k] < offset]
    pins = [{"indices": pin_indices, "weights": pin_weights, "mode": "fixed"}] if pin_indices else []

    collisions = []
    if props.add_ground:
        collisions.append({
            "id": "ground",
            "type": "plane",
            "point": [0.0, float(props.ground_z), 0.0],
            "normal": [0.0, 1.0, 0.0],
        })
    if props.add_sphere:
        collisions.append({
            "id": "sphere",
            "type": "sphere",
            "center": [float(props.sphere_center_x), float(props.sphere_center_z), -float(props.sphere_center_y)],
            "radius": float(props.sphere_radius),
        })
    mesh_colliders = collect_collision_collection(context, props)

    topology_version = int(offset) * 1000003 + len(triangles)
    scene_id = f"{objs[0].name}_cloth" if len(objs) == 1 else f"{objs[0].name}_cloth_{len(objs)}parts"
    # Seams: map persisted (object name, local vertex index) pairs to merged global indices.
    seam_pairs_raw = getattr(props, "seam_pairs_json", "") or ""
    seams = []
    if seam_pairs_raw.strip():
        try:
            raw_pairs = json.loads(seam_pairs_raw)
        except Exception:
            raw_pairs = []
        by_name = {p["name"]: p for p in parts}
        seam_compliance = float(getattr(props, "seam_compliance", 5e-5))
        seam_compliance = max(0.0, min(1.0, seam_compliance))
        seen = set()
        if isinstance(raw_pairs, list):
            for row in raw_pairs:
                if not isinstance(row, (list, tuple)) or len(row) != 4:
                    continue
                name_a, idx_a, name_b, idx_b = row
                part_a = by_name.get(str(name_a))
                part_b = by_name.get(str(name_b))
                if part_a is None or part_b is None:
                    continue
                try:
                    ia, ib = int(idx_a), int(idx_b)
                except Exception:
                    continue
                if ia < 0 or ib < 0 or ia >= int(part_a["vertex_count"]) or ib >= int(part_b["vertex_count"]):
                    continue
                ga = int(part_a["vertex_offset"]) + ia
                gb = int(part_b["vertex_offset"]) + ib
                if ga == gb:
                    continue
                key = (ga, gb) if ga < gb else (gb, ga)
                if key in seen:
                    continue
                seen.add(key)
                seams.append({"a": int(ga), "b": int(gb), "compliance": seam_compliance})
    # Shear constraints from quad diagonals (rest length taken from merged rest positions).
    shears = []
    shear_compliance = float(getattr(props, "shear_compliance", 5e-5))
    shear_compliance = max(0.0, min(1.0, shear_compliance))
    vert_count = len(pos_values) // 3
    seen_shears = set()
    for ga, gb in shear_local_pairs:
        if ga < 0 or gb < 0 or ga >= vert_count or gb >= vert_count or ga == gb:
            continue
        key = (ga, gb) if ga < gb else (gb, ga)
        if key in seen_shears:
            continue
        dx = pos_values[ga * 3] - pos_values[gb * 3]
        dy = pos_values[ga * 3 + 1] - pos_values[gb * 3 + 1]
        dz = pos_values[ga * 3 + 2] - pos_values[gb * 3 + 2]
        rest = (dx * dx + dy * dy + dz * dz) ** 0.5
        if rest <= 1e-9:
            continue
        seen_shears.add(key)
        shears.append({"a": int(ga), "b": int(gb), "rest": float(rest), "compliance": shear_compliance})
    scene_payload = {
        "scene_id": scene_id,
        "unit": "m",
        "up_axis": "Y",
        "topology_version": topology_version,
        "vertex_count": offset,
        "triangle_count": len(triangles) // 3,
        "pins": pins,
        "seams": seams,
        "shears": shears,
        "collision_objects": collisions,
    }
    config = {
        "dt": float(props.dt),
        "substeps": int(props.substeps),
        "iterations": int(props.iterations),
        "gravity": [0.0, float(props.gravity_z), 0.0],
        "damping": float(props.damping),
        "preview_every": int(props.preview_every),
        "realtime_priority": bool(getattr(props, "realtime_priority", True)),
        "seed": 1,
        "materials": [{
            "id": props.material_preset.lower(),
            "density_kg_m2": float(props.density),
            "stretch_compliance": float(props.stretch_compliance),
            "bend_compliance": float(props.bend_compliance),
            "shear_compliance": float(props.shear_compliance),
            "anisotropic": bool(getattr(props, "anisotropic", False)),
            "warp_compliance": float(getattr(props, "warp_compliance", props.stretch_compliance)),
            "weft_compliance": float(getattr(props, "weft_compliance", props.stretch_compliance)),
            "warp_dir": [1.0, 0.0, 0.0] if getattr(props, "warp_axis", "X") == "X" else [0.0, 0.0, -1.0],
            "friction": float(props.friction),
            "thickness_m": _clamp_engine_thickness(props.thickness),
        }],
        "collision": {
            "thickness_m": _clamp_engine_thickness(props.collision_thickness),
            "iterations": int(props.collision_iterations),
            "self_collision": bool(props.self_collision),
            "self_thickness_m": _clamp_engine_thickness(props.self_collision_thickness),
        },
        "output": {"positions": True, "velocities": False, "normals": False},
    }
    return (
        scene_payload,
        pos_values,
        triangles,
        {"pins": pins, "pin_group": pin_group_used, "seams": seams, "shears": shears,
         "collisions": collisions, "mesh_colliders": mesh_colliders, "parts": parts},
        config,
    )

def _collider_matrix_sig(obj) -> tuple:
    return tuple(round(float(v), 6) for row in obj.matrix_world for v in row)


def _collision_mesh_objects(context, props) -> List[Any]:
    coll = getattr(props, "collision_collection", None)
    if coll is None:
        return []
    cloth_names = {o.name for o in collect_cloth_objects(context, props)}
    return [o for o in coll.all_objects if o.type == "MESH" and o.name not in cloth_names]


def _has_deform_geometry(obj) -> bool:
    """True when modifiers/shape keys can change the collider mesh geometry (not just its transform)."""
    try:
        if obj.data is not None and obj.data.shape_keys is not None:
            return True
    except Exception:
        pass
    for mod in getattr(obj, "modifiers", []):
        if mod.type in ("ARMATURE", "CAST", "SURFACE_DEFORM", "MESH_CACHE", "HOOK", "SHRINKWRAP", "SIMPLE_DEFORM"):
            return True
    return False


def _matrix_rows(mat) -> list:
    return [[float(v) for v in row] for row in mat]


def _engine_delta_matrix(base_rows: list, cur_matrix) -> list:
    """Return row-major engine-coordinate delta = C * (cur * base^-1) * C^-1."""
    from mathutils import Matrix
    base = Matrix(base_rows)
    delta_bl = cur_matrix @ base.inverted()
    C = Matrix(((1.0, 0.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0), (0.0, -1.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0)))
    Ci = Matrix(((1.0, 0.0, 0.0, 0.0), (0.0, 0.0, -1.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0)))
    e = C @ delta_bl @ Ci
    return [float(e[r][c]) for r in range(4) for c in range(4)]


def _collider_deform_sig(obj) -> tuple:
    """Cheap signature of armature pose / shape keys so posing without frame change updates the collider."""
    items = []
    for mod in getattr(obj, "modifiers", []):
        if mod.type == "ARMATURE" and getattr(mod, "object", None) is not None:
            try:
                for pb in mod.object.pose.bones:
                    items.append(tuple(round(float(v), 4) for row in pb.matrix for v in row))
            except Exception:
                pass
    try:
        sk = obj.data.shape_keys if obj.data is not None else None
        if sk is not None:
            for kb in sk.key_blocks:
                items.append(round(float(kb.value), 4))
    except Exception:
        pass
    return tuple(items)


def reset_collider_tracking(context, props) -> None:
    global _collider_move_sig, _collider_base_world, _collider_deform_sigs
    global _last_seen_frame, _pending_geom_updates, _last_geom_update
    global _last_deform_change_time, _was_playing
    objs = _collision_mesh_objects(context, props)
    _collider_move_sig = {o.name: _collider_matrix_sig(o) for o in objs}
    _collider_base_world = {o.name: _matrix_rows(o.matrix_world) for o in objs}
    _collider_deform_sigs = {o.name: _collider_deform_sig(o) for o in objs}
    _pending_geom_updates = set()
    _last_geom_update = 0.0
    _last_deform_change_time = 0.0
    _was_playing = False
    try:
        _last_seen_frame = int(context.scene.frame_current)
    except Exception:
        _last_seen_frame = -1


def _collider_key(mc: Dict[str, Any]) -> str:
    return str(mc.get("name") or str(mc.get("id", "")).split(":", 1)[-1])


def _as_float32_positions(mc: Dict[str, Any]):
    np = _numpy()
    pos = mc.get("positions", [])
    if np is None:
        return None
    n = len(pos) // 3
    if n <= 0:
        return None
    return np.asarray(pos, dtype=np.float32).reshape(n, 3)


def _setup_pin_follow(cloth_positions, scene_payload: Dict[str, Any], mesh_colliders: List[Dict[str, Any]]) -> None:
    """Bind every fixed pin to nearby collider skin vertices at submission time.

    Each pin stores the rest offset from up to 4 collider vertices. When the
    collider deforms (armature/shape keys) or moves rigidly, the pin target is
    moved by the weighted displacement of those bound vertices, keeping the
    garment waistband on the character instead of freezing in world space.
    """
    global _scene_rest_positions, _pin_indices, _pin_rest_targets, _pin_bindings, _pin_bound_names
    _scene_rest_positions = None
    _pin_indices = []
    _pin_rest_targets = None
    _pin_bindings = None
    _pin_bound_names = set()
    np = _numpy()
    if np is None:
        return
    try:
        rest = np.asarray(cloth_positions, dtype=np.float64).reshape(-1, 3)
    except Exception:
        return
    _scene_rest_positions = rest
    pins = scene_payload.get("pins") or []
    indices = sorted({int(i) for p in pins for i in p.get("indices", [])
                      if isinstance(i, (int, float)) and 0 <= int(i) < rest.shape[0]})
    if not indices:
        return
    _pin_indices = indices
    _pin_rest_targets = rest[indices].copy()
    if not mesh_colliders:
        return
    rest_by: Dict[str, Any] = {}
    for mc in mesh_colliders:
        arr = _collider_rest_positions.get(_collider_key(mc))
        if arr is None:
            arr = _as_float32_positions(mc)
        if arr is not None and len(arr) > 0:
            rest_by[_collider_key(mc)] = np.asarray(arr, dtype=np.float64).reshape(-1, 3)
    if not rest_by:
        return
    names = []
    chunks = []
    off = 0
    for name, arr in rest_by.items():
        names.append((name, off, int(arr.shape[0])))
        chunks.append(arr)
        off += int(arr.shape[0])
    allpos = np.concatenate(chunks, axis=0)
    bindings: List[List[Tuple[str, int, float]]] = []
    bound_names = set()
    max_d = float(_PIN_FOLLOW_MAX_DISTANCE)
    for k in range(len(indices)):
        p = _pin_rest_targets[k]
        d2 = ((allpos - p) ** 2).sum(axis=1)
        k_near = min(4, int(d2.shape[0]))
        if k_near <= 0:
            bindings.append([])
            continue
        if k_near < int(d2.shape[0]):
            idx = np.argpartition(d2, k_near - 1)[:k_near]
        else:
            idx = np.arange(int(d2.shape[0]))
        idx = idx[np.argsort(d2[idx])]
        dmin = float(d2[int(idx[0])]) ** 0.5
        if dmin > max_d:
            bindings.append([])
            continue
        anchors = []
        weights = []
        for j in idx:
            jj = int(j)
            d = float(d2[jj]) ** 0.5
            if d > max(dmin * 1.5 + 0.01, dmin + 0.02):
                continue
            for name, start, count in names:
                if start <= jj < start + count:
                    anchors.append((name, jj - start))
                    weights.append(1.0 / (d + 1e-4))
                    break
        if not anchors:
            bindings.append([])
            continue
        wsum = sum(weights)
        row = [(name, vi, float(w / wsum)) for (name, vi), w in zip(anchors, weights)]
        bindings.append(row)
        bound_names.update(name for name, _vi, _w in row)
    _pin_bindings = bindings
    _pin_bound_names = bound_names


def _setup_collider_follow(mesh_colliders: List[Dict[str, Any]], cloth_positions, scene_payload: Dict[str, Any]) -> None:
    """Seed rest/current collider vertex buffers and pin bindings after scene submit."""
    global _collider_topology, _collider_rest_positions, _collider_current_positions
    _collider_topology = {}
    _collider_rest_positions = {}
    _collider_current_positions = {}
    for mc in mesh_colliders or []:
        name = _collider_key(mc)
        arr = _as_float32_positions(mc)
        if arr is not None:
            _collider_topology[name] = int(arr.shape[0])
            _collider_rest_positions[name] = arr.copy()
            _collider_current_positions[name] = arr.copy()
        else:
            _collider_topology[name] = len(mc.get("positions", [])) // 3
    _setup_pin_follow(cloth_positions, scene_payload, mesh_colliders or [])


def _extract_collider_positions(context, obj, expected_count: int):
    """Fast world-space vertex extraction for an evaluated mesh collider.

    Reads only vertex coordinates from the evaluated mesh (no to_mesh triangle
    extraction and no Python loop over vertices with numpy) so it can run on
    every animation frame while staying well under the Blender main-thread
    budget. Returns float32 ndarray[N,3] in engine coords, or None if topology
    changed/unavailable.
    """
    try:
        depsgraph = context.evaluated_depsgraph_get()
        eval_obj = obj.evaluated_get(depsgraph)
        mesh = None
        temp = False
        try:
            mesh = eval_obj.data
            if mesh is None or len(mesh.vertices) != expected_count:
                mesh = None
        except Exception:
            mesh = None
        if mesh is None:
            mesh = eval_obj.to_mesh()
            temp = True
        try:
            n = len(mesh.vertices)
            if n != expected_count:
                return None
            np = _numpy()
            if np is not None:
                co = np.empty(n * 3, dtype=np.float32)
                mesh.vertices.foreach_get("co", co)
                co = co.reshape(n, 3).astype(np.float64)
                mat = np.array(eval_obj.matrix_world, dtype=np.float64)
                world = co @ mat[:3, :3].T + mat[:3, 3]
                eng = np.empty((n, 3), dtype=np.float32)
                eng[:, 0] = world[:, 0]
                eng[:, 1] = world[:, 2]
                eng[:, 2] = -world[:, 1]
                return eng
            out = []
            mw = eval_obj.matrix_world
            for v in mesh.vertices:
                w = mw @ v.co
                out.extend((float(w.x), float(w.z), -float(w.y)))
            return out
        finally:
            if temp:
                try:
                    eval_obj.to_mesh_clear()
                except Exception:
                    pass
    except Exception:
        return None


def _compute_pin_targets(rigid_deltas: Dict[str, list]):
    """World-space targets for fixed pins, following the collider rigidly.

    Every pin is bound to up to 4 nearby collider skin vertices, but each pin's
    target is NOT computed by applying its own anchors' raw displacements:
    adjacent waistband pins then bind to different skin islands (waist vs arm
    vs thigh), move apart non-rigidly and tear the waistband (observed 12.7x
    stretch on a 7 mm rest edge of the real Konark skirt while every pin
    individually matched its target).  Instead fit one best rigid rotation +
    translation from all rest anchor samples to their current positions with
    weighted Kabsch/SVD, then transform every rest pin by that same rigid
    transform.  Pairwise pin distances stay constant (zero tearing), and the
    waistband now follows torso rotation/falling instead of translation only.
    """
    np = _numpy()
    if np is None or not _pin_bindings or _pin_rest_targets is None:
        return None
    if not _pin_bound_names:
        return None
    rest_by = _collider_rest_positions
    cur_by = _collider_current_positions
    rest_pins = np.asarray(_pin_rest_targets, dtype=np.float64)
    rest_samples = []
    cur_samples = []
    weights = []
    for anchors in _pin_bindings:
        if not anchors:
            continue
        for name, vi, w in anchors:
            cur = cur_by.get(name)
            rest = rest_by.get(name)
            if cur is None or rest is None or vi >= len(cur) or vi >= len(rest):
                continue
            base_p = np.asarray(cur[vi], dtype=np.float64)
            if name in rigid_deltas:
                D = rigid_deltas[name]
                x, y, z = float(base_p[0]), float(base_p[1]), float(base_p[2])
                new_p = np.array([
                    D[0] * x + D[1] * y + D[2] * z + D[3],
                    D[4] * x + D[5] * y + D[6] * z + D[7],
                    D[8] * x + D[9] * y + D[10] * z + D[11],
                ], dtype=np.float64)
            else:
                new_p = base_p
            rest_samples.append(np.asarray(rest[vi], dtype=np.float64))
            cur_samples.append(new_p)
            weights.append(max(0.0, float(w)))
    if not weights or float(sum(weights)) <= 0.0:
        return None
    A = np.asarray(rest_samples, dtype=np.float64).reshape(-1, 3)
    B = np.asarray(cur_samples, dtype=np.float64).reshape(-1, 3)
    W = np.asarray(weights, dtype=np.float64)
    W = W / max(float(W.sum()), 1e-12)
    ca = (A * W[:, None]).sum(axis=0)
    cb = (B * W[:, None]).sum(axis=0)
    Ac = A - ca
    Bc = B - cb
    spread = float(np.sqrt(max(0.0, float((W * (Ac * Ac).sum(axis=1)).sum()))))
    targets = None
    if A.shape[0] >= 3 and spread > 1e-9:
        try:
            H = (Ac * W[:, None]).T @ Bc
            U, _S, Vt = np.linalg.svd(H)
            Vt_fix = Vt.copy()
            if float(np.linalg.det(Vt_fix.T @ U.T)) < 0.0:
                Vt_fix[-1, :] *= -1.0
            R = Vt_fix.T @ U.T
            if np.isfinite(R).all():
                targets = (rest_pins - ca) @ R.T + cb
        except Exception:
            targets = None
    if targets is None:
        # Degenerate anchor cloud: fall back to weighted translation.
        targets = rest_pins + (cb - ca)
    if float(np.abs(targets - rest_pins).max()) <= 1e-12:
        return None
    return targets.astype(np.float32)


def sync_moving_colliders(context, props, client: Optional[EngineClient] = None) -> int:
    """Stream collider updates to the engine without blocking Blender's main thread.

    - Rigid move/rotate/scale: tiny transform delta (no BVH rebuild, no vertex read).
    - Animated/deformed mesh (armature pose, shape keys, timeline playback): read
      evaluated world-space vertices with a cached topology and send only positions;
      the engine refits its BVH bounds in place. This runs during timeline playback
      so a skinned body collider follows the character instead of freezing.
    - Pins: when props.pin_follow_collider is enabled, fixed pins follow the local
      displacement of nearby collider skin vertices and are sent with the same
      atomic command as the collider update.
    """
    global _collider_move_sig, _collider_base_world, _collider_deform_sigs
    global _last_seen_frame, _pending_geom_updates, _last_geom_update
    global _last_deform_change_time, _was_playing
    global _collider_topology, _collider_current_positions
    client = client or active_client
    if client is None or not client.connected or not client.scene_id:
        return 0
    if client.state not in ("RUNNING", "PAUSED", "READY", "STOPPED"):
        return 0
    if getattr(props, "collision_collection", None) is None:
        return 0
    objs = _collision_mesh_objects(context, props)
    if not objs:
        return 0
    now = time.monotonic()
    playing = _animation_playing(context)
    _was_playing = bool(playing)
    try:
        frame = int(context.scene.frame_current)
    except Exception:
        frame = _last_seen_frame
    frame_changed = frame != _last_seen_frame
    _last_seen_frame = frame

    geom_names = set()
    rigid_moved = []
    deform_sig_updates = {}
    for obj in objs:
        matrix_sig = _collider_matrix_sig(obj)
        matrix_changed = _collider_move_sig.get(obj.name) != matrix_sig
        if matrix_changed:
            _collider_move_sig[obj.name] = matrix_sig
        if obj.name not in _collider_base_world:
            _collider_base_world[obj.name] = _matrix_rows(obj.matrix_world)
        has_deform = _has_deform_geometry(obj)
        deform_changed = False
        dsig = None
        if has_deform:
            if frame_changed:
                deform_changed = True
                if not playing:
                    dsig = _collider_deform_sig(obj)
                    deform_sig_updates[obj.name] = dsig
            elif not playing:
                dsig = _collider_deform_sig(obj)
                prev_sig = _collider_deform_sigs.get(obj.name)
                if prev_sig is not None and prev_sig != dsig:
                    deform_changed = True
        if deform_changed:
            geom_names.add(obj.name)
            if dsig is not None:
                deform_sig_updates[obj.name] = dsig
        elif matrix_changed:
            rigid_moved.append(obj)
    if frame_changed and not playing:
        # Scrubbing while paused must also update all deformation-capable colliders.
        for obj in objs:
            if _has_deform_geometry(obj):
                geom_names.add(obj.name)

    deform_entries = []
    full_update_names = set(_pending_geom_updates)
    _pending_geom_updates.clear()
    updated = 0
    for obj in objs:
        if obj.name not in geom_names:
            continue
        expected = int(_collider_topology.get(obj.name, 0))
        if expected <= 0:
            full_update_names.add(obj.name)
            continue
        pos = _extract_collider_positions(context, obj, expected)
        if pos is None:
            full_update_names.add(obj.name)
            continue
        prev = _collider_current_positions.get(obj.name)
        changed = True
        if prev is not None and len(prev) == len(pos):
            np = _numpy()
            if np is not None:
                try:
                    changed = float(np.abs(np.asarray(pos) - np.asarray(prev)).max()) > 1e-5
                except Exception:
                    changed = True
            else:
                changed = True
        if changed:
            _collider_current_positions[obj.name] = pos.copy() if hasattr(pos, "copy") else list(pos)
            deform_entries.append({"id": f"collection:{obj.name}", "positions": pos})
            updated += 1
        # The extracted world positions already include the current object transform.
        _collider_base_world[obj.name] = _matrix_rows(obj.matrix_world)
        _collider_move_sig[obj.name] = _collider_matrix_sig(obj)
        if obj.name in deform_sig_updates:
            _collider_deform_sigs[obj.name] = deform_sig_updates[obj.name]

    if full_update_names:
        # Rare: vertex topology changed. Fall back to a full topology upload.
        try:
            context.view_layer.update()
        except Exception:
            pass
        mesh_colliders = collect_collision_collection(context, props, only_names=full_update_names)
        if mesh_colliders:
            _enqueue_sync("mesh", client, mesh_colliders)
            updated += len(mesh_colliders)
            for mc in mesh_colliders:
                name = _collider_key(mc)
                arr = _as_float32_positions(mc)
                if arr is None:
                    continue
                _collider_topology[name] = int(arr.shape[0])
                _collider_rest_positions[name] = arr.copy()
                _collider_current_positions[name] = arr.copy()
                obj = next((o for o in objs if o.name == name), None)
                if obj is not None:
                    _collider_base_world[name] = _matrix_rows(obj.matrix_world)
                    _collider_move_sig[name] = _collider_matrix_sig(obj)

    rigid_entries = []
    rigid_deltas: Dict[str, list] = {}
    for obj in rigid_moved:
        if obj.name in geom_names:
            continue
        base = _collider_base_world.get(obj.name)
        if base is None:
            continue
        try:
            mat = _engine_delta_matrix(base, obj.matrix_world)
        except Exception:
            _pending_geom_updates.add(obj.name)
            _last_deform_change_time = now
            continue
        rigid_entries.append({"id": f"collection:{obj.name}", "matrix": mat})
        rigid_deltas[obj.name] = mat
        updated += 1

    pin_follow = bool(getattr(props, "pin_follow_collider", True))
    pin_targets = None
    touched_for_pins = set(rigid_deltas.keys())
    for e in deform_entries:
        touched_for_pins.add(str(e["id"]).split(":", 1)[-1])
    if pin_follow and _pin_bindings and (_pin_bound_names & touched_for_pins):
        pin_targets = _compute_pin_targets(rigid_deltas)

    # Transforms must reach the engine before pins that were computed including
    # that rigid motion; deform updates carry their pin targets atomically.
    if rigid_entries:
        _enqueue_sync("transforms", client, rigid_entries)
    if deform_entries:
        _enqueue_sync("deform", client, {"colliders": deform_entries, "pin_targets": pin_targets})
    elif pin_targets is not None:
        _enqueue_sync("pins", client, pin_targets)
    return updated


def capture_initial_cloth_geometry(objs) -> None:
    """Snapshot local mesh vertex coordinates for later one-click restore."""
    global _initial_cloth_vertices
    snapshot: Dict[str, Tuple[int, Any]] = {}
    np = _numpy()
    for obj in objs or []:
        if obj is None or obj.type != "MESH":
            continue
        mesh = obj.data
        n = len(mesh.vertices)
        if n <= 0:
            continue
        if np is not None:
            co = np.empty(n * 3, dtype=np.float32)
            mesh.vertices.foreach_get("co", co)
            snapshot[obj.name] = (n, co.copy())
        else:
            co = [0.0] * (n * 3)
            mesh.vertices.foreach_get("co", co)
            snapshot[obj.name] = (n, co)
    _initial_cloth_vertices = snapshot


def restore_initial_cloth_geometry() -> Tuple[List[str], List[str]]:
    """Put every cloth object's vertices back to the snapshot taken at submission."""
    restored: List[str] = []
    skipped: List[str] = []
    np = _numpy()
    for name, rec in list(_initial_cloth_vertices.items()):
        obj = bpy.data.objects.get(name)
        if obj is None or obj.type != "MESH":
            skipped.append(f"{name}: 对象已不存在")
            continue
        n, buf = rec
        mesh = obj.data
        if len(mesh.vertices) != n:
            skipped.append(f"{name}: 顶点数已变化")
            continue
        if np is not None and isinstance(buf, np.ndarray):
            mesh.vertices.foreach_set("co", np.ascontiguousarray(buf, dtype=np.float32))
        else:
            mesh.vertices.foreach_set("co", list(buf))
        mesh.update()
        obj.update_tag()
        restored.append(name)
    if restored:
        try:
            bpy.context.view_layer.update()
        except Exception:
            pass
    return restored, skipped


def restore_initial_state(context, props) -> Dict[str, Any]:
    """One-click reset: stop/reset engine solver, clear playback, restore visible mesh."""
    global last_applied_frame_version
    reset_display_smoothing()
    reset_perf_props(props)
    info: Dict[str, Any] = {
        "engine_reset": False,
        "restored": [],
        "skipped": [],
        "has_snapshot": bool(_initial_cloth_vertices),
    }
    client = active_client
    if client is not None and getattr(client, "connected", False):
        _drain_sync_tasks(2.0)
        if client.scene_id and client.state not in ("CONNECTED", "SCENE_READY", "DISCONNECTED"):
            client.reset()
            info["engine_reset"] = True
        client.clear_preview()
        try:
            reset_collider_tracking(context, props)
            # Engine reset restores pins to their scene-submit world targets; if
            # the character is not at its rest pose, immediately re-anchor pins to
            # the current collider pose so a reset doesn't detach the waistband.
            pin_targets = _compute_pin_targets({})
            if pin_targets is not None and getattr(props, "pin_follow_collider", True):
                _enqueue_sync("pins", client, pin_targets)
        except Exception:
            pass
        last_applied_frame_version = client.frame_snapshot()[0]
    props.use_cache_playback = False
    restored, skipped = restore_initial_cloth_geometry()
    info["restored"] = restored
    info["skipped"] = skipped
    props.progress_text = ""
    # Clear stale per-frame diagnostics so the panel reflects the restored frame 0.
    props.diag_stretch_max = 1.0
    props.diag_stretch_min = 1.0
    props.diag_stretch_mean = 1.0
    props.diag_seam_max = 0.0
    props.diag_seam_mean = 0.0
    props.diag_seam_count = 0
    props.diag_shear_count = 0
    props.diag_stretch_count = 0
    props.diag_collision_depth = 0.0
    props.diag_self_depth = 0.0
    props.diag_stable = True
    props.diag_status = "已恢复初始状态（等待重新开始模拟）" if restored else "尚未记录初始布料形态"
    return info


def auto_restore_character_pins(props) -> bool:
    """Restore pins for a character-following garment unless free-fall was explicit.

    A .blend saved while testing with enable_pins=False leaves the panel in
    "未固定，布料自由下落" even though pin_follow_collider is still on; clicking
    the normal prepare / quick-start action would submit pins=[] and the skirt
    drops to the floor. The explicit free-fall toggle sets free_fall_test=True,
    which is the only state that keeps the unpinned free-fall test behavior.
    """
    if (not bool(getattr(props, "enable_pins", True))
            and bool(getattr(props, "pin_follow_collider", True))
            and not bool(getattr(props, "free_fall_test", False))):
        props.enable_pins = True
        return True
    return False


def prepare_scene(context, props, client: Optional[EngineClient] = None) -> Dict[str, Any]:
    client = client or ensure_client(context, props)
    # Do not let a background collider/grab request race scene re-submission.
    _drain_sync_tasks(2.0)
    # Character garments must stay attached when the user runs the normal
    # character-following workflow. A legacy/existing .blend can have
    # enable_pins=False saved from earlier debugging (the panel then reads
    # "未固定，布料自由下落" and the skirt drops to the floor during Mixamo
    # playback even though "固定点跟随角色动画" is still on). Unless the user
    # explicitly entered free-fall test mode through the toggle button, restore
    # pins automatically before submitting the scene.
    auto_pin_restored = auto_restore_character_pins(props)
    # Validate the mesh first so an invalid selection never interrupts a running sim.
    scene_payload, positions, triangles, extra, config = build_scene_data(context, props)
    global _active_pin_indices, _active_pin_weights
    _active_pin_indices = list(scene_payload["pins"][0]["indices"]) if scene_payload.get("pins") else []
    _active_pin_weights = list(scene_payload["pins"][0].get("weights", [])) if scene_payload.get("pins") else []
    capture_initial_cloth_geometry(collect_cloth_objects(context, props))
    mesh_colliders = extra.get("mesh_colliders", [])
    # Re-submitting a scene while a simulation/bake is active is a normal user
    # action ("prepare" or "quick start" clicked again). Stop cleanly first.
    if client.state in ("RUNNING", "PAUSED", "BAKING"):
        client.stop()
        client.clear_preview()
        global last_applied_frame_version
        last_applied_frame_version = 0
    reset_display_smoothing()
    scene_resp = client.create_scene(
        scene_payload["scene_id"],
        positions,
        triangles,
        pins=scene_payload["pins"],
        collision_objects=scene_payload["collision_objects"],
        mesh_colliders=mesh_colliders,
        seams=scene_payload.get("seams", []),
        shears=scene_payload.get("shears", []),
        topology_version=scene_payload["topology_version"],
        unit=scene_payload["unit"],
    )
    client.set_simulation(scene_payload["scene_id"], config)
    global _active_cloth_parts
    _active_cloth_parts = list(extra.get("parts", []))
    global _active_cloth_sig
    _active_cloth_sig = tuple(p["name"] for p in _active_cloth_parts)
    reset_collider_tracking(context, props)
    _setup_collider_follow(mesh_colliders, positions, scene_payload)
    mesh_tris = sum(len(mc["triangles"]) // 3 for mc in mesh_colliders)
    pin_count = len(scene_payload["pins"][0]["indices"]) if scene_payload["pins"] else 0
    pin_group = str(extra.get("pin_group", "") or getattr(props, "pin_vertex_group", "") or "")
    pin_label = "固定点 0（已解除固定）" if not bool(getattr(props, "enable_pins", True)) else f"固定点 {pin_count}（组 {pin_group}）"
    part_count = len(_active_cloth_parts)
    props.scene_info = (
        f"{scene_resp.get('vertex_count')} 顶点 / {scene_resp.get('triangle_count')} 三角面"
        f" | 布料 {part_count} 件"
        f" | {pin_label}"
        f" | 缝线 {len(scene_payload.get('seams', []))}"
        f" | 剪切 {len(scene_payload.get('shears', []))}"
        f" | 碰撞体 {len(scene_payload['collision_objects'])}"
        f" | 网格碰撞体 {len(mesh_colliders)} ({mesh_tris} 三角面)"
        f" | 自碰撞 {'开' if props.self_collision else '关'}"
    )
    if bool(getattr(props, "enable_pins", True)) and scene_payload.get("pins"):
        pw = scene_payload["pins"][0].get("weights") or []
        props.pin_status = (
            f"已提交固定组 {pin_group}：{pin_count} 个顶点，权重 "
            f"{min(pw) if pw else 0.0:.2f}–{max(pw) if pw else 0.0:.2f}"
        )
    elif not bool(getattr(props, "enable_pins", True)):
        props.pin_status = "固定已关闭（自由下落测试）"
    if auto_pin_restored:
        props.stats_text = "已自动恢复固定点并跟随角色动画（检测到固定点被解除，但“固定点跟随角色动画”仍开启）"
    return scene_resp


def ensure_simulation_running(context, props, client: Optional[EngineClient] = None) -> EngineClient:
    """Start/resume simulation as needed so mouse grab and controls work from any ready state."""
    client = client or ensure_client(context, props)
    state = client.state
    if state == "RUNNING":
        return client
    if state == "PAUSED":
        props.use_cache_playback = False
        client.resume()
        return client
    if state in ("READY", "STOPPED"):
        props.use_cache_playback = False
        if not client.scene_id:
            prepare_scene(context, props, client)
        client.start()
        return client
    if state in ("CONNECTED", "SCENE_READY"):
        props.use_cache_playback = False
        prepare_scene(context, props, client)
        client.start()
        return client
    raise EngineError("E_INVALID_STATE", f"当前状态 {state} 无法开始模拟", "请等待当前操作结束或重新提交场景")


# --------------------------------------------------------------------------- cache
def get_cache_reader(path: str) -> CspcReader:
    global _cache_reader, _cache_reader_path
    if _cache_reader is not None and _cache_reader_path == path:
        return _cache_reader
    close_cache_reader()
    _cache_reader = CspcReader(path)
    _cache_reader_path = path
    return _cache_reader


def verify_cache_file(path: str, progress=None) -> Dict[str, Any]:
    """Open a fresh read-only reader and deep-verify every frame (never deletes)."""
    reader = CspcReader(path)
    try:
        return reader.verify_all(progress=progress)
    finally:
        reader.close()


def close_cache_reader() -> None:
    global _cache_reader, _cache_reader_path
    if _cache_reader is not None:
        try:
            _cache_reader.close()
        except Exception:
            pass
    _cache_reader = None
    _cache_reader_path = ""


def apply_cache_frame(scene, props, frame: int, force: bool = False) -> bool:
    if not force and not props.use_cache_playback:
        return False
    path = bpy.path.abspath(props.cache_path) if props.cache_path else ""
    if not path or not os.path.isfile(path):
        return False
    parts = active_cloth_parts(props)
    if not parts:
        return False
    total_verts = sum(int(p.get("vertex_count", 0)) for p in parts)
    try:
        reader = get_cache_reader(path)
        if not reader.has_frame(frame):
            props.cache_status = f"缓存范围 {reader.frame_range[0]}..{reader.frame_range[1]}，无帧 {frame}"
            return False
        arr, sim_time = reader.read_frame(frame)
        if len(arr) != total_verts * 3:
            props.cache_status = f"缓存顶点数不匹配: 缓存 {len(arr)//3} / 网格 {total_verts}"
            return False
        apply_engine_positions_parts(parts, arr)
        props.cache_status = f"已读取缓存帧 {frame} (t={sim_time:.4f}s)"
        return True
    except Exception as exc:
        props.cache_status = f"读取缓存失败: {format_error(exc)}"
        return False


def reset_runtime() -> None:
    global active_client, last_applied_frame_version, _cache_reader, _cache_reader_path, _active_cloth_parts
    global _initial_cloth_vertices
    global _last_ui_redraw
    global _collider_move_sig, _collider_base_world, _collider_deform_sigs
    global _last_seen_frame, _pending_geom_updates, _last_geom_update
    global _active_cloth_sig
    global _collider_topology, _collider_rest_positions, _collider_current_positions
    global _scene_rest_positions, _pin_indices, _pin_rest_targets, _pin_bindings, _pin_bound_names
    _clear_sync_tasks()
    close_client()
    reset_display_smoothing()
    reset_perf_runtime()
    close_cache_reader()
    active_client = None
    last_applied_frame_version = 0
    _last_ui_redraw = 0.0
    _cache_reader = None
    _cache_reader_path = ""
    _active_cloth_parts = []
    _initial_cloth_vertices = {}
    _active_cloth_sig = ()
    _collider_move_sig = {}
    _collider_base_world = {}
    _collider_deform_sigs = {}
    _pending_geom_updates = set()
    _last_geom_update = 0.0
    _last_seen_frame = -1
    _collider_topology = {}
    _collider_rest_positions = {}
    _collider_current_positions = {}
    _scene_rest_positions = None
    _pin_indices = []
    _pin_rest_targets = None
    _pin_bindings = None
    _pin_bound_names = set()
    global _active_pin_indices, _active_pin_weights, _pin_sync_busy
    _active_pin_indices = []
    _active_pin_weights = []
    _pin_sync_busy = False
