"""Compact six-page fallback for narrow N-panels (v0.11.0).

Blender's stock 220-280px sidebar cannot host a side-by-side vertical nav and
main column, so the same six pages are exposed as a native 2x3 enum grid with
the active page highlighted by Blender, followed by the active page's real
controls and the CTA into the wide Cloth Studio workspace.  Every value is
bound to the same PropertyGroup/Operator/runtime source as the full workbench.
"""
from __future__ import annotations

from . import design, full_workbench, modules


def draw_quick_panel(layout, context, props, width, width_units: int | None = None):
    units = int(width_units) if width_units is not None else design.wrap_units_for_width(width)
    full_workbench.draw_top_bar(layout, props, units, compact=True)
    full_workbench._draw_error_banner(layout, props, units)
    full_workbench._draw_nav_grid(layout, props)

    row = design.primary_row(layout, 1.2)
    row.operator("cloth_studio_ai_pro.open_workbench",
                 text="打开 Cloth Studio 工作台", icon="WORKSPACE")

    full_workbench._draw_page_header(layout, props, units)
    key = design.active_tab_key(props)
    drawer = modules.TAB_DRAWERS.get(key, modules.draw_simulation)
    drawer(layout, context, props, units, False, compact=True)
    modules.draw_bottom_monitor(layout, props, units, compact=True, context=context)
