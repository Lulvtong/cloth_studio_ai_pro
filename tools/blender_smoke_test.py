"""Blender 5.2+ headless smoke / acceptance test for Cloth Studio AI Pro.

Run:
  blender --background --python tools/blender_smoke_test.py -- --mode source --out /tmp/csp_blender_smoke.json
  blender --background --python tools/blender_smoke_test.py -- --mode installed --out /tmp/csp_blender_smoke.json

Covers B3-B8 on the Blender side (independent engine launch, scene submit, live
preview timer, pause/step/stop, bake, cache playback, Cycles CPU render).
EEVEE headless rendering is intentionally probed separately in a child process
(see tools/blender_eevee_probe.py) because VMs without a GPU can terminate
Blender's GPU context.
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

RESULTS = {"steps": {}, "errors": []}


def record(name, ok, detail=""):
    RESULTS["steps"][name] = {"ok": bool(ok), "detail": str(detail)}
    print(f"[SMOKE] {'PASS' if ok else 'FAIL'} {name}: {detail}")


def require(cond, msg):
    if not cond:
        raise AssertionError(msg)


def get_addon_modules(mode: str):
    mode_arg = "source"
    if mode == "source":
        root = str(Path(__file__).resolve().parents[1])
        if root not in sys.path:
            sys.path.insert(0, root)
        import blender_addon  # type: ignore

        blender_addon.register()
        return blender_addon, blender_addon.runtime, blender_addon.cache, blender_addon.bridge
    # Installed extension: find the enabled module by suffix.
    candidates = [m for m in bpy.context.preferences.addons.keys() if m.endswith("cloth_studio_ai_pro")]
    require(candidates, f"no enabled Cloth Studio AI Pro add-on found in {list(bpy.context.preferences.addons.keys())}")
    name = candidates[0]
    mod = importlib.import_module(name)
    runtime = importlib.import_module(name + ".runtime")
    cache = importlib.import_module(name + ".cache")
    bridge = importlib.import_module(name + ".bridge")
    return mod, runtime, cache, bridge


def wait_frames(runtime, timeout=15.0, min_new_frames=3, until=None):
    client = runtime.get_client()
    require(client is not None, "engine client is not active")
    start_version = runtime.last_applied_frame_version
    _, start_pkt = client.frame_snapshot()
    start_frame = start_pkt.frame_index if start_pkt is not None else -1
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout:
        runtime._timer_tick()
        v, pkt = client.frame_snapshot()
        if pkt is not None and v != start_version and runtime.last_applied_frame_version != start_version:
            if runtime.last_applied_frame_version >= start_version + min_new_frames:
                if until is None or until():
                    break
        time.sleep(0.03)
    elapsed = time.perf_counter() - t0
    version, packet = client.frame_snapshot()
    require(packet is not None, "no frame received from engine")
    require(runtime.last_applied_frame_version >= start_version + min_new_frames,
            f"preview did not advance enough: version {start_version} -> {runtime.last_applied_frame_version}")
    if until is not None and not until():
        raise AssertionError("preview wait condition was not met before timeout")
    return {
        "elapsed_s": elapsed,
        "frames_applied": runtime.last_applied_frame_version - start_version,
        "latest_frame_index": packet.frame_index,
        "step_ms": float((packet.stats or {}).get("step_ms", 0.0)),
    }


def mesh_coords(obj):
    n = len(obj.data.vertices)
    co = [0.0] * (n * 3)
    obj.data.vertices.foreach_get("co", co)
    return co


def make_render_setup(scene, cloth_obj):
    cam = bpy.data.objects.get("CSP_Smoke_Camera")
    if cam is None:
        cam_data = bpy.data.cameras.new("CSP_Smoke_Camera")
        cam = bpy.data.objects.new("CSP_Smoke_Camera", cam_data)
        scene.collection.objects.link(cam)
    cam.location = (0.0, -3.0, 1.4)
    target = (0.0, 0.45, 0.45)
    from mathutils import Vector
    direction = Vector(target) - cam.location
    cam.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    scene.camera = cam

    light = bpy.data.objects.get("CSP_Smoke_Light")
    if light is None:
        light_data = bpy.data.lights.new("CSP_Smoke_Light", type="SUN")
        light_data.energy = 3.0
        light = bpy.data.objects.new("CSP_Smoke_Light", light_data)
        scene.collection.objects.link(light)
    light.location = (2.0, -2.0, 4.0)
    light.rotation_euler = (math.radians(45), 0.0, math.radians(30))
    return cam, light


def render_check(scene, path: Path, engine: str):
    scene.render.engine = engine
    if engine == "BLENDER_EEVEE":
        scene.render.resolution_x = 160
        scene.render.resolution_y = 120
    else:
        scene.render.resolution_x = 320
        scene.render.resolution_y = 240
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.filepath = str(path)
    if engine == "CYCLES":
        scene.cycles.device = "CPU"
        scene.cycles.samples = 4
        try:
            scene.cycles.use_denoising = False
        except Exception:
            pass
    t0 = time.perf_counter()
    bpy.ops.render.render(write_still=True)
    elapsed = time.perf_counter() - t0
    require(path.is_file() and path.stat().st_size > 1000, f"render output missing/too small: {path}")
    img = bpy.data.images.load(str(path), check_existing=False)
    try:
        pixels = list(img.pixels)  # whole image; small 160x120/320x240 render
    finally:
        bpy.data.images.remove(img)
    rgb = [pixels[i] for i in range(len(pixels)) if i % 4 != 3]
    spread = (max(rgb) - min(rgb)) if rgb else 0.0
    require(spread > 0.02, f"render looks blank: spread={spread:.4f}")
    return {"engine": engine, "path": str(path), "bytes": path.stat().st_size, "render_s": elapsed, "pixel_spread": spread}


def main():
    argv = sys.argv
    argv = argv[argv.index("--") + 1:] if "--" in argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["source", "installed"], default="source")
    ap.add_argument("--out", default="/tmp/csp_blender_smoke.json")
    ap.add_argument("--skip-render", action="store_true")
    ap.add_argument("--with-eevee", action="store_true", help="also render frame 10 with headless EEVEE (slow on software GL)")
    args = ap.parse_args(argv)

    out_path = Path(args.out)
    tmpdir = Path(tempfile.mkdtemp(prefix="csp_smoke_"))
    scene = bpy.context.scene
    RESULTS["blender_version"] = bpy.app.version_string
    RESULTS["mode"] = args.mode
    RESULTS["tmpdir"] = str(tmpdir)
    mod = runtime = cache = bridge = None
    try:
        mod, runtime, cache, bridge = get_addon_modules(args.mode)
        addon_name = mod.__name__
        RESULTS["addon_name"] = addon_name
        props = scene.cloth_studio
        obj = props.cloth_object
        if obj is None or obj.name != "ClothStudio_Cloth":
            r = bpy.ops.cloth_studio_ai_pro.create_test_cloth()
            require("FINISHED" in r, f"create_test_cloth returned {r}")
            obj = props.cloth_object
        require(obj is not None and obj.type == "MESH", "cloth object not set")
        require(len(obj.data.vertices) == 256, f"expected 256 vertices, got {len(obj.data.vertices)}")
        pin_indices = [int(x) for x in obj["csp_pin_indices"].split(",")]
        require(len(pin_indices) == 16, f"expected 16 pinned vertices, got {len(pin_indices)}")
        record("B1_Blender_mesh_generation", True, f"{len(obj.data.vertices)} verts, pins={pin_indices[:3]}...")

        # Engine discovery / bundled binary
        engine_path = runtime.find_engine_path(props)
        require(os.path.isfile(engine_path), f"engine binary not found: {engine_path}")
        RESULTS["engine_path"] = engine_path
        record("engine_path", True, engine_path)

        # B2 handshake / capabilities
        r = bpy.ops.cloth_studio_ai_pro.engine_connect()
        require("FINISHED" in r, f"engine_connect failed: {props.last_error}")
        client = runtime.get_client()
        require(client is not None and client.connected, "client not connected")
        require("引擎" in props.engine_info, f"engine_info not populated: {props.engine_info}")
        RESULTS["engine_info"] = props.engine_info
        RESULTS["capabilities"] = client.capabilities
        record("B2_handshake", True, props.engine_info)

        # v0.7.0 engine memory observation (STATE/CAPABILITIES/FRAME_RESULT).
        caps_mem = client.capabilities.get("engine_memory")
        require(isinstance(caps_mem, dict), f"capabilities missing engine_memory: {client.capabilities}")
        caps_rss = caps_mem.get("rss_mb")
        caps_peak = caps_mem.get("peak_rss_mb")
        require(isinstance(caps_rss, (int, float)) and caps_rss > 0.0, f"bad rss_mb: {caps_mem}")
        require(isinstance(caps_peak, (int, float)) and caps_peak >= caps_rss - 1e-6, f"bad peak_rss_mb: {caps_mem}")
        RESULTS["engine_memory_caps"] = caps_mem
        record("v070_engine_memory_caps", True, f"rss={caps_rss} MB, peak={caps_peak} MB")

        # B4 scene submit + config apply
        props.frame_end_bake = 10
        props.cache_path = str(tmpdir / "smoke_cache.cspc")
        props.use_cache_playback = False
        r = bpy.ops.cloth_studio_ai_pro.prepare_scene()
        require("FINISHED" in r, f"prepare_scene failed: {props.last_error}")
        require("256 顶点" in props.scene_info and "450 三角面" in props.scene_info, f"scene_info: {props.scene_info}")
        require(client.state == "READY", f"expected READY, got {client.state}")
        RESULTS["scene_info"] = props.scene_info
        record("B4_scene_submit", True, f"state={client.state}, {props.scene_info}")

        # B3/B5/B6 quick start + live preview through timer callback
        co_init = mesh_coords(obj)
        front_idx = 15 * 16 + 8  # last row, middle column
        front_z_init = co_init[front_idx * 3 + 2]
        r = bpy.ops.cloth_studio_ai_pro.quick_start()
        require("FINISHED" in r, f"quick_start failed: {props.last_error}")
        require(client.state == "RUNNING", f"expected RUNNING, got {client.state}")
        wait_info = wait_frames(
            runtime, timeout=20.0, min_new_frames=6,
            until=lambda: mesh_coords(obj)[front_idx * 3 + 2] < front_z_init - 0.03,
        )
        co_mid = mesh_coords(obj)
        front_z_mid = co_mid[front_idx * 3 + 2]
        require(front_z_mid < front_z_init - 0.02, f"cloth did not fall visibly: z {front_z_init} -> {front_z_mid}")
        pin_z = [co_mid[i * 3 + 2] for i in pin_indices]
        require(all(abs(z - 1.2) < 1e-3 for z in pin_z), f"pinned vertices moved: {pin_z[:4]}")
        RESULTS["preview"] = wait_info
        RESULTS["drop"] = {"front_z_initial": front_z_init, "front_z_after": front_z_mid}
        record("B5_B6_live_preview", True, f"{wait_info}, front_z {front_z_init:.3f}->{front_z_mid:.3f}")

        # v0.7.0 runtime memory reaches props + FRAME_RESULT stats.
        runtime._timer_tick()
        require(props.diag_engine_rss_mb > 0.0, f"diag_engine_rss_mb={props.diag_engine_rss_mb}")
        require(props.diag_engine_peak_mb >= props.diag_engine_rss_mb - 1e-6,
                f"peak={props.diag_engine_peak_mb} < rss={props.diag_engine_rss_mb}")
        latest_packet = client.latest_frame()
        frame_mem = (latest_packet.stats or {}).get("engine_memory") if latest_packet is not None else None
        require(isinstance(frame_mem, dict), f"FRAME_RESULT stats missing engine_memory: {latest_packet}")
        RESULTS["engine_memory_runtime"] = {
            "rss_mb": props.diag_engine_rss_mb,
            "peak_rss_mb": props.diag_engine_peak_mb,
            "frame_stat": frame_mem,
        }
        record("v070_engine_memory_runtime", True,
               f"panel rss={props.diag_engine_rss_mb:.1f} MB, peak={props.diag_engine_peak_mb:.1f} MB")

        # M1: engine WARNING messages drain into props.last_warning (runtime wiring).
        require(hasattr(props, "last_warning"), "props missing last_warning")
        class _WarnProps:
            last_warning = ""
        class _WarnClient:
            def take_warnings(self):
                return ["示例告警：OpenCL 运行时失败，已回退 CPU"]
        warn_props = _WarnProps()
        drained = runtime.apply_client_warnings(warn_props, _WarnClient())
        require(len(drained) == 1 and "回退 CPU" in warn_props.last_warning,
                f"warning wiring failed: drained={drained}, last_warning={warn_props.last_warning!r}")
        RESULTS["warning_wiring"] = warn_props.last_warning
        record("M1_runtime_warning_wiring", True, warn_props.last_warning)

        # pause / step / resume / stop
        r = bpy.ops.cloth_studio_ai_pro.pause()
        require("FINISHED" in r and client.state == "PAUSED", f"pause failed: {client.state}, {props.last_error}")
        frame_paused = client.frame_snapshot()[0]
        time.sleep(0.15)
        runtime._timer_tick()
        r = bpy.ops.cloth_studio_ai_pro.step()
        require("FINISHED" in r, f"step failed: {props.last_error}")
        time.sleep(0.15)
        runtime._timer_tick()
        ft, pkt_step = client.frame_snapshot()
        require(pkt_step is not None, "no packet after step")
        require(client.state == "PAUSED", f"expected PAUSED after step, got {client.state}")
        r = bpy.ops.cloth_studio_ai_pro.resume()
        require("FINISHED" in r and client.state == "RUNNING", f"resume failed: {client.state}, {props.last_error}")
        wait_frames(runtime, timeout=10.0, min_new_frames=2)
        r = bpy.ops.cloth_studio_ai_pro.stop()
        require("FINISHED" in r and client.state == "STOPPED", f"stop failed: {client.state}, {props.last_error}")
        record("B6_pause_step_resume_stop", True, f"PAUSED -> step -> RESUME -> STOPPED (frame {pkt_step.frame_index})")

        # B9 one-click restore initial state (visible mesh + engine solver)
        co_before_reset = mesh_coords(obj)
        require(max(abs(a - b) for a, b in zip(co_before_reset, co_init)) > 0.02,
                "cloth did not deform before reset test")
        r = bpy.ops.cloth_studio_ai_pro.reset()
        require("FINISHED" in r, f"reset failed: {props.last_error}")
        require(client.state == "READY", f"expected READY after reset, got {client.state}")
        require(not props.use_cache_playback, "reset should disable cache playback")
        require("已恢复初始状态" in props.stats_text, f"reset stats text: {props.stats_text}")
        reset_delta = max(abs(a - b) for a, b in zip(mesh_coords(obj), co_init))
        require(reset_delta < 1e-6, f"mesh not restored to initial shape: max delta {reset_delta}")
        require(client.latest_frame() is None, "stale preview frame remained after reset")
        RESULTS["reset"] = {"max_delta_to_initial": reset_delta, "state": client.state, "stats": props.stats_text}
        record("B9_reset_initial", True, f"mesh max delta={reset_delta:.3g}, state={client.state}")
        # Restart from the restored state must simulate again from the initial shape.
        r = bpy.ops.cloth_studio_ai_pro.quick_start()
        require("FINISHED" in r, f"quick_start after reset failed: {props.last_error}")
        wait_frames(runtime, timeout=10.0, min_new_frames=2,
                    until=lambda: mesh_coords(obj)[front_idx * 3 + 2] < front_z_init - 0.02)
        r = bpy.ops.cloth_studio_ai_pro.reset()
        require("FINISHED" in r, f"second reset failed: {props.last_error}")
        reset_delta2 = max(abs(a - b) for a, b in zip(mesh_coords(obj), co_init))
        require(reset_delta2 < 1e-6, f"second reset mesh delta {reset_delta2}")
        RESULTS["reset"]["second_restart_and_reset_delta"] = reset_delta2
        record("B9_reset_restart", True, f"restart+reset max delta={reset_delta2:.3g}")

        # B7 bake
        r = bpy.ops.cloth_studio_ai_pro.bake()
        require("FINISHED" in r, f"bake failed: {props.last_error}")
        cache_path = props.cache_path
        require(os.path.isfile(cache_path), f"cache file missing: {cache_path}")
        tmp_file = Path(cache_path + ".tmp")
        require(not tmp_file.exists(), "aborted .tmp file should not remain after successful bake")
        require("烘焙完成" in props.cache_status, f"cache_status: {props.cache_status}")
        reader = cache.CspcReader(cache_path)
        try:
            hdr = reader.header
            require(hdr["vertex_count"] == 256, f"cache vertex count {hdr['vertex_count']}")
            require(hdr["frame_count"] == 10, f"cache frame_count {hdr['frame_count']}")
            require(reader.frame_range == (1, 10), f"cache frame range {reader.frame_range}")
            first, t1 = reader.read_frame(1)
            last, t10 = reader.read_frame(10)
            require(all(math.isfinite(v) for v in first) and all(math.isfinite(v) for v in last), "non-finite cache data")
            max_delta = max(abs(a - b) for a, b in zip(first, last))
            require(max_delta > 0.01, f"cache frames barely differ: {max_delta}")
            cache_info = {
                "path": cache_path,
                "bytes": os.path.getsize(cache_path),
                "frame_range": list(reader.frame_range),
                "frame_count": hdr["frame_count"],
                "max_delta_f1_f10": max_delta,
                "particle_sha": hdr.get("params_sha256", "")[:16],
            }
        finally:
            reader.close()
        RESULTS["cache"] = cache_info
        record("B7_bake_cache", True, cache_info)

        # v0.7.0 deep cache verification + Chinese error hint (before playback).
        bake_status = props.cache_status
        props.cache_path = cache_path
        r = bpy.ops.cloth_studio_ai_pro.verify_cache()
        require("FINISHED" in r, f"verify_cache(valid) failed: {props.last_error}")
        require("缓存完整：10 帧校验通过" in props.cache_status, f"cache_status: {props.cache_status}")
        require(props.last_error == "", f"valid cache left an error: {props.last_error}")
        corrupt_path = tmpdir / "smoke_corrupt.cspc"
        corrupt_bytes = bytearray(Path(cache_path).read_bytes())
        corrupt_bytes[-1] ^= 0xFF
        corrupt_path.write_bytes(bytes(corrupt_bytes))
        props.cache_path = str(corrupt_path)
        corrupt_raised = ""
        try:
            r = bpy.ops.cloth_studio_ai_pro.verify_cache()
            require("CANCELLED" in r, f"verify_cache(corrupt) unexpectedly finished: {r}")
        except RuntimeError as exc:
            # Blender turns self.report({'ERROR'}, ...) into RuntimeError for Python callers.
            corrupt_raised = str(exc)
        require(corrupt_raised and "校验失败" in corrupt_raised, f"unexpected corrupt result: {corrupt_raised}")
        require("首个损坏帧 10" in props.cache_status, f"corrupt cache_status: {props.cache_status}")
        require("E_CACHE_CRC" in props.last_error and "E_CACHE_CRC" in props.last_error_detail,
                f"missing raw error code: {props.last_error} / {props.last_error_detail}")
        require("处理：" in props.last_error and "详情：" in props.last_error,
                f"error hint not humanized: {props.last_error}")
        require(corrupt_path.exists() and Path(cache_path).exists(), "verify_cache must not delete cache files")
        RESULTS["verify_cache"] = {
            "valid_status": "缓存完整：10 帧校验通过",
            "corrupt_status": props.cache_status,
            "corrupt_error": props.last_error,
            "corrupt_detail": props.last_error_detail,
        }
        record("v070_verify_cache", True,
               f"valid=10 frames, corrupt frame 10 caught with humanized hint + raw code")
        props.cache_path = cache_path
        props.cache_status = bake_status
        props.last_error = ""
        props.last_error_detail = ""

        # v0.7.0: real engine rejection (self-collision thickness 0) is converted
        # to a Chinese hint with the raw code/message/suggestion preserved.
        scene_payload, _, _, _, bad_cfg = runtime.build_scene_data(bpy.context, props)
        bad_cfg = json.loads(json.dumps(bad_cfg))
        bad_cfg["collision"]["self_collision"] = True
        bad_cfg["collision"]["self_thickness_m"] = 0.0
        zero_detail = ""
        try:
            client.set_simulation(scene_payload["scene_id"], bad_cfg)
            raise AssertionError("engine accepted self_thickness_m=0")
        except bridge.EngineError as exc:
            require(exc.code == "E_INVALID_CONFIG" and "self_thickness" in exc.message,
                    f"unexpected engine error: {exc}")
            zero_detail = runtime.error_record(exc)["detail"]
            props.last_error = runtime.format_error(exc)
            props.last_error_detail = zero_detail
        require("自碰撞厚度" in props.last_error and "处理：" in props.last_error and "详情：" in props.last_error,
                f"self-collision error not humanized: {props.last_error}")
        require("E_INVALID_CONFIG" in zero_detail and "self_thickness_m" in zero_detail,
                f"raw self-collision error missing: {zero_detail}")
        RESULTS["error_hint_self_collision"] = {
            "display": props.last_error,
            "detail": props.last_error_detail,
        }
        record("v070_error_hint_self_collision", True,
               "self_thickness=0 -> E_INVALID_CONFIG humanized + raw detail preserved")
        # Invalid config must leave the engine usable: restore the valid scene/config.
        runtime.prepare_scene(bpy.context, props, client)
        props.last_error = ""
        props.last_error_detail = ""

        # B8 cache playback + offline playback (after disconnecting engine)
        props.use_cache_playback = True
        scene.frame_set(1)
        co_f1 = mesh_coords(obj)
        require("已读取缓存帧 1" in props.cache_status, f"frame 1 not applied: {props.cache_status}")
        scene.frame_set(10)
        runtime._timer_tick()  # must NOT overwrite playback with stale live preview
        co_f10 = mesh_coords(obj)
        require("已读取缓存帧 10" in props.cache_status, f"frame 10 not applied: {props.cache_status}")
        f1_to_f10_delta = max(abs(a - b) for a, b in zip(co_f1, co_f10))
        # Expected mesh delta between cache frames 1 and 10 (engine Y == Blender Z).
        expected_delta = max(abs(last[i * 3 + 1] - first[i * 3 + 1]) for i in range(256))
        require(abs(f1_to_f10_delta - expected_delta) < 1e-4,
                f"playback mesh delta {f1_to_f10_delta} != cache delta {expected_delta}")
        require(f1_to_f10_delta > 0.01, "playback did not change mesh between frames 1 and 10")
        r = bpy.ops.cloth_studio_ai_pro.engine_disconnect()
        require("FINISHED" in r, "disconnect failed")
        require(runtime.get_client() is None, "client still active after disconnect")
        scene.frame_set(5)
        co_f5_offline = mesh_coords(obj)
        require("已读取缓存帧 5" in props.cache_status, f"offline playback failed: {props.cache_status}")
        require(max(abs(a - b) for a, b in zip(co_f1, co_f5_offline)) > 0.002, "offline frame 5 same as frame 1")
        RESULTS["playback"] = {
            "f1_to_f10_delta": f1_to_f10_delta,
            "expected_cache_delta": expected_delta,
            "f1_to_f5_offline_delta": max(abs(a - b) for a, b in zip(co_f1, co_f5_offline)),
            "status_offline": props.cache_status,
        }
        record("B8_playback_offline", True, RESULTS["playback"])

        # Render with Cycles CPU (B8)
        if not args.skip_render:
            scene.frame_set(10)  # last cached frame
            make_render_setup(scene, obj)
            cyc_path = tmpdir / "cycles_frame10.png"
            cinfo = render_check(scene, cyc_path, "CYCLES")
            RESULTS["render_cycles"] = cinfo
            record("B8_render_cycles_cpu", True, cinfo)
            if args.with_eevee:
                eevee_path = tmpdir / "eevee_frame10.png"
                einfo = render_check(scene, eevee_path, "BLENDER_EEVEE")
                RESULTS["render_eevee"] = einfo
                record("B8_render_eevee", True, einfo)
            else:
                RESULTS["render_eevee"] = {"skipped": True}
        else:
            record("B8_render_cycles_cpu", True, "skipped by flag")

        RESULTS["ok"] = all(s["ok"] for s in RESULTS["steps"].values())
    except Exception as exc:
        tb = traceback.format_exc()
        RESULTS["errors"].append({"error": f"{type(exc).__name__}: {exc}", "traceback": tb})
        RESULTS["ok"] = False
        print("[SMOKE] EXCEPTION:\n" + tb)
    finally:
        try:
            if mod is not None and args.mode == "source":
                mod.unregister()
        except Exception as exc:
            RESULTS["errors"].append({"unregister_error": str(exc)})
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(RESULTS, ensure_ascii=False, indent=2), encoding="utf-8")
        print("SMOKE_RESULT_PATH=" + str(out_path))
        print("SMOKE_OK=" + str(bool(RESULTS.get("ok"))))
    # Non-zero exit makes shell/CI failures visible.
    if not RESULTS.get("ok"):
        sys.exit(1)


if __name__ == "__main__":
    main()
