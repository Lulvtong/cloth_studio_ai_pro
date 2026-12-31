"""Blender 5.2 headless regression for v0.1.2 state-recovery fixes.

Reproduces the Windows v0.1.1 sequence (quick_start -> cloth_object=None /
grid_nx=16 -> quick_start / prepare_scene / resume while RUNNING) and checks
that every operator recovers or behaves idempotently without E_INVALID_STATE.

Run:
  blender --background --factory-startup --python tools/blender_state_recovery_test.py -- \
      --out /tmp/csp_state_recovery.json
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from pathlib import Path

import bpy

RESULTS = {"steps": {}, "errors": []}


def record(name, ok, detail=""):
    RESULTS["steps"][name] = {"ok": bool(ok), "detail": str(detail)}
    print(f"[STATE] {'PASS' if ok else 'FAIL'} {name}: {detail}")


def require(cond, msg):
    if not cond:
        raise AssertionError(msg)


def load_addon(mode="source"):
    if mode == "installed":
        candidates = [m for m in bpy.context.preferences.addons.keys() if m.endswith("cloth_studio_ai_pro")]
        require(candidates, "no enabled Cloth Studio AI Pro add-on found")
        import importlib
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
    for block in (bpy.data.meshes, bpy.data.curves):
        for item in list(block):
            if item.users == 0:
                block.remove(item)


def tick(runtime, n=3):
    for _ in range(n):
        runtime._timer_tick()
        time.sleep(0.03)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="")
    ap.add_argument("--mode", choices=["source", "installed"], default="source")
    args = ap.parse_args(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
    mod, runtime = load_addon(args.mode)
    props = bpy.context.scene.cloth_studio
    try:
        clear_scene()
        bpy.context.scene.frame_start = 1
        bpy.context.scene.frame_end = 24

        record("setup", "FINISHED" in bpy.ops.cloth_studio_ai_pro.create_test_cloth(), props.scene_info)
        r = bpy.ops.cloth_studio_ai_pro.quick_start()
        client = runtime.get_client()
        require("FINISHED" in r and client is not None and client.state == "RUNNING", props.last_error)
        record("quick_start_initial", True, f"state={client.state}")

        # ---- Reproduce Windows report: actions while simulation is RUNNING ----
        # v0.1.1 failed here with E_INVALID_STATE (CREATE_SCENE while RUNNING).
        r = bpy.ops.cloth_studio_ai_pro.quick_start()
        require("FINISHED" in r and client.state == "RUNNING", f"quick_start while RUNNING failed: {props.last_error}")
        require("E_INVALID_STATE" not in props.last_error and props.last_error == "", props.last_error)
        tick(runtime, 4)
        pkt = client.latest_frame()
        require(pkt is not None and pkt.vertex_count == 16 * 16, f"no 256-vertex preview after re-prepare: {pkt}")
        record("quick_start_while_running", True,
               f"state={client.state}, vertices={pkt.vertex_count}, scene={props.scene_info}")

        # Changing grid size while RUNNING: clear object -> invalid click must keep old run,
        # then create a new cloth and quick_start must stop the old run and resubmit 16x16.
        props.cloth_object = None
        props.grid_nx = 16
        try:
            r = bpy.ops.cloth_studio_ai_pro.quick_start()
            raised = False
        except RuntimeError as exc:
            raised = True
            err = str(exc)
        require(raised and client.state == "RUNNING", f"expected rejection, got raised={raised} state={client.state}")
        require("E_NO_CLOTH_OBJECT" in props.last_error and "E_INVALID_STATE" not in props.last_error,
                f"unexpected error: {props.last_error}")
        record("invalid_object_keeps_running_sim", True, f"state={client.state}, err={props.last_error}")
        r = bpy.ops.cloth_studio_ai_pro.create_test_cloth()
        require("FINISHED" in r and props.cloth_object is not None, props.last_error)
        r = bpy.ops.cloth_studio_ai_pro.quick_start()
        require("FINISHED" in r and client.state == "RUNNING" and props.last_error == "",
                f"quick_start after changing grid failed: {props.last_error} state={client.state}")
        tick(runtime, 4)
        pkt = client.latest_frame()
        require(pkt is not None and pkt.vertex_count == 16 * 16, f"no 256-vertex preview after re-prepare: {pkt}")
        record("quick_start_after_grid_change", True, f"state={client.state}, vertices={pkt.vertex_count}")

        # One-click again without changing anything (common double click).
        old_version = props.scene_info
        r = bpy.ops.cloth_studio_ai_pro.quick_start()
        require("FINISHED" in r and client.state == "RUNNING" and props.last_error == "",
                f"repeated quick_start failed: {props.last_error}")
        record("quick_start_repeated", True, f"state={client.state}")

        # resume while RUNNING must be a harmless no-op.
        r = bpy.ops.cloth_studio_ai_pro.resume()
        require("FINISHED" in r and client.state == "RUNNING" and props.last_error == "",
                f"resume while RUNNING failed: {props.last_error}")
        record("resume_while_running_idempotent", True, f"state={client.state}")

        # pause twice, then resume twice.
        r = bpy.ops.cloth_studio_ai_pro.pause()
        require("FINISHED" in r and client.state == "PAUSED" and props.last_error == "", props.last_error)
        frame_before = client.latest_frame().frame_index
        r = bpy.ops.cloth_studio_ai_pro.pause()
        require("FINISHED" in r and client.state == "PAUSED" and props.last_error == "",
                f"second pause failed: {props.last_error}")
        record("pause_idempotent", True, f"state={client.state}, frame={frame_before}")

        r = bpy.ops.cloth_studio_ai_pro.resume()
        require("FINISHED" in r and client.state == "RUNNING" and props.last_error == "", props.last_error)
        r = bpy.ops.cloth_studio_ai_pro.resume()
        require("FINISHED" in r and client.state == "RUNNING" and props.last_error == "",
                f"second resume failed: {props.last_error}")
        record("resume_idempotent", True, f"state={client.state}")

        # step while RUNNING auto-pauses and advances exactly one frame.
        tick(runtime, 3)
        before_pkt = client.latest_frame()
        before_frame = before_pkt.frame_index if before_pkt else 0
        r = bpy.ops.cloth_studio_ai_pro.step()
        require("FINISHED" in r and client.state == "PAUSED" and props.last_error == "",
                f"step while RUNNING failed: {props.last_error}")
        after_pkt = client.latest_frame()
        require(after_pkt is not None and after_pkt.frame_index > before_frame,
                f"step did not advance frame: {before_frame} -> {after_pkt.frame_index if after_pkt else None}")
        record("step_while_running_auto_pause", True,
               f"state={client.state}, frame {before_frame} -> {after_pkt.frame_index}")

        # prepare_scene while RUNNING/PAUSED auto-stops and resubmits.
        r = bpy.ops.cloth_studio_ai_pro.prepare_scene()
        require("FINISHED" in r and client.state == "READY" and props.last_error == "",
                f"prepare_scene while PAUSED failed: {props.last_error} state={client.state}")
        record("prepare_scene_while_active", True, f"state={client.state}")

        # resume from READY starts a new run.
        r = bpy.ops.cloth_studio_ai_pro.resume()
        require("FINISHED" in r and client.state == "RUNNING" and props.last_error == "",
                f"resume from READY failed: {props.last_error} state={client.state}")
        require(props.use_cache_playback is False, "resume from READY left cache playback on")
        record("resume_from_ready", True, f"state={client.state}")

        # prepare_scene while RUNNING (no pause) auto-stops and resubmits.
        r = bpy.ops.cloth_studio_ai_pro.prepare_scene()
        require("FINISHED" in r and client.state == "READY" and props.last_error == "",
                f"prepare_scene while RUNNING failed: {props.last_error} state={client.state}")
        record("prepare_scene_while_running", True, f"state={client.state}")

        # stop twice + resume from STOPPED continues.
        r = bpy.ops.cloth_studio_ai_pro.resume()
        require("FINISHED" in r and client.state == "RUNNING", props.last_error)
        r = bpy.ops.cloth_studio_ai_pro.stop()
        require("FINISHED" in r and client.state == "STOPPED" and props.last_error == "", props.last_error)
        r = bpy.ops.cloth_studio_ai_pro.stop()
        require("FINISHED" in r and client.state == "STOPPED" and props.last_error == "",
                f"second stop failed: {props.last_error}")
        r = bpy.ops.cloth_studio_ai_pro.resume()
        require("FINISHED" in r and client.state == "RUNNING" and props.last_error == "",
                f"resume from STOPPED failed: {props.last_error} state={client.state}")
        record("stop_idempotent_resume_from_stopped", True, f"state={client.state}")

        # reset + resume from READY, and reset when idle.
        r = bpy.ops.cloth_studio_ai_pro.reset()
        require("FINISHED" in r and client.state == "READY" and props.last_error == "", props.last_error)
        r = bpy.ops.cloth_studio_ai_pro.resume()
        require("FINISHED" in r and client.state == "RUNNING" and props.last_error == "", props.last_error)
        record("reset_then_resume", True, f"state={client.state}")

        # bake while RUNNING: auto-stop then bake, cache playback turns on.
        props.frame_end_bake = 4
        r = bpy.ops.cloth_studio_ai_pro.bake()
        require("FINISHED" in r and client.state == "READY" and props.last_error == "",
                f"bake while RUNNING failed: {props.last_error} state={client.state}")
        require(props.use_cache_playback is True and Path(props.cache_path).exists(), props.cache_status)
        record("bake_while_running", True, f"state={client.state}, {props.cache_status}")

        # resume after bake turns cache playback off and restarts live preview.
        r = bpy.ops.cloth_studio_ai_pro.resume()
        require("FINISHED" in r and client.state == "RUNNING" and props.use_cache_playback is False,
                f"resume after bake failed: {props.last_error}")
        tick(runtime, 4)
        record("resume_after_bake_live_preview", True, f"state={client.state}, playback={props.use_cache_playback}")

        bpy.ops.cloth_studio_ai_pro.engine_disconnect()
        RESULTS["ok"] = True
        print("STATE_RECOVERY_OK")
    except Exception as exc:
        RESULTS["ok"] = False
        RESULTS["errors"].append(f"{exc}\n{traceback.format_exc()}")
        print("STATE_RECOVERY_FAILED:", exc)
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
