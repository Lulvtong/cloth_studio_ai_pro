"""Workspace template handling for the v0.11.0 six-page workbench.

Blender 5.2 does not expose Region.width / Area.width to Python (read-only), so
a 680px-wide workbench sidebar cannot be created by changing a property.  The
add-on ships a prebuilt "Cloth Studio" workspace template with a wide UI region
and appends only that workspace into the user's current file.  The operator
then switches to it and a short timer ensures the sidebar is visible and the
"布料" panel category is active.

Fallback: if the template file is missing or rejected by a future Blender, a
duplicate of the current workspace is created instead; the workbench degrades
to single-column mode there.  Scene data, undo history and user workspaces are
never replaced or deleted.
"""
from __future__ import annotations

from pathlib import Path

import bpy

from . import design

ASSET_PATH = Path(__file__).resolve().parent / "assets" / "workbench_layout_wide.blend"
_finalize_state: dict[str, dict] = {}


def template_path() -> Path:
    return ASSET_PATH


def _append_workspace():
    path = template_path()
    if not path.is_file():
        return None, f"missing_template:{path}"
    try:
        with bpy.data.libraries.load(str(path), link=False) as (data_from, data_to):
            names = [str(n) for n in (getattr(data_from, "workspaces", None) or [])]
            match = design.WORKSPACE_NAME if design.WORKSPACE_NAME in names else None
            if match is None:
                match = next((n for n in names if "Cloth Studio" in n), None)
            if match is None:
                return None, "template_has_no_workspace"
            data_to.workspaces = [match]
        loaded = [w for w in (getattr(data_to, "workspaces", None) or []) if w is not None]
    except Exception as exc:  # noqa: BLE001 - report readable fallback reason
        return None, f"append_failed:{exc}"
    if not loaded:
        return None, "template_load_returned_none"
    ws = loaded[0]
    try:
        if getattr(ws, "name", "") != design.WORKSPACE_NAME:
            if bpy.data.workspaces.get(design.WORKSPACE_NAME) is None:
                ws.name = design.WORKSPACE_NAME
    except Exception:
        pass
    return ws, ""


def _duplicate_workspace(window):
    before = set(bpy.data.workspaces)
    try:
        with bpy.context.temp_override(window=window):
            result = bpy.ops.workspace.duplicate()
    except Exception as exc:  # noqa: BLE001
        return None, f"duplicate_failed:{exc}"
    if "FINISHED" not in (result or set()):
        return None, "duplicate_not_finished"
    created = [w for w in bpy.data.workspaces if w not in before]
    if not created:
        return None, "duplicate_returned_none"
    ws = created[0]
    try:
        ws.name = design.WORKSPACE_NAME
    except Exception:
        pass
    return ws, ""


def _arm_finalize(ws_name: str) -> None:
    _finalize_state[ws_name] = {"attempts": 0}
    try:
        if bpy.app.timers.is_registered(_finalize_tick):
            bpy.app.timers.unregister(_finalize_tick)
    except Exception:
        pass
    try:
        bpy.app.timers.register(_finalize_tick, first_interval=0.15)
    except Exception:
        pass


def _finalize_tick():
    """Wait for the deferred workspace switch, then reveal/focus the sidebar."""
    if not _finalize_state:
        return None
    try:
        windows = list(getattr(getattr(bpy.context, "window_manager", None), "windows", ()) or ())
    except Exception:
        windows = []
    for ws_name in list(_finalize_state.keys()):
        state = _finalize_state[ws_name]
        found_active = False
        for win in windows:
            try:
                cur = getattr(win, "workspace", None)
                if cur is None or getattr(cur, "name", "") != ws_name:
                    continue
                found_active = True
                screen = getattr(win, "screen", None)
                for area in (getattr(screen, "areas", None) or []):
                    if getattr(area, "type", "") != "VIEW_3D":
                        continue
                    for space in (getattr(area, "spaces", None) or []):
                        if getattr(space, "type", "") == "VIEW_3D":
                            try:
                                space.show_region_ui = True
                            except Exception:
                                pass
                    for region in (getattr(area, "regions", None) or []):
                        if getattr(region, "type", "") == "UI":
                            try:
                                region.active_panel_category = design.CATEGORY
                            except Exception:
                                pass
                    try:
                        area.tag_redraw()
                    except Exception:
                        pass
            except Exception:
                continue
        state["attempts"] = int(state.get("attempts", 0)) + 1
        if found_active and state["attempts"] >= 2:
            del _finalize_state[ws_name]
        elif state["attempts"] > 32:
            del _finalize_state[ws_name]
    if not _finalize_state:
        return None
    return 0.12


def open_workbench(context, props) -> dict:
    window = getattr(context, "window", None) or getattr(bpy.context, "window", None)
    if window is None:
        raise RuntimeError("需要活动的 Blender 窗口")
    current = getattr(getattr(window, "workspace", None), "name", "") or ""
    if current and current != design.WORKSPACE_NAME:
        props.ui_previous_workspace = current

    warnings: list[str] = []
    created = False
    ws = bpy.data.workspaces.get(design.WORKSPACE_NAME)
    if ws is None:
        ws, err = _append_workspace()
        if ws is not None:
            created = True
        elif err:
            warnings.append(err)
    if ws is None:
        ws, err = _duplicate_workspace(window)
        if ws is None:
            raise RuntimeError(err or "无法创建工作台工作区")
        warnings.append("fallback_duplicate")
    window.workspace = ws
    _arm_finalize(str(ws.name))
    return {"workspace": str(ws.name), "created": created, "warnings": warnings}


def leave_workbench(context, props) -> dict:
    window = getattr(context, "window", None) or getattr(bpy.context, "window", None)
    if window is None:
        raise RuntimeError("需要活动的 Blender 窗口")
    current = getattr(window, "workspace", None)
    target = None
    previous = str(getattr(props, "ui_previous_workspace", "") or "")
    if previous:
        cand = bpy.data.workspaces.get(previous)
        if cand is not None and cand != current:
            target = cand
    if target is None:
        for name in ("Layout", "布局", "Shading", "着色", "Modeling", "建模"):
            cand = bpy.data.workspaces.get(name)
            if cand is not None and cand != current:
                target = cand
                break
    if target is None:
        for cand in bpy.data.workspaces:
            if cand != current and getattr(cand, "name", "") != design.WORKSPACE_NAME:
                target = cand
                break
    if target is None:
        raise RuntimeError("没有可返回的工作区")
    window.workspace = target
    _arm_finalize(str(target.name))
    return {"workspace": str(target.name)}


def unregister_workspace_ui() -> None:
    _finalize_state.clear()
    try:
        if bpy.app.timers.is_registered(_finalize_tick):
            bpy.app.timers.unregister(_finalize_tick)
    except Exception:
        pass
