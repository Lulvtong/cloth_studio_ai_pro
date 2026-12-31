"""Measure realtime responsiveness on the currently loaded .blend (headless).

Run:
  blender --background <scene.blend> --python tools/blender_realtime_scene_test.py

Does not save the .blend. Collects engine frame stats for realtime_priority ON,
tests grab->frame latency through the real background runtime worker, then
re-submits with realtime_priority OFF to measure full-quality timing.
"""
from __future__ import annotations

import importlib
import json
import statistics
import time

import bpy


def get_mods():
    cands = [m for m in bpy.context.preferences.addons.keys() if m.endswith("cloth_studio_ai_pro")]
    if not cands:
        raise RuntimeError("Cloth Studio AI Pro extension not enabled")
    name = cands[0]
    return name, importlib.import_module(name), importlib.import_module(name + ".runtime")


def collect(mod, runtime, props, count, timeout=30.0):
    client = runtime.get_client()
    frames = []
    last = -1
    t_prev = time.perf_counter()
    deadline = time.perf_counter() + timeout
    while len(frames) < count and time.perf_counter() < deadline:
        runtime._timer_tick()
        pkt = client.latest_frame()
        if pkt is not None and pkt.frame_index > last:
            t = time.perf_counter()
            last = pkt.frame_index
            st = dict(pkt.stats or {})
            frames.append({
                "t": t, "period_ms": (t - t_prev) * 1000.0, "frame": pkt.frame_index,
                "step_ms": float(st.get("step_ms", 0.0)),
                "constraint_ms": float(st.get("constraint_ms", 0.0)),
                "collision_ms": float(st.get("collision_ms", 0.0)),
                "quality_level": int(st.get("quality_level", 0) or 0),
                "substeps": int(st.get("substeps", 0) or 0),
                "iterations": int(st.get("iterations", 0) or 0),
                "collision_iterations": int(st.get("collision_iterations", 0) or 0),
                "self_collisions": int(st.get("self_collisions", 0) or 0),
                "collisions": int(st.get("collisions", 0) or 0),
            })
            t_prev = t
        else:
            time.sleep(0.003)
    return frames


def summarize(frames):
    if not frames:
        return {}
    tail = frames[len(frames) // 3:]
    return {
        "frames": len(frames),
        "quality_levels": [f["quality_level"] for f in frames],
        "step_ms_median": statistics.median(f["step_ms"] for f in tail),
        "period_ms_median": statistics.median(f["period_ms"] for f in tail),
        "effective_last": {k: frames[-1][k] for k in ("substeps", "iterations", "collision_iterations")},
        "last_self_collisions": frames[-1]["self_collisions"],
        "last_collisions": frames[-1]["collisions"],
    }


def measure_grab(mod, runtime, props, timeout=3.0):
    client = runtime.get_client()
    pkt = client.latest_frame()
    if pkt is None or pkt.vertex_count < 10:
        return None
    # Pick a vertex near the middle of the first cloth part.
    parts = runtime.active_cloth_parts(props)
    idx = min(pkt.vertex_count - 1, max(0, int(parts[0].get("vertex_count", 20)) // 2)) if parts else 0
    base = [pkt.positions[idx * 3], pkt.positions[idx * 3 + 1], pkt.positions[idx * 3 + 2]]
    target = [base[0] + 0.12, base[1], base[2]]
    t0 = time.perf_counter()
    runtime.enqueue_grab(client, [idx], target, offsets=[0.0, 0.0, 0.0])
    seen = None
    deadline = t0 + timeout
    while time.perf_counter() < deadline:
        runtime._timer_tick()
        fresh = client.latest_frame()
        if fresh is not None:
            dx = abs(fresh.positions[idx * 3] - target[0])
            dy = abs(fresh.positions[idx * 3 + 1] - target[1])
            dz = abs(fresh.positions[idx * 3 + 2] - target[2])
            if dx < 1e-3 and dy < 1e-3 and dz < 1e-3:
                seen = time.perf_counter()
                break
        time.sleep(0.002)
    runtime.enqueue_release_grab(client)
    return round((seen - t0) * 1000.0, 1) if seen else -1.0


def main():
    mod_name, mod, runtime = get_mods()
    scene = bpy.context.scene
    props = scene.cloth_studio
    print("RT_SCENE file=", bpy.data.filepath)
    print("RT_SCENE addon=", mod_name, "rt_prop=", bool(getattr(props, "realtime_priority", None)))
    result = {"file": bpy.data.filepath, "addon": mod_name}
    try:
        runtime.close_client()
        props.use_cache_playback = False
        if hasattr(props, "realtime_priority"):
            props.realtime_priority = True
        ok = bpy.ops.cloth_studio_ai_pro.quick_start()
        if "FINISHED" not in ok:
            raise RuntimeError("quick_start failed: " + str(props.last_error))
        client = runtime.get_client()
        result["engine_info"] = props.engine_info
        result["scene_info"] = props.scene_info
        result["physics"] = {
            "dt": props.dt, "substeps": props.substeps, "iterations": props.iterations,
            "collision_iterations": props.collision_iterations,
            "collision_thickness": props.collision_thickness,
            "self_collision": bool(props.self_collision),
            "self_collision_thickness": props.self_collision_thickness,
        }
        # Warm-up: wait until adaptive controller settles (or 3s).
        runtime._timer_tick()
        warm = collect(mod, runtime, props, 6, timeout=10.0)
        rt_frames = collect(mod, runtime, props, 36, timeout=20.0)
        result["realtime_on"] = summarize(rt_frames)
        result["realtime_on_first"] = summarize(warm)
        grabs = [measure_grab(mod, runtime, props) for _ in range(4)]
        result["grab_to_frame_ms"] = grabs
        runtime._timer_tick()
        result["stats_text_realtime"] = props.stats_text
        runtime.close_client()

        # Full-quality comparison.
        props.realtime_priority = False
        ok = bpy.ops.cloth_studio_ai_pro.quick_start()
        if "FINISHED" not in ok:
            raise RuntimeError("quick_start(rt off) failed: " + str(props.last_error))
        runtime._timer_tick()
        full_warm = collect(mod, runtime, props, 1, timeout=15.0)
        full_frames = collect(mod, runtime, props, 4, timeout=20.0)
        result["realtime_off"] = summarize(full_warm + full_frames)
        result["stats_text_full"] = props.stats_text
        runtime.close_client()
        result["ok"] = True
    except Exception as exc:
        import traceback
        traceback.print_exc()
        result["ok"] = False
        result["error"] = str(exc)
    print("RT_RESULT_JSON=" + json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
