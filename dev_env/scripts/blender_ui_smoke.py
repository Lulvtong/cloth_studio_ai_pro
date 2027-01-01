"""Headless v0.11 workbench/UI registration check (replaces stale legacy UI helper).

Run:
  blender --background --factory-startup --python dev_env/scripts/blender_ui_smoke.py -- --out dev_env/reports/blender_ui_check.json
"""
from __future__ import annotations

import argparse
import importlib
import json
import sys
import traceback
from pathlib import Path

import bpy

ROOT = Path(__file__).resolve().parents[2]
REQUIRED_TABS = {"SIMULATION", "CLOTH", "PHYSICS", "CACHE", "EXPORT", "DIAGNOSTICS"}
REQUIRED_PROPS = [
    "cloth_object", "workbench_tab", "pin_vertex_group", "pin_status",
    "engine_info", "state_text", "perf_frame", "perf_fps", "perf_step_ms",
    "perf_backend", "cache_status", "export_format", "export_scope",
]


def main() -> int:
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "dev_env" / "reports" / "blender_ui_check.json"))
    args = ap.parse_args(argv)
    out = Path(args.out)
    if not out.is_absolute():
        out = ROOT / out
    out.parent.mkdir(parents=True, exist_ok=True)
    report = {"ok": False, "steps": {}, "errors": [], "blender_version": bpy.app.version_string}
    mod = None
    try:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        mod = importlib.import_module("blender_addon")
        mod.register()
        props = bpy.context.scene.cloth_studio
        tabs = {item.identifier for item in props.bl_rna.properties["workbench_tab"].enum_items}
        missing_tabs = sorted(REQUIRED_TABS - tabs)
        report["steps"]["tabs"] = {"ok": not missing_tabs, "tabs": sorted(tabs), "missing": missing_tabs}
        missing_props = [p for p in REQUIRED_PROPS if not hasattr(props, p)]
        report["steps"]["properties"] = {"ok": not missing_props, "missing": missing_props}
        ops = [n for n in dir(bpy.ops.cloth_studio_ai_pro) if not n.startswith("_")]
        report["steps"]["operators"] = {"ok": len(ops) >= 25, "count": len(ops)}
        panels = getattr(mod, "panels", None)
        panel_classes = getattr(panels, "CLASSES", []) if panels else []
        report["steps"]["panels"] = {"ok": len(panel_classes) >= 1, "count": len(panel_classes)}
        compile_errors = []
        for p in (ROOT / "blender_addon").rglob("*.py"):
            try:
                compile(p.read_text(encoding="utf-8"), str(p), "exec")
            except Exception as exc:  # noqa: BLE001
                compile_errors.append(f"{p.relative_to(ROOT)}: {exc}")
        report["steps"]["python_compile"] = {"ok": not compile_errors, "errors": compile_errors}
        report["ok"] = all(v.get("ok") for v in report["steps"].values())
    except Exception as exc:  # noqa: BLE001
        report["errors"].append({"error": f"{type(exc).__name__}: {exc}", "traceback": traceback.format_exc()})
    finally:
        try:
            if mod is not None:
                mod.unregister()
        except Exception as exc:  # noqa: BLE001
            report["errors"].append({"unregister_error": str(exc)})
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("UI_REPORT_PATH=" + str(out))
        print("SMOKE_OK=" + str(bool(report.get("ok"))))
    if not report.get("ok"):
        sys.exit(1)
    return 0


if __name__ == "__main__":
    main()
