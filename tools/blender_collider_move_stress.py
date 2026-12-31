"""v0.2.2 stress test: moving a dense mesh collider uses transform-only sync (no BVH rebuild / no freeze).

Run: blender --background --factory-startup --python tools/blender_collider_move_stress.py
"""
from __future__ import annotations
import importlib, json, math, sys, time, traceback
from pathlib import Path
import bpy

RESULT = {}
def main():
    if "--installed" in sys.argv:
        import importlib
        cands = [m for m in bpy.context.preferences.addons.keys() if m.endswith("cloth_studio_ai_pro")]
        if not cands:
            raise RuntimeError("installed Cloth Studio AI Pro add-on not enabled")
        blender_addon = importlib.import_module(cands[0])
        runtime = importlib.import_module(cands[0] + ".runtime")
        installed = True
    else:
        root = str(Path(__file__).resolve().parents[1])
        sys.path.insert(0, root)
        import blender_addon  # type: ignore
        blender_addon.register()
        runtime = blender_addon.runtime
        installed = False
    try:
        bpy.ops.object.select_all(action="SELECT")
        bpy.ops.object.delete(use_global=False)
        props = bpy.context.scene.cloth_studio
        # Dense collider: 450 x 450 quads = 202,500 verts / 403,200 triangles (close to user's 500k).
        bpy.ops.mesh.primitive_grid_add(x_subdivisions=450, y_subdivisions=450, size=6.0, location=(0, 0, 0.0))
        collider = bpy.context.active_object
        collider.name = "DenseBodyCollider"
        coll = bpy.data.collections.new("ClothStudio_Colliders")
        bpy.context.scene.collection.children.link(coll)
        coll.objects.link(collider)
        props.collision_collection = coll
        props.add_ground = False
        props.add_sphere = False
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.create_test_cloth(), props.last_error)
        props.enable_pins = True
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.quick_start(), props.last_error)
        client = runtime.get_client()
        require(client is not None and client.state == "RUNNING", "not running")
        require(client.scene_id, "no scene id")
        # Fail loudly if the slow full-mesh path is triggered during rigid moves.
        def _forbidden(*a, **k):
            raise RuntimeError("full mesh collider upload was called during rigid move")
        client.update_mesh_colliders = _forbidden
        times = []
        for i in range(20):
            collider.location.z += 0.005
            if i == 10:
                collider.rotation_euler[1] += 0.05
            bpy.context.view_layer.update()
            t0 = time.perf_counter()
            n = runtime.sync_moving_colliders(bpy.context, props, client)
            times.append((time.perf_counter() - t0) * 1000.0)
            require(n == 1, f"move {i}: expected 1 transform update, got {n}")
        times_sorted = sorted(times)
        pkt0 = client.latest_frame()
        f0 = pkt0.frame_index if pkt0 else -1
        deadline = time.perf_counter() + 6.0
        pkt = pkt0
        while time.perf_counter() < deadline:
            runtime._timer_tick()
            pkt = client.latest_frame()
            if pkt is not None and pkt.frame_index >= f0 + 5:
                break
            time.sleep(0.02)
        require(pkt is not None and pkt.frame_index >= f0 + 5, f"simulation stalled: f0={f0} now={pkt.frame_index if pkt else None}")
        RESULT.update({
            "ok": True,
            "collider_triangles": len(collider.data.polygons) * 2,
            "moves": len(times),
            "sync_ms_median": round(times_sorted[len(times)//2], 2),
            "sync_ms_max": round(max(times), 2),
            "sim_advanced_frames": pkt.frame_index - f0,
            "scene_info": props.scene_info,
            "stats": props.stats_text,
        })
        print("COLLIDER_MOVE_STRESS_OK", json.dumps(RESULT, ensure_ascii=False))
    except Exception as exc:
        RESULT.update({"ok": False, "error": f"{exc}\n{traceback.format_exc()}"})
        print("COLLIDER_MOVE_STRESS_FAILED:", exc)
    finally:
        try:
            bpy.ops.cloth_studio_ai_pro.engine_disconnect()
        except Exception:
            pass
        if not installed:
            try:
                blender_addon.unregister()
            except Exception:
                pass

def require(cond, msg):
    if not cond:
        raise AssertionError(msg)

main()
