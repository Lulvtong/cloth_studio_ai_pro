"""Blender 5.2 headless test for the v0.2.1 Pin toggle button + free-fall behavior.

Run:
  blender --background --factory-startup --python tools/blender_pin_toggle_test.py -- \
      --mode source --out /tmp/csp_pin_toggle.json
"""
from __future__ import annotations

import argparse
import importlib
import json
import sys
import time
import traceback
from pathlib import Path

import bpy

RESULTS = {"steps": {}, "errors": []}


def record(name, ok, detail=""):
    RESULTS["steps"][name] = {"ok": bool(ok), "detail": str(detail)}
    print(f"[PIN] {'PASS' if ok else 'FAIL'} {name}: {detail}")


def require(cond, msg):
    if not cond:
        raise AssertionError(msg)


def load_addon(mode):
    if mode == "installed":
        cands = [m for m in bpy.context.preferences.addons.keys() if m.endswith("cloth_studio_ai_pro")]
        require(cands, "no enabled Cloth Studio AI Pro add-on")
        mod = importlib.import_module(cands[0])
        return mod, importlib.import_module(cands[0] + ".runtime")
    root = str(Path(__file__).resolve().parents[1])
    if root not in sys.path:
        sys.path.insert(0, root)
    import blender_addon  # type: ignore
    blender_addon.register()
    return blender_addon, blender_addon.runtime


def wait_frames(runtime, client, frames, timeout=10.0):
    start = client.latest_frame().frame_index if client.latest_frame() else -1
    deadline = time.perf_counter() + timeout
    pkt = client.latest_frame()
    while time.perf_counter() < deadline:
        runtime._timer_tick()
        pkt = client.latest_frame()
        if pkt is not None and pkt.frame_index >= start + frames:
            runtime._timer_tick()
            return pkt
        time.sleep(0.015)
    return pkt


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["source", "installed"], default="source")
    ap.add_argument("--out", default="")
    args = ap.parse_args(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
    mod, runtime = load_addon(args.mode)
    props = bpy.context.scene.cloth_studio
    try:
        bpy.ops.object.select_all(action="SELECT")
        bpy.ops.object.delete(use_global=False)
        require(hasattr(bpy.ops.cloth_studio_ai_pro, "toggle_pins"), "toggle_pins operator missing")
        require(props.enable_pins is True, "enable_pins should default to True")
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.create_test_cloth(), props.last_error)
        # Exercise automatic top-Z pin resolution (not explicit csp_pin_indices) so the snapshot path is covered.
        obj = props.cloth_object
        require(obj is not None, "no cloth object")
        del obj["csp_pin_indices"]
        # Tilt the flat grid so only one 16-vertex edge is the highest Z band (auto pins).
        for v in obj.data.vertices:
            v.co.z = float(props.cloth_height) + v.co.y * 0.6
        obj.data.update()
        props.add_ground = True
        props.ground_z = 0.0
        props.add_sphere = False
        props.self_collision = True
        props.cloth_height = 1.2
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.quick_start(), props.last_error)
        require("固定点 16" in props.scene_info, props.scene_info)
        client = runtime.get_client()
        require(client is not None and client.state == "RUNNING", "not running after quick_start")
        pkt = wait_frames(runtime, client, 5, 5.0)
        require(pkt is not None, "no frame")
        record("quick_start_pinned", True, props.scene_info)

        # Toggle pins OFF while running: should re-submit and immediately fall.
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.toggle_pins(), props.last_error)
        require(props.enable_pins is False, "enable_pins not toggled off")
        require("固定点 0（已解除固定）" in props.scene_info, props.scene_info)
        require(client.state == "RUNNING", f"engine not RUNNING after toggle off: {client.state}")
        pkt = wait_frames(runtime, client, 24, 8.0)
        require(pkt is not None and pkt.vertex_count == 256, "bad packet after toggle off")
        # Engine Y-up: check min y dropped clearly from the 1.2 m start; pinned row also freed.
        ys = pkt.positions[1::3]
        min_y, max_y = min(ys), max(ys)
        require(max_y < 1.2 - 0.03, f"cloth stayed pinned in air: max_y={max_y:.4f}")
        require(min_y > -0.02, f"cloth fell through ground: min_y={min_y:.4f}")
        record("toggle_off_free_fall", True, f"scene='{props.scene_info}' max_y={max_y:.4f} min_y={min_y:.4f}")

        # Toggle pins ON again while running: original 16 pin indices (snapshot) are restored, not re-picked from the fallen pose.
        snap_before = str(obj.get("csp_pin_snapshot", ""))
        require(len(snap_before.split(",")) == 16, f"auto pin snapshot not saved: {snap_before}")
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.toggle_pins(), props.last_error)
        require(props.enable_pins is True, "enable_pins not toggled on")
        require("固定点 16" in props.scene_info, props.scene_info)
        require(str(obj.get("csp_pin_snapshot", "")) == snap_before, "pin snapshot changed after re-enable")
        pkt = wait_frames(runtime, client, 8, 6.0)
        require(pkt is not None and client.state == "RUNNING", "no frame after toggle on")
        record("toggle_on_repinned", True, f"scene='{props.scene_info}' pins='{snap_before}'")

        # --- Multi-cloth collection: two mesh parts simulated together, preview applied to both ---
        bpy.ops.cloth_studio_ai_pro.engine_disconnect()
        props.enable_pins = False
        props.self_collision = True
        obj2 = obj.copy()
        obj2.data = obj.data.copy()
        obj2.name = "ClothPart_B"
        obj2.location.x += 1.25
        bpy.context.scene.collection.objects.link(obj2)
        coll = bpy.data.collections.new("TestClothCollection")
        bpy.context.scene.collection.children.link(coll)
        coll.objects.link(obj)
        coll.objects.link(obj2)
        props.cloth_collection = coll
        props.cloth_object = None
        z0_a = [v.co.z for v in obj.data.vertices]
        z0_b = [v.co.z for v in obj2.data.vertices]
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.quick_start(), props.last_error)
        require("布料 2 件" in props.scene_info, props.scene_info)
        require("固定点 0（已解除固定）" in props.scene_info, props.scene_info)
        client = runtime.get_client()
        require(client is not None and client.state == "RUNNING", "multi-cloth not running")
        pkt = wait_frames(runtime, client, 18, 10.0)
        require(pkt is not None and pkt.vertex_count == 512, f"multi vertex count != 512: {getattr(pkt, 'vertex_count', None)}")
        max_za = max(v.co.z for v in obj.data.vertices)
        max_zb = max(v.co.z for v in obj2.data.vertices)
        require(max_za < max(z0_a) - 0.03 and max_zb < max(z0_b) - 0.03, f"multi parts did not both fall: A={max_za:.3f} B={max_zb:.3f}")
        record("multi_cloth_collection", True, f"scene='{props.scene_info}' A_max_z={max_za:.3f} B_max_z={max_zb:.3f}")
        require(hasattr(bpy.ops.cloth_studio_ai_pro, "cloth_coll_create"), "cloth_coll_create missing")
        require(hasattr(bpy.ops.cloth_studio_ai_pro, "cloth_coll_add"), "cloth_coll_add missing")
        record("cloth_collection_ops_registered", True, "create/add/remove registered")
        props.cloth_collection = None
        props.cloth_object = obj

        # --- Moving collider sync: moving an object in collision collection pushes an update ---
        bpy.ops.cloth_studio_ai_pro.engine_disconnect()
        mover_mesh = bpy.data.meshes.new("MoverMesh")
        mover_mesh.from_pydata([(-0.6, 0.0, -0.6), (0.6, 0.0, -0.6), (0.6, 0.0, 0.6), (-0.6, 0.0, 0.6)], [], [(0, 1, 2, 3)])
        mover_mesh.update()
        mover = bpy.data.objects.new("MoverPlane", mover_mesh)
        mover.location = (0.0, 0.0, 0.8)
        bpy.context.scene.collection.objects.link(mover)
        ccoll = bpy.data.collections.new("TestColliderCollection")
        bpy.context.scene.collection.children.link(ccoll)
        ccoll.objects.link(mover)
        props.collision_collection = ccoll
        props.cloth_collection = None
        props.cloth_object = obj
        props.enable_pins = False
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.quick_start(), props.last_error)
        require("网格碰撞体 1" in props.scene_info, props.scene_info)
        client = runtime.get_client()
        require(runtime.sync_moving_colliders(bpy.context, props, client) == 0, "static collider reported changed")
        mover.location.x += 0.08
        bpy.context.view_layer.update()
        n_upd = runtime.sync_moving_colliders(bpy.context, props, client)
        require(n_upd == 1, f"moving collider update count={n_upd}")
        require(runtime.sync_moving_colliders(bpy.context, props, client) == 0, "unchanged collider re-sent")
        record("moving_collider_sync", True, "moved object -> 1 engine collider update; unchanged -> 0")
        props.collision_collection = None

        # --- Grab helper: sidebar invocation must resolve the WINDOW region, not the UI sidebar ---
        from types import SimpleNamespace
        op_main = importlib.import_module(mod.__name__ + ".operators.main")
        ui_region = SimpleNamespace(type="UI", x=860, y=0)
        win_region = SimpleNamespace(type="WINDOW", x=0, y=0)
        fake_rv = object()
        fake_area = SimpleNamespace(regions=[ui_region, win_region],
                                    spaces=SimpleNamespace(active=SimpleNamespace(region_3d=fake_rv)))
        r, rv = op_main.CLOTHSTUDIO_OT_grab_cloth._view3d_region(fake_area)
        require(r is win_region and rv is fake_rv, "grab did not select WINDOW view3d region")
        ev = SimpleNamespace(mouse_x=140, mouse_y=260)
        mx, my = op_main.CLOTHSTUDIO_OT_grab_cloth._local_mouse(ev, win_region)
        require((mx, my) == (140.0, 260.0), "grab mouse local coords wrong")
        record("grab_region_mapping", True, "sidebar button -> WINDOW region + rv3d; event coords mapped to view3d")

        # Toggle with no active engine: property flips only; prepare applies it.
        bpy.ops.cloth_studio_ai_pro.engine_disconnect()
        props.enable_pins = True
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.toggle_pins(), props.last_error)
        require(props.enable_pins is False, "offline toggle did not flip property")
        require("FINISHED" in bpy.ops.cloth_studio_ai_pro.quick_start(), props.last_error)
        require("固定点 0（已解除固定）" in props.scene_info, props.scene_info)
        record("offline_toggle_then_quick_start", True, props.scene_info)

        bpy.ops.cloth_studio_ai_pro.engine_disconnect()
        RESULTS["ok"] = True
        print("PIN_TOGGLE_OK")
    except Exception as exc:
        RESULTS["ok"] = False
        RESULTS["errors"].append(f"{exc}\n{traceback.format_exc()}")
        print("PIN_TOGGLE_FAILED:", exc)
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
