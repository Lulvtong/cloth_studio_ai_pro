"""Cloth Studio AI Pro - Blender 5.2+ extension front-end.

The add-on is pure Python and talks to the bundled independent C++ engine
(`cloth_engine`) over a named pipe (Windows) or Unix Domain Socket (Linux).
"""
from __future__ import annotations

import importlib

import bpy

__version__ = "0.11.0"

if "_modules_loaded" in locals():
    importlib.reload(runtime)
    importlib.reload(properties)
    from .ui import design, modules, quick_panel, full_workbench, workspace
    importlib.reload(design)
    importlib.reload(modules)
    importlib.reload(quick_panel)
    importlib.reload(full_workbench)
    importlib.reload(workspace)
    importlib.reload(operators)
    importlib.reload(panels)
    importlib.reload(playback)
else:
    from . import runtime
    from . import properties
    from .ui import design, modules, quick_panel, full_workbench, workspace
    from . import operators
    from . import panels
    from .cache import playback

    _modules_loaded = True


def register():
    properties.register_properties()
    for cls in operators.CLASSES:
        bpy.utils.register_class(cls)
    for cls in panels.CLASSES:
        bpy.utils.register_class(cls)
    playback.register_handlers()


def unregister():
    playback.unregister_handlers()
    try:
        workspace.unregister_workspace_ui()
    except Exception:
        pass
    try:
        if bpy.app.timers.is_registered(runtime._timer_tick):
            bpy.app.timers.unregister(runtime._timer_tick)
    except Exception:
        pass
    runtime.reset_runtime()
    for cls in reversed(panels.CLASSES):
        bpy.utils.unregister_class(cls)
    for cls in reversed(operators.CLASSES):
        bpy.utils.unregister_class(cls)
    properties.unregister_properties()
