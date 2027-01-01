"""Headless structural check for the Cloth Studio AI Pro sidebar layout.

Runs the real panel draw() functions against a recording fake UILayout inside
Blender (no window needed), validating that:
- every panel registers and its child-panel links are valid;
- every drawn operator idname and icon name exists in this Blender build;
- every drawn property exists on the registered PropertyGroup;
- the Simulation main panel stays compact (advanced settings live in children);
- display-width wrapping produces lines no wider than the requested budget.

Usage:
  blender --background --python tools/blender_ui_check.py -- --out /tmp/ui.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import bpy

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import blender_addon  # noqa: E402
from blender_addon import panels  # noqa: E402

ERRORS: list[str] = []


def _icon_names() -> set[str]:
    fn = bpy.types.UILayout.bl_rna.functions.get("label")
    return {it.identifier for it in fn.parameters["icon"].enum_items}


def _operator_names() -> set[str]:
    return set(dir(bpy.ops.cloth_studio_ai_pro))


class RecordingLayout:
    """Minimal UILayout stand-in recording what each panel draws."""

    def __init__(self, panel_name: str, events: list, icons: set[str], ops: set[str]):
        self.panel_name = panel_name
        self.events = events
        self.icons = icons
        self.ops = ops
        self.use_property_split = False
        self.use_property_decorate = True
        self.scale_y = 1.0
        self.enabled = True

    def _child(self):
        return RecordingLayout(self.panel_name, self.events, self.icons, self.ops)

    def column(self, align=False):
        self.events.append(("layout", self.panel_name, "column", {"align": bool(align)}))
        return self._child()

    def row(self, align=False):
        self.events.append(("layout", self.panel_name, "row", {"align": bool(align)}))
        return self._child()

    def box(self):
        self.events.append(("layout", self.panel_name, "box", {}))
        return self._child()

    def label(self, text="", icon=None, **kwargs):
        if icon and icon not in self.icons:
            ERRORS.append(f"{self.panel_name}: unknown label icon {icon!r}")
        self.events.append(("label", self.panel_name, str(text), icon))

    def prop(self, data, prop, **kwargs):
        bl_rna = getattr(data, "bl_rna", None)
        if bl_rna is None or prop not in bl_rna.properties:
            ERRORS.append(f"{self.panel_name}: unknown property {prop!r}")
        self.events.append(("prop", self.panel_name, str(prop)))

    def operator(self, idname, text=None, icon=None, **kwargs):
        if not str(idname).startswith("cloth_studio_ai_pro."):
            ERRORS.append(f"{self.panel_name}: unexpected operator {idname!r}")
        else:
            op = str(idname).split(".", 1)[1]
            if op not in self.ops:
                ERRORS.append(f"{self.panel_name}: unknown operator {idname!r}")
        if icon and icon not in self.icons:
            ERRORS.append(f"{self.panel_name}: unknown operator icon {icon!r}")
        self.events.append(("operator", self.panel_name, str(idname), text or "", icon))

    def separator(self):
        self.events.append(("layout", self.panel_name, "separator", {}))


class FakePanel:
    layout: RecordingLayout

    def _props(self, context):
        return context.scene.cloth_studio


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="")
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    args = ap.parse_args(argv)

    blender_addon.register()
    icons = _icon_names()
    ops = _operator_names()
    events: list = []
    panel_records = []
    ctx = bpy.context
    # Exercise the non-fatal warning section in Diagnostics.
    ctx.scene.cloth_studio.last_warning = "示例告警：OpenCL 运行时失败，已自动回退 CPU"
    for cls in panels.CLASSES:
        events.clear()
        fake = FakePanel()
        fake.layout = RecordingLayout(cls.bl_idname, events, icons, ops)
        try:
            cls.draw(fake, ctx)
        except Exception as exc:  # noqa: BLE001
            ERRORS.append(f"{cls.bl_idname}: draw raised {type(exc).__name__}: {exc}")
        props = [e[2] for e in events if e[0] == "prop"]
        labels = [e for e in events if e[0] == "label"]
        ops_used = [e[2] for e in events if e[0] == "operator"]
        panel_records.append({
            "id": cls.bl_idname,
            "label": cls.bl_label,
            "parent": getattr(cls, "bl_parent_id", ""),
            "default_closed": "DEFAULT_CLOSED" in getattr(cls, "bl_options", set()),
            "prop_count": len(props),
            "props": props,
            "label_count": len(labels),
            "label_texts": [e[2] for e in labels],
            "operators": sorted(set(ops_used)),
        })

    # Contract checks for the layout redesign.
    by_id = {p["id"]: p for p in panel_records}
    sim = by_id.get("CLOTHSTUDIO_PT_simulation", {})
    if sim.get("prop_count", 99) > 1:
        ERRORS.append("Simulation main panel should only carry grab radius, not advanced physics/material props")
    for pid in ("CLOTHSTUDIO_PT_sim_physics", "CLOTHSTUDIO_PT_sim_material",
                "CLOTHSTUDIO_PT_sim_seams", "CLOTHSTUDIO_PT_sim_inverse"):
        rec = by_id.get(pid)
        if rec is None:
            ERRORS.append(f"missing child panel {pid}")
        elif not rec["default_closed"] or rec["parent"] != "CLOTHSTUDIO_PT_simulation":
            ERRORS.append(f"{pid} should be a DEFAULT_CLOSED child of Simulation")
    if [p["id"] for p in panel_records if not p["parent"]][:6] != [
        "CLOTHSTUDIO_PT_engine", "CLOTHSTUDIO_PT_setup", "CLOTHSTUDIO_PT_simulation",
        "CLOTHSTUDIO_PT_collision", "CLOTHSTUDIO_PT_cache", "CLOTHSTUDIO_PT_diagnostics",
    ]:
        ERRORS.append("top-level panel order should be Engine -> Cloth -> Simulation -> Collision -> Cache -> Diagnostics")
    cache_rec = by_id.get("CLOTHSTUDIO_PT_cache", {})
    if "cloth_studio_ai_pro.verify_cache" not in cache_rec.get("operators", []):
        ERRORS.append("Cache panel should expose cloth_studio_ai_pro.verify_cache")
    diag_rec = by_id.get("CLOTHSTUDIO_PT_diagnostics", {})
    if not any("引擎内存" in text for text in diag_rec.get("label_texts", [])):
        ERRORS.append("Diagnostics panel should show an engine memory line")
    if not any("最近告警" in text for text in diag_rec.get("label_texts", [])):
        ERRORS.append("Diagnostics panel should show a last-warning section when last_warning is set")
    if "示例告警" not in " ".join(diag_rec.get("label_texts", [])):
        ERRORS.append("Diagnostics panel should render the last_warning text")
    props_available = bpy.context.scene.cloth_studio.bl_rna.properties
    for prop_name in ("diag_engine_rss_mb", "diag_engine_peak_mb", "last_error_detail",
                      "last_warning", "cache_busy"):
        if prop_name not in props_available:
            ERRORS.append(f"missing property {prop_name}")

    # Display-width wrapping sanity (CJK glyphs count as width 2).
    wrap_checks = []
    for sample, width in [
        ("实时优先：帧率不足时自动降低内部精度保持跟手，性能足够后恢复；需要严格按上方参数逐帧计算时请关闭。", 50),
        ("一键准备并开始：提交当前场景并开始模拟。恢复初始状态：停止并回到最开始的布料形状。", 50),
        ("//csp_export/very/long/example/path/pattern.json", 50),
    ]:
        lines = panels._wrap_text(sample, width)
        widths = [sum(panels._char_width(ch) for ch in line) for line in lines]
        wrap_checks.append({"width": width, "line_widths": widths, "lines": lines})
        if max(widths, default=0) > width:
            ERRORS.append(f"wrap exceeded width {width}: {widths}")

    out = {
        "ok": not ERRORS,
        "blender_version": bpy.app.version_string,
        "panel_count": len(panel_records),
        "panels": panel_records,
        "wrap_checks": wrap_checks,
        "errors": ERRORS,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if args.out:
        Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2))
    try:
        blender_addon.unregister()
    except Exception:
        pass
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
