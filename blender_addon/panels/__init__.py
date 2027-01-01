"""Single native panel dispatcher for the v0.11.0 six-page workbench.

Architecture
------------
* Dedicated "Cloth Studio" workspace / wide sidebar (>=620px): persistent top
  bar (brand, version, real engine status/backend, settings), vertical six-page
  navigation (模拟 / 布料 / 物理 / 缓存 / 导出 / 诊断) with native active
  highlight, two-column page cards and live footer.  The actual drawing lives in
  ``ui/full_workbench.py`` and ``ui/modules.py``.
* Default narrow N-panel (<620px): compact same top bar plus a 2x3 native page
  grid and the active page's real controls (no static mockups), plus the CTA
  into the wide workspace.

This module keeps the single native panel registration and compatibility
constants only.
"""
from __future__ import annotations

import bpy

from ..ui import design, full_workbench, quick_panel

try:  # Package import (normal Blender addon registration).
    from .. import __version__ as ADDON_VERSION
except Exception:  # pragma: no cover - isolated module import in tests.
    ADDON_VERSION = "0.11.0"

CATEGORY_WORKBENCH = design.CATEGORY
ROOT_PANEL_ID = design.PANEL_ID
ROOT_PANEL_LABEL = design.PANEL_LABEL
WORKBENCH_TABS = design.WORKBENCH_TABS
TAB_KEYS = design.TAB_KEYS
MODULE_LABELS = design.MODULE_LABELS

# Compatibility helpers retained for docs/scripts written against v0.9.x.
wrap_text = design.wrap_text
_wrap_text = design.wrap_text


def _region_width(context) -> int:
    try:
        region = getattr(context, "region", None)
        width = int(getattr(region, "width", 0) or 0)
        return width if width > 0 else 280
    except Exception:
        return 280


def layout_mode(context, props=None, width=None) -> str:
    """Return ``"full"`` in the dedicated workspace/wide sidebar, else ``"quick"``."""
    w = _region_width(context) if width is None else int(width)
    ws_name = ""
    try:
        win = getattr(context, "window", None)
        ws = getattr(win, "workspace", None)
        ws_name = str(getattr(ws, "name", "") or "")
    except Exception:
        ws_name = ""
    if ws_name == design.WORKSPACE_NAME:
        return "full"
    if w >= design.FULL_WIDTH_THRESHOLD:
        return "full"
    return "quick"


class _BasePanel:
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"

    @staticmethod
    def _props(context):
        return context.scene.cloth_studio


class CLOTHSTUDIO_PT_wb_root(_BasePanel, bpy.types.Panel):
    bl_idname = ROOT_PANEL_ID
    bl_label = ROOT_PANEL_LABEL
    bl_category = CATEGORY_WORKBENCH
    bl_order = 10

    def draw(self, context):
        layout = self.layout
        props = self._props(context)
        width = _region_width(context)
        mode = layout_mode(context, props, width)
        if mode == "full":
            full_workbench.draw_full_workbench(layout, context, props, width)
        else:
            quick_panel.draw_quick_panel(layout, context, props, width)


CLASSES = (CLOTHSTUDIO_PT_wb_root,)
