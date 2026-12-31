"""v0.2.2 test: adding cloths to the cloth collection auto-restarts and simulates ALL parts together."""
from __future__ import annotations
import json, sys, time, traceback
from pathlib import Path
import bpy

RESULT = {}
def require(c, m):
    if not c: raise AssertionError(m)

def wait_frames(runtime, client, frames, timeout=8.0):
    start = client.latest_frame().frame_index if client.latest_frame() else -1
    deadline = time.perf_counter() + timeout
    pkt = client.latest_frame()
    while time.perf_counter() < deadline:
        runtime._timer_tick()
        pkt = client.latest_frame()
        if pkt is not None and pkt.frame_index >= start + frames:
            return pkt
        time.sleep(0.02)
    return pkt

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
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.create_test_cloth(), props.last_error)
        objA = props.cloth_object
        objA.name = "Cloth_Coat"
        objA["csp_pin_indices"] = ""  # free fall so both parts obviously move
        props.add_ground = False
        props.add_sphere = False
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.quick_start(), props.last_error)
        client = runtime.get_client()
        pkt = wait_frames(runtime, client, 3)
        require(pkt is not None and len(runtime.active_cloth_parts(props)) == 1, "single cloth did not start")
        # Create second cloth object away from first.
        objB = objA.copy(); objB.data = objA.data.copy(); objB.name = "Cloth_Skirt"
        objB.location.x = 1.2
        objB["csp_pin_indices"] = ""
        bpy.context.scene.collection.objects.link(objB)
        bpy.context.view_layer.update()
        # Select ONLY A and click "New cloth collection": auto-adds selected A.
        for o in bpy.context.selected_objects: o.select_set(False)
        objA.select_set(True); bpy.context.view_layer.objects.active = objA
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.cloth_coll_create(), props.last_error)
        coll = props.cloth_collection
        require(coll is not None and objA.name in coll.objects, "new collection did not auto-add selected mesh")
        # Select ONLY B and click "Add selected to cloth collection" while simulation is RUNNING.
        for o in bpy.context.selected_objects: o.select_set(False)
        objB.select_set(True); bpy.context.view_layer.objects.active = objB
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.cloth_coll_add(), props.last_error)
        require(objB.name in coll.objects, "B not in cloth collection")
        summary = runtime.cloth_collection_summary(props)
        require("2 件" in summary and "Cloth_Coat" in summary and "Cloth_Skirt" in summary, summary)
        # Next timer tick must auto re-submit scene with BOTH cloth parts and keep running.
        runtime._timer_tick()
        parts = runtime.active_cloth_parts(props)
        require(len(parts) == 2, f"auto collection resubmit did not include 2 parts: {parts}")
        require("布料 2 件" in props.scene_info, props.scene_info)
        require(client.state == "RUNNING", client.state)
        def minmax_z(o):
            zs = [(o.matrix_world @ v.co).z for v in o.data.vertices]
            return min(zs), max(zs)
        a0 = minmax_z(objA); b0 = minmax_z(objB)
        pkt = wait_frames(runtime, client, 18)
        require(pkt is not None and len(pkt.positions) == sum(p["vertex_count"] for p in parts) * 3, "frame did not contain both parts")
        a1 = minmax_z(objA); b1 = minmax_z(objB)
        require(a1[0] < a0[0] - 0.02, f"A did not simulate: {a0}->{a1}")
        require(b1[0] < b0[0] - 0.02, f"B did not simulate: {b0}->{b1}")
        # Removing B also auto-resubmits back to 1 part.
        for o in bpy.context.selected_objects: o.select_set(False)
        objB.select_set(True); bpy.context.view_layer.objects.active = objB
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.cloth_coll_remove(), props.last_error)
        runtime._timer_tick()
        require(len(runtime.active_cloth_parts(props)) == 1 and "布料 1 件" in props.scene_info, props.scene_info)
        RESULT.update({"ok": True, "summary": summary, "scene_info": props.scene_info,
                       "A_z": [round(a0[0], 4), round(a1[0], 4)], "B_z": [round(b0[0], 4), round(b1[0], 4)]})
        print("MULTI_CLOTH_AUTO_OK", json.dumps(RESULT, ensure_ascii=False))
    except Exception as exc:
        RESULT.update({"ok": False, "error": f"{exc}\n{traceback.format_exc()}"})
        print("MULTI_CLOTH_AUTO_FAILED:", exc)
    finally:
        try: bpy.ops.cloth_studio_ai_pro.engine_disconnect()
        except Exception: pass
        if not installed:
            try: blender_addon.unregister()
            except Exception: pass

main()
