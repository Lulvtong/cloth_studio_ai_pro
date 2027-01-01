"""v0.11.0 six-page workbench: brand top bar + left nav + native page cards.

The dedicated "Cloth Studio" workspace (680px sidebar from the bundled layout
template) shows the full reference-style layout: persistent top bar with brand,
version, real engine state/backend and settings; a vertical six-entry navigation
with native active highlight; the active page in the main column; and a live
status/footer bar.  Any sidebar wider than 620px gets the same layout.  Narrow
sidebars use the compact same-page fallback in quick_panel.py.
"""
from __future__ import annotations

from . import design, modules


def draw_top_bar(layout, props, units: int = 60, compact: bool = False):
    """Always-visible header: brand, version, real state/backend, settings."""
    box = layout.box()
    if compact:
        row = box.row(align=True)
        row.label(text="Cloth Studio AI Pro", icon="MOD_CLOTH")
        row.label(text=f"v{design.ADDON_VERSION}")
        row.prop_enum(props, "workbench_tab", value="DIAGNOSTICS", text="设置", icon="SETTINGS")
        row = box.row(align=True)
        row.label(text=f"{design.state_text(props)} · {design.backend_chip(props)}",
                  icon=design.state_icon(props))
    else:
        row = box.row(align=True)
        brand_split = row.split(factor=0.34, align=True)
        brand_split.label(text="Cloth Studio AI Pro", icon="MOD_CLOTH")
        tail = brand_split.row(align=True)
        tail.label(text=f"v{design.ADDON_VERSION}")
        tail.label(text=f"{design.state_text(props)} · {design.backend_chip(props)}",
                   icon=design.state_icon(props))
        tail.prop_enum(props, "workbench_tab", value="DIAGNOSTICS", text="设置", icon="SETTINGS")
        tail.operator("cloth_studio_ai_pro.leave_workbench", text="", icon="LOOP_BACK")
    return box


# Backwards-compatible alias used by older docs/tests.
_draw_brand_bar = draw_top_bar


def _draw_error_banner(layout, props, units):
    error = str(getattr(props, "last_error", "") or "").strip()
    if not error:
        return
    box = layout.box()
    box.label(text="错误", icon="ERROR")
    design.wrap_label(box, error, max(18, int(units)), icon="ERROR", max_lines=4)


def _draw_nav_vertical(layout, props):
    nav = layout.column(align=True)
    for item in design.WORKBENCH_TABS:
        row = nav.row(align=True)
        row.scale_y = 1.45
        row.prop_enum(props, "workbench_tab", value=item["key"],
                      text=item["label"], icon=item["icon"])
    return nav


def _draw_nav_grid(layout, props):
    grid = layout.column(align=True)
    items = design.WORKBENCH_TABS
    for i in range(0, len(items), 2):
        row = grid.row(align=True)
        row.scale_y = 1.22
        for item in items[i:i + 2]:
            row.prop_enum(props, "workbench_tab", value=item["key"],
                          text=item["label"], icon=item["icon"])
    return grid


def _draw_page_header(layout, props, units):
    tab = design.active_tab(props)
    row = layout.row(align=True)
    row.scale_y = 1.12
    row.label(text=tab["title"], icon=tab["icon"])


def draw_full_workbench(layout, context, props, width, width_units: int | None = None):
    total_width = max(320, int(width))
    draw_top_bar(layout, props, width_units or design.wrap_units_for_width(total_width), compact=False)
    _draw_error_banner(layout, props, width_units or design.wrap_units_for_width(total_width))

    nav_factor = 0.155
    main_width = max(240, int(total_width * (1.0 - nav_factor)))
    main_units = design.wrap_units_for_width(main_width)
    two_cols = main_width >= design.TWO_COL_THRESHOLD

    split = layout.split(factor=nav_factor, align=True)
    nav_col = split.column(align=True)
    main_col = split.column(align=True)
    _draw_nav_vertical(nav_col, props)
    _draw_page_header(main_col, props, main_units)

    key = design.active_tab_key(props)
    drawer = modules.TAB_DRAWERS.get(key, modules.draw_simulation)
    drawer(main_col, context, props, main_units, two_cols, compact=False)
    modules.draw_bottom_monitor(layout, props, width_units or design.wrap_units_for_width(total_width),
                                compact=False, context=context)
