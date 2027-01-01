"""Blender operators for Cloth Studio AI Pro."""
from __future__ import annotations

import json
import math
import os
import sys
import threading
import time
import traceback
from pathlib import Path

import bpy
from mathutils import Vector

from .. import properties, runtime
from ..bridge import EngineError
from ..cache import CspcError
from ..properties import MATERIAL_PRESETS
from ..redraw_throttle import RedrawThrottle


def _props(context):
    return context.scene.cloth_studio


def _report_error(op, props, exc: Exception) -> None:
    text = runtime.format_error(exc)
    props.last_error = text
    props.last_error_detail = runtime.error_record(exc)["detail"]
    op.report({"ERROR"}, text)


def _get_or_create_material(name: str):
    mat = bpy.data.materials.get(name)
    if mat is None:
        mat = bpy.data.materials.new(name)
    return mat


def _setup_cloth_material(props):
    mat = _get_or_create_material("ClothStudio_Fabric")
    mat.use_nodes = True
    mat.diffuse_color = (*props.render_color, 1.0)
    nodes = mat.node_tree.nodes if mat.node_tree else None
    if nodes is not None:
        bsdf = next((n for n in nodes if n.type == "BSDF_PRINCIPLED"), None)
        if bsdf is not None:
            color = (*props.render_color, 1.0)
            if "Base Color" in bsdf.inputs:
                bsdf.inputs["Base Color"].default_value = color
            if "Roughness" in bsdf.inputs:
                bsdf.inputs["Roughness"].default_value = 0.65
    return mat


def _new_mesh_object(name: str, verts, faces, collection):
    old = bpy.data.objects.get(name)
    if old is not None:
        bpy.data.objects.remove(old, do_unlink=True)
    mesh = bpy.data.meshes.new(name + "_Mesh")
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    collection.objects.link(obj)
    return obj


def _make_sphere_mesh(radius: float, segments: int = 24, rings: int = 12):
    verts = [(0.0, 0.0, radius)]
    for r in range(1, rings):
        theta = math.pi * r / rings
        z = radius * math.cos(theta)
        rr = radius * math.sin(theta)
        for s in range(segments):
            phi = 2.0 * math.pi * s / segments
            verts.append((rr * math.cos(phi), rr * math.sin(phi), z))
    verts.append((0.0, 0.0, -radius))
    faces = []
    for s in range(segments):
        faces.append((0, 1 + s, 1 + (s + 1) % segments))
    for r in range(rings - 2):
        base = 1 + r * segments
        nxt = base + segments
        for s in range(segments):
            s2 = (s + 1) % segments
            faces.append((base + s, nxt + s, nxt + s2, base + s2))
    last_index = len(verts) - 1
    base = 1 + (rings - 2) * segments
    for s in range(segments):
        faces.append((last_index, base + (s + 1) % segments, base + s))
    return verts, faces


def ensure_collision_helpers(context, props):
    collection = context.collection or context.scene.collection
    # Ground visual
    ground = bpy.data.objects.get("ClothStudio_Ground")
    if ground is None and props.add_ground:
        verts = [(-3.0, -3.0, 0.0), (3.0, -3.0, 0.0), (3.0, 3.0, 0.0), (-3.0, 3.0, 0.0)]
        ground = _new_mesh_object("ClothStudio_Ground", verts, [(0, 1, 2, 3)], collection)
        mat = _get_or_create_material("ClothStudio_GroundMat")
        mat.diffuse_color = (0.22, 0.22, 0.24, 1.0)
        ground.data.materials.append(mat)
    if ground is not None:
        ground.location = (0.0, 0.0, float(props.ground_z))
        ground.hide_viewport = not props.add_ground
        ground.hide_render = not props.add_ground

    # Sphere visual
    sphere = bpy.data.objects.get("ClothStudio_Sphere")
    if sphere is not None and (not props.add_sphere or abs(float(sphere.get("csp_radius", 0.0)) - props.sphere_radius) > 1e-6):
        bpy.data.objects.remove(sphere, do_unlink=True)
        sphere = None
    if sphere is None and props.add_sphere:
        verts, faces = _make_sphere_mesh(float(props.sphere_radius))
        sphere = _new_mesh_object("ClothStudio_Sphere", verts, faces, collection)
        for poly in sphere.data.polygons:
            poly.use_smooth = True
        mat = _get_or_create_material("ClothStudio_SphereMat")
        mat.diffuse_color = (0.8, 0.35, 0.2, 1.0)
        sphere.data.materials.append(mat)
        sphere["csp_radius"] = float(props.sphere_radius)
    if sphere is not None:
        sphere.location = (float(props.sphere_center_x), float(props.sphere_center_y), float(props.sphere_center_z))
        sphere.hide_viewport = not props.add_sphere
        sphere.hide_render = not props.add_sphere


def _apply_state_text(props, client):
    props.state_text = runtime.STATE_LABELS.get(client.state, client.state)
    runtime.apply_engine_memory(props, client)


def _engine_info_text(props, caps) -> str:
    active = str(caps.get("active_backend", "cpu"))
    backends = caps.get("backends") or []
    devices = caps.get("devices") or []
    dev_text = ", ".join(
        f"{d.get('name')} ({d.get('compute_capability')}, {d.get('vram_total_mb')} MB)" for d in devices
    ) or "无 GPU 设备"
    text = (
        f"引擎 {caps.get('engine_version')} | 协议 {caps.get('protocol_version', '1.0')} | 平台 {caps.get('platform')}"
        f" | 请求 {props.backend} / 实际 {active} | 可用 {','.join(backends)} | 设备: {dev_text}"
    )
    if props.backend == "cuda" and active != "cuda":
        text += " | CUDA 目前仅探测，求解未接入 CUDA；需要显卡解算请选 自动/OpenCL"
    elif props.backend == "opencl" and active != "opencl":
        text += " | OpenCL 不可用，已回退 CPU"
    return text


class CLOTHSTUDIO_OT_create_test_cloth(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.create_test_cloth"
    bl_label = "创建测试布料"
    bl_description = "按网格参数生成一块规则布料（后缘固定，水平放置，重力下自由下落）"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        props = _props(context)
        nx = max(2, int(props.grid_nx))
        ny = max(2, int(props.grid_ny))
        size = float(props.cloth_size)
        height = float(props.cloth_height)
        verts = []
        for j in range(ny):
            y = size * j / (ny - 1)
            for i in range(nx):
                x = -0.5 * size + size * i / (nx - 1)
                verts.append((x, y, height))
        faces = []
        for j in range(ny - 1):
            for i in range(nx - 1):
                a = j * nx + i
                b = a + 1
                c = a + nx
                d = c + 1
                faces.append((a, b, d, c))
        collection = context.collection or context.scene.collection
        obj = _new_mesh_object("ClothStudio_Cloth", verts, faces, collection)
        mat = _setup_cloth_material(props)
        obj.data.materials.append(mat)
        obj["csp_generated"] = True
        props.cloth_object = obj
        ensure_collision_helpers(context, props)
        try:
            for o in context.view_layer.objects:
                o.select_set(False)
            obj.select_set(True)
            context.view_layer.objects.active = obj
        except Exception:
            pass
        # v0.11: native vertex-group pins are the source of truth.  Create the
        # default group from the geometric top region (default upper 30%) on
        # this fresh cloth; old projects with custom csp_pin_indices migrate
        # inside runtime._resolve_part_pin_weights without being overwritten.
        try:
            group_name = str(getattr(props, "pin_vertex_group", "") or "ClothStudio_Pin")
            info = runtime.ensure_pin_vertex_group(obj, props, group_name, overwrite=False)
            props.pin_status = (
                f"固定组 {info.get('group')} 已创建：{info.get('pinned', 0)} 个顶点，"
                f"上方区域 {float(props.pin_region_ratio) * 100:.0f}%，权重 {float(props.pin_strength):.2f}"
            )
        except Exception as exc:
            props.pin_status = f"固定组创建失败：{runtime.format_error(exc)}"
        props.scene_info = (
            f"已创建 {nx}×{ny} 网格（{len(verts)} 顶点）；原生固定组 {props.pin_vertex_group}"
            f"（上方 {float(props.pin_region_ratio) * 100:.0f}%）"
        )
        props.last_error = ""
        self.report({"INFO"}, props.scene_info)
        return {"FINISHED"}


class CLOTHSTUDIO_OT_focus_cloth(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.focus_cloth"
    bl_label = "在视口定位布料"
    bl_description = "选中当前布料对象/集合，并把 3D 视口对准布料，直观查看当前效果"
    bl_options = {"REGISTER"}

    def execute(self, context):
        props = _props(context)
        try:
            targets = []
            if props.cloth_collection is not None:
                targets = [o for o in props.cloth_collection.all_objects if o.type == "MESH"]
            if not targets and props.cloth_object is not None and props.cloth_object.type == "MESH":
                targets = [props.cloth_object]
            if not targets:
                props.last_error = "尚未选择布料对象或布料集合；请先在「布料」页指定布料。"
                self.report({"WARNING"}, props.last_error)
                return {"CANCELLED"}
            view_layer = getattr(context, "view_layer", None)
            if view_layer is not None:
                for obj in view_layer.objects:
                    try:
                        obj.select_set(False)
                    except Exception:
                        pass
                for obj in targets:
                    try:
                        obj.select_set(True)
                    except Exception:
                        pass
                try:
                    view_layer.objects.active = targets[0]
                except Exception:
                    pass
            # Center the 3D viewport on the combined cloth bounds without relying
            # on area-specific operators (works from any sidebar tab / layout).
            center = Vector((0.0, 0.0, 0.0))
            pts = []
            for obj in targets:
                mw = getattr(obj, "matrix_world", None)
                bbox = getattr(obj, "bound_box", None) or []
                if mw is not None and bbox:
                    pts.extend([mw @ Vector(corner) for corner in bbox])
            if pts:
                lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
                hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
                center = (lo + hi) * 0.5
                size = max((hi - lo).length, 0.25)
            else:
                try:
                    center = targets[0].matrix_world.translation.copy()
                except Exception:
                    pass
                size = 1.0
            screen = getattr(context, "screen", None)
            for area in (getattr(screen, "areas", []) or []):
                if getattr(area, "type", "") != "VIEW_3D":
                    continue
                for space in (getattr(area, "spaces", []) or []):
                    if getattr(space, "type", "") != "VIEW_3D":
                        continue
                    region = getattr(space, "region_3d", None)
                    if region is not None:
                        region.view_location = center
                        region.view_distance = max(0.5, size * 1.6)
            props.last_error = ""
            self.report({"INFO"}, f"已在视口定位 {len(targets)} 件布料")
            return {"FINISHED"}
        except Exception as exc:
            _report_error(self, props, exc)
            return {"CANCELLED"}


class CLOTHSTUDIO_OT_engine_connect(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.engine_connect"
    bl_label = "启动并连接引擎"
    bl_description = "启动扩展自带的 cloth_engine 独立进程并完成握手"

    def execute(self, context):
        props = _props(context)
        try:
            client = runtime.ensure_client(context, props)
            caps = client.capabilities
            props.engine_info = _engine_info_text(props, caps)
            _apply_state_text(props, client)
            props.last_error = ""
            self.report({"INFO"}, "引擎已连接")
        except Exception as exc:
            _report_error(self, props, exc)
            return {"CANCELLED"}
        return {"FINISHED"}


class CLOTHSTUDIO_OT_engine_disconnect(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.engine_disconnect"
    bl_label = "断开引擎"
    bl_description = "通知独立引擎正常退出并断开连接"

    def execute(self, context):
        props = _props(context)
        runtime.close_client()
        props.state_text = "未启动"
        props.engine_info = ""
        props.progress_text = ""
        runtime.reset_engine_memory_props(props)
        runtime.reset_perf_props(props)
        self.report({"INFO"}, "引擎已断开")
        return {"FINISHED"}


class CLOTHSTUDIO_OT_prepare_scene(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.prepare_scene"
    bl_label = "提交场景与参数"
    bl_description = "把布料网格、固定点、碰撞体与物理参数发送给独立引擎（B4）"

    def execute(self, context):
        props = _props(context)
        try:
            ensure_collision_helpers(context, props)
            client = runtime.ensure_client(context, props)
            runtime.prepare_scene(context, props, client)
            runtime.reset_perf_props(props)
            _apply_state_text(props, client)
            props.last_error = ""
            self.report({"INFO"}, props.scene_info)
        except Exception as exc:
            _report_error(self, props, exc)
            return {"CANCELLED"}
        return {"FINISHED"}


class CLOTHSTUDIO_OT_quick_start(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.quick_start"
    bl_label = "一键准备并开始"
    bl_description = "连接引擎 → 提交布料与参数 → 开始模拟并实时预览（B3–B6）"

    def execute(self, context):
        props = _props(context)
        try:
            ensure_collision_helpers(context, props)
            client = runtime.ensure_client(context, props)
            caps = client.capabilities
            props.engine_info = _engine_info_text(props, caps)
            props.use_cache_playback = False
            runtime.prepare_scene(context, props, client)
            runtime.reset_perf_props(props)
            client.start()
            _apply_state_text(props, client)
            props.last_error = ""
            self.report({"INFO"}, "已开始模拟，视口将实时更新")
        except Exception as exc:
            _report_error(self, props, exc)
            return {"CANCELLED"}
        return {"FINISHED"}


class CLOTHSTUDIO_OT_toggle_pins(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.toggle_pins"
    bl_label = "固定 / 解除固定"
    bl_description = "切换布料是否固定在空中。解除后不固定任何顶点，布料自由下落（需确认，仅用于自由下落测试）；运行中切换会自动重新提交场景并继续模拟"

    def invoke(self, context, event):
        props = _props(context)
        if bool(props.enable_pins):
            return context.window_manager.invoke_confirm(
                self, event,
                title="解除固定（自由下落测试）？",
                message="解除后裙子/衣物不再固定在腰口，人物播放动画时布料会直接自由下落掉到地面。仅用于自由下落测试，确定继续？",
            )
        return self.execute(context)

    def execute(self, context):
        props = _props(context)
        old = bool(props.enable_pins)
        old_free_fall = bool(getattr(props, "free_fall_test", False))
        props.enable_pins = not old
        # Only an explicit toggle-off enters free-fall test mode. If the scene
        # was left unpinned from an older save, quick_start will auto-restore
        # pins unless this flag is set.
        props.free_fall_test = not props.enable_pins
        client = runtime.get_client()
        has_cloth = bool(runtime.collect_cloth_objects(context, props))
        if client is not None and client.connected and has_cloth:
            try:
                props.use_cache_playback = False
                runtime.prepare_scene(context, props, client)
                client.start()
                _apply_state_text(props, client)
                props.last_error = ""
                self.report({"INFO"}, "已解除固定并重新开始模拟（布料可自由下落）" if not props.enable_pins else "已恢复固定并重新开始模拟")
            except Exception as exc:
                props.enable_pins = old
                props.free_fall_test = old_free_fall
                _report_error(self, props, exc)
                return {"CANCELLED"}
        else:
            self.report(
                {"INFO"},
                "已恢复固定点；点击“一键准备并开始”生效" if props.enable_pins
                else "已进入自由下落测试模式（不再固定在空中）；点击“一键准备并开始”生效",
            )
        return {"FINISHED"}


class CLOTHSTUDIO_OT_pause(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.pause"
    bl_label = "暂停"

    def execute(self, context):
        props = _props(context)
        try:
            client = runtime.ensure_client(context, props)
            if client.state == "PAUSED":
                self.report({"INFO"}, "当前已处于暂停状态")
            elif client.state == "RUNNING":
                client.pause()
                # Apply the last preview packet already produced before the pause
                # took effect so the displayed paused frame matches the engine and
                # no stale preview arrives after this operator returns.
                runtime._timer_tick()
            else:
                raise EngineError("E_INVALID_STATE", f"当前状态 {client.state} 无法暂停", "请先开始模拟")
            _apply_state_text(props, client)
            props.last_error = ""
        except Exception as exc:
            _report_error(self, props, exc)
            return {"CANCELLED"}
        return {"FINISHED"}


class CLOTHSTUDIO_OT_resume(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.resume"
    bl_label = "继续"

    def execute(self, context):
        props = _props(context)
        try:
            client = runtime.ensure_client(context, props)
            if client.state == "RUNNING":
                self.report({"INFO"}, "模拟已在运行")
            else:
                runtime.ensure_simulation_running(context, props, client)
            _apply_state_text(props, client)
            props.last_error = ""
        except Exception as exc:
            _report_error(self, props, exc)
            return {"CANCELLED"}
        return {"FINISHED"}


class CLOTHSTUDIO_OT_step(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.step"
    bl_label = "单步"

    def execute(self, context):
        props = _props(context)
        try:
            client = runtime.ensure_client(context, props)
            props.use_cache_playback = False
            if client.state == "RUNNING":
                client.pause()
                runtime._timer_tick()
            elif client.state == "BAKING":
                raise EngineError("E_INVALID_STATE", "烘焙进行中，无法单步", "等待烘焙完成或先停止")
            elif client.state in ("CONNECTED", "SCENE_READY") or not client.scene_id:
                runtime.prepare_scene(context, props, client)
            elif client.state not in ("PAUSED", "READY", "STOPPED"):
                raise EngineError("E_INVALID_STATE", f"当前状态 {client.state} 无法单步", "请先暂停或重新提交场景")
            client.step(1)
            # STEP pushes FRAME_RESULT before its ACK; apply it immediately.
            runtime._timer_tick()
            _apply_state_text(props, client)
            props.last_error = ""
        except Exception as exc:
            _report_error(self, props, exc)
            return {"CANCELLED"}
        return {"FINISHED"}


class CLOTHSTUDIO_OT_stop(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.stop"
    bl_label = "停止"

    def execute(self, context):
        props = _props(context)
        try:
            client = runtime.ensure_client(context, props)
            if client.state == "BAKING":
                # BAKING is cancelled through its dedicated RPC; STOP is
                # rejected by the engine while a bake job is in progress.
                props.progress_text = "正在停止烘焙…"
                client.bake_cancel()
            elif client.state in ("RUNNING", "PAUSED"):
                client.stop()
            elif client.state == "STOPPED":
                self.report({"INFO"}, "模拟已处于停止状态")
            elif client.state in ("READY", "CONNECTED", "SCENE_READY"):
                self.report({"INFO"}, "当前没有运行中的模拟")
            else:
                raise EngineError("E_INVALID_STATE", f"当前状态 {client.state} 无法停止", "请查看引擎状态")
            _apply_state_text(props, client)
            props.last_error = ""
        except Exception as exc:
            _report_error(self, props, exc)
            return {"CANCELLED"}
        return {"FINISHED"}


class CLOTHSTUDIO_OT_reset(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.reset"
    bl_label = "恢复初始状态"
    bl_description = "一键停止并恢复到布料最开始的样子：引擎回到帧 0，布料顶点回到提交场景时的初始位置，并关闭缓存回放"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        props = _props(context)
        try:
            info = runtime.restore_initial_state(context, props)
            client = runtime.get_client()
            if client is not None and client.connected:
                _apply_state_text(props, client)
            if not info.get("has_snapshot"):
                if info.get("engine_reset"):
                    props.stats_text = "引擎已重置到帧 0，但未找到布料初始形态快照；请先重新提交场景"
                else:
                    props.stats_text = "尚未提交场景，没有可恢复的初始形态；请先点击“一键准备并开始”"
                props.last_error = ""
                self.report({"WARNING"}, props.stats_text)
                return {"FINISHED"}
            restored = info.get("restored") or []
            skipped = info.get("skipped") or []
            if not restored:
                props.stats_text = "未能恢复布料初始形态" + (f"（{'；'.join(skipped[:2])}）" if skipped else "")
                props.last_error = ""
                self.report({"WARNING"}, props.stats_text)
                return {"FINISHED"}
            msg = f"已恢复初始状态：{len(restored)} 件布料回到最开始的样子（帧 0）"
            if skipped:
                msg += f"；跳过 {len(skipped)} 件（{skipped[0]}）"
            props.stats_text = msg
            props.last_error = ""
            self.report({"INFO"}, msg)
        except Exception as exc:
            _report_error(self, props, exc)
            return {"CANCELLED"}
        return {"FINISHED"}


class CLOTHSTUDIO_OT_bake(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.bake"
    bl_label = "烘焙到 .cspc 缓存"
    bl_description = "异步烘焙当前场景到 .cspc 缓存；进度来自引擎真实 PROGRESS 推送，可随时停止"

    _thread = None
    _timer = None
    _client = None
    _props = None
    _result = None
    _error = None
    _done = False
    _cache_path = ""
    _frame_start = 1
    _frame_end = 60
    _frames = 0

    def _prepare_job(self, context, props):
        client = runtime.ensure_client(context, props)
        if client.state in ("CONNECTED", "SCENE_READY", "DISCONNECTED") or not client.scene_id:
            runtime.prepare_scene(context, props, client)
        elif client.state == "BAKING":
            raise EngineError("E_INVALID_STATE", "已有烘焙任务进行中", "等待完成或先停止烘焙")
        elif client.state in ("RUNNING", "PAUSED"):
            client.stop()
        props.use_cache_playback = False
        scene = context.scene
        cache_path = bpy.path.abspath(props.cache_path) if props.cache_path else runtime.default_cache_path(scene)
        cache_path = str(Path(cache_path))
        frame_start = int(scene.frame_start)
        frame_end = max(frame_start, int(props.frame_end_bake))
        frames = frame_end - frame_start + 1
        fps = int(round(float(scene.render.fps) / max(1e-6, float(scene.render.fps_base))))
        return client, cache_path, frame_start, frame_end, frames, max(1, fps)

    def _worker(self, client, cache_path, frame_start, frame_end, frames, fps):
        try:
            resp = client.bake(
                cache_path,
                frame_start,
                frame_end,
                overwrite=True,
                reset=True,
                fps_num=fps,
                fps_den=1,
                timeout=max(60.0, frames * 0.5),
            )
            self._result = resp
        except Exception as exc:  # noqa: BLE001 - delivered to modal main thread
            self._error = exc
        finally:
            self._done = True

    def _finish_success(self, props, client, resp):
        props.cache_path = self._cache_path
        props.use_cache_playback = True
        props.cache_status = (
            f"烘焙完成: {resp.get('frame_count')} 帧, {resp.get('file_bytes')} 字节"
            f" | 版本 {resp.get('engine_version')} / cspc v{resp.get('cache_version')}"
        )
        props.progress_text = f"烘焙完成 {resp.get('frame_count')}/{resp.get('frame_count')} 帧"
        runtime.update_cache_info_props(props)
        props.last_error = ""
        props.last_error_detail = ""
        props.bake_running = False
        _apply_state_text(props, client)

    def _finish_error(self, props, client, exc):
        props.bake_running = False
        code = getattr(exc, "code", "")
        if code == "E_BAKE_CANCELLED":
            props.progress_text = "烘焙已停止（用户取消）"
            props.cache_status = "烘焙已取消：未写出完整缓存"
            props.last_error = ""
            props.last_error_detail = ""
        else:
            _report_error(self, props, exc)
            props.progress_text = ""
        try:
            _apply_state_text(props, client)
        except Exception:
            pass

    def _execute_sync(self, context, props, prepared=None):
        """Background/headless path: no window means no modal timer can run.

        Progress is still read from the engine's real PROGRESS pushes (only the
        final state is visible because no UI redraws happen in background mode);
        this is not a timed placeholder.
        """
        try:
            client, cache_path, fstart, fend, frames, fps = (
                prepared if prepared is not None else self._prepare_job(context, props))
            props.bake_running = True
            props.bake_progress_current = 0
            props.bake_progress_total = frames
            props.progress_text = f"烘焙中 0/{frames} 帧"
            resp = client.bake(
                cache_path, fstart, fend, overwrite=True, reset=True,
                fps_num=fps, fps_den=1, timeout=max(60.0, frames * 0.5),
            )
            self._cache_path = cache_path
            self._finish_success(props, client, resp)
            self.report({"INFO"}, props.cache_status)
            return {"FINISHED"}
        except Exception as exc:
            self._finish_error(props, runtime.get_client(), exc)
            return {"CANCELLED"} if getattr(exc, "code", "") != "E_BAKE_CANCELLED" else {"FINISHED"}

    def _start(self, context):
        props = _props(context)
        try:
            client, cache_path, fstart, fend, frames, fps = self._prepare_job(context, props)
        except Exception as exc:
            _report_error(self, props, exc)
            props.progress_text = ""
            props.bake_running = False
            return {"CANCELLED"}
        if bpy.app.background or getattr(context, "window", None) is None:
            # Reset the already-prepared client state path: _prepare_job above
            # may have submitted the scene; reuse its tuple when possible.
            self._cache_path = cache_path
            return self._execute_sync(context, props, prepared=(client, cache_path, fstart, fend, frames, fps))
        self._client = client
        self._props = props
        self._cache_path = cache_path
        self._frame_start = fstart
        self._frame_end = fend
        self._frames = frames
        self._result = None
        self._error = None
        self._done = False
        props.bake_running = True
        props.bake_progress_current = 0
        props.bake_progress_total = frames
        props.progress_text = f"准备烘焙 0/{frames} 帧…"
        _apply_state_text(props, client)
        thread = threading.Thread(
            target=self._worker,
            args=(client, cache_path, fstart, fend, frames, fps),
            name="cloth_studio_bake",
            daemon=True,
        )
        self._thread = thread
        thread.start()
        wm = context.window_manager
        self._timer = wm.event_timer_add(0.1, window=context.window)
        wm.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def invoke(self, context, event):
        return self._start(context)

    def execute(self, context):
        return self._start(context)

    def _cleanup(self, context):
        try:
            if self._timer is not None and context.window_manager is not None:
                context.window_manager.event_timer_remove(self._timer)
        except Exception:
            pass
        self._timer = None
        try:
            runtime.tag_workbench_redraw(now=0.0)
        except Exception:
            pass

    def modal(self, context, event):
        props = self._props
        client = self._client
        if props is None or client is None:
            return {"CANCELLED"}
        if event.type == "ESC" and self._thread is not None and self._thread.is_alive():
            try:
                client.bake_cancel()
                self.report({"INFO"}, "已请求停止烘焙")
            except Exception as exc:
                self.report({"WARNING"}, f"停止烘焙请求失败: {exc}")
            return {"RUNNING_MODAL"}
        progress = getattr(client, "last_progress", {}) or {}
        if str(progress.get("phase", "")) == "bake":
            cur = int(progress.get("current", 0) or 0)
            total = int(progress.get("total", 0) or 0)
            if total > 0:
                if (cur != int(getattr(props, "bake_progress_current", 0) or 0)
                        or total != int(getattr(props, "bake_progress_total", 0) or 0)):
                    props.bake_progress_current = cur
                    props.bake_progress_total = total
                    props.progress_text = f"烘焙中 {cur}/{total} 帧"
                    try:
                        runtime.tag_workbench_redraw()
                    except Exception:
                        pass
        if self._thread is not None and not self._thread.is_alive() and self._done:
            try:
                self._thread.join(timeout=0.2)
            except Exception:
                pass
            if self._result is not None:
                self._finish_success(props, client, self._result)
                self._cleanup(context)
                try:
                    context.area.tag_redraw()
                except Exception:
                    pass
                self.report({"INFO"}, props.cache_status)
                return {"FINISHED"}
            exc = self._error or EngineError("E_INTERNAL", "烘焙线程异常结束")
            self._finish_error(props, client, exc)
            self._cleanup(context)
            try:
                context.area.tag_redraw()
            except Exception:
                pass
            if getattr(exc, "code", "") == "E_BAKE_CANCELLED":
                return {"FINISHED"}
            return {"CANCELLED"}
        return {"PASS_THROUGH"}

    def cancel(self, context):
        try:
            if self._client is not None and self._thread is not None and self._thread.is_alive():
                self._client.bake_cancel()
        except Exception:
            pass
        if self._props is not None:
            self._props.bake_running = False
            self._props.progress_text = "烘焙已停止"
        self._cleanup(context)


class CLOTHSTUDIO_OT_apply_cache_frame(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.apply_cache_frame"
    bl_label = "应用当前帧缓存"
    bl_description = "从 .cspc 按当前时间轴帧号读取几何并更新网格（无需引擎在线）"

    def execute(self, context):
        props = _props(context)
        props.use_cache_playback = True
        ok = runtime.apply_cache_frame(context.scene, props, int(context.scene.frame_current), force=True)
        if not ok:
            self.report({"WARNING"}, props.cache_status or "读取缓存失败")
            return {"CANCELLED"}
        self.report({"INFO"}, props.cache_status)
        return {"FINISHED"}


class CLOTHSTUDIO_OT_verify_cache(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.verify_cache"
    bl_label = "校验缓存"
    bl_description = "逐帧校验当前 .cspc 缓存的帧号、大小与 CRC32；只读检查，不删除缓存文件"

    def execute(self, context):
        props = _props(context)
        if props.cache_busy:
            self.report({"WARNING"}, "缓存校验正在进行，请等待完成")
            return {"CANCELLED"}
        path = bpy.path.abspath(props.cache_path) if props.cache_path else ""
        if not path:
            exc = EngineError("E_CACHE_IO", "尚未指定缓存文件路径", "先在「缓存」页烘焙生成缓存，或在该页选择已有 .cspc 文件")
            _report_error(self, props, exc)
            props.cache_status = "校验失败：未指定缓存文件"
            return {"CANCELLED"}
        props.cache_busy = True
        props.cache_status = "正在校验缓存…"
        try:
            result = runtime.verify_cache_file(path)
            if result.get("ok"):
                n = int(result.get("frame_count", 0) or 0)
                props.cache_status = f"缓存完整：{n} 帧校验通过"
                runtime.update_cache_info_props(props)
                props.last_error = ""
                props.last_error_detail = ""
                self.report({"INFO"}, props.cache_status)
                return {"FINISHED"}
            bad_frame = result.get("first_bad_frame")
            code = str(result.get("first_bad_code") or "E_CACHE_INVALID")
            message = str(result.get("first_bad_message") or result.get("first_bad_error") or "缓存帧校验失败")
            if bad_frame is not None:
                message = f"首个损坏帧 {bad_frame}：{message}"
            exc = CspcError(code, message)
            props.last_error = runtime.format_error(exc)
            props.last_error_detail = runtime.error_record(exc)["detail"]
            if bad_frame is not None:
                props.cache_status = f"校验失败：首个损坏帧 {bad_frame}（{code}）"
            else:
                props.cache_status = f"校验失败（{code}）"
            self.report({"ERROR"}, props.cache_status)
            return {"CANCELLED"}
        except Exception as exc:
            _report_error(self, props, exc)
            record = runtime.error_record(exc)
            props.cache_status = f"校验失败：{record['summary']}"
            return {"CANCELLED"}
        finally:
            props.cache_busy = False


class CLOTHSTUDIO_OT_clear_cache(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.clear_cache"
    bl_label = "清理缓存"
    bl_description = "关闭缓存读取器并删除当前 .cspc、.done 与 .tmp 文件"

    def execute(self, context):
        props = _props(context)
        runtime.close_cache_reader()
        path = bpy.path.abspath(props.cache_path) if props.cache_path else ""
        removed = []
        if path:
            for suffix in ("", ".done", ".tmp"):
                p = path + suffix
                if os.path.isfile(p):
                    try:
                        os.remove(p)
                        removed.append(os.path.basename(p))
                    except OSError as exc:
                        _report_error(self, props, exc)
                        return {"CANCELLED"}
        props.cache_status = "已清理: " + ", ".join(removed) if removed else "没有可清理的缓存文件"
        props.use_cache_playback = False
        props.last_error = ""
        props.last_error_detail = ""
        runtime.update_cache_info_props(props)
        self.report({"INFO"}, props.cache_status)
        return {"FINISHED"}


CLOTH_COLLECTION_NAME = "ClothStudio_Cloth"


def _ensure_cloth_collection(context, props):
    coll = props.cloth_collection
    if coll is None:
        coll = bpy.data.collections.get(CLOTH_COLLECTION_NAME)
        if coll is None:
            coll = bpy.data.collections.new(CLOTH_COLLECTION_NAME)
        scene_coll = context.scene.collection
        if coll.name not in scene_coll.children:
            try:
                scene_coll.children.link(coll)
            except RuntimeError:
                pass
        props.cloth_collection = coll
    return coll


class CLOTHSTUDIO_OT_create_cloth_collection(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.cloth_coll_create"
    bl_label = "新建布料集合（自动加入选中网格）"
    bl_description = "创建/选用 ClothStudio_Cloth 集合，并把当前选中的网格自动加入；集合内所有网格会一起模拟"

    def execute(self, context):
        props = _props(context)
        try:
            coll = _ensure_cloth_collection(context, props)
            collision_names = set()
            if props.collision_collection is not None:
                collision_names = {o.name for o in props.collision_collection.all_objects}
            added = 0
            for obj in context.selected_objects:
                if obj.type != "MESH" or obj.name in collision_names or obj.name in ("ClothStudio_Ground", "ClothStudio_Sphere"):
                    continue
                if obj.name not in coll.objects:
                    coll.objects.link(obj)
                    added += 1
            if props.cloth_object is None:
                first_mesh = next((o for o in coll.all_objects if o.type == "MESH"), None)
                if first_mesh is not None:
                    props.cloth_object = first_mesh
            n = sum(1 for o in coll.all_objects if o.type == "MESH")
            props.last_error = ""
            self.report({"INFO"}, f"布料集合已就绪: {coll.name}（已加入 {added} 个选中网格，共 {n} 个网格）")
        except Exception as exc:
            _report_error(self, props, exc)
            return {"CANCELLED"}
        return {"FINISHED"}


class CLOTHSTUDIO_OT_add_selected_to_cloth_collection(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.cloth_coll_add"
    bl_label = "选中对象加入布料集合"
    bl_description = "把当前选中的网格对象加入布料集合，作为同一块布料的组成部分一起解算"

    def execute(self, context):
        props = _props(context)
        try:
            coll = _ensure_cloth_collection(context, props)
            collision_names = set()
            if props.collision_collection is not None:
                collision_names = {o.name for o in props.collision_collection.all_objects}
            added = 0
            skipped = 0
            for obj in context.selected_objects:
                if obj.type != "MESH" or obj.name in collision_names or obj.name in ("ClothStudio_Ground", "ClothStudio_Sphere"):
                    skipped += 1
                    continue
                if obj.name not in coll.objects:
                    coll.objects.link(obj)
                    added += 1
            if added and props.cloth_object is None and len(coll.objects) > 0:
                first_mesh = next((o for o in coll.all_objects if o.type == "MESH"), None)
                if first_mesh is not None:
                    props.cloth_object = first_mesh
            props.last_error = ""
            self.report({"INFO"}, f"已加入 {added} 个网格到布料集合 {coll.name}（跳过 {skipped} 个非网格/碰撞体对象）")
        except Exception as exc:
            _report_error(self, props, exc)
            return {"CANCELLED"}
        return {"FINISHED"}


class CLOTHSTUDIO_OT_remove_selected_from_cloth_collection(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.cloth_coll_remove"
    bl_label = "选中对象移出布料集合"
    bl_description = "把当前选中的对象从布料集合中移除（不会删除对象）"

    def execute(self, context):
        props = _props(context)
        coll = props.cloth_collection or runtime._cloth_collection(props)
        if coll is None:
            self.report({"INFO"}, "尚未设置布料集合")
            return {"FINISHED"}
        removed = 0
        for obj in context.selected_objects:
            if obj.name in coll.objects:
                coll.objects.unlink(obj)
                removed += 1
        props.last_error = ""
        self.report({"INFO"}, f"已从 {coll.name} 移除 {removed} 个对象")
        return {"FINISHED"}


COLLISION_COLLECTION_NAME = "ClothStudio_Colliders"


def _ensure_collision_collection(context, props):
    coll = props.collision_collection
    if coll is None:
        coll = bpy.data.collections.get(COLLISION_COLLECTION_NAME)
        if coll is None:
            coll = bpy.data.collections.new(COLLISION_COLLECTION_NAME)
        scene_coll = context.scene.collection
        if coll.name not in scene_coll.children:
            try:
                scene_coll.children.link(coll)
            except RuntimeError:
                pass
        props.collision_collection = coll
    return coll


class CLOTHSTUDIO_OT_create_collision_collection(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.coll_coll_create"
    bl_label = "新建碰撞集合"
    bl_description = "创建/选用 ClothStudio_Colliders 集合；加入集合的网格对象将作为碰撞体"

    def execute(self, context):
        props = _props(context)
        try:
            coll = _ensure_collision_collection(context, props)
            props.last_error = ""
            self.report({"INFO"}, f"碰撞集合已就绪: {coll.name}")
        except Exception as exc:
            _report_error(self, props, exc)
            return {"CANCELLED"}
        return {"FINISHED"}


class CLOTHSTUDIO_OT_add_selected_to_collision_collection(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.coll_coll_add"
    bl_label = "选中对象加入碰撞集合"
    bl_description = "把当前选中的网格对象加入碰撞集合（布料对象本身会被跳过）"

    def execute(self, context):
        props = _props(context)
        try:
            coll = _ensure_collision_collection(context, props)
            added = 0
            skipped = 0
            for obj in context.selected_objects:
                if obj.type != "MESH" or obj is props.cloth_object:
                    skipped += 1
                    continue
                if obj.name not in coll.objects:
                    coll.objects.link(obj)
                    added += 1
            props.last_error = ""
            msg = f"已加入 {added} 个碰撞体到 {coll.name}（跳过 {skipped} 个非网格/布料对象）"
            self.report({"INFO"}, msg)
        except Exception as exc:
            _report_error(self, props, exc)
            return {"CANCELLED"}
        return {"FINISHED"}


class CLOTHSTUDIO_OT_remove_selected_from_collision_collection(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.coll_coll_remove"
    bl_label = "选中对象移出碰撞集合"
    bl_description = "把当前选中的对象从碰撞集合中移除（不会删除对象）"

    def execute(self, context):
        props = _props(context)
        coll = props.collision_collection
        if coll is None:
            self.report({"INFO"}, "尚未设置碰撞集合")
            return {"FINISHED"}
        removed = 0
        for obj in context.selected_objects:
            if obj.name in coll.objects:
                coll.objects.unlink(obj)
                removed += 1
        props.last_error = ""
        self.report({"INFO"}, f"已从 {coll.name} 移除 {removed} 个对象")
        return {"FINISHED"}


class CLOTHSTUDIO_OT_grab_cloth(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.grab_cloth"
    bl_label = "鼠标抓取布料（MD 抓取模式）"
    bl_description = "Marvelous Designer 式抓取：进入模式后左键点住布料任意位置直接拖动，松开可再次抓取；右键或 Esc 退出"
    bl_options = {"REGISTER", "UNDO"}
    _active_instance = None
    _client = None
    _area = None
    _region = None
    _rv3d = None
    _window = None
    _props = None
    _grabbing = False

    @classmethod
    def poll(cls, context):
        props = getattr(context.scene, "cloth_studio", None)
        return (
            props is not None
            and (props.cloth_object is not None or props.cloth_collection is not None
                 or runtime.collect_cloth_objects(context, props))
            and context.area is not None
            and context.area.type == "VIEW_3D"
        )

    @staticmethod
    def _view3d_region(area):
        region = next((r for r in area.regions if r.type == "WINDOW"), None)
        space = area.spaces.active if area.spaces.active is not None else None
        rv3d = getattr(space, "region_3d", None) if space is not None else None
        return region, rv3d

    @staticmethod
    def _local_mouse(event, region):
        # Window coordinates minus the WINDOW region origin are always viewport-local,
        # even when the cursor currently sits over a sidebar/panel region.
        if hasattr(event, "mouse_x") and hasattr(event, "mouse_y"):
            return float(event.mouse_x - region.x), float(event.mouse_y - region.y)
        return float(getattr(event, "mouse_region_x", 0.0)), float(getattr(event, "mouse_region_y", 0.0))

    def _mouse_in_viewport(self, event) -> bool:
        try:
            mx, my = self._local_mouse(event, self._region)
            w = float(getattr(self._region, "width", 1e9))
            h = float(getattr(self._region, "height", 1e9))
            return 0.0 <= mx <= w and 0.0 <= my <= h
        except Exception:
            return True

    def _header(self, text):
        try:
            if self._area is not None:
                self._area.header_text_set(text)
        except Exception:
            pass

    @classmethod
    def request_exit(cls, context=None):
        """Release any active grab and end the modal mode from the UI button."""
        inst = cls._active_instance
        if inst is not None:
            try:
                inst._finish(context or bpy.context, release=True)
            except Exception:
                pass
            cls._active_instance = None
            return True
        client = runtime.get_client()
        if client is not None and client.connected:
            try:
                runtime.enqueue_release_grab(client)
            except Exception:
                pass
        return False

    def _finish(self, context, release: bool = False):
        if release and self._client is not None:
            try:
                runtime.enqueue_release_grab(self._client)
            except Exception:
                pass
        if self._props is not None:
            try:
                self._props.grab_active = False
            except Exception:
                pass
        if self._window is not None:
            try:
                self._window.cursor_modal_restore()
            except Exception:
                pass
        self._header(None)
        self._grabbing = False
        self._client = None
        if CLOTHSTUDIO_OT_grab_cloth._active_instance is self:
            CLOTHSTUDIO_OT_grab_cloth._active_instance = None

    def _pick(self, context, props, mx: float, my: float):
        """Raycast the actual cloth surface under the cursor (works far from vertices)."""
        from bpy_extras import view3d_utils

        objs = runtime.collect_cloth_objects(context, props)
        if not objs:
            return None
        region, rv3d = self._region, self._rv3d
        try:
            ray_origin = view3d_utils.region_2d_to_origin_3d(region, rv3d, (mx, my))
            ray_dir = view3d_utils.region_2d_to_vector_3d(region, rv3d, (mx, my)).normalized()
        except Exception:
            return None
        best = None  # (distance, obj, world_hit)
        for obj in objs:
            try:
                inv = obj.matrix_world.inverted()
                o_local = inv @ ray_origin
                d_local = (inv.to_3x3() @ ray_dir).normalized()
                ok, loc, _normal, _face = obj.ray_cast(o_local, d_local)
                if not ok:
                    continue
                world_hit = obj.matrix_world @ loc
                dist = (world_hit - ray_origin).length
                if best is None or dist < best[0]:
                    best = (dist, obj, world_hit)
            except Exception:
                continue
        # Fallback: nearest visible vertex within 64 px if raycast missed (e.g. edited preview mesh).
        hit_obj = None
        hit_world = None
        if best is not None:
            hit_obj = best[1]
            hit_world = best[2].copy()
        else:
            best_d2 = 64.0 * 64.0
            offset = 0
            for obj in objs:
                mat = obj.matrix_world
                for v in obj.data.vertices:
                    wco = mat @ v.co
                    co2 = view3d_utils.location_3d_to_region_2d(region, rv3d, wco)
                    if co2 is None:
                        continue
                    dx = co2.x - mx
                    dy = co2.y - my
                    d2 = dx * dx + dy * dy
                    if d2 < best_d2:
                        best_d2 = d2
                        hit_obj = obj
                        hit_world = wco.copy()
                offset += len(obj.data.vertices)
        if hit_obj is None or hit_world is None:
            return None
        radius = float(props.grab_radius)
        world_by_index = {}
        offset = 0
        best_idx = -1
        best_vert_d = 1e30
        for obj in objs:
            mat = obj.matrix_world
            for v in obj.data.vertices:
                wco = mat @ v.co
                gidx = offset + v.index
                world_by_index[gidx] = wco
                d = (wco - hit_world).length
                if d < best_vert_d:
                    best_vert_d = d
                    best_idx = gidx
            offset += len(obj.data.vertices)
        candidates = []
        for idx, wco in world_by_index.items():
            d = (wco - hit_world).length
            if d <= radius:
                candidates.append((d, idx))
        candidates.sort(key=lambda t: (t[0], t[1]))
        if len(candidates) > 128:
            candidates = candidates[:128]
        indices = [idx for _, idx in candidates]
        if not indices and best_idx >= 0:
            indices = [best_idx]
        offsets = []
        for idx in indices:
            wco = world_by_index[idx]
            dx = wco.x - hit_world.x
            dy = wco.y - hit_world.y
            dz = wco.z - hit_world.z
            offsets.extend((float(dx), float(dz), -float(dy)))
        # Drag plane faces the camera, anchored at the grabbed surface point.
        try:
            plane_normal = view3d_utils.region_2d_to_vector_3d(region, rv3d, (mx, my)).normalized()
        except Exception:
            plane_normal = rv3d.view_rotation @ Vector((0.0, 0.0, -1.0))
        return {
            "indices": indices,
            "offsets": offsets,
            "plane_point": hit_world,
            "plane_normal": plane_normal,
        }

    def _start_grab(self, props, client, picked) -> None:
        target = runtime.world_to_engine_point(
            picked["plane_point"].x, picked["plane_point"].y, picked["plane_point"].z
        )
        runtime.enqueue_grab(client, picked["indices"], target, picked["offsets"])
        props.use_cache_playback = False
        props.last_error = ""
        self._client = client
        self._indices = picked["indices"]
        self._offsets = picked["offsets"]
        self._plane_point = picked["plane_point"]
        self._plane_normal = picked["plane_normal"]
        self._grabbing = True
        self._last_grab_send = 0.0
        self._grab_redraw_throttle = RedrawThrottle(1.0 / 60.0)
        self._header("Cloth Studio 抓取中：移动鼠标拖动，松开左键释放（再按左键可继续抓）· 中键旋转 / Shift+中键平移 / 滚轮缩放 · Esc/右键退出")

    def _mode_header(self):
        self._header("Cloth Studio 抓取模式：左键按住布料拖动 · 中键旋转视角 · Shift+中键平移 · 滚轮缩放 · Esc/右键退出")

    def _begin_grab_at(self, client, mx, my):
        picked = self._pick(bpy.context, self._props, mx, my)
        if picked is None:
            self._header("未点到布料：把鼠标移到布料上再按住左键拖动；右键 / Esc 退出")
            return False
        self._start_grab(self._props, client, picked)
        return True

    def invoke(self, context, event):
        props = _props(context)
        if bool(getattr(props, "grab_active", False)):
            self.report({"INFO"}, "抓取模式已开启：左键拖动布料，右键或 Esc 退出")
            return {"CANCELLED"}
        objs = runtime.collect_cloth_objects(context, props)
        if not objs:
            self.report({"ERROR"}, "请先选择或创建布料网格，或点击“新建布料集合 / 加入选中”")
            return {"CANCELLED"}
        area = context.area
        window = context.window
        if area is None or window is None or area.type != "VIEW_3D":
            self.report({"ERROR"}, "需要在 3D 视口中使用鼠标抓取")
            return {"CANCELLED"}
        region, rv3d = self._view3d_region(area)
        if region is None or rv3d is None:
            self.report({"ERROR"}, "找不到 3D 视口区域，请确认在 3D 视图侧栏里点击")
            return {"CANCELLED"}
        try:
            client = runtime.ensure_client(context, props)
            client = runtime.ensure_simulation_running(context, props, client)
        except Exception as exc:
            _report_error(self, props, exc)
            return {"CANCELLED"}
        self._props = props
        self._client = client
        self._region = region
        self._rv3d = rv3d
        self._area = area
        self._window = window
        self._grabbing = False
        props.grab_active = True
        try:
            context.window_manager.modal_handler_add(self)
        except Exception as exc:
            props.grab_active = False
            _report_error(self, props, exc)
            return {"CANCELLED"}
        try:
            window.cursor_modal_set("HAND")
        except Exception:
            pass
        CLOTHSTUDIO_OT_grab_cloth._active_instance = self
        # Clicking the panel button: stay in MD grab mode and grab on the next left press.
        self._mode_header()
        try:
            area.tag_redraw()
        except Exception:
            pass
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        from bpy_extras import view3d_utils

        client = self._client
        if client is None:
            self._finish(context)
            return {"CANCELLED"}
        if event.type == "ESC":
            was = self._grabbing
            self._finish(context, release=True)
            if was:
                self.report({"INFO"}, "已松开布料并退出抓取模式")
            return {"FINISHED"}
        if event.type == "RIGHTMOUSE" and event.value == "PRESS":
            if not self._mouse_in_viewport(event):
                return {"PASS_THROUGH"}
            was = self._grabbing
            self._finish(context, release=True)
            if was:
                self.report({"INFO"}, "已松开布料并退出抓取模式")
            return {"FINISHED"}
        if event.type == "WINDOW_DEACTIVATE":
            self._finish(context, release=True)
            return {"FINISHED"}
        # Viewport navigation stays fully usable in grab mode: MMB orbit, Shift+MMB pan,
        # Ctrl+MMB zoom, wheel zoom, trackpad pan/zoom and Numpad/NDOF view changes all
        # pass through to Blender's own handlers.
        if event.type in {"MIDDLEMOUSE", "WHEELUPMOUSE", "WHEELDOWNMOUSE", "MOUSEPAN",
                          "MOUSEZOOM", "MOUSEINVERTZOOM", "NDOF_MOTION", "NDOF_BUTTON",
                          "NDOF_ZOOM"}:
            if self._grabbing and event.type == "MIDDLEMOUSE" and event.value == "PRESS":
                runtime.enqueue_release_grab(client)
                self._grabbing = False
                self._props.last_error = ""
                self._mode_header()
            return {"PASS_THROUGH"}
        if event.type == "MOUSEMOVE":
            if not self._grabbing:
                # Let navigation/other Blender modal operators track mouse movement too.
                return {"PASS_THROUGH"}
            try:
                mx, my = self._local_mouse(event, self._region)
                origin = view3d_utils.region_2d_to_origin_3d(self._region, self._rv3d, (mx, my))
                direction = view3d_utils.region_2d_to_vector_3d(self._region, self._rv3d, (mx, my)).normalized()
                denom = direction.dot(self._plane_normal)
                if abs(denom) > 1e-6:
                    t = (self._plane_point - origin).dot(self._plane_normal) / denom
                    if -1000.0 < t < 1000.0:
                        now = time.monotonic()
                        if now - getattr(self, "_last_grab_send", 0.0) >= 0.010:
                            target = origin + direction * t
                            runtime.enqueue_grab(
                                client,
                                self._indices,
                                runtime.world_to_engine_point(target.x, target.y, target.z),
                                self._offsets,
                            )
                            self._last_grab_send = now
            except Exception as exc:
                # A slow physics step must not kick the user out of grab mode.
                self._props.last_error = runtime.format_error(exc)
                if not getattr(client, "connected", False):
                    self._finish(context, release=True)
                    return {"CANCELLED"}
            # High-polling-rate mice can emit hundreds of MOUSEMOVE events per
            # second; redraw tags are coalesced by Blender, but flooding them
            # still burns main-thread time while a simulation step is running.
            # The engine preview timer already refreshes the viewport at 60 Hz,
            # so cap explicit modal redraws to the same cadence.
            throttle = getattr(self, "_grab_redraw_throttle", None)
            if throttle is None:
                throttle = RedrawThrottle(1.0 / 60.0)
                self._grab_redraw_throttle = throttle
            if throttle.allow(time.monotonic()):
                try:
                    self._area.tag_redraw()
                except Exception:
                    pass
            return {"RUNNING_MODAL"}
        if event.type == "LEFTMOUSE" and event.value == "PRESS" and not self._grabbing:
            if not self._mouse_in_viewport(event):
                # Clicking panels, timeline or other editors works normally while in grab mode.
                return {"PASS_THROUGH"}
            mx, my = self._local_mouse(event, self._region)
            try:
                self._begin_grab_at(client, mx, my)
            except Exception as exc:
                self._props.last_error = runtime.format_error(exc)
                if not getattr(client, "connected", False):
                    self._finish(context, release=True)
                    return {"CANCELLED"}
                self._header("抓取请求暂时失败（引擎忙），请再按住左键试一次；右键 / Esc 退出")
            try:
                self._area.tag_redraw()
            except Exception:
                pass
            return {"RUNNING_MODAL"}
        if event.type == "LEFTMOUSE" and event.value == "RELEASE" and self._grabbing:
            # Keep the modal grab mode alive so the user can immediately grab another spot,
            # like the Marvelous Designer "G" grab tool.
            runtime.enqueue_release_grab(client)
            self._grabbing = False
            self._props.last_error = ""
            self._mode_header()
            try:
                self._area.tag_redraw()
            except Exception:
                pass
            return {"RUNNING_MODAL"}
        # All other keyboard/mouse shortcuts (timeline playback, Numpad views, F3, etc.)
        # remain available while grab mode is active.
        return {"PASS_THROUGH"}

    def cancel(self, context):
        self._finish(context, release=True)


def _boundary_vertex_indices(obj) -> list:
    """Open boundary vertices of a mesh (edges referenced by exactly one polygon)."""
    counts = {}
    for poly in obj.data.polygons:
        vs = poly.vertices
        n = len(vs)
        for k in range(n):
            a = int(vs[k])
            b = int(vs[(k + 1) % n])
            if a == b:
                continue
            key = (a, b) if a < b else (b, a)
            counts[key] = counts.get(key, 0) + 1
    boundary = set()
    for (a, b), count in counts.items():
        if count == 1:
            boundary.add(a)
            boundary.add(b)
    return sorted(boundary)


class CLOTHSTUDIO_OT_auto_seams(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.auto_seams"
    bl_label = "自动生成缝线（边界最近配对）"
    bl_description = "把布料 A 的开放边界顶点与布料 B 最近的未使用边界顶点配对，生成零静止长度缝线约束"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        props = _props(context)
        a = getattr(props, "seam_object_a", None)
        b = getattr(props, "seam_object_b", None)
        if a is None or b is None or a.type != "MESH" or b.type != "MESH":
            props.last_error = "请选择两块网格类型的布料 A、B"
            self.report({"ERROR"}, props.last_error)
            return {"CANCELLED"}
        if a.name == b.name:
            props.last_error = "布料 A 和布料 B 不能是同一个物体"
            self.report({"ERROR"}, props.last_error)
            return {"CANCELLED"}
        try:
            cloth_names = {o.name for o in runtime.collect_cloth_objects(context, props)}
            if a.name not in cloth_names or b.name not in cloth_names:
                raise EngineError(
                    "E_NO_CLOTH_OBJECT",
                    "布料 A、B 必须都参与当前模拟（加入布料集合并设为当前布料集合）",
                    "在“布料与场景”里把两块布料都加入布料集合",
                )
            ba = _boundary_vertex_indices(a)
            bb = _boundary_vertex_indices(b)
            if not ba or not bb:
                raise EngineError("E_INVALID_MESH", "布料 A 或 B 没有开放边界（可能已封闭或网格损坏）",
                                  "缝线需要至少一条开放边界的布料网格")
            from mathutils import kdtree  # type: ignore

            mesh_b = b.data
            kd = kdtree.KDTree(len(bb))
            for k, ib in enumerate(bb):
                kd.insert(b.matrix_world @ mesh_b.vertices[ib].co, k)
            kd.balance()
            max_dist = float(props.seam_max_distance)
            used = set()
            pairs = []
            mesh_a = a.data
            k_near = min(16, len(bb))
            for ia in ba:
                co = a.matrix_world @ mesh_a.vertices[ia].co
                for _co_b, kb, dist in kd.find_n(co, k_near):
                    if kb in used or dist > max_dist:
                        continue
                    used.add(kb)
                    pairs.append([a.name, int(ia), b.name, int(bb[kb])])
                    break
            if not pairs:
                raise EngineError(
                    "E_INVALID_MESH",
                    f"在最大配对距离 {max_dist:.3f} m 内没有找到可配对的边界顶点",
                    "把两块布料的缝线边界靠近，或调大“自动配对最大距离”",
                )
            props.seam_pairs_json = json.dumps(pairs, ensure_ascii=False, separators=(",", ":"))
            props.seam_status = (
                f"已生成 {len(pairs)} 对缝线（{a.name} ↔ {b.name}）；"
                "重新“一键准备并开始”后生效"
            )
            props.last_error = ""
            self.report({"INFO"}, props.seam_status)
        except Exception as exc:
            _report_error(self, props, exc)
            return {"CANCELLED"}
        return {"FINISHED"}


class CLOTHSTUDIO_OT_clear_seams(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.clear_seams"
    bl_label = "清除缝线"

    def execute(self, context):
        props = _props(context)
        props.seam_pairs_json = ""
        props.seam_status = "已清除全部缝线；重新“一键准备并开始”后生效"
        self.report({"INFO"}, props.seam_status)
        return {"FINISHED"}


def _mesh_world_to_engine_positions(obj, expected_count: int) -> list:
    mesh = obj.data
    n = len(mesh.vertices)
    if n != expected_count:
        raise EngineError(
            "E_INVALID_MESH",
            f"目标物体顶点数 {n} 与布料总顶点数 {expected_count} 不一致",
            "请选择一个顶点数和顶点顺序都与当前布料一致的目标形状网格（可复制布料后改成目标形状）",
        )
    try:
        import numpy as np  # type: ignore
    except Exception:
        np = None
    mat = obj.matrix_world
    if np is not None:
        co = np.empty(n * 3, dtype=np.float32)
        mesh.vertices.foreach_get("co", co)
        co = co.reshape(n, 3).astype(np.float64)
        m = np.array(mat, dtype=np.float64)
        world = (m[:3, :3] @ co.T).T + m[:3, 3]
        gen = np.empty((n, 3), dtype=np.float32)
        gen[:, 0] = world[:, 0]
        gen[:, 1] = world[:, 2]
        gen[:, 2] = -world[:, 1]
        return gen.ravel().tolist()
    out = []
    for v in mesh.vertices:
        w = mat @ v.co
        out.extend((float(w.x), float(w.z), -float(w.y)))
    return out


class CLOTHSTUDIO_OT_inverse_fit(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.inverse_fit"
    bl_label = "逆向拟合目标形状（多次迭代）"
    bl_description = "以目标形状物体为参考，反复正向模拟→比较顶点误差→反向修正静置形状；完成后把反求的静置形状写回布料网格"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        props = _props(context)
        target = getattr(props, "inverse_target", None)
        if target is None or target.type != "MESH":
            props.last_error = "请先选择目标形状物体（网格类型）"
            self.report({"ERROR"}, props.last_error)
            return {"CANCELLED"}
        if target in runtime.collect_cloth_objects(context, props):
            props.last_error = "目标形状物体不能同时是正在解算的布料；请复制一份布料并摆成目标形状后作为目标"
            self.report({"ERROR"}, props.last_error)
            return {"CANCELLED"}
        try:
            client = runtime.ensure_client(context, props)
            props.use_cache_playback = False
            runtime.prepare_scene(context, props, client)
            parts = runtime.active_cloth_parts(props)
            total = sum(int(p.get("vertex_count", 0)) for p in parts)
            target_pos = _mesh_world_to_engine_positions(target, total)
            props.inverse_status = "逆向迭代中，请稍候…"
            props.last_error = ""
            payload, _sim, rest = client.inverse_fit(
                target_pos,
                iterations=int(props.inverse_iterations),
                steps=int(props.inverse_steps),
                learning_rate=float(props.inverse_learning_rate),
                timeout=600.0,
            )
            runtime.apply_engine_positions_parts(parts, rest)
            try:
                context.view_layer.update()
            except Exception:
                pass
            rms = float(payload.get("rms_error", 0.0))
            initial = float(payload.get("initial_rms_error", 0.0))
            used = int(payload.get("iterations", 0))
            best_iter = int(payload.get("best_iteration", 0))
            props.inverse_status = (
                f"完成 {used} 轮（最佳第 {best_iter} 轮）：误差 {initial*1000:.1f} → {rms*1000:.1f} mm；"
                "已把反求静置形状写回布料，点“一键准备并开始”验证"
            )
            props.stats_text = props.inverse_status
            self.report({"INFO"}, props.inverse_status)
        except Exception as exc:
            props.inverse_status = "逆向拟合失败"
            _report_error(self, props, exc)
            return {"CANCELLED"}
        return {"FINISHED"}


class CLOTHSTUDIO_OT_export_diagnostics(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.export_diagnostics"
    bl_label = "导出诊断信息"
    bl_description = "把版本、参数、状态、最近错误与引擎日志末尾写入本地文本文件（不会上传）"

    def execute(self, context):
        props = _props(context)
        client = runtime.get_client()
        if bpy.data.filepath:
            out_path = bpy.path.abspath("//cloth_studio_ai_pro_diagnostics.json")
        else:
            out_path = str(Path(runtime.default_log_dir()).parent / "cloth_studio_ai_pro_diagnostics.json")
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        data = {
            "blender_version": ".".join(str(v) for v in bpy.app.version),
            "platform": runtime.platform_dir_name(),
            "engine_path": runtime.find_engine_path(props),
            "backend": props.backend,
            "state": props.state_text,
            "engine_info": props.engine_info,
            "scene_info": props.scene_info,
            "stats": props.stats_text,
            "progress": props.progress_text,
            "last_error": props.last_error,
            "last_error_detail": props.last_error_detail if props.last_error else "",
            "last_warning": props.last_warning,
            "engine_memory": {
                "rss_mb": float(props.diag_engine_rss_mb) if props.diag_engine_rss_mb > 0.0 else None,
                "peak_rss_mb": float(props.diag_engine_peak_mb) if props.diag_engine_peak_mb > 0.0 else None,
            },
            "cache_path": props.cache_path,
            "cache_status": props.cache_status,
            "cache_info": {
                "file_size": int(getattr(props, "cache_file_size", 0) or 0),
                "frame_start": int(getattr(props, "cache_frame_start", 0) or 0),
                "frame_end": int(getattr(props, "cache_frame_end", 0) or 0),
                "frame_count": int(getattr(props, "cache_frame_count", 0) or 0),
                "info_text": str(getattr(props, "cache_info_text", "") or ""),
            },
            "material_preset": props.material_preset,
            "physics": {
                "dt": props.dt,
                "substeps": props.substeps,
                "iterations": props.iterations,
                "damping": props.damping,
                "gravity_z": props.gravity_z,
                "density": props.density,
                "stretch_compliance": props.stretch_compliance,
                "bend_compliance": props.bend_compliance,
                "shear_compliance": props.shear_compliance,
                "anisotropic": bool(props.anisotropic),
                "warp_axis": props.warp_axis,
                "warp_compliance": props.warp_compliance,
                "weft_compliance": props.weft_compliance,
                "friction": props.friction,
                "thickness": props.thickness,
                "collision_thickness": props.collision_thickness,
                "collision_iterations": props.collision_iterations,
                "enable_pins": bool(props.enable_pins),
                "self_collision": bool(props.self_collision),
                "self_collision_thickness": props.self_collision_thickness,
                "collision_collection": props.collision_collection.name if props.collision_collection else "",
                "collision_collection_summary": runtime.collision_collection_summary(props),
                "cloth_collection": props.cloth_collection.name if props.cloth_collection else "",
                "cloth_collection_summary": runtime.cloth_collection_summary(props),
                "cloth_objects": [o.name for o in runtime.collect_cloth_objects(context, props)],
                "cloth_object": props.cloth_object.name if props.cloth_object else "",
                "active_cloth_parts": [p.get("name", "") for p in runtime.active_cloth_parts(props)],
                "grab_radius": props.grab_radius,
                "grab_active": bool(getattr(props, "grab_active", False)),
                "seam_count": len(json.loads(props.seam_pairs_json)) if props.seam_pairs_json.strip().startswith("[") else 0,
                "pin_vertex_group": str(getattr(props, "pin_vertex_group", "") or ""),
                "pin_region_ratio": float(getattr(props, "pin_region_ratio", 0.30)),
                "pin_strength": float(getattr(props, "pin_strength", 1.0)),
                "pin_status": str(getattr(props, "pin_status", "") or ""),
                "active_pin_weights": runtime.active_pin_weights(props),
            },
            "performance": {
                "fps": float(getattr(props, "perf_fps", 0.0) or 0.0),
                "step_ms": float(getattr(props, "perf_step_ms", 0.0) or 0.0),
                "collisions": int(getattr(props, "perf_collisions", 0) or 0),
                "self_collisions": int(getattr(props, "perf_self_collisions", 0) or 0),
                "frame": int(getattr(props, "perf_frame", 0) or 0),
                "engine_memory_rss_mb": float(getattr(props, "diag_engine_rss_mb", 0.0) or 0.0),
                "engine_memory_peak_mb": float(getattr(props, "diag_engine_peak_mb", 0.0) or 0.0),
                "time_window": str(getattr(props, "diag_time_window", "10S")),
                "step_curve": runtime.perf_series(str(getattr(props, "diag_time_window", "10S")), "step_ms"),
                "fps_curve": runtime.perf_series(str(getattr(props, "diag_time_window", "10S")), "fps"),
                "run_report": str(getattr(props, "diag_run_report", "") or ""),
            },
            "export": {
                "format": str(getattr(props, "export_format", "OBJ")),
                "scope": str(getattr(props, "export_scope", "ALL")),
                "frame_start": int(getattr(props, "export_frame_start", 1) or 1),
                "frame_end": int(getattr(props, "export_frame_end", 60) or 60),
                "animation": bool(getattr(props, "export_animation", True)),
                "normals": bool(getattr(props, "export_normals", True)),
                "apply_modifiers": bool(getattr(props, "export_apply_modifiers", True)),
                "status": str(getattr(props, "export_status", "") or ""),
                "dir": str(getattr(props, "export_dir", "") or ""),
            },
            "quality_diagnostics": {
                "stable": bool(props.diag_stable),
                "stretch_max_ratio": props.diag_stretch_max,
                "stretch_min_ratio": props.diag_stretch_min,
                "stretch_mean_ratio": props.diag_stretch_mean,
                "seam_max_error_m": props.diag_seam_max,
                "seam_mean_error_m": props.diag_seam_mean,
                "seam_constraint_count": props.diag_seam_count,
                "shear_constraint_count": props.diag_shear_count,
                "stretch_constraint_count": props.diag_stretch_count,
                "collision_max_depth_m": props.diag_collision_depth,
                "self_collision_max_depth_m": props.diag_self_depth,
                "status": props.diag_status,
            },
            "capabilities": client.capabilities if client is not None else {},
            "engine_log_tail": client.log_tail(40) if client is not None else "",
        }
        try:
            with open(out_path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
        except OSError as exc:
            _report_error(self, props, exc)
            return {"CANCELLED"}
        props.log_path = out_path
        props.diag_run_status = f"诊断报告已导出：{out_path}"
        props.last_error = ""
        props.last_error_detail = ""
        self.report({"INFO"}, f"诊断信息已导出: {out_path}")
        return {"FINISHED"}


class CLOTHSTUDIO_OT_export_bundle(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.export_bundle"
    bl_label = "导出资产包（版型 JSON + OBJ 序列 + 质检）"
    bl_description = "导出可二次编辑的版型/缝线/剪切/固定点/面料参数 JSON；若已有烘焙缓存则同时导出 OBJ 顶点动画序列与质检报告"

    def execute(self, context):
        props = _props(context)
        try:
            scene_payload, pos_values, triangles, extra, config = runtime.build_scene_data(context, props)
            if bpy.data.filepath:
                base_dir = bpy.path.abspath(props.export_dir) if props.export_dir else bpy.path.abspath("//csp_export")
            else:
                base_dir = (str(Path(runtime.default_log_dir()).parent / "csp_export")
                            if not props.export_dir or props.export_dir.startswith("//") else props.export_dir)
            out_dir = Path(base_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            vertex_count = len(pos_values) // 3
            triangle_count = len(triangles) // 3
            quality = {
                "stable": bool(props.diag_stable),
                "stretch_max_ratio": float(props.diag_stretch_max),
                "stretch_min_ratio": float(props.diag_stretch_min),
                "stretch_mean_ratio": float(props.diag_stretch_mean),
                "seam_max_error_m": float(props.diag_seam_max),
                "seam_mean_error_m": float(props.diag_seam_mean),
                "seam_constraint_count": int(props.diag_seam_count),
                "shear_constraint_count": int(props.diag_shear_count),
                "stretch_constraint_count": int(props.diag_stretch_count),
                "status": props.diag_status,
                "stats_text": props.stats_text,
                "scene_info": props.scene_info,
            }
            pattern = {
                "format": "cloth_studio_ai_pro.pattern.v1",
                "coordinate_system": "engine_world_Y_up",
                "scene": scene_payload,
                "vertices": pos_values,
                "triangles": triangles,
                "seams": extra.get("seams", []),
                "shears": extra.get("shears", []),
                "pins": extra.get("pins", []),
                "parts": extra.get("parts", []),
                "material": config.get("materials", [{}])[0],
                "simulation": config,
                "quality_report": quality,
            }
            pattern_path = out_dir / "pattern.json"
            with open(pattern_path, "w", encoding="utf-8") as fh:
                json.dump(pattern, fh, ensure_ascii=False, separators=(",", ":"))

            obj_info = {"exported": False, "reason": "未找到烘焙缓存 .cspc（先烘焙再导出）"}
            cache_path = bpy.path.abspath(props.cache_path) if props.cache_path else ""
            if cache_path and os.path.isfile(cache_path):
                try:
                    reader = runtime.get_cache_reader(cache_path)
                    hdr = reader.header
                    if int(hdr.get("vertex_count", -1)) != vertex_count or int(hdr.get("triangle_count", -1)) != triangle_count:
                        obj_info = {"exported": False,
                                    "reason": "缓存拓扑与当前布料不一致（顶点/三角面数不同），请重新烘焙后再导出"}
                    else:
                        frames = reader.index[:max(1, int(props.export_max_frames))]
                        face_lines = [f"f {int(a) + 1} {int(b) + 1} {int(c) + 1}\n"
                                      for a, b, c in zip(triangles[0::3], triangles[1::3], triangles[2::3])]
                        obj_dir = out_dir / "obj_sequence"
                        obj_dir.mkdir(parents=True, exist_ok=True)
                        n = vertex_count
                        written = 0
                        for entry in frames:
                            arr, _sim_time = reader.read_frame(int(entry.frame_index))
                            if len(arr) != n * 3:
                                raise EngineError("E_CACHE_INVALID", "缓存帧顶点数与场景不一致")
                            lines = [f"# Cloth Studio AI Pro frame {entry.frame_index} (Blender Z-up)\n"]
                            lines.extend(
                                f"v {arr[i * 3]:.6g} {-arr[i * 3 + 2]:.6g} {arr[i * 3 + 1]:.6g}\n"
                                for i in range(n)
                            )
                            lines.extend(face_lines)
                            (obj_dir / f"frame_{int(entry.frame_index):04d}.obj").write_text("".join(lines), encoding="utf-8")
                            written += 1
                        obj_info = {
                            "exported": True,
                            "dir": str(obj_dir),
                            "frame_start": int(frames[0].frame_index) if frames else 0,
                            "frame_end": int(frames[-1].frame_index) if frames else 0,
                            "frame_count": written,
                            "vertex_count": n,
                            "triangle_count": triangle_count,
                        }
                except Exception as exc:
                    obj_info = {"exported": False, "reason": runtime.format_error(exc)}
            report = {"pattern_json": str(pattern_path), "obj_sequence": obj_info, "quality": quality}
            with open(out_dir / "bundle_report.json", "w", encoding="utf-8") as fh:
                json.dump(report, fh, ensure_ascii=False, indent=2)
            props.log_path = str(out_dir)
            props.last_error = ""
            if obj_info.get("exported"):
                props.export_status = (
                    f"导出完成：版型资产包 → {out_dir}（版型 JSON + {obj_info['frame_count']} 帧 OBJ + 质检报告）"
                )
            else:
                props.export_status = (
                    f"导出完成：版型资产包 → {out_dir}（版型 JSON + 质检报告；OBJ 未导出：{obj_info.get('reason', '')}）"
                )
            self.report({"INFO"}, props.export_status)
        except Exception as exc:
            _report_error(self, props, exc)
            props.export_status = f"导出失败：{runtime.format_error(exc)}"
            return {"CANCELLED"}
        return {"FINISHED"}


def _resolve_export_dir(props) -> str:
    raw = str(getattr(props, "export_dir", "") or "").strip()
    if bpy.data.filepath:
        base_dir = bpy.path.abspath(raw) if raw else bpy.path.abspath("//csp_export")
    else:
        base_dir = (str(Path(runtime.default_log_dir()).parent / "csp_export")
                    if (not raw or raw.startswith("//")) else raw)
    return str(Path(base_dir))


def _safe_filename(name: str) -> str:
    cleaned = "".join(c if (c.isalnum() or c in "._-") else "_" for c in str(name))
    return cleaned or "ClothStudio"


def _compute_vertex_normals(verts, tris):
    nx = [0.0, 0.0, 0.0]
    normals = [[0.0, 0.0, 0.0] for _ in verts]
    for a, b, c in tris:
        if a >= len(verts) or b >= len(verts) or c >= len(verts):
            continue
        ax, ay, az = verts[a]; bx, by, bz = verts[b]; cx, cy, cz = verts[c]
        ux, uy, uz = bx - ax, by - ay, bz - az
        vx, vy, vz = cx - ax, cy - ay, cz - az
        fx, fy, fz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        for idx in (a, b, c):
            normals[idx][0] += fx; normals[idx][1] += fy; normals[idx][2] += fz
    out = []
    for x, y, z in normals:
        ln = math.sqrt(x * x + y * y + z * z)
        if ln <= 1e-12:
            out.append((0.0, 0.0, 1.0))
        else:
            out.append((x / ln, y / ln, z / ln))
    return out


def _write_obj_file(path, verts, tris, normals=None, object_name="ClothStudio"):
    lines = ["# Cloth Studio AI Pro OBJ export (Blender Z-up)\n", f"o {object_name}\n"]
    lines.extend(f"v {x:.9g} {y:.9g} {z:.9g}\n" for x, y, z in verts)
    if normals is not None:
        lines.extend(f"vn {x:.7g} {y:.7g} {z:.7g}\n" for x, y, z in normals)
    if normals is not None:
        lines.extend(f"f {a + 1}//{a + 1} {b + 1}//{b + 1} {c + 1}//{c + 1}\n" for a, b, c in tris)
    else:
        lines.extend(f"f {a + 1} {b + 1} {c + 1}\n" for a, b, c in tris)
    Path(path).write_text("".join(lines), encoding="utf-8")


def _current_mesh_geometry(context, obj, apply_modifiers: bool):
    mesh = None
    eval_obj = None
    try:
        if apply_modifiers:
            depsgraph = context.evaluated_depsgraph_get()
            eval_obj = obj.evaluated_get(depsgraph)
            mesh = eval_obj.to_mesh()
        else:
            mesh = obj.data
        mat = obj.matrix_world
        verts = []
        for v in mesh.vertices:
            co = mat @ v.co
            verts.append((float(co.x), float(co.y), float(co.z)))
        mesh.calc_loop_triangles()
        tris = [(int(lt.vertices[0]), int(lt.vertices[1]), int(lt.vertices[2]))
                for lt in mesh.loop_triangles]
        return verts, tris
    finally:
        if eval_obj is not None:
            try:
                eval_obj.to_mesh_clear()
            except Exception:
                pass


class CLOTHSTUDIO_OT_apply_material_preset(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.apply_material_preset"
    bl_label = "应用材质预设"
    bl_description = "把材质预设对应的真实密度/拉伸/弯曲/剪切/摩擦/厚度写入当前布料物理属性"
    preset: bpy.props.StringProperty(default="COTTON")

    def execute(self, context):
        props = _props(context)
        key = str(self.preset or "COTTON")
        preset = properties.MATERIAL_PRESETS.get(key)
        if preset is None:
            props.last_error = f"未知材质预设: {key}"
            self.report({"ERROR"}, props.last_error)
            return {"CANCELLED"}
        if properties.apply_material_preset(props, key):
            props.last_error = ""
            if key == "CUSTOM":
                self.report({"INFO"}, "材质已切换为自定义：保留当前物理参数，可继续手动微调")
            else:
                self.report({"INFO"}, f"已应用材质预设 {key}：密度 {props.density:.4g}，拉伸柔量 {props.stretch_compliance:.4g}")
            return {"FINISHED"}
        return {"CANCELLED"}


class CLOTHSTUDIO_OT_pin_create_group(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.pin_create_group"
    bl_label = "创建固定组"
    bl_description = "在布料对象上创建原生顶点组（默认 ClothStudio_Pin，上方 30%，权重 1.0）；已存在时不覆盖用户修改"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        props = _props(context)
        try:
            runtime.ensure_pin_groups_for_context(context, props, overwrite=False)
            props.last_error = ""
            self.report({"INFO"}, props.pin_status)
        except Exception as exc:
            _report_error(self, props, exc)
            return {"CANCELLED"}
        return {"FINISHED"}


class CLOTHSTUDIO_OT_pin_regenerate_group(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.pin_regenerate_group"
    bl_label = "重新生成固定组"
    bl_description = "按当前比例/强度重新计算几何上方区域并覆盖顶点组权重；若引擎会话存在会重新提交同步"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        props = _props(context)
        try:
            runtime.ensure_pin_groups_for_context(context, props, overwrite=True)
            runtime.sync_pin_group_if_active(context, props, preserve_running=True)
            props.last_error = ""
            self.report({"INFO"}, props.pin_status)
        except Exception as exc:
            _report_error(self, props, exc)
            return {"CANCELLED"}
        return {"FINISHED"}


class CLOTHSTUDIO_OT_pin_sync_weights(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.pin_sync_weights"
    bl_label = "同步权重到引擎"
    bl_description = "不修改顶点组权重，直接把当前顶点组权重重新提交给 XPBD 引擎"
    bl_options = {"REGISTER"}

    def execute(self, context):
        props = _props(context)
        try:
            runtime.ensure_pin_groups_for_context(context, props, overwrite=False)
            synced = runtime.sync_pin_group_if_active(context, props, preserve_running=True)
            props.last_error = ""
            if not synced and runtime.get_client() is None:
                props.pin_status = (
                    f"固定组 {props.pin_vertex_group} 当前未连接引擎；开始模拟/提交场景时读取最新权重"
                )
            self.report({"INFO"}, props.pin_status)
        except Exception as exc:
            _report_error(self, props, exc)
            return {"CANCELLED"}
        return {"FINISHED"}


class CLOTHSTUDIO_OT_edit_pin_region(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.edit_pin_region"
    bl_label = "编辑固定区域"
    bl_description = "进入/退出布料对象的 Weight Paint 模式编辑固定顶点组权重（退出后可用“同步权重到引擎”）"
    bl_options = {"REGISTER"}

    def execute(self, context):
        props = _props(context)
        try:
            if getattr(context, "mode", "OBJECT") != "OBJECT":
                bpy.ops.object.mode_set(mode="OBJECT")
                props.pin_status = (
                    f"已退出固定区域编辑；顶点组 {props.pin_vertex_group} 权重已保留，"
                    "可用“同步权重到引擎”立即同步"
                )
                props.last_error = ""
                self.report({"INFO"}, props.pin_status)
                return {"FINISHED"}
            objs = runtime.collect_cloth_objects(context, props)
            if not objs:
                raise EngineError("E_NO_CLOTH_OBJECT", "请先选择或创建布料对象", "在布料页创建测试布料或选择布料对象")
            obj = objs[0]
            try:
                if obj.hide_get():
                    obj.hide_set(False)
            except Exception:
                pass
            obs = list(context.view_layer.objects)
            for o in obs:
                try:
                    o.select_set(False)
                except Exception:
                    pass
            try:
                obj.select_set(True)
                context.view_layer.objects.active = obj
            except Exception:
                pass
            info = runtime.ensure_pin_vertex_group(obj, props, props.pin_vertex_group, overwrite=False)
            name = info.get("group", props.pin_vertex_group)
            vg = obj.vertex_groups.get(name)
            if vg is not None:
                try:
                    obj.vertex_groups.active_index = vg.index
                except Exception:
                    pass
            bpy.ops.object.mode_set(mode="WEIGHT_PAINT")
            props.pin_status = (
                f"正在 Weight Paint 编辑固定组 {name}（{info.get('pinned', 0)} 个顶点）："
                "绘制权重后点击“完成/退出编辑固定区域”，再点“同步权重到引擎”"
            )
            props.last_error = ""
            self.report({"INFO"}, props.pin_status)
        except Exception as exc:
            _report_error(self, props, exc)
            return {"CANCELLED"}
        return {"FINISHED"}


class CLOTHSTUDIO_OT_grab_exit(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.grab_exit"
    bl_label = "退出抓取"
    bl_description = "释放鼠标抓取并退出 Grab 模态模式（与右键/Esc 等效）"

    def execute(self, context):
        props = _props(context)
        released = CLOTHSTUDIO_OT_grab_cloth.request_exit(context)
        props.grab_active = False
        props.last_error = ""
        msg = "已退出 Grab 抓取模式" if released else "当前没有活动的 Grab 抓取"
        self.report({"INFO"}, msg)
        return {"FINISHED"}


class CLOTHSTUDIO_OT_coll_add_object(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.coll_coll_add_object"
    bl_label = "添加对象到碰撞集合"
    bl_description = "把原生对象选择器中的网格对象加入当前碰撞集合"

    def execute(self, context):
        props = _props(context)
        obj = getattr(props, "collision_object_pick", None)
        if obj is None or getattr(obj, "type", "") != "MESH":
            props.last_error = "请先在“添加碰撞对象”中选择一个网格对象"
            self.report({"ERROR"}, props.last_error)
            return {"CANCELLED"}
        try:
            cloth_objs = runtime.collect_cloth_objects(context, props)
            if any(obj is o or obj.name == o.name for o in cloth_objs):
                props.last_error = "不能把当前布料对象本身加入碰撞集合"
                self.report({"ERROR"}, props.last_error)
                return {"CANCELLED"}
            coll = _ensure_collision_collection(context, props)
            added = obj.name not in coll.objects
            if added:
                coll.objects.link(obj)
            props.last_error = ""
            self.report({"INFO"}, f"{'已添加' if added else '已存在'}：{obj.name} ∈ {coll.name}")
        except Exception as exc:
            _report_error(self, props, exc)
            return {"CANCELLED"}
        return {"FINISHED"}


class CLOTHSTUDIO_OT_coll_remove_object(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.coll_coll_remove_object"
    bl_label = "移除对象出碰撞集合"
    bl_description = "把原生对象选择器中的对象从当前碰撞集合移除（不删除对象）"

    def execute(self, context):
        props = _props(context)
        obj = getattr(props, "collision_object_pick", None)
        coll = getattr(props, "collision_collection", None)
        if obj is None:
            props.last_error = "请先选择一个对象"
            self.report({"ERROR"}, props.last_error)
            return {"CANCELLED"}
        if coll is None:
            self.report({"INFO"}, "尚未设置碰撞集合")
            return {"FINISHED"}
        removed = False
        try:
            if obj.name in coll.objects:
                coll.objects.unlink(obj)
                removed = True
            props.last_error = ""
            self.report({"INFO"}, f"{'已移除' if removed else '不在集合中'}：{obj.name} ∉ {coll.name}")
        except Exception as exc:
            _report_error(self, props, exc)
            return {"CANCELLED"}
        return {"FINISHED"}


class CLOTHSTUDIO_OT_cache_inspect(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.cache_inspect"
    bl_label = "刷新缓存信息"
    bl_description = "读取当前 .cspc 文件头/索引，更新缓存大小、帧数、起止帧"

    def execute(self, context):
        props = _props(context)
        info = runtime.update_cache_info_props(props)
        if info is None:
            props.cache_status = props.cache_info_text
            props.last_error = props.cache_info_text
            self.report({"ERROR"}, props.cache_info_text)
            return {"CANCELLED"}
        props.cache_status = f"缓存信息已刷新：{props.cache_info_text}"
        props.last_error = ""
        self.report({"INFO"}, props.cache_info_text)
        return {"FINISHED"}


class CLOTHSTUDIO_OT_export_cloth(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.export_cloth"
    bl_label = "导出 OBJ"
    bl_description = "按范围/动画/法线/修改器设置导出真实 OBJ 文件；动画 OBJ 序列读取已烘焙 .cspc 缓存"
    bl_options = {"REGISTER"}

    def execute(self, context):
        props = _props(context)
        try:
            fmt = str(getattr(props, "export_format", "OBJ"))
            if fmt == "BUNDLE":
                res = bpy.ops.cloth_studio_ai_pro.export_bundle()
                return {"FINISHED"} if "FINISHED" in res else {"CANCELLED"}
            if fmt != "OBJ":
                raise EngineError("E_EXPORT_FORMAT", f"不支持的导出格式: {fmt}", "选择 OBJ 网格或版型资产包")
            objs = runtime.collect_cloth_objects(context, props)
            if not objs:
                raise EngineError("E_NO_CLOTH_OBJECT", "没有可导出的布料对象", "在布料页创建或选择布料")
            out_dir = Path(_resolve_export_dir(props))
            out_dir.mkdir(parents=True, exist_ok=True)
            scope = str(getattr(props, "export_scope", "ALL"))
            animation = bool(getattr(props, "export_animation", True)) and scope != "CURRENT"
            want_normals = bool(getattr(props, "export_normals", True))
            if animation:
                cache_path = bpy.path.abspath(props.cache_path) if props.cache_path else ""
                if not cache_path or not os.path.isfile(cache_path):
                    raise EngineError(
                        "E_EXPORT_NO_CACHE",
                        "导出动画 OBJ 序列需要已烘焙的 .cspc 缓存",
                        "先在缓存页烘焙，或关闭“导出动画”只导出当前帧网格",
                    )
                reader = runtime.get_cache_reader(cache_path)
                scene_payload, pos_values, triangles, extra, config = runtime.build_scene_data(context, props)
                vertex_count = len(pos_values) // 3
                tri_count = len(triangles) // 3
                hdr = reader.header
                if (int(hdr.get("vertex_count", -1)) != vertex_count
                        or int(hdr.get("triangle_count", -1)) != tri_count):
                    raise EngineError(
                        "E_EXPORT_CACHE_MISMATCH",
                        "缓存拓扑与当前布料不一致（顶点/三角面数不同）",
                        "重新烘焙当前场景后再导出动画 OBJ",
                    )
                frames = [int(e.frame_index) for e in reader.index]
                if scope == "RANGE":
                    lo = min(int(props.export_frame_start), int(props.export_frame_end))
                    hi = max(int(props.export_frame_start), int(props.export_frame_end))
                    frames = [f for f in frames if lo <= f <= hi]
                elif scope == "ALL":
                    pass
                if not frames:
                    raise EngineError(
                        "E_EXPORT_EMPTY_RANGE",
                        "所选导出范围内没有缓存帧",
                        "调整起止帧或选择“全部”范围",
                    )
                tris = [(int(triangles[i]), int(triangles[i + 1]), int(triangles[i + 2]))
                        for i in range(0, len(triangles), 3)]
                written = []
                for fr in frames:
                    arr, _sim_t = reader.read_frame(fr)
                    if len(arr) != vertex_count * 3:
                        raise EngineError("E_CACHE_INVALID", f"缓存帧 {fr} 顶点数与场景不一致")
                    verts = [(float(arr[i * 3]), float(-arr[i * 3 + 2]), float(arr[i * 3 + 1]))
                             for i in range(vertex_count)]
                    normals = _compute_vertex_normals(verts, tris) if want_normals else None
                    fpath = out_dir / f"frame_{fr:04d}.obj"
                    _write_obj_file(fpath, verts, tris, normals, f"ClothStudio_frame_{fr}")
                    written.append(str(fpath))
                props.export_status = (
                    f"导出完成：OBJ 序列 {len(written)} 帧（{frames[0]}–{frames[-1]}）→ {out_dir}"
                )
                self.report({"INFO"}, props.export_status)
            else:
                written = []
                for obj in objs:
                    verts, tris = _current_mesh_geometry(
                        context, obj, bool(getattr(props, "export_apply_modifiers", True)))
                    if not tris:
                        raise EngineError("E_EXPORT_EMPTY_MESH", f"布料对象 {obj.name} 没有可导出的三角面")
                    normals = _compute_vertex_normals(verts, tris) if want_normals else None
                    fpath = out_dir / f"{_safe_filename(obj.name)}.obj"
                    _write_obj_file(fpath, verts, tris, normals, _safe_filename(obj.name))
                    written.append(str(fpath))
                props.export_status = (
                    f"导出完成：当前帧 OBJ {len(written)} 个文件（Blender 帧 {context.scene.frame_current}）→ {out_dir}"
                )
                self.report({"INFO"}, props.export_status)
            props.last_error = ""
            props.last_error_detail = ""
            return {"FINISHED"}
        except Exception as exc:
            _report_error(self, props, exc)
            props.export_status = f"导出失败：{runtime.format_error(exc)}"
            return {"CANCELLED"}


class CLOTHSTUDIO_OT_export_open_dir(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.export_open_dir"
    bl_label = "打开导出目录"
    bl_description = "在系统文件管理器中打开当前导出目录"

    def execute(self, context):
        props = _props(context)
        try:
            out_dir = Path(_resolve_export_dir(props))
            out_dir.mkdir(parents=True, exist_ok=True)
            _open_path_external(str(out_dir))
            props.export_status = f"已打开导出目录：{out_dir}"
            self.report({"INFO"}, props.export_status)
        except Exception as exc:
            props.last_error = str(exc)
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


def _open_path_external(path: str) -> None:
    if not path or not os.path.exists(path):
        raise FileNotFoundError(f"路径不存在: {path}")
    if sys.platform.startswith("win"):
        os.startfile(path)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        import subprocess
        subprocess.Popen(["open", path])
    else:
        import subprocess
        subprocess.Popen(["xdg-open", path])


class CLOTHSTUDIO_OT_open_log(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.open_log"
    bl_label = "查看日志"
    bl_description = "打开当前引擎/诊断日志文件；若已导出诊断 JSON 则优先打开它"

    def execute(self, context):
        props = _props(context)
        client = runtime.get_client()
        candidates = []
        lp = str(getattr(props, "log_path", "") or "")
        if lp and os.path.isfile(lp):
            candidates.append(lp)
        dirs = []
        for d in (getattr(client, "log_dir", None), runtime.default_log_dir(), lp if os.path.isdir(lp) else None):
            if d and os.path.isdir(d) and d not in dirs:
                dirs.append(d)
        for d in dirs:
            try:
                files = [os.path.join(d, f) for f in os.listdir(d)
                         if (f.endswith(".log") or f.endswith(".txt") or f.endswith(".json")) and os.path.isfile(os.path.join(d, f))]
                files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
                if files:
                    candidates.append(files[0])
            except Exception:
                continue
        if not candidates:
            props.diag_run_status = "未找到日志文件：请先运行模拟或导出诊断报告"
            self.report({"WARNING"}, props.diag_run_status)
            return {"CANCELLED"}
        path = candidates[0]
        try:
            _open_path_external(path)
            props.diag_run_status = f"已打开日志文件：{path}"
            props.log_path = path
            self.report({"INFO"}, props.diag_run_status)
        except Exception as exc:
            props.diag_run_status = f"打开日志失败：{exc}（路径：{path}）"
            self.report({"WARNING"}, props.diag_run_status)
            return {"CANCELLED"}
        return {"FINISHED"}


class CLOTHSTUDIO_OT_run_diagnostics(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.run_diagnostics"
    bl_label = "运行诊断"
    bl_description = "检查真实引擎连接、布料/固定顶点组、缓存文件、导出目录与遥测采样并生成诊断结果"

    def execute(self, context):
        props = _props(context)
        checks = []
        try:
            client = runtime.get_client()
            connected = bool(client is not None and getattr(client, "connected", False))
            checks.append(("引擎连接", connected, props.state_text if connected else "未连接引擎"))
            if connected:
                diag = runtime.engine_diag_info(props)
                checks.append(("计算后端", True, f"{diag['backend_chip']} / 协议 {diag['protocol']}"))
            objs = runtime.collect_cloth_objects(context, props)
            checks.append(("布料对象", bool(objs), f"{len(objs)} 件：" + ", ".join(o.name for o in objs[:4]) if objs else "无"))
            if objs:
                name = str(props.pin_vertex_group or "ClothStudio_Pin")
                details = []
                total_pinned = 0
                for obj in objs:
                    idx, w = runtime.read_pin_vertex_group(obj, name)
                    total_pinned += len(idx)
                    details.append(f"{obj.name}:{len(idx)}点/{len(obj.data.vertices)}顶点")
                checks.append(("固定顶点组", total_pinned > 0, f"{name} -> " + "；".join(details)))
            cache_path = bpy.path.abspath(props.cache_path) if props.cache_path else ""
            if cache_path and os.path.isfile(cache_path):
                info = runtime.update_cache_info_props(props)
                checks.append(("缓存文件", info is not None, props.cache_info_text))
            else:
                checks.append(("缓存文件", True, "尚未烘焙或路径为空（不影响实时模拟）"))
            out_dir = Path(_resolve_export_dir(props))
            parent = out_dir if out_dir.exists() else out_dir.parent
            checks.append(("导出目录", parent.exists() or os.access(str(parent if parent.exists() else Path.cwd()), os.W_OK),
                           f"{out_dir}（{'已存在' if out_dir.exists() else '首次导出时创建'}）"))
            samples = runtime.perf_series(str(getattr(props, "diag_time_window", "10S")), "step_ms")
            checks.append(("性能遥测", bool(samples.get("ready")),
                           f"{samples.get('sample_count', 0)} 个样本 / 窗口 {getattr(props, 'diag_time_window', '10S')}"))
            errors = []
            if getattr(props, "last_error", ""):
                errors.append(f"最近错误：{props.last_error}")
            if getattr(props, "last_warning", ""):
                errors.append(f"警告：{props.last_warning}")
            checks.append(("错误日志", not errors, "；".join(errors) if errors else "无错误/警告"))
            passed = sum(1 for _n, ok, _d in checks if ok)
            lines = [f"{'通过' if ok else '注意'} | {name}: {detail}" for name, ok, detail in checks]
            props.diag_run_report = "\n".join(lines)
            props.diag_run_status = (
                f"诊断完成 {time.strftime('%H:%M:%S')}：{passed}/{len(checks)} 项通过"
            )
            self.report({"INFO"}, props.diag_run_status)
        except Exception as exc:
            props.diag_run_status = f"诊断执行失败：{runtime.format_error(exc)}"
            self.report({"ERROR"}, props.diag_run_status)
            return {"CANCELLED"}
        return {"FINISHED"}


class CLOTHSTUDIO_OT_reset_stats(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.reset_stats"
    bl_label = "重置统计"
    bl_description = "清零本地性能统计与曲线历史（不关闭引擎；若引擎继续运行会重新采集真实数据）"

    def execute(self, context):
        props = _props(context)
        for name, default in (
            ("perf_fps", 0.0), ("perf_step_ms", 0.0), ("perf_collisions", 0),
            ("perf_self_collisions", 0), ("perf_frame", 0), ("perf_sparkline", ""),
            ("diag_stretch_max", 1.0), ("diag_stretch_min", 1.0), ("diag_stretch_mean", 1.0),
            ("diag_seam_max", 0.0), ("diag_seam_mean", 0.0), ("diag_seam_count", 0),
            ("diag_shear_count", 0), ("diag_stretch_count", 0),
            ("diag_stable", True), ("diag_status", "尚未运行模拟"),
        ):
            try:
                setattr(props, name, default)
            except Exception:
                pass
        runtime.reset_perf_runtime()
        props.diag_run_report = "已重置本地性能统计与 1 秒/10 秒/1 分钟曲线历史（引擎继续运行）"
        props.diag_run_status = f"统计已重置 {time.strftime('%H:%M:%S')}"
        props.last_error = ""
        self.report({"INFO"}, props.diag_run_status)
        return {"FINISHED"}


CLASSES = (
    CLOTHSTUDIO_OT_create_test_cloth,
    CLOTHSTUDIO_OT_focus_cloth,
    CLOTHSTUDIO_OT_engine_connect,
    CLOTHSTUDIO_OT_engine_disconnect,
    CLOTHSTUDIO_OT_prepare_scene,
    CLOTHSTUDIO_OT_quick_start,
    CLOTHSTUDIO_OT_toggle_pins,
    CLOTHSTUDIO_OT_pause,
    CLOTHSTUDIO_OT_resume,
    CLOTHSTUDIO_OT_step,
    CLOTHSTUDIO_OT_stop,
    CLOTHSTUDIO_OT_reset,
    CLOTHSTUDIO_OT_bake,
    CLOTHSTUDIO_OT_apply_cache_frame,
    CLOTHSTUDIO_OT_verify_cache,
    CLOTHSTUDIO_OT_clear_cache,
    CLOTHSTUDIO_OT_create_cloth_collection,
    CLOTHSTUDIO_OT_add_selected_to_cloth_collection,
    CLOTHSTUDIO_OT_remove_selected_from_cloth_collection,
    CLOTHSTUDIO_OT_create_collision_collection,
    CLOTHSTUDIO_OT_add_selected_to_collision_collection,
    CLOTHSTUDIO_OT_remove_selected_from_collision_collection,
    CLOTHSTUDIO_OT_grab_cloth,
    CLOTHSTUDIO_OT_inverse_fit,
    CLOTHSTUDIO_OT_auto_seams,
    CLOTHSTUDIO_OT_clear_seams,
    CLOTHSTUDIO_OT_export_bundle,
    CLOTHSTUDIO_OT_export_cloth,
    CLOTHSTUDIO_OT_export_open_dir,
    CLOTHSTUDIO_OT_apply_material_preset,
    CLOTHSTUDIO_OT_pin_create_group,
    CLOTHSTUDIO_OT_pin_regenerate_group,
    CLOTHSTUDIO_OT_pin_sync_weights,
    CLOTHSTUDIO_OT_edit_pin_region,
    CLOTHSTUDIO_OT_grab_exit,
    CLOTHSTUDIO_OT_coll_add_object,
    CLOTHSTUDIO_OT_coll_remove_object,
    CLOTHSTUDIO_OT_cache_inspect,
    CLOTHSTUDIO_OT_open_log,
    CLOTHSTUDIO_OT_run_diagnostics,
    CLOTHSTUDIO_OT_reset_stats,
    CLOTHSTUDIO_OT_export_diagnostics,
)
