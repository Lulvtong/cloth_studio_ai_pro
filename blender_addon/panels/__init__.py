"""Blender sidebar panels for Cloth Studio AI Pro (3D Viewport > Sidebar).

UI layout conventions:
- top-level panels follow the 1-6 workflow order (Engine -> Cloth -> Simulation
  -> Collision -> Cache/Export -> Diagnostics);
- Simulation keeps only everyday controls; advanced parameter groups are
  collapsible child panels (closed by default) so the sidebar stays short;
- numeric properties use Blender's property-split layout for clean alignment,
  and explanatory text is wrapped by display width (CJK glyphs count as 2) and
  kept short on purpose.
"""
from __future__ import annotations

import unicodedata

import bpy

CATEGORY = "Cloth Studio AI Pro"


def _char_width(ch: str) -> int:
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def _wrap_text(text: str, width: int = 50) -> list[str]:
    lines: list[str] = []
    cur = ""
    cur_w = 0
    for ch in str(text):
        if ch == "\n":
            lines.append(cur)
            cur = ""
            cur_w = 0
            continue
        cw = _char_width(ch)
        if cur and cur_w + cw > width:
            lines.append(cur)
            cur = ch
            cur_w = cw
        else:
            cur += ch
            cur_w += cw
    if cur or not lines:
        lines.append(cur)
    return lines


def _wrap(layout, text: str, width: int = 50, icon: str | None = None):
    if not text:
        return None
    col = layout.column(align=True)
    for i, line in enumerate(_wrap_text(text, width)):
        if icon and i == 0:
            col.label(text=line, icon=icon)
        else:
            col.label(text=line)
    return col


def _settings_col(layout):
    """Aligned label/value column for numeric and enum properties."""
    col = layout.column(align=True)
    col.use_property_split = True
    col.use_property_decorate = False
    return col


def _primary_row(layout, scale: float = 1.25):
    row = layout.row(align=True)
    row.scale_y = scale
    return row


class _BasePanel:
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = CATEGORY

    @staticmethod
    def _props(context):
        return context.scene.cloth_studio


class CLOTHSTUDIO_PT_engine(_BasePanel, bpy.types.Panel):
    bl_idname = "CLOTHSTUDIO_PT_engine"
    bl_label = "1 · Engine 引擎"
    bl_order = 10

    def draw(self, context):
        layout = self.layout
        props = self._props(context)
        col = _settings_col(layout)
        col.prop(props, "engine_path")
        col.prop(props, "backend")

        row = _primary_row(layout, 1.15)
        row.operator("cloth_studio_ai_pro.engine_connect", icon="PLAY")
        row.operator("cloth_studio_ai_pro.engine_disconnect", icon="PAUSE")

        box = layout.box()
        box.label(text=f"状态：{props.state_text}", icon="INFO")
        if props.engine_info:
            _wrap(box, props.engine_info)


class CLOTHSTUDIO_PT_setup(_BasePanel, bpy.types.Panel):
    bl_idname = "CLOTHSTUDIO_PT_setup"
    bl_label = "2 · Cloth 布料与场景"
    bl_order = 20

    def draw(self, context):
        layout = self.layout
        props = self._props(context)

        # Primary workflow: create/choose cloth, then start; reset stays nearby.
        box = layout.box()
        box.label(text="快速开始", icon="PLAY")
        box.operator("cloth_studio_ai_pro.create_test_cloth", icon="MESH_GRID")
        row = _primary_row(box, 1.35)
        row.operator("cloth_studio_ai_pro.quick_start", icon="PLAY")
        row = _primary_row(box, 1.05)
        row.operator("cloth_studio_ai_pro.reset", text="恢复初始状态（最开始的样子）", icon="LOOP_BACK")
        _wrap(box, "先创建或选择布料，再点一键准备并开始（提交场景并模拟）；恢复初始状态：停止并回到最初形状。")

        box = layout.box()
        box.label(text="布料对象与集合", icon="MESH_GRID")
        col = _settings_col(box)
        col.prop(props, "cloth_object")
        col.prop(props, "cloth_collection")
        row = box.row(align=True)
        row.operator("cloth_studio_ai_pro.cloth_coll_create", text="新建集合", icon="ADD")
        row.operator("cloth_studio_ai_pro.cloth_coll_add", text="加入选中", icon="ADD")
        row.operator("cloth_studio_ai_pro.cloth_coll_remove", text="移出选中", icon="REMOVE")
        from .. import runtime
        _wrap(box, runtime.cloth_collection_summary(props))

        box = layout.box()
        box.label(text="测试布料参数（新建时生效）")
        col = _settings_col(box)
        col.prop(props, "grid_nx")
        col.prop(props, "grid_ny")
        col.prop(props, "cloth_size")
        col.prop(props, "cloth_height")
        col.prop(props, "render_color")

        box = layout.box()
        box.label(text="场景同步", icon="EXPORT")
        box.operator("cloth_studio_ai_pro.prepare_scene", icon="EXPORT")
        if props.scene_info:
            _wrap(box, props.scene_info)


class CLOTHSTUDIO_PT_simulation(_BasePanel, bpy.types.Panel):
    bl_idname = "CLOTHSTUDIO_PT_simulation"
    bl_label = "3 · Simulation 模拟"
    bl_order = 30

    def draw(self, context):
        layout = self.layout
        props = self._props(context)

        box = layout.box()
        box.label(text="模拟控制", icon="INFO")
        if props.stats_text:
            _wrap(box, props.stats_text)
        row = _primary_row(box, 1.2)
        row.operator("cloth_studio_ai_pro.pause", icon="PAUSE")
        row.operator("cloth_studio_ai_pro.resume", icon="PLAY")
        row.operator("cloth_studio_ai_pro.step", icon="FRAME_NEXT")
        row = box.row(align=True)
        row.operator("cloth_studio_ai_pro.stop", icon="CANCEL")
        row.operator("cloth_studio_ai_pro.reset", text="恢复初始", icon="LOOP_BACK")

        box = layout.box()
        box.label(text="鼠标抓取（MD 抓取模式）", icon="HAND")
        if getattr(props, "grab_active", False):
            _wrap(box, "● 抓取中：左键按住布料拖动，松开可继续抓取；右键或 Esc 退出。", icon="HAND")
            _wrap(box, "中键旋转 · Shift+中键平移 · 滚轮缩放照常可用。")
        else:
            row = _primary_row(box, 1.15)
            row.operator("cloth_studio_ai_pro.grab_cloth", text="进入鼠标抓取模式", icon="HAND")
            _wrap(box, "左键拖动布料任意位置；中键旋转、Shift+中键平移、滚轮缩放；右键或 Esc 退出。")
        col = _settings_col(box)
        col.prop(props, "grab_radius")

        box = layout.box()
        box.label(text="固定（Pin）", icon="PINNED")
        row = box.row(align=True)
        row.operator(
            "cloth_studio_ai_pro.toggle_pins",
            text="解除固定（自由下落）" if props.enable_pins else "恢复固定（Pin）",
            icon="PINNED",
        )
        _wrap(box, "当前：已固定在空中" if props.enable_pins else "当前：未固定，布料自由下落")


class CLOTHSTUDIO_PT_sim_physics(_BasePanel, bpy.types.Panel):
    bl_idname = "CLOTHSTUDIO_PT_sim_physics"
    bl_label = "Physics 物理参数"
    bl_parent_id = "CLOTHSTUDIO_PT_simulation"
    bl_order = 10
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        props = self._props(context)
        col = _settings_col(layout)
        col.prop(props, "dt")
        col.prop(props, "substeps")
        col.prop(props, "iterations")
        col.prop(props, "damping")
        col.prop(props, "gravity_z")
        col.prop(props, "preview_every")
        col.prop(props, "realtime_priority")
        _wrap(layout, "实时优先：帧率不足时自动降低内部精度保持跟手，性能足够后恢复；需要严格按上方参数逐帧计算时请关闭。")


class CLOTHSTUDIO_PT_sim_material(_BasePanel, bpy.types.Panel):
    bl_idname = "CLOTHSTUDIO_PT_sim_material"
    bl_label = "Material 材质预设"
    bl_parent_id = "CLOTHSTUDIO_PT_simulation"
    bl_order = 20
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        props = self._props(context)
        col = _settings_col(layout)
        col.prop(props, "material_preset")
        col.prop(props, "density")
        col.prop(props, "stretch_compliance")
        col.prop(props, "bend_compliance")
        col.prop(props, "shear_compliance")
        col.prop(props, "friction")
        col.prop(props, "thickness")
        col.prop(props, "anisotropic")
        if props.anisotropic:
            col.prop(props, "warp_axis")
            col.prop(props, "warp_compliance")
            col.prop(props, "weft_compliance")
            _wrap(layout, "各向异性为原型：按边长方向与经向轴夹角混合经/纬柔量。")
        _wrap(layout, "预设为工程估算起步值（非厂商实测），请按真实面料校准；四边形面自动生成对角剪切约束。")


class CLOTHSTUDIO_PT_sim_seams(_BasePanel, bpy.types.Panel):
    bl_idname = "CLOTHSTUDIO_PT_sim_seams"
    bl_label = "Seams 缝线"
    bl_parent_id = "CLOTHSTUDIO_PT_simulation"
    bl_order = 30
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        props = self._props(context)
        col = _settings_col(layout)
        col.prop(props, "seam_object_a")
        col.prop(props, "seam_object_b")
        col.prop(props, "seam_max_distance")
        col.prop(props, "seam_compliance")
        row = layout.row(align=True)
        row.operator("cloth_studio_ai_pro.auto_seams", text="自动生成缝线", icon="LINKED")
        row.operator("cloth_studio_ai_pro.clear_seams", text="清除", icon="UNLINKED")
        if getattr(props, "seam_status", ""):
            _wrap(layout, props.seam_status, icon="INFO")
        _wrap(layout, "A、B 两块布料都要加入布料集合；自动按开放边界最近配对生成缝线（距离 ≤ 配对最大距离）。修改后需重新“一键准备并开始”。")


class CLOTHSTUDIO_PT_sim_inverse(_BasePanel, bpy.types.Panel):
    bl_idname = "CLOTHSTUDIO_PT_sim_inverse"
    bl_label = "Inverse 逆向拟合"
    bl_parent_id = "CLOTHSTUDIO_PT_simulation"
    bl_order = 40
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        props = self._props(context)
        col = _settings_col(layout)
        col.prop(props, "inverse_target")
        col.prop(props, "inverse_iterations")
        col.prop(props, "inverse_steps")
        col.prop(props, "inverse_learning_rate")
        row = _primary_row(layout, 1.1)
        row.operator("cloth_studio_ai_pro.inverse_fit", text="逆向拟合目标形状", icon="MOD_MIRROR")
        if getattr(props, "inverse_status", ""):
            _wrap(layout, props.inverse_status, icon="INFO")
        _wrap(layout, "目标物体需与布料顶点顺序一致。每轮先正向模拟，再按顶点误差修正静置形状并自动收敛；完成后点一键开始查看效果。")


class CLOTHSTUDIO_PT_sim_quality(_BasePanel, bpy.types.Panel):
    bl_idname = "CLOTHSTUDIO_PT_sim_quality"
    bl_label = "Quality 质量诊断"
    bl_parent_id = "CLOTHSTUDIO_PT_simulation"
    bl_order = 50

    def draw(self, context):
        layout = self.layout
        props = self._props(context)
        col = layout.column(align=True)
        col.label(text=f"拉伸：最大 {props.diag_stretch_max:.2f}  最小 {props.diag_stretch_min:.2f}  平均 {props.diag_stretch_mean:.2f}")
        col.label(text=f"缝线误差：最大 {props.diag_seam_max * 1000:.2f} mm  平均 {props.diag_seam_mean * 1000:.2f} mm")
        col.label(text=f"约束数：拉伸边 {props.diag_stretch_count}  剪切 {props.diag_shear_count}  缝线 {props.diag_seam_count}")
        col.label(text=f"穿透深度：碰撞 {props.diag_collision_depth * 1000:.2f} mm  自碰撞 {props.diag_self_depth * 1000:.2f} mm")
        status = props.diag_status or ""
        if status.startswith("正常"):
            icon = "CHECKMARK"
        elif status and not status.startswith("尚未"):
            icon = "ERROR"
        else:
            icon = "INFO"
        _wrap(layout, status, icon=icon)


class CLOTHSTUDIO_PT_collision(_BasePanel, bpy.types.Panel):
    bl_idname = "CLOTHSTUDIO_PT_collision"
    bl_label = "4 · Collision 碰撞"
    bl_order = 40

    def draw(self, context):
        layout = self.layout
        props = self._props(context)

        box = layout.box()
        box.label(text="碰撞求解", icon="INFO")
        col = _settings_col(box)
        col.prop(props, "self_collision")
        if props.self_collision:
            col.prop(props, "self_collision_thickness")
        col.prop(props, "collision_thickness")
        col.prop(props, "collision_iterations")

        box = layout.box()
        box.label(text="碰撞集合（集合内网格均为碰撞体）", icon="ADD")
        col = _settings_col(box)
        col.prop(props, "collision_collection")
        row = box.row(align=True)
        row.operator("cloth_studio_ai_pro.coll_coll_create", text="新建集合", icon="ADD")
        row.operator("cloth_studio_ai_pro.coll_coll_add", text="加入选中", icon="ADD")
        row.operator("cloth_studio_ai_pro.coll_coll_remove", text="移出选中", icon="REMOVE")
        _wrap(box, _collision_summary(props))

        box = layout.box()
        box.label(text="基础碰撞体", icon="MESH_UVSPHERE")
        col = _settings_col(box)
        col.prop(props, "add_ground")
        if props.add_ground:
            col.prop(props, "ground_z")
        col.prop(props, "add_sphere")
        if props.add_sphere:
            col.prop(props, "sphere_radius")
            col.prop(props, "sphere_center_x")
            col.prop(props, "sphere_center_y")
            col.prop(props, "sphere_center_z")


class CLOTHSTUDIO_PT_cache(_BasePanel, bpy.types.Panel):
    bl_idname = "CLOTHSTUDIO_PT_cache"
    bl_label = "5 · Cache 缓存与导出"
    bl_order = 50

    def draw(self, context):
        layout = self.layout
        props = self._props(context)
        scene = context.scene

        box = layout.box()
        box.label(text="缓存 / 烘焙", icon="REC")
        col = _settings_col(box)
        col.prop(props, "cache_path")
        frame_row = box.row(align=True)
        frame_row.use_property_split = False
        frame_row.label(text=f"起始帧：{scene.frame_start}", icon="TIME")
        col = _settings_col(box)
        col.prop(props, "frame_end_bake")
        row = _primary_row(box, 1.15)
        row.operator("cloth_studio_ai_pro.bake", icon="REC")
        col = _settings_col(box)
        col.prop(props, "use_cache_playback")
        row = box.row(align=True)
        row.operator("cloth_studio_ai_pro.apply_cache_frame", icon="FILE_REFRESH")
        row.operator("cloth_studio_ai_pro.clear_cache", icon="TRASH")
        verify_row = box.row(align=True)
        verify_row.enabled = not bool(getattr(props, "cache_busy", False))
        verify_row.operator("cloth_studio_ai_pro.verify_cache", text="校验缓存", icon="CHECKMARK")
        _wrap(box, "校验缓存：逐帧核对帧号、大小与 CRC，只读不删文件；缓存很大时可能短暂停顿。")
        if props.progress_text:
            _wrap(box, props.progress_text, icon="INFO")
        if props.cache_status:
            _wrap(box, props.cache_status)

        box = layout.box()
        box.label(text="资产导出", icon="EXPORT")
        col = _settings_col(box)
        col.prop(props, "export_dir")
        col.prop(props, "export_max_frames")
        row = _primary_row(box, 1.1)
        row.operator("cloth_studio_ai_pro.export_bundle", icon="EXPORT")
        _wrap(box, "导出 pattern.json（可编辑版型、缝线、剪切、固定点、面料参数与质检报告）；有烘焙缓存时同时写出 obj_sequence/frame_*.obj。")


class CLOTHSTUDIO_PT_diagnostics(_BasePanel, bpy.types.Panel):
    bl_idname = "CLOTHSTUDIO_PT_diagnostics"
    bl_label = "6 · Diagnostics 诊断"
    bl_order = 60

    def draw(self, context):
        layout = self.layout
        props = self._props(context)
        box = layout.box()
        has_error = bool(props.last_error)
        box.label(text="最近错误 / 提示", icon="ERROR" if has_error else "INFO")
        if has_error:
            _wrap(box, props.last_error)
        else:
            box.label(text="无")
        if props.last_warning:
            warn_box = layout.box()
            warn_box.label(text="最近告警", icon="INFO")
            _wrap(warn_box, props.last_warning)
        box = layout.box()
        box.label(text="引擎内存（进程 RSS，不含 Blender）", icon="INFO")
        rss = float(props.diag_engine_rss_mb)
        peak = float(props.diag_engine_peak_mb)
        if rss > 0.0:
            if peak > 0.0:
                _wrap(box, f"引擎内存：当前 {rss:.1f} MB / 峰值 {peak:.1f} MB（进程 RSS，不含 Blender）")
            else:
                _wrap(box, f"引擎内存：当前 {rss:.1f} MB / 峰值 未知（进程 RSS，不含 Blender）")
        else:
            _wrap(box, "引擎内存：未知（旧引擎未提供，或进程内存读取失败）")
        box = layout.box()
        box.label(text="日志路径", icon="TEXT")
        if props.log_path:
            _wrap(box, props.log_path)
        else:
            _wrap(box, "连接引擎后在此显示日志/诊断路径。")
        layout.operator("cloth_studio_ai_pro.export_diagnostics", icon="TEXT")
        _wrap(layout, "实时预览由 Blender 主线程定时器更新网格；EEVEE/Cycles 渲染读取已烘焙的 .cspc 缓存，不依赖引擎在线。")


def _collision_summary(props) -> str:
    from .. import runtime
    return runtime.collision_collection_summary(props)


CLASSES = (
    CLOTHSTUDIO_PT_engine,
    CLOTHSTUDIO_PT_setup,
    CLOTHSTUDIO_PT_simulation,
    CLOTHSTUDIO_PT_sim_physics,
    CLOTHSTUDIO_PT_sim_material,
    CLOTHSTUDIO_PT_sim_seams,
    CLOTHSTUDIO_PT_sim_inverse,
    CLOTHSTUDIO_PT_sim_quality,
    CLOTHSTUDIO_PT_collision,
    CLOTHSTUDIO_PT_cache,
    CLOTHSTUDIO_PT_diagnostics,
)
