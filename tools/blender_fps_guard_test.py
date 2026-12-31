"""v0.2.4 test: main thread never blocks on collider/grab sync; playback skips heavy collider extraction."""
from __future__ import annotations
import json, sys, time, traceback
from pathlib import Path
import bpy

RESULT = {"ok": False}
def require(c, m):
    if not c: raise AssertionError(m)

def main():
    installed = "--installed" in sys.argv
    if installed:
        import importlib
        cands = [m for m in bpy.context.preferences.addons.keys() if m.endswith("cloth_studio_ai_pro")]
        mod = importlib.import_module(cands[0]); runtime = importlib.import_module(cands[0] + ".runtime")
    else:
        root = str(Path(__file__).resolve().parents[1]); sys.path.insert(0, root)
        import blender_addon as mod
        mod.register(); runtime = mod.runtime
    try:
        bpy.ops.object.select_all(action="SELECT"); bpy.ops.object.delete(use_global=False)
        props = bpy.context.scene.cloth_studio
        bpy.ops.mesh.primitive_grid_add(x_subdivisions=300, y_subdivisions=300, size=6.0, location=(0,0,0))
        collider = bpy.context.active_object; collider.name = "FpsDenseCollider"
        cast = collider.modifiers.new("DummyDeform", "CAST")  # makes _has_deform_geometry True
        cast.factor = 0.0
        coll = bpy.data.collections.new("ClothStudio_Colliders"); bpy.context.scene.collection.children.link(coll); coll.objects.link(collider)
        props.collision_collection = coll; props.add_ground = False; props.add_sphere = False
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.create_test_cloth(), props.last_error)
        props.enable_pins = True
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.quick_start(), props.last_error)
        client = runtime.get_client(); require(client and client.state == "RUNNING", "not running")
        # Prime one frame
        deadline = time.perf_counter() + 6; pkt = None
        while time.perf_counter() < deadline and pkt is None:
            runtime._timer_tick(); pkt = client.latest_frame(); time.sleep(0.02)
        require(pkt is not None, "no initial frame")
        # ---- Phase 1: simulated timeline playback: deform collider + frame changes must NOT extract meshes ----
        orig_collect = runtime.collect_collision_collection
        orig_playing = runtime._animation_playing
        runtime._animation_playing = lambda ctx=None: True
        def forbidden_collect(*a, **k):
            raise RuntimeError("heavy collision mesh extraction ran during timeline playback")
        runtime.collect_collision_collection = forbidden_collect
        tick_ms = []
        for i in range(20):
            bpy.context.scene.frame_set(bpy.context.scene.frame_current + 1)
            collider.location.x += 0.002
            bpy.context.view_layer.update()
            t0 = time.perf_counter()
            runtime._timer_tick()
            tick_ms.append((time.perf_counter() - t0) * 1000.0)
        runtime.collect_collision_collection = orig_collect
        runtime._animation_playing = orig_playing
        require(max(tick_ms) < 25.0, f"main-thread tick too slow during playback: max={max(tick_ms):.1f}ms")
        # Worker should not report errors and engine should still advance asynchronously.
        pkt0 = client.latest_frame(); f0 = pkt0.frame_index if pkt0 else -1
        deadline = time.perf_counter() + 8; pkt = pkt0
        while time.perf_counter() < deadline:
            runtime._timer_tick(); pkt = client.latest_frame()
            if pkt is not None and pkt.frame_index >= f0 + 3: break
            time.sleep(0.02)
        require(pkt is not None and pkt.frame_index >= f0 + 3, "engine did not advance asynchronously")
        err = runtime._take_sync_error(); require(not err, f"worker error: {err}")
        # ---- Phase 2: 30 rigid moves of a 180k-tri collider: main thread cost must be tiny ----
        sync_ms = []
        for i in range(30):
            collider.location.z += 0.002
            bpy.context.view_layer.update()
            t0 = time.perf_counter(); n = runtime.sync_moving_colliders(bpy.context, props, client)
            sync_ms.append((time.perf_counter() - t0) * 1000.0)
            require(n == 1, f"move {i} queued={n}")
            time.sleep(0.005)
        require(max(sync_ms) < 15.0, f"sync_moving_colliders blocked main thread: max={max(sync_ms):.1f}ms")
        # ---- Phase 3: async grab on free vertices (200..207) ----
        deadline = time.perf_counter() + 6
        while time.perf_counter() < deadline:
            runtime._timer_tick(); pkt = client.latest_frame()
            if pkt is not None and len(pkt.positions) == 256 * 3: break
            time.sleep(0.02)
        require(pkt is not None, "no frame before grab")
        idxs = list(range(200, 208))
        pos0 = [pkt.positions[i*3:i*3+3] for i in idxs]
        tgt = [pos0[0][0], pos0[0][1] + 0.2, pos0[0][2]]
        offsets = []
        for p in pos0: offsets.extend([p[0]-pos0[0][0], p[1]-pos0[0][1], p[2]-pos0[0][2]])
        t0 = time.perf_counter(); runtime.enqueue_grab(client, idxs, tgt, offsets); grab_enqueue_ms = (time.perf_counter()-t0)*1000
        deadline = time.perf_counter() + 8; grab_err = 99.0
        while time.perf_counter() < deadline:
            runtime._timer_tick(); p2 = client.latest_frame()
            if p2 is not None and len(p2.positions) == 256 * 3:
                grab_err = abs(p2.positions[idxs[0]*3+1] - tgt[1])
                if grab_err < 0.03: break
            time.sleep(0.02)
        runtime.enqueue_release_grab(client)
        require(grab_err < 0.05, f"async grab did not follow: err={grab_err}")
        RESULT.update({"ok": True, "collider_tris": len(collider.data.polygons)*2,
                       "playback_tick_ms_max": round(max(tick_ms), 2), "playback_tick_ms_median": round(sorted(tick_ms)[len(tick_ms)//2], 2),
                       "rigid_sync_ms_max": round(max(sync_ms), 2), "rigid_sync_ms_median": round(sorted(sync_ms)[len(sync_ms)//2], 2),
                       "grab_enqueue_ms": round(grab_enqueue_ms, 3), "grab_follow_err": round(grab_err, 4),
                       "engine_info": props.engine_info, "scene_info": props.scene_info})
        print("FPS_GUARD_OK", json.dumps(RESULT, ensure_ascii=False))
    except Exception as exc:
        RESULT["error"] = f"{exc}\n{traceback.format_exc()}"
        print("FPS_GUARD_FAILED:", exc)
    finally:
        try: bpy.ops.cloth_studio_ai_pro.engine_disconnect()
        except Exception: pass
        if not installed:
            try: mod.unregister()
            except Exception: pass

main()
