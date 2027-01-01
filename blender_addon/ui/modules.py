"""Six real functional pages for Cloth Studio AI Pro v0.11.0.

Every widget in this file is bound to an existing PropertyGroup field, a
native Blender selector, or an Operator that performs a real action.  Nothing
uses static bitmap mockups, fixed timers, invented hardware or dummy controls.
Blender's add-on UI API has no custom 2-D canvas; the Diagnostics curves are
therefore rendered from real timestamped engine samples as native Unicode
block profiles plus sampled min/avg/max/current values (1 s / 10 s / 1 min).
"""
from __future__ import annotations

import json

from .. import runtime
from . import design

MATERIAL_LABELS = {
    "COTTON": "棉布", "SILK": "丝绸", "DENIM": "牛仔布", "LEATHER": "皮革",
    "WOOL": "羊毛", "KNIT": "针织", "SYNTHETIC": "合成纤维",
    "CHIFFON": "雪纺", "CANVAS": "帆布", "NYLON": "尼龙", "CUSTOM": "自定义",
}
PRIMARY_MATERIALS = (
    ("COTTON", "棉布", "MATERIAL"),
    ("SILK", "丝绸", "MATERIAL"),
    ("DENIM", "牛仔布", "MATERIAL"),
    ("LEATHER", "皮革", "MATERIAL"),
    ("WOOL", "羊毛", "MATERIAL"),
    ("CUSTOM", "自定义", "MATERIAL"),
)
SIM_MODE_LABELS = {"STANDARD": "标准", "FAST": "快速", "EXACT": "精确", "CUSTOM": "自定义"}


def _short_backend(props) -> str:
    return design.backend_chip(props)


def _col_units(units: int, two_cols: bool) -> int:
    return max(18, int(units) // 2 - 2) if two_cols else max(18, int(units))


def _primary_cloth_object(context, props):
    try:
        objs = runtime.collect_cloth_objects(context, props)
        if objs:
            return objs[0]
    except Exception:
        pass
    try:
        obj = getattr(props, "cloth_object", None)
        return obj if obj is not None and getattr(obj, "type", "") == "MESH" else None
    except Exception:
        return None


def _cloth_facts(props, context=None):
    """Real scene counts from the current cloth object or cloth collection."""
    try:
        import bpy
        ctx = context if context is not None else bpy.context
        objs = runtime.collect_cloth_objects(ctx, props)
    except Exception:
        objs = []
    if not objs:
        try:
            obj = getattr(props, "cloth_object", None)
            if obj is not None and getattr(obj, "type", "") == "MESH":
                objs = [obj]
        except Exception:
            objs = []
    if not objs:
        return None
    coll = getattr(props, "cloth_collection", None)
    if coll is not None and len(objs) > 1:
        kind = "布料集合"
        name = coll.name
    else:
        kind = "布料对象"
        name = objs[0].name if len(objs) == 1 else f"{len(objs)} 件布料"
    verts = 0
    faces = 0
    for obj in objs:
        try:
            verts += len(obj.data.vertices)
            faces += len(obj.data.polygons)
        except Exception:
            continue
    return {"kind": kind, "name": name, "verts": verts, "faces": faces, "objects": len(objs)}


def _collision_summary(props) -> str:
    coll = getattr(props, "collision_collection", None)
    if coll is None:
        return "当前碰撞集合：未设置"
    try:
        names = [o.name for o in coll.all_objects if getattr(o, "type", "") == "MESH"]
    except Exception:
        names = []
    if not names:
        return f"当前碰撞集合：{coll.name}（空）"
    shown = "、".join(names[:6])
    more = f" 等 {len(names)} 个" if len(names) > 6 else f"（{len(names)} 个）"
    return f"当前碰撞集合：{coll.name} → {shown}{more}"


def _seam_pair_count(props) -> int:
    raw = str(getattr(props, "seam_pairs_json", "") or "").strip()
    if not raw:
        return 0
    try:
        data = json.loads(raw)
        return len(data) if isinstance(data, list) else 0
    except Exception:
        return 0


def _abs_path(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return "（未设置）"
    try:
        import bpy
        return bpy.path.abspath(text) if text.startswith("//") else text
    except Exception:
        return text


def _note(parent, text: str, units: int, icon: str = "INFO", max_lines: int = 3):
    return design.wrap_label(parent, text, max(14, units), icon=icon, max_lines=max_lines)


# ---------------------------------------------------------------------------
# SIMULATION page
# ---------------------------------------------------------------------------
def draw_transport_controls(box, props):
    """State-driven transport: never shows two start buttons at once."""
    state = design.state_key(props)
    row = design.primary_row(box, 1.55)
    if state == "RUNNING":
        row.operator("cloth_studio_ai_pro.pause", text="暂停", icon="PAUSE")
        row.operator("cloth_studio_ai_pro.stop", text="停止", icon="CANCEL")
    elif state == "PAUSED":
        row.operator("cloth_studio_ai_pro.resume", text="继续", icon="PLAY")
        row.operator("cloth_studio_ai_pro.step", text="单步", icon="FF")
        row.operator("cloth_studio_ai_pro.stop", text="停止", icon="CANCEL")
    elif state == "BAKING":
        row.operator("cloth_studio_ai_pro.stop", text="停止烘焙", icon="CANCEL")
    else:
        row.operator("cloth_studio_ai_pro.quick_start", text="开始模拟", icon="PLAY")


def draw_transport_compact(layout, props):
    """Compact transport (used by narrow fallback headers/tests)."""
    box = layout.box()
    draw_transport_controls(box, props)
    return box


def draw_simulation(layout, context, props, units, two_cols: bool, compact: bool = False):
    left, right = design.two_columns(layout) if two_cols else (layout, layout)
    cu = _col_units(units, two_cols)

    # A. Big state-driven transport row ------------------------------------
    box = design.card(left, "模拟控制", "PLAY", locked=design.is_session_active(props))
    draw_transport_controls(box, props)
    if bool(getattr(props, "grab_active", False)):
        box.label(text="Grab 抓取中", icon="GREASEPENCIL")
    if str(getattr(props, "last_warning", "") or "").strip():
        _note(box, str(props.last_warning), cu, icon="ERROR", max_lines=2)

    # B. Common tools: Grab / pin edit / reset are one row, always visible ---
    box = design.card(left, "常用工具", "TOOL_SETTINGS")
    row = box.row(align=True)
    row.scale_y = 1.4
    row.operator("cloth_studio_ai_pro.grab_cloth", text="Grab 抓取",
                 icon="GREASEPENCIL", depress=bool(getattr(props, "grab_active", False)))
    in_edit = str(getattr(context, "mode", "OBJECT") or "OBJECT") in ("WEIGHT_PAINT", "EDIT_MESH")
    row.operator(
        "cloth_studio_ai_pro.edit_pin_region",
        text="完成编辑" if in_edit else "固定区域编辑",
        icon="GROUP_VERTEX",
        depress=in_edit,
    )
    row = box.row(align=True)
    row.scale_y = 1.2
    row.operator("cloth_studio_ai_pro.grab_exit", text="退出抓取", icon="CANCEL")
    row.operator("cloth_studio_ai_pro.reset", text="恢复初始", icon="LOOP_BACK")
    col = design.settings_col(box, True)
    col.prop(props, "grab_radius", text="抓取半径 (m)", slider=True)

    # C. Native vertex-group pin settings ----------------------------------
    box = design.card(left, "固定设置（原生顶点组）", "GROUP_VERTEX")
    cloth_obj = _primary_cloth_object(context, props)
    if cloth_obj is not None:
        try:
            box.prop_search(props, "pin_vertex_group", cloth_obj, "vertex_groups",
                            text="固定顶点组")
        except Exception:
            box.prop(props, "pin_vertex_group", text="固定顶点组")
    else:
        box.prop(props, "pin_vertex_group", text="固定顶点组")
    row = box.row(align=True)
    row.prop(props, "enable_pins", text="启用固定")
    row.prop(props, "pin_follow_collider", text="跟随角色")
    col = design.settings_col(box, True)
    col.prop(props, "pin_region_ratio", text="固定区域比例", slider=True)
    col.prop(props, "pin_strength", text="固定强度", slider=True)
    if cloth_obj is not None:
        gname = str(getattr(props, "pin_vertex_group", "") or runtime.DEFAULT_PIN_GROUP_NAME)
        try:
            exists = cloth_obj.vertex_groups.get(gname) is not None
        except Exception:
            exists = False
        _note(
            box,
            f"{'已启用' if bool(getattr(props, 'enable_pins', True)) else '未启用'} · {gname}"
            f"{' · 已存在' if exists else ' · 未创建'}",
            cu, icon="CHECKMARK" if exists else "INFO", max_lines=2,
        )
    else:
        box.label(text="未选择布料对象；请先到「布料」页选择或创建布料", icon="ERROR")
    row = box.row(align=True)
    row.operator("cloth_studio_ai_pro.pin_create_group", text="创建固定组", icon="ADD")
    row.operator("cloth_studio_ai_pro.pin_regenerate_group", text="重新生成固定组", icon="FILE_REFRESH")
    row = box.row(align=True)
    row.operator("cloth_studio_ai_pro.pin_sync_weights", text="同步权重到引擎", icon="LOOP_BACK")
    pin_label = "解除固定" if bool(getattr(props, "enable_pins", True)) else "恢复固定"
    row.operator("cloth_studio_ai_pro.toggle_pins", text=pin_label, icon="PINNED")
    if str(getattr(props, "pin_status", "") or "").strip():
        _note(box, str(props.pin_status), cu, icon="INFO", max_lines=2)

    # D. Scene info (real Blender data) ------------------------------------
    box = design.card(right, "场景信息", "SCENE_DATA")
    facts = _cloth_facts(props, context)
    cloth_name = getattr(getattr(props, "cloth_object", None), "name", "") or "未选择"
    coll_name = getattr(getattr(props, "cloth_collection", None), "name", "") or "未选择"
    scene = getattr(context, "scene", None)
    timeline_frame = int(getattr(scene, "frame_current", 0) or 0)
    sim_frame = int(getattr(props, "perf_frame", 0) or 0) if design.has_perf(props) else -1
    rows = [
        ("当前布料对象", cloth_name),
        ("当前布料集合", coll_name),
        ("顶点数量", str(facts["verts"]) if facts else "0"),
        ("面数量", str(facts["faces"]) if facts else "0"),
        ("当前模拟帧", str(sim_frame) if sim_frame >= 0 else f"—（时间轴 {timeline_frame}）"),
    ]
    grid = box.column(align=True)
    for label, value in rows:
        r = grid.row(align=True)
        r.label(text=f"{label}：")
        r.label(text=value)
    if facts is None:
        box.label(text="尚无布料：到「布料」页创建或选择对象", icon="INFO")
    row = box.row(align=True)
    row.operator("cloth_studio_ai_pro.prepare_scene", text="提交场景与参数", icon="EXPORT")
    row.operator("cloth_studio_ai_pro.focus_cloth", text="聚焦布料", icon="ZOOM_SELECTED")
    if facts is None:
        row.operator("cloth_studio_ai_pro.create_test_cloth", text="创建测试布料", icon="MESH_GRID")
    if str(getattr(props, "scene_info", "") or "").strip():
        _note(box, str(props.scene_info), cu, icon="SCENE_DATA", max_lines=3)
    if str(getattr(props, "stats_text", "") or "").strip():
        _note(box, str(props.stats_text), cu, icon="TIME", max_lines=3)


# ---------------------------------------------------------------------------
# CLOTH page
# ---------------------------------------------------------------------------
def draw_cloth(layout, context, props, units, two_cols: bool, compact: bool = False):
    left, right = design.two_columns(layout) if two_cols else (layout, layout)
    cu = _col_units(units, two_cols)
    locked = design.is_session_active(props)

    # A. Material presets ---------------------------------------------------
    box = design.card(left, "材质预设", "MATERIAL")
    row = None
    for idx, (key, label, icon) in enumerate(PRIMARY_MATERIALS):
        if idx % 3 == 0:
            row = box.row(align=True)
        row.scale_y = 1.12
        row.operator("cloth_studio_ai_pro.apply_material_preset", text=label, icon=icon,
                     depress=(str(getattr(props, "material_preset", "")) == key)).preset = key
    current = str(getattr(props, "material_preset", "COTTON") or "COTTON")
    box.label(text=f"当前预设：{MATERIAL_LABELS.get(current, current)}（{current}）", icon="CHECKMARK")
    if design.collapsible_header(box, props, "ui_show_material_extra", "全部材质预设（专业）", icon="MATERIAL"):
        col = design.settings_col(box, not locked)
        col.prop(props, "material_preset", text="预设")

    # B. Physical parameters: real properties, sliders + numeric input ------
    box = design.card(left, "布料参数", "MOD_PHYSICS", locked=locked)
    col = design.settings_col(box, not locked)
    col.prop(props, "density", text="密度 (kg/m²)", slider=True)
    col.prop(props, "stretch_compliance", text="拉伸柔量 (m/N)", slider=True)
    col.prop(props, "bend_compliance", text="弯曲柔量 (m/N)", slider=True)
    col.prop(props, "shear_compliance", text="剪切柔量 (m/N)", slider=True)
    col.prop(props, "friction", text="摩擦系数", slider=True)
    col.prop(props, "thickness", text="布料厚度 (m)", slider=True)

    # C. Advanced parameters (collapsed by default) ------------------------
    adv_box = left.box()
    if design.collapsible_header(adv_box, props, "ui_show_xpbd", "高级参数：XPBD / 约束 / 各向异性", icon="PREFERENCES"):
        col = design.settings_col(adv_box, not locked)
        col.prop(props, "anisotropic", text="各向异性拉伸")
        if bool(getattr(props, "anisotropic", False)):
            col.prop(props, "warp_axis", text="经向轴")
            col.prop(props, "warp_compliance", text="经向柔量 (m/N)")
            col.prop(props, "weft_compliance", text="纬向柔量 (m/N)")
        col.prop(props, "dt", text="时间步长 dt (s)")
        col.prop(props, "damping", text="阻尼")
        col.prop(props, "gravity_z", text="重力 Z (m/s²)")
        col.prop(props, "preview_every", text="预览间隔帧")
        adv_box.label(
            text=f"子步 {int(getattr(props, 'substeps', 0) or 0)} · 迭代 {int(getattr(props, 'iterations', 0) or 0)}"
                 f"（由物理页模拟模式设置）",
            icon="INFO",
        )

    # Object/collection management (retained old feature) ------------------
    box = design.card(right, "布料对象与集合", "OUTLINER_OB_MESH", locked=locked)
    col = design.settings_col(box, not locked)
    col.prop(props, "cloth_object", text="布料对象")
    col.prop(props, "cloth_collection", text="布料集合")
    row = box.row(align=True)
    row.operator("cloth_studio_ai_pro.cloth_coll_create", text="新建/选用集合", icon="ADD")
    row.operator("cloth_studio_ai_pro.cloth_coll_add", text="加入选中", icon="IMPORT")
    row.operator("cloth_studio_ai_pro.cloth_coll_remove", text="移除选中", icon="X")
    facts = _cloth_facts(props, context)
    if facts:
        box.label(text=f"{facts['name']} · {facts['objects']} 件 · {facts['verts']} 顶点 · {facts['faces']} 面",
                  icon="SCENE_DATA")
    else:
        box.label(text="尚未选择布料对象或集合", icon="INFO")
    row = box.row(align=True)
    row.operator("cloth_studio_ai_pro.focus_cloth", text="聚焦布料", icon="ZOOM_SELECTED")
    row.operator("cloth_studio_ai_pro.create_test_cloth", text="创建测试布料", icon="MESH_GRID")

    # Test cloth generator collapsible (old feature) -----------------------
    box = right.box()
    if design.collapsible_header(box, props, "ui_show_test_params", "测试布料生成参数", icon="MESH_GRID"):
        col = design.settings_col(box, not locked)
        col.prop(props, "grid_nx", text="横向分段 X")
        col.prop(props, "grid_ny", text="纵向分段 Y")
        col.prop(props, "cloth_size", text="宽度 (m)")
        col.prop(props, "cloth_height", text="高度/深度 (m)")
        col.prop(props, "render_color", text="显示颜色")
        row = box.row(align=True)
        row.operator("cloth_studio_ai_pro.create_test_cloth", text="按参数创建测试布料", icon="MESH_GRID")


# ---------------------------------------------------------------------------
# PHYSICS page
# ---------------------------------------------------------------------------
def draw_physics(layout, context, props, units, two_cols: bool, compact: bool = False):
    left, right = design.two_columns(layout) if two_cols else (layout, layout)
    cu = _col_units(units, two_cols)
    locked = design.is_session_active(props)
    mode = str(getattr(props, "sim_mode", "STANDARD") or "STANDARD")

    # A. Simulation mode ----------------------------------------------------
    box = design.card(left, "模拟模式", "MOD_TIME", locked=locked)
    row = box.row(align=True)
    row.scale_y = 1.25
    for key, label in (("STANDARD", "标准"), ("FAST", "快速"), ("EXACT", "精确")):
        row.prop_enum(props, "sim_mode", value=key, text=label)
    col = design.settings_col(box, not locked)
    col.prop(props, "substeps", text="子步数", slider=True)
    col.prop(props, "iterations", text="约束迭代", slider=True)
    col.prop(props, "realtime_priority", text="实时优先")
    box.label(
        text=f"当前：{SIM_MODE_LABELS.get(mode, mode)} · {int(getattr(props, 'substeps', 0) or 0)} 子步"
             f" · {int(getattr(props, 'iterations', 0) or 0)} 迭代",
        icon="CHECKMARK",
    )

    # B. Collision settings -------------------------------------------------
    box = design.card(left, "碰撞设置", "MOD_PHYSICS", locked=locked)
    col = design.settings_col(box, not locked)
    col.prop(props, "self_collision", text="自碰撞")
    if bool(getattr(props, "self_collision", True)):
        col.prop(props, "self_collision_thickness", text="自碰撞厚度 (m)", slider=True)
    col.prop(props, "collision_thickness", text="碰撞厚度 (m)", slider=True)
    col.prop(props, "collision_iterations", text="碰撞迭代", slider=True)
    box.prop(props, "collision_collection", text="碰撞集合")
    row = box.row(align=True)
    row.operator("cloth_studio_ai_pro.coll_coll_create", text="新建/选用碰撞集合", icon="ADD")

    # C. Native object selector + add/remove object ------------------------
    col = design.settings_col(box, True)
    col.prop(props, "collision_object_pick", text="添加碰撞对象")
    row = box.row(align=True)
    row.operator("cloth_studio_ai_pro.coll_coll_add_object", text="添加对象", icon="IMPORT")
    row.operator("cloth_studio_ai_pro.coll_coll_remove_object", text="移除对象", icon="X")
    row = box.row(align=True)
    row.operator("cloth_studio_ai_pro.coll_coll_add", text="选中加入", icon="IMPORT")
    row.operator("cloth_studio_ai_pro.coll_coll_remove", text="选中移出", icon="X")
    _note(box, _collision_summary(props), cu, icon="OUTLINER_COLLECTION", max_lines=2)

    # D. Ground collision ---------------------------------------------------
    box = design.card(right, "地面碰撞", "MESH_PLANE", locked=locked)
    col = design.settings_col(box, not locked)
    col.prop(props, "add_ground", text="启用地面碰撞")
    if bool(getattr(props, "add_ground", True)):
        col.prop(props, "ground_z", text="地面高度 Z (m)")
    if design.collapsible_header(box, props, "ui_show_collision_extra", "球体碰撞体（专业）", icon="MESH_UVSPHERE"):
        col = design.settings_col(box, not locked)
        col.prop(props, "add_sphere", text="启用球体碰撞")
        if bool(getattr(props, "add_sphere", False)):
            col.prop(props, "sphere_radius", text="半径 (m)")
            col.prop(props, "sphere_center_x", text="球心 X (m)")
            col.prop(props, "sphere_center_y", text="球心 Y (m)")
            col.prop(props, "sphere_center_z", text="球心 Z (m)")

    # E. Seams (retained existing interface) -------------------------------
    box = design.card(right, "Seams 缝线", "EDGE_SEAM", locked=locked)
    col = design.settings_col(box, not locked)
    col.prop(props, "seam_object_a", text="布料 A")
    col.prop(props, "seam_object_b", text="布料 B")
    col.prop(props, "seam_max_distance", text="最大配对距离 (m)")
    col.prop(props, "seam_compliance", text="缝线柔量 (m/N)")
    row = box.row(align=True)
    row.operator("cloth_studio_ai_pro.auto_seams", text="自动生成缝线", icon="EDGE_SEAM")
    row.operator("cloth_studio_ai_pro.clear_seams", text="删除全部缝线", icon="TRASH")
    box.label(text=f"当前缝线：{_seam_pair_count(props)} 对", icon="EDGE_SEAM")
    if str(getattr(props, "seam_status", "") or "").strip():
        _note(box, str(props.seam_status), cu, icon="INFO", max_lines=2)


# ---------------------------------------------------------------------------
# CACHE page
# ---------------------------------------------------------------------------
def draw_cache(layout, context, props, units, two_cols: bool, compact: bool = False):
    left, right = design.two_columns(layout) if two_cols else (layout, layout)
    cu = _col_units(units, two_cols)
    state = design.state_key(props)
    baking = bool(getattr(props, "bake_running", False)) or state == "BAKING"
    scene = getattr(context, "scene", None)
    start_frame = int(getattr(scene, "frame_start", 1) or 1)

    # Left: path + bake/stop/playback big row + real progress ---------------
    box = design.card(left, "缓存烘焙与回放", "REC")
    col = design.settings_col(box, not baking)
    col.prop(props, "cache_path", text="缓存路径")
    _note(box, _abs_path(getattr(props, "cache_path", "")), cu, icon="FILE_FOLDER", max_lines=1)
    r = box.row(align=True)
    r.label(text=f"起始帧：{start_frame}（场景）", icon="INFO")
    r.prop(props, "frame_end_bake", text="结束帧")
    row = box.row(align=True)
    row.scale_y = 1.45
    c_start = row.column(align=True)
    c_start.enabled = not baking
    c_start.operator("cloth_studio_ai_pro.bake", text="开始烘焙", icon="PLAY")
    c_stop = row.column(align=True)
    c_stop.enabled = baking
    c_stop.operator("cloth_studio_ai_pro.stop", text="停止烘焙", icon="CANCEL")
    c_play = row.column(align=True)
    c_play.enabled = not baking
    c_play.operator("cloth_studio_ai_pro.apply_cache_frame", text="回放缓存", icon="FILE_MOVIE")
    cur = int(getattr(props, "bake_progress_current", 0) or 0)
    total = int(getattr(props, "bake_progress_total", 0) or 0)
    progress_text = str(getattr(props, "progress_text", "") or "")
    if baking and total > 0:
        factor = max(0.0, min(1.0, cur / float(total)))
        if hasattr(box, "progress"):
            box.progress(factor=factor, type="BAR", text=progress_text or f"烘焙中 {cur}/{total} 帧")
        else:
            box.label(text=progress_text or f"烘焙中 {cur}/{total} 帧", icon="REC")
    elif progress_text:
        box.label(text=progress_text, icon="REC")
    if str(getattr(props, "cache_status", "") or "").strip():
        _note(box, str(props.cache_status), cu, icon="INFO", max_lines=2)
    row = box.row(align=True)
    row.prop(props, "use_cache_playback", text="时间轴回放缓存")

    # Right: verify / clear / inspect / cache info -------------------------
    box = design.card(right, "缓存校验与信息", "CHECKMARK")
    row = box.row(align=True)
    row.operator("cloth_studio_ai_pro.verify_cache", text="校验缓存", icon="CHECKMARK")
    row.operator("cloth_studio_ai_pro.clear_cache", text="清理缓存", icon="TRASH")
    box.operator("cloth_studio_ai_pro.cache_inspect", text="刷新信息", icon="FILE_REFRESH")
    size = int(getattr(props, "cache_file_size", 0) or 0)
    info_rows = [
        ("缓存大小", f"{size / 1024.0:.1f} KiB（{size} 字节）" if size > 0 else "—"),
        ("缓存帧数", str(int(getattr(props, "cache_frame_count", 0) or 0)) if size > 0 else "—"),
        ("起始帧", str(int(getattr(props, "cache_frame_start", 0) or 0)) if size > 0 else "—"),
        ("结束帧", str(int(getattr(props, "cache_frame_end", 0) or 0)) if size > 0 else "—"),
    ]
    for label, value in info_rows:
        r = box.row(align=True)
        r.label(text=f"{label}：")
        r.label(text=value)
    if str(getattr(props, "cache_info_text", "") or "").strip():
        _note(box, str(props.cache_info_text), cu, icon="FILE_CACHE", max_lines=3)


# ---------------------------------------------------------------------------
# EXPORT page
# ---------------------------------------------------------------------------
def draw_export(layout, context, props, units, two_cols: bool, compact: bool = False):
    left, right = design.two_columns(layout) if two_cols else (layout, layout)
    cu = _col_units(units, two_cols)
    fmt = str(getattr(props, "export_format", "OBJ") or "OBJ")
    out_dir = _abs_path(getattr(props, "export_dir", ""))
    facts = _cloth_facts(props, context)
    scene = getattr(context, "scene", None)

    # Left: format + scope + options + dir + primary export ---------------
    box = design.card(left, "导出设置", "EXPORT")
    row = box.row(align=True)
    row.scale_y = 1.15
    row.prop_enum(props, "export_format", value="OBJ", text="OBJ 网格", icon="MESH_DATA")
    row.prop_enum(props, "export_format", value="BUNDLE", text="版型资产包", icon="PACKAGE")
    scope = str(getattr(props, "export_scope", "ALL") or "ALL")
    if fmt == "OBJ":
        row = box.row(align=True)
        for key, label in (("ALL", "全部"), ("CURRENT", "当前帧"), ("RANGE", "指定范围")):
            row.prop_enum(props, "export_scope", value=key, text=label)
        if scope == "RANGE":
            col = design.settings_col(box, True)
            col.prop(props, "export_frame_start", text="起始帧")
            col.prop(props, "export_frame_end", text="结束帧")
        col = design.settings_col(box, True)
        anim_row = col.row(align=True)
        anim_row.enabled = scope != "CURRENT"
        anim_row.prop(props, "export_animation", text="导出动画 OBJ 序列")
        col.prop(props, "export_normals", text="导出顶点法线")
        col.prop(props, "export_apply_modifiers", text="应用修改器")
    else:
        col = design.settings_col(box, True)
        col.prop(props, "export_max_frames", text="最多导出帧数")
    col = design.settings_col(box, True)
    col.prop(props, "export_dir", text="导出目录")
    _note(box, out_dir, cu, icon="FILE_FOLDER", max_lines=1)
    row = box.row(align=True)
    row.operator("cloth_studio_ai_pro.export_open_dir", text="打开导出目录", icon="FILE_FOLDER")
    if facts is None:
        box.label(text="当前没有布料对象，导出将返回真实错误", icon="ERROR")
    row = design.primary_row(box, 1.45)
    if fmt == "BUNDLE":
        row.operator("cloth_studio_ai_pro.export_bundle", text="导出资产包", icon="EXPORT")
    else:
        row.operator("cloth_studio_ai_pro.export_cloth", text="导出 OBJ", icon="EXPORT")
    if str(getattr(props, "export_status", "") or "").strip():
        _note(box, str(props.export_status), cu, icon="INFO", max_lines=3)
    else:
        box.label(text="尚未导出", icon="INFO")

    # Right: concise real export summary -----------------------------------
    box = design.card(right, "导出信息", "INFO")
    scope_label = {"ALL": "全部", "CURRENT": "当前帧", "RANGE": "指定范围"}.get(scope, scope)
    rows = [
        ("导出格式", "OBJ 网格" if fmt == "OBJ" else "版型资产包"),
        ("导出范围", scope_label if fmt == "OBJ" else f"最多 {int(getattr(props, 'export_max_frames', 0) or 0)} 帧"),
    ]
    if fmt == "OBJ":
        if scope == "RANGE":
            rows.append(("帧范围", f"{int(getattr(props, 'export_frame_start', 1) or 1)} – "
                                    f"{int(getattr(props, 'export_frame_end', 1) or 1)}"))
        else:
            rows.append(("动画序列", "开" if bool(getattr(props, "export_animation", True)) else "关"))
    if facts:
        rows.extend([
            ("当前布料", facts["name"]),
            ("顶点数", str(facts["verts"])),
            ("面数", str(facts["faces"])),
        ])
    for label, value in rows:
        r = box.row(align=True)
        r.label(text=f"{label}：")
        r.label(text=value)
    if fmt == "OBJ" and bool(getattr(props, "export_animation", True)) and scope != "CURRENT":
        box.label(text="动画序列读取当前 .cspc 缓存", icon="FILE_CACHE")


# ---------------------------------------------------------------------------
# DIAGNOSTICS page
# ---------------------------------------------------------------------------
def _series_widget(parent, props, window_key: str, metric: str, title: str, unit: str,
                   units: int):
    series = runtime.perf_series(window_key, metric)
    row = parent.row(align=True)
    row.label(text=f"{title}（{unit}）", icon="FCURVE")
    if not series.get("ready"):
        design.wrap_label(parent,
                          f"等待数据…（窗口内真实采样 {int(series.get('sample_count', 0) or 0)} 个）",
                          max(14, units), icon="TIME", max_lines=2)
        return
    curve = parent.row(align=True)
    curve.scale_y = 1.25
    curve.label(text=str(series.get("text", "")))
    design.wrap_label(
        parent,
        f"样本 {int(series.get('sample_count', 0))} · 最小 {float(series.get('min', 0.0)):.2f} · "
        f"平均 {float(series.get('avg', 0.0)):.2f} · 最大 {float(series.get('max', 0.0)):.2f} · "
        f"当前 {float(series.get('current', 0.0)):.2f} {unit}",
        max(14, units), icon="INFO", max_lines=2,
    )


def draw_diagnostics(layout, context, props, units, two_cols: bool, compact: bool = False):
    left, right = design.two_columns(layout) if two_cols else (layout, layout)
    cu = _col_units(units, two_cols)

    # Metrics ---------------------------------------------------------------
    box = design.card(left, "性能监控（实时）", "TIME")
    has = design.has_perf(props)
    rss = float(getattr(props, "diag_engine_rss_mb", 0.0) or 0.0)
    peak = float(getattr(props, "diag_engine_peak_mb", 0.0) or 0.0)
    metrics = [
        ("FPS", f"{float(getattr(props, 'perf_fps', 0.0) or 0.0):.1f}" if has else "—"),
        ("单步耗时", f"{float(getattr(props, 'perf_step_ms', 0.0) or 0.0):.2f} ms" if has else "—"),
        ("碰撞对", str(int(getattr(props, "perf_collisions", 0) or 0)) if has else "—"),
        ("自碰撞对", str(int(getattr(props, "perf_self_collisions", 0) or 0)) if has else "—"),
        ("当前帧", str(int(getattr(props, "perf_frame", 0) or 0)) if has else "—"),
        ("引擎内存", f"{rss:.1f} MB" if rss > 0.0 else "—"),
    ]
    for i in range(0, len(metrics), 2):
        pair = metrics[i:i + 2]
        if len(pair) == 2:
            lc, rc = design.two_columns(box)
            design.metric_tile(lc, pair[0][0], pair[0][1], "TIME" if i == 0 else "PARTICLE_POINT")
            design.metric_tile(rc, pair[1][0], pair[1][1], "TIME" if i == 0 else "INFO")
        else:
            design.metric_tile(box, pair[0][0], pair[0][1], "INFO")
    if peak > 0.0:
        box.label(text=f"峰值内存：{peak:.1f} MB（真实 RSS）", icon="INFO")
    if not has:
        box.label(text="开始模拟后显示真实引擎数据", icon="INFO")

    # Real curves -----------------------------------------------------------
    box = design.card(left, "性能曲线（真实采样）", "FCURVE")
    row = box.row(align=True)
    for key, label in (("1S", "1 秒"), ("10S", "10 秒"), ("60S", "1 分钟")):
        row.prop_enum(props, "diag_time_window", value=key, text=label)
    window = str(getattr(props, "diag_time_window", "10S") or "10S")
    _series_widget(box, props, window, "step_ms", "单步耗时", "ms", cu)
    box.separator()
    _series_widget(box, props, window, "fps", "FPS", "fps", cu)

    # Diagnostic tools ------------------------------------------------------
    box = design.card(right, "诊断工具", "TOOL_SETTINGS")
    row = box.row(align=True)
    row.operator("cloth_studio_ai_pro.open_log", text="查看日志", icon="TEXT")
    row.operator("cloth_studio_ai_pro.run_diagnostics", text="运行诊断", icon="CHECKMARK")
    row = box.row(align=True)
    row.operator("cloth_studio_ai_pro.export_diagnostics", text="导出诊断报告", icon="EXPORT")
    row.operator("cloth_studio_ai_pro.reset_stats", text="重置统计", icon="LOOP_BACK")
    if str(getattr(props, "diag_run_status", "") or "").strip():
        _note(box, str(props.diag_run_status), cu, icon="INFO", max_lines=2)
    if str(getattr(props, "diag_run_report", "") or "").strip():
        _note(box, str(props.diag_run_report), cu, icon="TEXT", max_lines=8)
    _note(box, "日志：" + _abs_path(getattr(props, "log_path", "")), cu, icon="FILE_FOLDER", max_lines=1)

    # Engine information ----------------------------------------------------
    box = design.card(right, "引擎信息", "SETTINGS")
    diag = runtime.engine_diag_info(props)
    info_rows = [
        ("连接状态", ("已连接 · " + design.state_text(props)) if diag["connected"] else ("未连接 · " + design.state_text(props))),
        ("计算后端", diag["backend_chip"]),
        ("引擎版本", diag["engine_version"]),
        ("协议状态", f"v{diag['protocol']}（{'正常' if diag['connected'] else '未连接'}）"),
        ("平台", diag["platform"]),
    ]
    for label, value in info_rows:
        r = box.row(align=True)
        r.label(text=f"{label}：")
        r.label(text=str(value))
    _note(box, "GPU/CPU 设备：" + diag["gpu_text"], cu, icon="DESKTOP", max_lines=3)
    if diag["last_error"]:
        _note(box, "错误日志：" + diag["last_error"], cu, icon="ERROR", max_lines=3)
    else:
        box.label(text="错误日志：无错误", icon="CHECKMARK")
    if diag["last_warning"]:
        _note(box, "警告：" + diag["last_warning"], cu, icon="ERROR", max_lines=2)
    if diag["raw_info"]:
        _note(box, "能力上报：" + diag["raw_info"], cu, icon="INFO", max_lines=4)
    col = design.settings_col(box, True)
    col.prop(props, "engine_path", text="引擎路径")
    col.prop(props, "backend", text="请求后端")
    row = box.row(align=True)
    row.operator("cloth_studio_ai_pro.engine_connect", text="连接引擎", icon="LINKED")
    row.operator("cloth_studio_ai_pro.engine_disconnect", text="断开引擎", icon="UNLINKED")

    # Retained professional tools (collapsible) -----------------------------
    adv = right.box()
    if design.collapsible_header(adv, props, "ui_show_inverse", "逆向拟合工具（专业）", icon="MOD_MIRROR"):
        col = design.settings_col(adv, True)
        col.prop(props, "inverse_target", text="目标形状网格")
        col.prop(props, "inverse_iterations", text="迭代次数")
        col.prop(props, "inverse_steps", text="每轮步数")
        col.prop(props, "inverse_learning_rate", text="学习率")
        row = adv.row(align=True)
        row.operator("cloth_studio_ai_pro.inverse_fit", text="运行逆向拟合", icon="MOD_MIRROR")
        if str(getattr(props, "inverse_status", "") or "").strip():
            _note(adv, str(props.inverse_status), cu, max_lines=2)

    adv = right.box()
    if design.collapsible_header(adv, props, "ui_show_quality", "质量诊断（专业）", icon="CHECKMARK"):
        r = adv.row(align=True)
        r.label(text=f"稳定：{'是' if bool(getattr(props, 'diag_stable', True)) else '否'}", icon="INFO")
        r.label(text=f"拉伸比 {float(getattr(props, 'diag_stretch_mean', 1.0) or 1.0):.4f}")
        adv.label(text=f"拉伸范围 {float(getattr(props, 'diag_stretch_min', 1.0) or 1.0):.4f} – {float(getattr(props, 'diag_stretch_max', 1.0) or 1.0):.4f}")
        adv.label(text=f"缝线误差 max {float(getattr(props, 'diag_seam_max', 0.0) or 0.0):.5f} m · 平均 {float(getattr(props, 'diag_seam_mean', 0.0) or 0.0):.5f} m")
        adv.label(text=f"缝线 {int(getattr(props, 'diag_seam_count', 0) or 0)} · 剪切 {int(getattr(props, 'diag_shear_count', 0) or 0)} · 拉伸 {int(getattr(props, 'diag_stretch_count', 0) or 0)}")
        if str(getattr(props, "diag_status", "") or "").strip():
            _note(adv, str(props.diag_status), cu, max_lines=2)


# ---------------------------------------------------------------------------
# Shared live footer / dispatcher
# ---------------------------------------------------------------------------
def draw_bottom_monitor(layout, props, units, compact: bool = False, context=None):
    box = layout.box()
    row = box.row(align=True)
    row.label(text=design.state_text(props), icon=design.state_icon(props))
    if design.has_perf(props):
        row.label(text=f"帧 {int(getattr(props, 'perf_frame', 0) or 0)}")
        row.label(text=f"FPS {float(getattr(props, 'perf_fps', 0.0) or 0.0):.1f}")
        row.label(text=f"步耗时 {float(getattr(props, 'perf_step_ms', 0.0) or 0.0):.2f} ms")
        if not compact:
            series = runtime.perf_series("10S", "step_ms")
            if series.get("ready"):
                row.label(text=str(series.get("text", ""))[-36:], icon="FCURVE")
    else:
        row.label(text="FPS —")
        row.label(text="步耗时 —")
        row.label(text="等待数据", icon="TIME")
    if compact:
        series = runtime.perf_series("10S", "step_ms")
        if series.get("ready"):
            box.row(align=True).label(text=str(series.get("text", ""))[-36:], icon="FCURVE")
        elif design.has_perf(props):
            box.label(text="曲线采样中…", icon="FCURVE")


TAB_DRAWERS = {
    "SIMULATION": draw_simulation,
    "CLOTH": draw_cloth,
    "PHYSICS": draw_physics,
    "CACHE": draw_cache,
    "EXPORT": draw_export,
    "DIAGNOSTICS": draw_diagnostics,
}
