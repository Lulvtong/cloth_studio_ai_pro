"""Blender operators for Cloth Studio AI Pro."""
from __future__ import annotations

import json
import math
import os
import time
import traceback
from pathlib import Path

import bpy
from mathutils import Vector

from .. import runtime
from ..bridge import EngineError
from ..cache import CspcError
from ..properties import MATERIAL_PRESETS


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
        pin_indices = list(range(nx))  # back edge (j == 0)
        obj["csp_pin_indices"] = ",".join(str(i) for i in pin_indices)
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
        props.scene_info = f"已创建 {nx}×{ny} 网格（{len(verts)} 顶点），后缘固定 {nx} 点"
        props.last_error = ""
        self.report({"INFO"}, props.scene_info)
        return {"FINISHED"}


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
    bl_description = "切换布料是否固定在空中。解除后不固定任何顶点，布料自由下落；运行中切换会自动重新提交场景并继续模拟"

    def execute(self, context):
        props = _props(context)
        old = bool(props.enable_pins)
        props.enable_pins = not old
        client = runtime.get_client()
        obj = props.cloth_object
        if client is not None and client.connected and obj is not None and obj.type == "MESH":
            try:
                props.use_cache_playback = False
                runtime.prepare_scene(context, props, client)
                client.start()
                _apply_state_text(props, client)
                props.last_error = ""
                self.report({"INFO"}, "已解除固定并重新开始模拟（布料可自由下落）" if not props.enable_pins else "已恢复固定并重新开始模拟")
            except Exception as exc:
                props.enable_pins = old
                _report_error(self, props, exc)
                return {"CANCELLED"}
        else:
            self.report(
                {"INFO"},
                "已恢复固定点；点击“一键准备并开始”生效" if props.enable_pins
                else "已关闭固定点（不再固定在空中）；点击“一键准备并开始”生效",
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
            if client.state in ("RUNNING", "PAUSED", "BAKING"):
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
    bl_description = "从初始帧烘焙到结束帧，写入带 CRC 校验和完成标记的 .cspc 文件（B7）"

    def execute(self, context):
        props = _props(context)
        scene = context.scene
        try:
            client = runtime.ensure_client(context, props)
            if client.state in ("CONNECTED", "SCENE_READY", "DISCONNECTED") or not client.scene_id:
                runtime.prepare_scene(context, props, client)
            elif client.state in ("RUNNING", "PAUSED", "BAKING"):
                # Stop any live run or an in-progress bake before starting a fresh bake.
                client.stop()
            props.use_cache_playback = False
            cache_path = bpy.path.abspath(props.cache_path) if props.cache_path else runtime.default_cache_path(scene)
            cache_path = str(Path(cache_path))
            frame_start = int(scene.frame_start)
            frame_end = max(frame_start, int(props.frame_end_bake))
            frames = frame_end - frame_start + 1
            props.progress_text = f"烘焙中 0/{frames}…"
            fps = int(round(float(scene.render.fps) / max(1e-6, float(scene.render.fps_base))))
            resp = client.bake(
                cache_path,
                frame_start,
                frame_end,
                overwrite=True,
                reset=True,
                fps_num=max(1, fps),
                fps_den=1,
                timeout=max(60.0, frames * 0.2),
            )
            props.cache_path = cache_path
            props.use_cache_playback = True
            props.cache_status = (
                f"烘焙完成: {resp.get('frame_count')} 帧, {resp.get('file_bytes')} 字节"
                f" | 版本 {resp.get('engine_version')} / cspc v{resp.get('cache_version')}"
            )
            props.progress_text = f"烘焙完成 {resp.get('frame_count')}/{resp.get('frame_count')} 帧"
            props.last_error = ""
            _apply_state_text(props, client)
            self.report({"INFO"}, props.cache_status)
        except Exception as exc:
            _report_error(self, props, exc)
            props.progress_text = ""
            return {"CANCELLED"}
        return {"FINISHED"}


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
            exc = EngineError("E_CACHE_IO", "尚未指定缓存文件路径", "先烘焙生成缓存，或在缓存面板选择已有 .cspc 文件")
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
                self.report({"INFO"}, f"资产包已导出: {out_dir}（版型 JSON + {obj_info['frame_count']} 帧 OBJ + 质检报告）")
            else:
                self.report({"INFO"}, f"资产包已导出: {out_dir}（版型 JSON + 质检报告；OBJ 未导出：{obj_info.get('reason', '')}）")
        except Exception as exc:
            _report_error(self, props, exc)
            return {"CANCELLED"}
        return {"FINISHED"}


CLASSES = (
    CLOTHSTUDIO_OT_create_test_cloth,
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
    CLOTHSTUDIO_OT_export_diagnostics,
)
