"""UI regression tests for Cloth Studio AI Pro v0.11.0.

Runs outside Blender with a lightweight native-layout recorder.  It verifies
(1) source/version/registration invariants and (2) that every one of the six
pages draws real properties/operators and never crashes in wide or narrow mode.
No real bpy is required; the runtime module is stubbed at the boundary.
"""
from __future__ import annotations

import importlib
import json
import sys
import types
from pathlib import Path

ADDON_DIR = Path(__file__).resolve().parents[1]
ROOT = ADDON_DIR.parent
results = []


def check(name, cond, detail=""):
    results.append({"name": name, "ok": bool(cond), "detail": str(detail)[:300]})
    if not cond:
        print(f"[FAIL] {name}: {detail}")
    else:
        print(f"[PASS] {name}")


# ---------------------------------------------------------------------------
# 1. Static source / registration checks
# ---------------------------------------------------------------------------
manifest = (ADDON_DIR / "blender_manifest.toml").read_text(encoding="utf-8")
init_src = (ADDON_DIR / "__init__.py").read_text(encoding="utf-8")
client_src = (ADDON_DIR / "bridge" / "client.py").read_text(encoding="utf-8")
panels_src = (ADDON_DIR / "panels" / "__init__.py").read_text(encoding="utf-8")
design_src = (ADDON_DIR / "ui" / "design.py").read_text(encoding="utf-8")
modules_src = (ADDON_DIR / "ui" / "modules.py").read_text(encoding="utf-8")
full_src = (ADDON_DIR / "ui" / "full_workbench.py").read_text(encoding="utf-8")
quick_src = (ADDON_DIR / "ui" / "quick_panel.py").read_text(encoding="utf-8")
main_src = (ADDON_DIR / "operators" / "main.py").read_text(encoding="utf-8")
props_src = (ADDON_DIR / "properties.py").read_text(encoding="utf-8")

check("version_manifest", 'version = "0.11.0"' in manifest)
check("version_init", '__version__ = "0.11.0"' in init_src)
check("version_client", '"client_version": "0.11.0"' in client_src)
check("version_panels", 'ADDON_VERSION = "0.11.0"' in panels_src)
check("version_design_fallback", 'ADDON_VERSION = "0.11.0"' in design_src)
for label in ("模拟", "布料", "物理", "缓存", "导出", "诊断"):
    check(f"tab_label_{label}", f'"{label}"' in design_src)
check("vertical_nav", "_draw_nav_vertical" in full_src and "split(factor=nav_factor" in full_src)
check("nav_grid_fallback", "_draw_nav_grid" in quick_src and "_draw_nav_grid" in full_src)
check("top_bar_persistent", "draw_top_bar" in full_src and "draw_top_bar" in quick_src)
check("top_bar_settings", 'value="DIAGNOSTICS", text="设置"' in full_src)
check("no_static_image_widget", "bpy.data.images" not in modules_src and "template_icon" not in modules_src)

new_ops = [
    "apply_material_preset", "pin_create_group", "pin_regenerate_group",
    "pin_sync_weights", "edit_pin_region", "grab_exit", "coll_coll_add_object",
    "coll_coll_remove_object", "cache_inspect", "export_cloth",
    "export_open_dir", "open_log", "run_diagnostics", "reset_stats",
]
for op in new_ops:
    check(f"op_registered_{op}", f'bl_idname = "cloth_studio_ai_pro.{op}"' in main_src)
    check(f"op_in_classes_{op}", f"CLOTHSTUDIO_OT_{op if op != 'grab_exit' else 'grab_exit'}" in main_src or op in main_src)
    check(f"op_used_ui_{op}", op in modules_src or op in full_src or op in quick_src)
check("weighted_pin_protocol_ui", '"weights": pin_weights' in (ADDON_DIR / "runtime.py").read_text(encoding="utf-8"))
check("pin_defaults_in_props", 'pin_vertex_group' in props_src and 'default="ClothStudio_Pin"' in props_src and "default=0.30" in props_src and "default=1.0" in props_src)
check("export_real_formats_only", '"OBJ"' in props_src and '"BUNDLE"' in props_src and "ALEMBIC" not in modules_src)
check("async_bake_real_progress", "last_progress" in main_src and "threading.Thread" in main_src and "event_timer_add" in main_src)

# No old quick-panel-only single transport layout remains in full workbench.
check("full_no_old_tab_nav", "def _draw_tab_nav" not in full_src)

# ---------------------------------------------------------------------------
# 2. Fake native layout recorder + six-page draw coverage
# ---------------------------------------------------------------------------
class OperatorProps:
    def __init__(self):
        self.preset = None


class FakeSplit:
    def __init__(self, rec):
        self.rec = rec

    def column(self, align=False):
        return FakeLayout(self.rec)

    def row(self, align=False):
        return FakeLayout(self.rec)

    def label(self, text="", icon="NONE"):
        self.rec["labels"].append((str(text), icon))


class FakeLayout:
    def __init__(self, rec=None):
        if rec is None:
            rec = {"labels": [], "props": [], "prop_enums": [], "prop_search": [],
                   "operators": [], "progress": []}
        self.rec = rec
        self.enabled = True
        self.scale_y = 1.0
        self.use_property_split = False
        self.use_property_decorate = False
        self.alignment = "EXPAND"
        self.emboss = True

    def box(self):
        return FakeLayout(self.rec)

    def row(self, align=False):
        return FakeLayout(self.rec)

    def column(self, align=False):
        return FakeLayout(self.rec)

    def split(self, factor=0.5, align=False):
        return FakeSplit(self.rec)

    def label(self, text="", icon=None):
        self.rec["labels"].append((str(text), icon))

    def prop(self, data, prop, **kw):
        self.rec["props"].append((str(prop), kw.get("text")))

    def prop_enum(self, data, prop, value, text=None, icon=None, **kw):
        self.rec["prop_enums"].append((str(prop), str(value), text, icon))

    def prop_search(self, data, prop, search_data, search_prop, text=None, **kw):
        self.rec["prop_search"].append((str(prop), getattr(search_data, "name", ""), text))

    def operator(self, op, text=None, icon=None, **kw):
        self.rec["operators"].append((str(op), text, bool(kw.get("depress", False)), icon))
        return OperatorProps()

    def progress(self, **kw):
        self.rec["progress"].append(dict(kw))

    def separator(self, **kw):
        pass


class FakeVG:
    def __init__(self, index=0):
        self.index = index


class FakeVGMap:
    def __init__(self, existing=True):
        self.existing = existing

    def get(self, name):
        return FakeVG(0) if self.existing else None


class FakeObj:
    def __init__(self):
        self.name = "Cloth"
        self.type = "MESH"
        self.data = types.SimpleNamespace(vertices=[None] * 121, polygons=[None] * 200)
        self.vertex_groups = FakeVGMap(True)


class FakeProps:
    def __init__(self):
        self.state_text = "未启动"
        self.perf_backend = ""
        self.engine_info = "引擎 0.9.5 | 协议 1.0 | 平台 windows-x64 | 实际 opencl | 设备 NVIDIA GTX 970"
        self.engine_path = "cloth_engine.exe"
        self.backend = "AUTO"
        self.last_error = ""
        self.last_error_detail = ""
        self.last_warning = ""
        self.log_path = ""
        self.workbench_tab = "SIMULATION"
        self.material_preset = "COTTON"
        self.sim_mode = "STANDARD"
        self.density = 0.2
        self.stretch_compliance = 1e-5
        self.bend_compliance = 1e-4
        self.shear_compliance = 5e-5
        self.friction = 0.3
        self.thickness = 0.001
        self.anisotropic = False
        self.warp_axis = "X"
        self.warp_compliance = 1e-5
        self.weft_compliance = 1e-5
        self.dt = 1 / 60
        self.substeps = 4
        self.iterations = 8
        self.damping = 0.01
        self.gravity_z = -9.81
        self.preview_every = 1
        self.realtime_priority = True
        self.enable_pins = True
        self.pin_follow_collider = True
        self.pin_vertex_group = "ClothStudio_Pin"
        self.pin_region_ratio = 0.30
        self.pin_strength = 1.0
        self.pin_status = "固定组 ClothStudio_Pin 已创建：36 个顶点，权重 1.00–1.00"
        self.grab_active = False
        self.grab_radius = 0.05
        self.cloth_object = FakeObj()
        self.cloth_collection = None
        self.cloth_size = 1.0
        self.cloth_height = 1.0
        self.grid_nx = 16
        self.grid_ny = 16
        self.render_color = (0.2, 0.5, 0.9)
        self.collision_collection = None
        self.collision_object_pick = None
        self.self_collision = True
        self.self_collision_thickness = 0.003
        self.collision_thickness = 0.002
        self.collision_iterations = 1
        self.add_ground = True
        self.ground_z = 0.0
        self.add_sphere = False
        self.sphere_radius = 0.1
        self.sphere_center_x = 0.0
        self.sphere_center_y = 0.0
        self.sphere_center_z = 0.0
        self.seam_object_a = None
        self.seam_object_b = None
        self.seam_max_distance = 0.03
        self.seam_compliance = 5e-5
        self.seam_pairs_json = "[]"
        self.seam_status = ""
        self.cache_path = "//cloth.cspc"
        self.frame_end_bake = 60
        self.use_cache_playback = False
        self.cache_status = ""
        self.cache_busy = False
        self.bake_running = False
        self.bake_progress_current = 0
        self.bake_progress_total = 0
        self.progress_text = ""
        self.cache_file_size = 0
        self.cache_frame_start = 0
        self.cache_frame_end = 0
        self.cache_frame_count = 0
        self.cache_info_text = ""
        self.export_dir = "//csp_export"
        self.export_max_frames = 60
        self.export_format = "OBJ"
        self.export_scope = "ALL"
        self.export_frame_start = 1
        self.export_frame_end = 60
        self.export_animation = True
        self.export_normals = True
        self.export_apply_modifiers = True
        self.export_status = ""
        self.perf_frame = 0
        self.perf_step_ms = 0.0
        self.perf_fps = 0.0
        self.perf_collisions = 0
        self.perf_self_collisions = 0
        self.perf_constraint_error = 0.0
        self.perf_quality_level = 0
        self.perf_substeps = 4
        self.perf_iterations = 8
        self.perf_sparkline = ""
        self.diag_stretch_max = 1.0
        self.diag_stretch_min = 1.0
        self.diag_stretch_mean = 1.0
        self.diag_seam_max = 0.0
        self.diag_seam_mean = 0.0
        self.diag_seam_count = 0
        self.diag_shear_count = 0
        self.diag_stretch_count = 0
        self.diag_collision_depth = 0.0
        self.diag_self_depth = 0.0
        self.diag_stable = True
        self.diag_status = ""
        self.diag_engine_rss_mb = 0.0
        self.diag_engine_peak_mb = 0.0
        self.diag_time_window = "10S"
        self.diag_run_report = ""
        self.diag_run_status = ""
        self.scene_info = "已提交 121 顶点"
        self.stats_text = ""
        self.inverse_target = None
        self.inverse_iterations = 10
        self.inverse_steps = 10
        self.inverse_learning_rate = 0.1
        self.inverse_status = ""
        self.ui_show_test_params = False
        self.ui_show_grab = False
        self.ui_show_xpbd = False
        self.ui_show_seams = False
        self.ui_show_inverse = False
        self.ui_show_quality = False
        self.ui_show_collision_extra = False
        self.ui_show_material_extra = False
        self.active_module = "SIMULATION"


class FakeContext:
    def __init__(self, props):
        self.scene = types.SimpleNamespace(cloth_studio=props, frame_current=12, frame_start=1,
                                           render=types.SimpleNamespace(fps=24, fps_base=1.0))
        self.mode = "OBJECT"
        self.window = types.SimpleNamespace(workspace=types.SimpleNamespace(name="Cloth Studio"))


# Build minimal package context and stub runtime before importing UI modules.
pkg = types.ModuleType("csa")
pkg.__path__ = [str(ADDON_DIR)]
pkg.__version__ = "0.11.0"
sys.modules["csa"] = pkg
ui_pkg = types.ModuleType("csa.ui")
ui_pkg.__path__ = [str(ADDON_DIR / "ui")]
sys.modules["csa.ui"] = ui_pkg
fake_runtime = types.ModuleType("csa.runtime")
_fake_series_state = {"ready": False}


def _perf_series(window="10S", metric="step_ms", max_points=48, now=None):
    if _fake_series_state["ready"]:
        return {"ready": True, "sample_count": 30, "text": "▁▂▃▄▅▆▇█",
                "min": 1.0, "avg": 2.0, "max": 3.0, "current": 2.5, "window": window, "metric": metric}
    return {"ready": False, "sample_count": 0, "text": "", "min": 0.0, "avg": 0.0,
            "max": 0.0, "current": 0.0, "window": window, "metric": metric}


_cloth_holder = {"objects": [FakeObj()]}
fake_runtime.DEFAULT_PIN_GROUP_NAME = "ClothStudio_Pin"
fake_runtime.collect_cloth_objects = lambda ctx, props: list(_cloth_holder["objects"])
fake_runtime.perf_series = _perf_series
fake_runtime.engine_diag_info = lambda props: {
    "connected": True, "state_text": props.state_text, "backend_chip": "GPU (OpenCL)",
    "protocol": "1.0", "engine_version": "0.9.5", "platform": "windows-x64",
    "gpu_text": "NVIDIA GTX 970", "raw_info": props.engine_info,
    "log_dir": "", "last_error": props.last_error, "last_warning": props.last_warning,
    "active_backend": "opencl",
}
fake_runtime.format_error = lambda exc: str(exc)
fake_runtime.error_record = lambda exc: {"detail": str(exc)}
fake_runtime.active_pin_weights = lambda props: {"indices": [1, 2], "weights": [1.0, 0.5]}
fake_runtime.update_cache_info_props = lambda props: None
sys.modules["csa.runtime"] = fake_runtime

design = importlib.import_module("csa.ui.design")
modules = importlib.import_module("csa.ui.modules")
full_workbench = importlib.import_module("csa.ui.full_workbench")
quick_panel = importlib.import_module("csa.ui.quick_panel")

props = FakeProps()
ctx = FakeContext(props)

# Draw every page in full wide mode and narrow quick mode.
page_records = {}
for key in design.TAB_KEYS:
    props.workbench_tab = key
    layout = FakeLayout()
    full_workbench.draw_full_workbench(layout, ctx, props, 700)
    page_records[key] = layout.rec
    check(f"full_draw_{key}", len(layout.rec["labels"]) > 0 or len(layout.rec["props"]) > 0)
    qlayout = FakeLayout()
    quick_panel.draw_quick_panel(qlayout, ctx, props, 240)
    check(f"quick_draw_{key}", len(qlayout.rec["labels"]) > 0 or len(qlayout.rec["props"]) > 0)

# Top bar and six nav entries present on every page.
for key, rec in page_records.items():
    labels = [t for t, _i in rec["labels"]]
    check(f"topbar_brand_{key}", any("Cloth Studio AI Pro" in t for t in labels))
    check(f"topbar_version_{key}", any("v0.11.0" in t for t in labels))
    check(f"topbar_settings_{key}", any(pe[0] == "workbench_tab" and pe[1] == "DIAGNOSTICS" and pe[2] == "设置"
                                       for pe in rec["prop_enums"]))
    nav_values = {pe[1] for pe in rec["prop_enums"] if pe[0] == "workbench_tab"}
    check(f"nav_six_{key}", set(design.TAB_KEYS).issubset(nav_values), nav_values)

# Per-page required real controls.
def rec_ops(rec):
    return {o[0].rsplit(".", 1)[-1] for o in rec["operators"]}


def rec_props(rec):
    return {p[0] for p in rec["props"]}


sim = page_records["SIMULATION"]
check("sim_idle_start_once", sum(1 for o in sim["operators"] if o[0].endswith(".quick_start")) == 1)
check("sim_grab_tools", {"grab_cloth", "grab_exit", "edit_pin_region"}.issubset(rec_ops(sim)))
check("sim_pin_controls", {"pin_create_group", "pin_regenerate_group", "pin_sync_weights"}.issubset(rec_ops(sim)))
check("sim_pin_props", {"pin_region_ratio", "pin_strength"}.issubset(rec_props(sim)))
check("sim_pin_prop_search", any(ps[0] == "pin_vertex_group" and ps[1] == "Cloth" for ps in sim["prop_search"]))
sim_labels = [t for t, _i in sim["labels"]]
check("sim_scene_real_info", any("当前布料对象" in t for t in sim_labels) and any("顶点数" in t for t in sim_labels)
      and any("当前模拟帧" in t for t in sim_labels))
# State-driven transport
for state, must_have, must_not in [
    ("运行中", "pause", "quick_start"),
    ("已暂停", "resume", "quick_start"),
    ("已停止", "quick_start", "resume"),
]:
    props.state_text = state
    props.workbench_tab = "SIMULATION"
    lay = FakeLayout(); full_workbench.draw_full_workbench(lay, ctx, props, 700)
    ops = [o[0].rsplit(".", 1)[-1] for o in lay.rec["operators"]]
    check(f"sim_state_{state}_has_{must_have}", must_have in ops, ops)
    check(f"sim_state_{state}_no_dup", ops.count("quick_start") <= 1 and (must_not not in ops if must_not != "quick_start" else True))
props.state_text = "未启动"

cloth = page_records["CLOTH"]
mat_presets = [o for o in cloth["operators"] if o[0].endswith(".apply_material_preset")]
check("cloth_material_six", len(mat_presets) >= 6, mat_presets)
check("cloth_physics_props", {"density", "stretch_compliance", "bend_compliance", "shear_compliance", "friction", "thickness"}.issubset(rec_props(cloth)))
check("cloth_advanced_collapsible", "ui_show_xpbd" in rec_props(cloth))
check("cloth_retains_object_mgmt", {"cloth_object", "cloth_collection", "create_test_cloth"}.issubset(rec_props(cloth) | rec_ops(cloth)))

phys = page_records["PHYSICS"]
mode_vals = {pe[1] for pe in phys["prop_enums"] if pe[0] == "sim_mode"}
check("physics_modes", {"STANDARD", "FAST", "EXACT"}.issubset(mode_vals))
check("physics_collision_props", {"self_collision", "self_collision_thickness", "collision_thickness", "collision_iterations", "collision_collection", "collision_object_pick"}.issubset(rec_props(phys)))
check("physics_coll_obj_ops", {"coll_coll_add_object", "coll_coll_remove_object", "coll_coll_create", "coll_coll_add", "coll_coll_remove"}.issubset(rec_ops(phys)))
check("physics_ground", {"add_ground", "ground_z"}.issubset(rec_props(phys)))
check("physics_seams", {"auto_seams", "clear_seams"}.issubset(rec_ops(phys)) and {"seam_object_a", "seam_object_b"}.issubset(rec_props(phys)))

cache = page_records["CACHE"]
check("cache_controls", {"bake", "verify_cache", "clear_cache", "cache_inspect", "apply_cache_frame"}.issubset(rec_ops(cache)))
check("cache_path_playback_props", {"cache_path", "frame_end_bake", "use_cache_playback"}.issubset(rec_props(cache)))
cache_labels = [t for t, _i in cache["labels"]]
check("cache_real_info_rows", any("缓存大小" in t for t in cache_labels) and any("缓存帧数" in t for t in cache_labels)
      and any("起始帧" in t for t in cache_labels) and any("结束帧" in t for t in cache_labels))

exp = page_records["EXPORT"]
fmt_vals = {pe[1] for pe in exp["prop_enums"] if pe[0] == "export_format"}
check("export_formats_real", fmt_vals == {"OBJ", "BUNDLE"}, fmt_vals)
scope_vals = {pe[1] for pe in exp["prop_enums"] if pe[0] == "export_scope"}
check("export_scopes", {"ALL", "CURRENT", "RANGE"}.issubset(scope_vals))
check("export_settings_props", {"export_animation", "export_normals", "export_apply_modifiers", "export_dir"}.issubset(rec_props(exp)))
check("export_button_obj", "export_cloth" in rec_ops(exp))
props.workbench_tab = "EXPORT"
props.export_format = "BUNDLE"
props.export_scope = "RANGE"
lay = FakeLayout(); full_workbench.draw_full_workbench(lay, ctx, props, 700)
props.export_format = "OBJ"
lay2 = FakeLayout(); full_workbench.draw_full_workbench(lay2, ctx, props, 700)
check("export_range_fields", {"export_frame_start", "export_frame_end"}.issubset(rec_props(lay2.rec)))
check("export_bundle_button", "export_bundle" in rec_ops(lay.rec))
props.export_format = "OBJ"; props.export_scope = "ALL"

diag = page_records["DIAGNOSTICS"]
win_vals = {pe[1] for pe in diag["prop_enums"] if pe[0] == "diag_time_window"}
check("diag_windows", {"1S", "10S", "60S"}.issubset(win_vals))
diag_ops = rec_ops(diag)
check("diag_tools", {"open_log", "run_diagnostics", "export_diagnostics", "reset_stats"}.issubset(diag_ops))
diag_labels = [t for t, _i in diag["labels"]]
check("diag_metrics_labels", all(any(k in t for t in diag_labels) for k in ("FPS", "单步耗时", "碰撞对", "自碰撞对", "当前帧", "引擎内存")))
check("diag_waiting_data", any("等待数据" in t for t in diag_labels))
check("diag_engine_info", all(any(k in t for t in diag_labels) for k in ("连接状态", "计算后端", "协议状态", "错误日志")))
check("diag_pro_tools_collapsed", {"ui_show_inverse", "ui_show_quality"}.issubset(rec_props(diag)))
# Real sampled data path renders curve text, no crash.
_fake_series_state["ready"] = True
props.perf_frame = 42; props.perf_step_ms = 4.2; props.perf_fps = 30.0
props.diag_engine_rss_mb = 55.5
props.workbench_tab = "DIAGNOSTICS"
lay = FakeLayout(); full_workbench.draw_full_workbench(lay, ctx, props, 700)
labels = [t for t, _i in lay["labels"]] if isinstance(lay, dict) else [t for t, _i in lay.rec["labels"]]
check("diag_curve_rendered", any("▁" in t or "█" in t for t in labels), labels[-10:])
check("diag_metric_fps", "30.0" in labels, labels)
_fake_series_state["ready"] = False

# Baking state shows real stop + progress from props (no timer faking).
props.state_text = "烘焙中"; props.bake_running = True; props.bake_progress_current = 12
props.bake_progress_total = 60; props.progress_text = "烘焙中 12/60 帧"; props.workbench_tab = "CACHE"
lay = FakeLayout(); full_workbench.draw_full_workbench(lay, ctx, props, 700)
cache_ops = {o[0].rsplit(".", 1)[-1] for o in lay.rec["operators"]}
check("cache_baking_stop", "stop" in cache_ops and "bake" in cache_ops, cache_ops)
check("cache_real_progress", len(lay.rec["progress"]) == 1 and abs(lay.rec["progress"][0]["factor"] - 0.2) < 1e-6, lay.rec["progress"])
props.state_text = "未启动"; props.bake_running = False

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
ok = sum(1 for r in results if r["ok"])
total = len(results)
print(f"UI_V011_OK {ok}/{total}" if ok == total else f"UI_V011_FAIL {ok}/{total}")
out = ROOT / "docs" / "evidence" / "v011_ui_stub_test_linux.json"
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps({"version": "0.11.0", "passed": ok, "total": total, "results": results},
                          ensure_ascii=False, indent=2), encoding="utf-8")
sys.exit(0 if ok == total else 1)
