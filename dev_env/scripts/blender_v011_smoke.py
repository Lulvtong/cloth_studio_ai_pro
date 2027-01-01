"""Headless Blender 5.2.6 smoke test for Cloth Studio AI Pro v0.11.

Tests the real add-on + C++ engine: native Pin vertex group, engine handshake,
real-time simulation, metrics extraction, pause/step/resume/stop, reset, bake
and cache integrity. Works in --mode source or --mode installed.

Run:
  blender --background --factory-startup --python dev_env/scripts/blender_v011_smoke.py -- --mode source --out dev_env/reports/blender_smoke.json
"""
from __future__ import annotations

import argparse
import importlib
import json
import math
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

import bpy

ROOT = Path(__file__).resolve().parents[2]
RESULTS = {"ok": False, "steps": {}, "errors": []}


def record(name: str, ok: bool, detail=None) -> None:
    RESULTS["steps"][name] = {"ok": bool(ok), "detail": detail}
    print(f"[V011_SMOKE] {'PASS' if ok else 'FAIL'} {name}: {detail}")


def require(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def load_addon(mode: str):
    if mode == "source":
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        mod = importlib.import_module("blender_addon")
        mod.register()
        return mod, importlib.import_module("blender_addon.runtime"), importlib.import_module("blender_addon.bridge")
    module_name = "bl_ext.user_default.cloth_studio_ai_pro"
    bpy.ops.preferences.addon_enable(module=module_name)
    mod = importlib.import_module(module_name)
    return mod, importlib.import_module(module_name + ".runtime"), importlib.import_module(module_name + ".bridge")


def mesh_coords(obj):
    n = len(obj.data.vertices)
    co = [0.0] * (n * 3)
    obj.data.vertices.foreach_get("co", co)
    return co


def wait_frames(runtime, timeout=20.0, min_new_frames=4, check=None):
    client = runtime.get_client()
    require(client is not None, "engine client is not active")
    start_version = runtime.last_applied_frame_version
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout:
        runtime._timer_tick()
        _, pkt = client.frame_snapshot()
        if pkt is not None and runtime.last_applied_frame_version >= start_version + min_new_frames:
            if check is None or check():
                return {"elapsed_s": round(time.perf_counter() - t0, 3),
                        "frames_applied": runtime.last_applied_frame_version - start_version,
                        "latest_frame_index": pkt.frame_index,
                        "step_ms": float((pkt.stats or {}).get("step_ms", 0.0))}
        time.sleep(0.03)
    raise AssertionError(f"preview did not advance: version {start_version} -> {runtime.last_applied_frame_version}")


def weight_count(obj, group_name: str):
    g = obj.vertex_groups.get(group_name)
    if g is None:
        return 0
    n = 0
    for v in obj.data.vertices:
        for ge in v.groups:
            if ge.group == g.index and ge.weight > 0:
                n += 1
    return n


def main() -> int:
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["source", "installed"], default="source")
    ap.add_argument("--out", default=str(ROOT / "dev_env" / "reports" / "blender_smoke.json"))
    args = ap.parse_args(argv)
    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = ROOT / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    mod = runtime = bridge = None
    tmpdir = Path(tempfile.mkdtemp(prefix="csp_v011_smoke_"))
    try:
        mod, runtime, bridge = load_addon(args.mode)
        props = bpy.context.scene.cloth_studio
        RESULTS["blender_version"] = bpy.app.version_string
        RESULTS["mode"] = args.mode
        RESULTS["addon_name"] = mod.__name__
        if props.cloth_object is None or props.cloth_object.name != "ClothStudio_Cloth":
            r = bpy.ops.cloth_studio_ai_pro.create_test_cloth()
            require("FINISHED" in r, f"create_test_cloth failed: {props.last_error}")
        obj = props.cloth_object
        require(obj is not None and obj.type == "MESH", "cloth object not set")
        require(len(obj.data.vertices) == 256, f"expected 256 verts, got {len(obj.data.vertices)}")
        pin_group = props.pin_vertex_group or "ClothStudio_Pin"
        wc = weight_count(obj, pin_group)
        require(wc > 0, f"native pin vertex group {pin_group!r} has no weights")
        record("v011_native_pin_vertex_group", True, f"{len(obj.data.vertices)} verts, pin_group={pin_group}, weighted={wc}")

        engine_path = runtime.find_engine_path(props)
        require(os.path.isfile(engine_path), f"engine binary missing: {engine_path}")
        RESULTS["engine_path"] = engine_path
        require(hasattr(props, "workbench_tab"), "v0.11 property workbench_tab missing")
        record("engine_path_and_v011_props", True, engine_path)

        r = bpy.ops.cloth_studio_ai_pro.engine_connect()
        require("FINISHED" in r, f"engine_connect failed: {props.last_error}")
        client = runtime.get_client()
        require(client is not None and client.connected, "client not connected")
        require("引擎" in props.engine_info, f"engine_info missing: {props.engine_info}")
        RESULTS["engine_info"] = props.engine_info
        caps_mem = client.capabilities.get("engine_memory", {})
        require(isinstance(caps_mem, dict) and (caps_mem.get("rss_mb") or 0) > 0, f"bad engine_memory: {caps_mem}")
        record("engine_handshake", True, props.engine_info)

        props.frame_end_bake = 6
        props.cache_path = str(tmpdir / "v011_smoke_cache.cspc")
        props.use_cache_playback = False
        r = bpy.ops.cloth_studio_ai_pro.prepare_scene()
        require("FINISHED" in r, f"prepare_scene failed: {props.last_error}")
        require(client.state == "READY", f"expected READY after prepare_scene, got {client.state}")
        record("scene_submit", True, props.scene_info)

        co_init = mesh_coords(obj)
        free_idx = 15 * 16 + 8
        free_z0 = co_init[free_idx * 3 + 2]
        r = bpy.ops.cloth_studio_ai_pro.quick_start()
        require("FINISHED" in r, f"quick_start failed: {props.last_error}")
        require(client.state == "RUNNING", f"expected RUNNING, got {client.state}")
        wait_info = wait_frames(
            runtime, timeout=20.0, min_new_frames=4,
            check=lambda: mesh_coords(obj)[free_idx * 3 + 2] < free_z0 - 0.02,
        )
        co_mid = mesh_coords(obj)
        free_z1 = co_mid[free_idx * 3 + 2]
        require(free_z1 < free_z0 - 0.01, f"cloth did not fall: z {free_z0:.3f} -> {free_z1:.3f}")
        pkt = client.latest_frame()
        stats = dict(pkt.stats or {}) if pkt is not None else {}
        require(float(stats.get("step_ms", 0.0)) > 0, f"missing step_ms stats: {stats}")
        require(bool(stats.get("stable", True)), f"unstable solve: {stats}")
        RESULTS["simulation"] = {
            "frame": wait_info.get("latest_frame_index"),
            "frames_applied": wait_info.get("frames_applied"),
            "step_ms": stats.get("step_ms"),
            "constraint_max_error": stats.get("constraint_max_error"),
            "constraint_error": stats.get("constraint_error"),
            "collision_max_depth": stats.get("collision_max_depth"),
            "self_collision_max_depth": stats.get("self_collision_max_depth"),
            "collisions": stats.get("collisions"),
            "self_collisions": stats.get("self_collisions"),
            "backend": stats.get("backend"),
            "gpu_used": stats.get("gpu_used"),
            "fps": props.perf_fps,
            "drop": {"free_z_before": free_z0, "free_z_after": free_z1},
            "engine_memory": client.capabilities.get("engine_memory"),
        }
        record("live_simulation_and_metrics", True, RESULTS["simulation"])

        r = bpy.ops.cloth_studio_ai_pro.pause()
        require("FINISHED" in r and client.state == "PAUSED", f"pause failed: {client.state} {props.last_error}")
        time.sleep(0.12)
        runtime._timer_tick()
        r = bpy.ops.cloth_studio_ai_pro.step()
        require("FINISHED" in r, f"step failed: {props.last_error}")
        time.sleep(0.12)
        runtime._timer_tick()
        r = bpy.ops.cloth_studio_ai_pro.resume()
        require("FINISHED" in r and client.state == "RUNNING", f"resume failed: {client.state}")
        wait_frames(runtime, timeout=10.0, min_new_frames=2)
        r = bpy.ops.cloth_studio_ai_pro.stop()
        require("FINISHED" in r and client.state == "STOPPED", f"stop failed: {client.state}")
        record("pause_step_resume_stop", True, "PAUSED -> step -> RUNNING -> STOPPED")

        r = bpy.ops.cloth_studio_ai_pro.reset()
        require("FINISHED" in r, f"reset failed: {props.last_error}")
        require(client.state == "READY", f"expected READY after reset, got {client.state}")
        reset_delta = max(abs(a - b) for a, b in zip(mesh_coords(obj), co_init))
        require(reset_delta < 1e-6, f"mesh not restored: max delta {reset_delta}")
        record("reset_initial_state", True, f"state=READY max_delta={reset_delta:.3g}")

        r = bpy.ops.cloth_studio_ai_pro.bake()
        require("FINISHED" in r, f"bake failed: {props.last_error}")
        cache_path = props.cache_path
        require(os.path.isfile(cache_path), f"cache file missing: {cache_path}")
        require(os.path.getsize(cache_path) > 0, "cache file empty")
        require("烘焙完成" in props.cache_status, f"cache_status: {props.cache_status}")
        r = bpy.ops.cloth_studio_ai_pro.verify_cache()
        require("FINISHED" in r, f"verify_cache failed: {props.last_error}")
        require("校验通过" in props.cache_status or "完整" in props.cache_status, f"verify status: {props.cache_status}")
        RESULTS["cache"] = {"path": cache_path, "bytes": os.path.getsize(cache_path), "status": props.cache_status}
        record("bake_and_verify_cache", True, RESULTS["cache"])

        try:
            bpy.ops.cloth_studio_ai_pro.engine_disconnect()
        except Exception:  # noqa: BLE001
            pass
        RESULTS["ok"] = all(v.get("ok") for v in RESULTS["steps"].values()) and not RESULTS["errors"]
    except Exception as exc:  # noqa: BLE001
        tb = traceback.format_exc()
        RESULTS["errors"].append({"error": f"{type(exc).__name__}: {exc}", "traceback": tb})
        RESULTS["ok"] = False
        print("[V011_SMOKE] EXCEPTION:\n" + tb)
    finally:
        try:
            if mod is not None and args.mode == "source":
                mod.unregister()
        except Exception as exc:  # noqa: BLE001
            RESULTS["errors"].append({"unregister_error": str(exc)})
        RESULTS["report_path"] = str(out_path)
        out_path.write_text(json.dumps(RESULTS, ensure_ascii=False, indent=2), encoding="utf-8")
        print("SMOKE_RESULT_PATH=" + str(out_path))
        print("SMOKE_OK=" + str(bool(RESULTS.get("ok"))))
    if not RESULTS.get("ok"):
        sys.exit(1)
    return 0


if __name__ == "__main__":
    main()
