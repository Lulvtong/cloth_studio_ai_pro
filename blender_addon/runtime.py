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

active_client: Optional[EngineClient] = None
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
_sync_error: str = ""
GEOM_IDLE_DELAY = 0.6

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
            "请重新安装扩展包，或在 Engine 面板中指定正确路径",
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
    last_applied_frame_version = 0
    props.last_warning = ""
    props.log_path = default_log_dir()
    ensure_timer()
    return client


def close_client() -> None:
    global active_client
    client = active_client
    active_client = None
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
        # While timeline cache playback is enabled, the frame_change handler owns
        # the mesh; applying a live preview packet here would fight the cache.
        if packet is not None and version != last_applied_frame_version and not props.use_cache_playback:
            parts = active_cloth_parts(props)
            total_verts = sum(int(p.get("vertex_count", 0)) for p in parts)
            if parts and total_verts * 3 == len(packet.positions):
                apply_engine_positions_parts(parts, packet.positions)
                last_applied_frame_version = version
                st = packet.stats or {}
                quality = int(st.get("quality_level", 0) or 0)
                quality_note = ""
                if quality > 0:
                    quality_note = (
                        f" | 实时{quality}档(子步{int(st.get('substeps', 0))}/迭代{int(st.get('iterations', 0))}"
                        f"/碰撞{int(st.get('collision_iterations', 0))})"
                    )
                backend_note = " | GPU(OpenCL)" if (st.get("gpu_used") and st.get("backend") == "opencl") else " | CPU"
                props.stats_text = (
                    f"帧 {packet.frame_index} | 步耗时 {float(st.get('step_ms', 0.0)):.2f} ms"
                    f" | 碰撞 {int(st.get('collisions', 0))} | 自碰撞 {int(st.get('self_collisions', 0))}"
                    f" | 约束误差 {float(st.get('constraint_max_error', 0.0)):.5f}{quality_note}{backend_note}"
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
    except Exception as exc:  # timer must never raise into Blender
        props.last_error = f"预览更新失败: {format_error(exc)}"
        props.last_error_detail = f"{type(exc).__name__}: {exc}"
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
    if isinstance(snap, str) and snap.strip():
        cached = sorted({int(x) for x in snap.split(",") if x.strip().isdigit() and 0 <= int(x) < n})
        if cached:
            return cached
    if len(world_z) > 0:
        zmax = max(world_z)
        zmin = min(world_z)
        if zmax - zmin > 1e-4:
            pin_indices = [i for i, z in enumerate(world_z) if z >= zmax - 1e-3]
        obj["csp_pin_snapshot"] = ",".join(str(i) for i in pin_indices)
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
            part_pins = _resolve_part_pins(obj, n, world_z)
            pin_indices.extend(offset + i for i in part_pins)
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
    pin_indices = sorted({i for i in pin_indices if 0 <= i < offset})
    pins = [{"indices": pin_indices, "mode": "fixed"}] if pin_indices else []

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
        {"pins": pins, "seams": seams, "shears": shears, "collisions": collisions, "mesh_colliders": mesh_colliders, "parts": parts},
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


def sync_moving_colliders(context, props, client: Optional[EngineClient] = None) -> int:
    """Queue collider updates to a background thread; never block Blender's main thread.

    - Rigid move/rotate/scale: tiny transform matrix task (no BVH rebuild).
    - Deformed mesh (armature pose/shape keys): expensive extraction happens only after
      posing/playback has been idle for GEOM_IDLE_DELAY seconds, and is skipped entirely
      while Blender's timeline is playing so playback FPS is not affected.
    """
    global _collider_move_sig, _collider_base_world, _collider_deform_sigs
    global _last_seen_frame, _pending_geom_updates, _last_geom_update
    global _last_deform_change_time, _was_playing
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
    if playing:
        _was_playing = True
    elif _was_playing:
        # Playback just stopped: refresh deformed colliders once after a short idle delay.
        _was_playing = False
        for obj in objs:
            if _has_deform_geometry(obj):
                _pending_geom_updates.add(obj.name)
        _last_deform_change_time = now
    moved_objs = []
    for obj in objs:
        sig = _collider_matrix_sig(obj)
        if _collider_move_sig.get(obj.name) != sig:
            _collider_move_sig[obj.name] = sig
            moved_objs.append(obj)
        if obj.name not in _collider_base_world:
            _collider_base_world[obj.name] = _matrix_rows(obj.matrix_world)
        if not playing:
            dsig = _collider_deform_sig(obj)
            if obj.name in _collider_deform_sigs and _collider_deform_sigs.get(obj.name) != dsig:
                _pending_geom_updates.add(obj.name)
                _last_deform_change_time = now
            _collider_deform_sigs[obj.name] = dsig
    try:
        frame = int(context.scene.frame_current)
    except Exception:
        frame = _last_seen_frame
    if frame != _last_seen_frame:
        _last_seen_frame = frame
        if not playing:
            for obj in objs:
                if _has_deform_geometry(obj):
                    _pending_geom_updates.add(obj.name)
                    _last_deform_change_time = now
    # Heavy mesh extraction/upload is debounced until posing/scrubbing stops and is
    # deferred completely during timeline playback.
    geom_names = set()
    if (not playing and _pending_geom_updates
            and (now - _last_deform_change_time) >= GEOM_IDLE_DELAY):
        geom_names = set(_pending_geom_updates)
        _pending_geom_updates.clear()
        _last_geom_update = now
    updated = 0
    if geom_names:
        try:
            context.view_layer.update()
        except Exception:
            pass
        mesh_colliders = collect_collision_collection(context, props, only_names=geom_names)
        if mesh_colliders:
            _enqueue_sync("mesh", client, mesh_colliders)
            updated += len(mesh_colliders)
        for obj in objs:
            if obj.name in geom_names:
                _collider_base_world[obj.name] = _matrix_rows(obj.matrix_world)
    # Rigid object moves: enqueue tiny transform deltas; the worker sends them asynchronously.
    pose_entries = []
    for obj in moved_objs:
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
        pose_entries.append({"id": f"collection:{obj.name}", "matrix": mat})
    if pose_entries:
        _enqueue_sync("transforms", client, pose_entries)
        updated += len(pose_entries)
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


def prepare_scene(context, props, client: Optional[EngineClient] = None) -> Dict[str, Any]:
    client = client or ensure_client(context, props)
    # Do not let a background collider/grab request race scene re-submission.
    _drain_sync_tasks(2.0)
    # Validate the mesh first so an invalid selection never interrupts a running sim.
    scene_payload, positions, triangles, extra, config = build_scene_data(context, props)
    capture_initial_cloth_geometry(collect_cloth_objects(context, props))
    mesh_colliders = extra.get("mesh_colliders", [])
    # Re-submitting a scene while a simulation/bake is active is a normal user
    # action ("prepare" or "quick start" clicked again). Stop cleanly first.
    if client.state in ("RUNNING", "PAUSED", "BAKING"):
        client.stop()
        client.clear_preview()
        global last_applied_frame_version
        last_applied_frame_version = 0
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
    mesh_tris = sum(len(mc["triangles"]) // 3 for mc in mesh_colliders)
    pin_count = len(scene_payload["pins"][0]["indices"]) if scene_payload["pins"] else 0
    pin_label = "固定点 0（已解除固定）" if not bool(getattr(props, "enable_pins", True)) else f"固定点 {pin_count}"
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
    global _collider_move_sig, _collider_base_world, _collider_deform_sigs
    global _last_seen_frame, _pending_geom_updates, _last_geom_update
    global _active_cloth_sig
    _clear_sync_tasks()
    close_client()
    close_cache_reader()
    active_client = None
    last_applied_frame_version = 0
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
