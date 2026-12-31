"""Blender 5.2 headless acceptance for v0.2.0 physics features.

Covers: collision collection (mesh objects as colliders), self-collision config,
mouse-grab engine path through Blender mesh/world coordinate conversion, and
the new operators/panels registration.

Run:
  blender --background --factory-startup --python tools/blender_physics_v2_test.py -- \
      --mode source --out /tmp/csp_physics_v2.json
"""
from __future__ import annotations

import argparse
import importlib
import json
import math
import sys
import time
import traceback
from pathlib import Path

import bpy

RESULTS = {"steps": {}, "errors": []}


def record(name, ok, detail=""):
    RESULTS["steps"][name] = {"ok": bool(ok), "detail": str(detail)}
    print(f"[V2] {'PASS' if ok else 'FAIL'} {name}: {detail}")


def require(cond, msg):
    if not cond:
        raise AssertionError(msg)


def load_addon(mode="source"):
    if mode == "installed":
        candidates = [m for m in bpy.context.preferences.addons.keys() if m.endswith("cloth_studio_ai_pro")]
        require(candidates, "no enabled Cloth Studio AI Pro add-on found")
        mod = importlib.import_module(candidates[0])
        return mod, importlib.import_module(candidates[0] + ".runtime")
    root = str(Path(__file__).resolve().parents[1])
    if root not in sys.path:
        sys.path.insert(0, root)
    import blender_addon  # type: ignore

    blender_addon.register()
    return blender_addon, blender_addon.runtime


def clear_scene():
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    for coll in list(bpy.data.collections):
        if coll.name.startswith("ClothStudio_Colliders"):
            for obj in list(coll.objects):
                coll.objects.unlink(obj)
            bpy.data.collections.remove(coll)
    for block in (bpy.data.meshes, bpy.data.curves):
        for item in list(block):
            if item.users == 0:
                block.remove(item)


def make_box(name, center, size):
    cx, cy, cz = center
    sx, sy, sz = size
    hx, hy, hz = sx / 2, sy / 2, sz / 2
    verts = [
        (cx - hx, cy - hy, cz - hz), (cx + hx, cy - hy, cz - hz),
        (cx + hx, cy + hy, cz - hz), (cx - hx, cy + hy, cz - hz),
        (cx - hx, cy - hy, cz + hz), (cx + hx, cy - hy, cz + hz),
        (cx + hx, cy + hy, cz + hz), (cx - hx, cy + hy, cz + hz),
    ]
    faces = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    mesh = bpy.data.meshes.new(name + "_Mesh")
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def tick_until(runtime, client, frames=12, timeout=12.0):
    t0 = time.perf_counter()
    start_frame = -1
    pkt = client.latest_frame()
    if pkt is not None:
        start_frame = pkt.frame_index
    while time.perf_counter() - t0 < timeout:
        runtime._timer_tick()
        pkt = client.latest_frame()
        if pkt is not None and pkt.frame_index >= start_frame + frames:
            runtime._timer_tick()
            return pkt
        time.sleep(0.02)
    return client.latest_frame()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["source", "installed"], default="source")
    ap.add_argument("--out", default="")
    args = ap.parse_args(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
    mod, runtime = load_addon(args.mode)
    props = bpy.context.scene.cloth_studio
    try:
        clear_scene()
        bpy.context.scene.frame_start = 1
        bpy.context.scene.frame_end = 24

        # New operators registered?
        for op_name in ("coll_coll_create", "coll_coll_add", "coll_coll_remove", "grab_cloth"):
            require(hasattr(bpy.ops.cloth_studio_ai_pro, op_name), f"missing operator {op_name}")
        record("operators_registered", True, "collision collection + grab operators")

        # Coordinate mapping roundtrip.
        e = runtime.world_to_engine_point(1.0, 2.0, 3.0)
        w = runtime.engine_to_world_point(*e)
        require(all(abs(a - b) < 1e-9 for a, b in zip(w, (1.0, 2.0, 3.0))), (e, w))
        record("coord_mapping", True, f"world->engine->world = {w}")

        # Build cloth and a box mesh collider (top face z = 0.75).
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.create_test_cloth(), props.last_error)
        props.add_ground = False
        props.add_sphere = False
        props.self_collision = True
        props.self_collision_thickness = 0.004
        props.self_collision = True
        box = make_box("Test_BoxCollider", (0.0, 0.5, 0.55), (0.8, 0.8, 0.4))  # top z=0.75
        bpy.ops.object.select_all(action="DESELECT")
        box.select_set(True)
        bpy.context.view_layer.objects.active = box
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.coll_coll_create(), props.last_error)
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.coll_coll_add(), props.last_error)
        require(props.collision_collection is not None and box.name in props.collision_collection.objects,
                "box not linked to collision collection")
        record("collision_collection_add", True, runtime.collision_collection_summary(props))

        # Drag: also exercise remove/add roundtrip.
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.coll_coll_remove(), props.last_error)
        require(box.name not in props.collision_collection.objects, "box still in collection after remove")
        bpy.ops.object.select_all(action="DESELECT")
        box.select_set(True)
        bpy.context.view_layer.objects.active = box
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.coll_coll_add(), props.last_error)
        record("collision_collection_remove_roundtrip", True, runtime.collision_collection_summary(props))

        # Quick start: submits cloth + collection mesh collider + self-collision config.
        props.cloth_height = 1.2
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.quick_start(), props.last_error)
        require("自碰撞 开" in props.scene_info and "网格碰撞体 1" in props.scene_info, props.scene_info)
        client = runtime.get_client()
        require(client is not None and client.state == "RUNNING", "engine not running")
        # Wait for the cloth to fall onto the box and settle; sample every frame.
        max_coll = 0
        pkt = client.latest_frame()
        start_frame = pkt.frame_index if pkt is not None else -1
        deadline = time.perf_counter() + 15.0
        while time.perf_counter() < deadline:
            runtime._timer_tick()
            fresh = client.latest_frame()
            if fresh is not None:
                pkt = fresh
                max_coll = max(max_coll, int(fresh.stats.get("collisions", 0)))
                if fresh.frame_index >= start_frame + 100:
                    break
            time.sleep(0.015)
        require(pkt is not None and pkt.frame_index >= start_frame + 90, "simulation did not advance 100 frames")
        runtime._timer_tick()
        min_z = 1e9
        interior_min_z = 1e9
        for engine_idx in range(pkt.vertex_count):
            wx, wy, wz = runtime.engine_to_world_point(
                pkt.positions[engine_idx * 3], pkt.positions[engine_idx * 3 + 1], pkt.positions[engine_idx * 3 + 2])
            min_z = min(min_z, wz)
            if abs(wx) < 0.32 and 0.18 < wy < 0.82:
                interior_min_z = min(interior_min_z, wz)
        require(max_coll > 0, "mesh collider produced no collisions")
        require(interior_min_z >= 0.75 - 0.02,
                f"cloth penetrated box mesh collider: interior_min_z={interior_min_z:.4f} min_z={min_z:.4f}")
        record("mesh_collider_drape_via_blender", True,
               f"frame={pkt.frame_index} interior_min_z={interior_min_z:.4f} overall_min_z={min_z:.4f} "
               f"collisions={max_coll} scene='{props.scene_info}'")

        # Mouse-grab underlying path through Blender mesh/world coordinates:
        # pick vertices near the free front edge (y ~ 0.0), drag up/sideways, then release.
        obj = props.cloth_object
        mesh = obj.data
        mat = obj.matrix_world
        world_by_idx = {v.index: (mat @ v.co).copy() for v in mesh.vertices}
        # Choose vertices near the free front edge (largest world y; j == 0 row is pinned)
        ordered = sorted(world_by_idx.items(), key=lambda kv: (-kv[1].y, abs(kv[1].x)))[:5]
        indices = [idx for idx, _ in ordered]
        center_world = sum((wco for _, wco in ordered), ordered[0][1] * 0.0) / len(ordered)
        offsets = []
        for idx in indices:
            wco = world_by_idx[idx]
            dx, dy, dz = wco.x - center_world.x, wco.y - center_world.y, wco.z - center_world.z
            offsets.extend((dx, dz, -dy))
        target_x, target_y, target_z = center_world.x + 0.15, center_world.y + 0.25, center_world.z + 0.15
        target_eng = runtime.world_to_engine_point(target_x, target_y, target_z)
        before = {idx: world_by_idx[idx].copy() for idx in indices}
        # Ensure cache playback is off and simulation running.
        props.use_cache_playback = False
        if client.state != "RUNNING":
            runtime.ensure_simulation_running(bpy.context, props, client)
        client.grab(indices, target_eng, offsets)
        time.sleep(0.08)
        for _ in range(4):
            runtime._timer_tick()
            time.sleep(0.03)
        after = {idx: (obj.matrix_world @ mesh.vertices[idx].co).copy() for idx in indices}
        want_world = runtime.engine_to_world_point(*target_eng)
        errs = []
        for k, idx in enumerate(indices):
            want = (want_world[0] + offsets[k * 3], want_world[1] - offsets[k * 3 + 2], want_world[2] + offsets[k * 3 + 1])
            got = after[idx]
            errs.append(math.sqrt((want[0] - got.x) ** 2 + (want[1] - got.y) ** 2 + (want[2] - got.z) ** 2))
        max_err = max(errs)
        moved = max((after[i] - before[i]).length for i in indices)
        require(max_err < 0.03, f"grabbed vertices did not reach target after timer apply: max_err={max_err:.4f}")
        require(moved > 0.05, f"grabbed vertices did not move: {moved:.4f}")
        client.release_grab()
        time.sleep(0.12)
        for _ in range(4):
            runtime._timer_tick()
            time.sleep(0.03)
        after_release = {idx: (obj.matrix_world @ mesh.vertices[idx].co).copy() for idx in indices}
        swing_delta = max((after_release[i] - after[i]).length for i in indices)
        require(swing_delta > 0.003, f"cloth did not continue swinging after release: {swing_delta:.5f}")
        record("grab_swing_via_blender_timer", True,
               f"max_follow_err={max_err:.5f} moved={moved:.4f} swing_delta={swing_delta:.4f} vertices={len(indices)}")

        # Self-collision stats must appear in the UI stats string.
        pkt = tick_until(runtime, client, frames=2, timeout=2.0)
        require("自碰撞" in props.stats_text, props.stats_text)
        record("stats_text_self_collision", True, props.stats_text)

        # State recovery still intact after grab/collection: stop twice + resume.
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.stop(), props.last_error)
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.stop(), props.last_error)
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.resume(), props.last_error)
        record("state_after_v2_features", True, f"state={client.state}")

        bpy.ops.cloth_studio_ai_pro.engine_disconnect()
        RESULTS["ok"] = True
        print("PHYSICS_V2_BLENDER_OK")
    except Exception as exc:
        RESULTS["ok"] = False
        RESULTS["errors"].append(f"{exc}\n{traceback.format_exc()}")
        print("PHYSICS_V2_BLENDER_FAILED:", exc)
        try:
            bpy.ops.cloth_studio_ai_pro.engine_disconnect()
        except Exception:
            pass
    finally:
        if args.out:
            Path(args.out).write_text(json.dumps(RESULTS, ensure_ascii=False, indent=2), encoding="utf-8")
        if args.mode == "source":
            try:
                mod.unregister()
            except Exception:
                pass
    if not RESULTS.get("ok"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
