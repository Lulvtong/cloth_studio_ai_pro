"""Design tokens, state helpers and native layout primitives for v0.11.0.

The six-page UI is built exclusively from Blender-native widgets (boxes,
columns, rows, properties, enum buttons, operators).  Blender's theme system
does not let an add-on paint arbitrary rounded cards or custom canvases, so
visual hierarchy comes from consistent native grouping, icons, emphasis,
compact spacing and real topology/profile charts drawn from sampled engine
telemetry.  No widget here fabricates values or static screenshots.
"""
from __future__ import annotations

import re
import unicodedata

try:  # Normal add-on import.
    from .. import __version__ as ADDON_VERSION
except Exception:  # pragma: no cover - isolated unit-test import
    ADDON_VERSION = "0.11.0"

CATEGORY = "布料"
PANEL_ID = "CLOTHSTUDIO_PT_wb_root"
PANEL_LABEL = "Cloth Studio AI Pro"
WORKSPACE_NAME = "Cloth Studio"
FULL_WIDTH_THRESHOLD = 620
TWO_COL_THRESHOLD = 500

# Six pages in the exact requested order.  In the wide workbench they are
# rendered as a left vertical navigation column; narrow sidebars degrade to a
# compact 3x2 native enum grid (still six distinct pages, same active blue state).
WORKBENCH_TABS = (
    {"key": "SIMULATION", "label": "模拟", "icon": "PLAY",
     "title": "模拟", "subtitle": "运行控制 · Grab 抓取 · 固定顶点组 · 场景信息"},
    {"key": "CLOTH", "label": "布料", "icon": "OUTLINER_OB_MESH",
     "title": "布料", "subtitle": "材质预设 · 物理参数 · 高级 XPBD 参数"},
    {"key": "PHYSICS", "label": "物理", "icon": "MOD_PHYSICS",
     "title": "物理", "subtitle": "模拟模式 · 碰撞设置 · 碰撞对象 · 地面 · Seams"},
    {"key": "CACHE", "label": "缓存", "icon": "REC",
     "title": "缓存", "subtitle": "路径 · 烘焙/停止 · 回放 · 校验清理 · 缓存信息"},
    {"key": "EXPORT", "label": "导出", "icon": "EXPORT",
     "title": "导出", "subtitle": "真实格式 · 范围/动画/法线/修改器 · 当前目录"},
    {"key": "DIAGNOSTICS", "label": "诊断", "icon": "SETTINGS",
     "title": "诊断与设置", "subtitle": "性能监控 · 真实曲线 · 诊断工具 · 引擎信息"},
)
TAB_BY_KEY = {item["key"]: item for item in WORKBENCH_TABS}
TAB_KEYS = tuple(item["key"] for item in WORKBENCH_TABS)
MODULE_LABELS = {item["key"]: item["label"] for item in WORKBENCH_TABS}


def state_key(props) -> str:
    text = str(getattr(props, "state_text", "") or "未启动")
    if "错误" in text or "失败" in text:
        return "ERROR"
    if "烘焙" in text or bool(getattr(props, "bake_running", False)):
        return "BAKING"
    if "运行" in text:
        return "RUNNING"
    if "暂停" in text:
        return "PAUSED"
    if "停止" in text:
        return "STOPPED"
    if "就绪" in text or "已连接" in text:
        return "READY"
    return "IDLE"


def state_text(props) -> str:
    return str(getattr(props, "state_text", "") or "未启动")


def state_icon(props_or_key) -> str:
    key = props_or_key if isinstance(props_or_key, str) else state_key(props_or_key)
    return {
        "ERROR": "ERROR",
        "BAKING": "REC",
        "RUNNING": "PLAY",
        "PAUSED": "PAUSE",
        "STOPPED": "CANCEL",
        "READY": "CHECKMARK",
        "IDLE": "INFO",
    }.get(key, "INFO")


def is_session_active(props) -> bool:
    """True while a live run is paused/running or a bake is in progress.

    Physics/material/collision parameters are submitted when a scene is
    prepared, so they are disabled with a real LOCKED badge during an active
    session; safe actions (pause/step/stop/grab/pin sync) stay live.
    """
    return state_key(props) in ("RUNNING", "PAUSED", "BAKING")


def is_running(props) -> bool:
    return state_key(props) == "RUNNING"


def is_paused(props) -> bool:
    return state_key(props) == "PAUSED"


def is_baking(props) -> bool:
    return state_key(props) == "BAKING"


def backend_chip(props) -> str:
    backend = str(getattr(props, "perf_backend", "") or "")
    if backend:
        return backend
    info = str(getattr(props, "engine_info", "") or "")
    low = info.lower()
    if "实际 opencl" in low or "opencl" in low and "gpu" in low:
        return "GPU (OpenCL)"
    if "实际 cuda" in low or "cuda" in low:
        return "CUDA"
    if "实际 cpu" in low or "cpu" in low:
        return "CPU"
    return "未连接"


def active_tab_key(props) -> str:
    key = str(getattr(props, "workbench_tab", "SIMULATION") or "SIMULATION")
    return key if key in TAB_BY_KEY else "SIMULATION"


def active_tab(props) -> dict:
    return TAB_BY_KEY[active_tab_key(props)]


def has_perf(props) -> bool:
    return int(getattr(props, "perf_frame", 0) or 0) > 0 or float(
        getattr(props, "perf_step_ms", 0.0) or 0.0) > 0.0


def perf_tiles(props) -> list[dict]:
    if not has_perf(props):
        return [
            {"label": "FPS", "value": "—", "icon": "TIME"},
            {"label": "单步耗时", "value": "—", "icon": "TIME"},
            {"label": "碰撞对", "value": "—", "icon": "PARTICLE_POINT"},
            {"label": "自碰撞对", "value": "—", "icon": "MOD_CLOTH"},
        ]
    return [
        {"label": "FPS", "value": f"{float(getattr(props, 'perf_fps', 0.0) or 0.0):.1f}", "icon": "TIME"},
        {"label": "单步耗时", "value": f"{float(getattr(props, 'perf_step_ms', 0.0) or 0.0):.2f} ms", "icon": "TIME"},
        {"label": "碰撞对", "value": str(int(getattr(props, "perf_collisions", 0) or 0)), "icon": "PARTICLE_POINT"},
        {"label": "自碰撞对", "value": str(int(getattr(props, "perf_self_collisions", 0) or 0)), "icon": "MOD_CLOTH"},
    ]


# ---------------------------------------------------------------------------
# Width-aware text wrapping
# ---------------------------------------------------------------------------
def _char_width(ch: str) -> int:
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


_WRAP_TOKEN = re.compile(r"[A-Za-z0-9_./:+%#@&=\-\\]+|\s+|.", re.UNICODE)
_NO_LINE_START = set("，。；：！？、）】》」』,.!?;:%)]")


def wrap_units_for_width(width, minimum: int = 20, maximum: int = 110) -> int:
    """Approximate half-width character units that fit in the UI region."""
    try:
        px = int(width)
    except Exception:
        px = 280
    usable = max(130, px - 58)
    return max(minimum, min(maximum, int(usable / 7.0)))


def wrap_text(text: str, width: int = 23) -> list[str]:
    lines: list[str] = []
    cur = ""
    cur_w = 0

    def flush():
        nonlocal cur, cur_w
        lines.append(cur.rstrip())
        cur = ""
        cur_w = 0

    width = max(8, int(width))
    for token in _WRAP_TOKEN.findall(str(text)):
        if token == "\n":
            flush()
            continue
        token_w = sum(_char_width(ch) for ch in token)
        pieces = list(token) if token_w > width else [token]
        for piece in pieces:
            pw = sum(_char_width(ch) for ch in piece)
            if cur and cur_w + pw > width:
                if len(piece) == 1 and piece in _NO_LINE_START and cur_w + pw <= width + 2:
                    cur += piece
                    cur_w += pw
                    continue
                flush()
                if piece.isspace():
                    continue
            if not cur and piece.isspace():
                continue
            cur += piece
            cur_w += pw
    if cur or not lines:
        lines.append(cur.rstrip())
    return lines


def wrap_label(parent, text: str, width: int = 60, icon: str | None = None,
               enabled: bool = True, max_lines: int = 0):
    """Draw width-aware wrapped labels inside a new aligned column."""
    if not str(text or "").strip():
        return None
    col = parent.column(align=True)
    col.enabled = bool(enabled)
    lines = wrap_text(str(text), width)
    if max_lines and len(lines) > max_lines:
        lines = lines[:max_lines]
        if lines:
            lines[-1] = lines[-1][:-1] + "…" if len(lines[-1]) > 1 else "…"
    for i, line in enumerate(lines):
        if icon and i == 0:
            col.label(text=line, icon=icon)
        else:
            col.label(text=line)
    return col


# ---------------------------------------------------------------------------
# Native Blender widgets shared by the quick panel and the full workbench
# ---------------------------------------------------------------------------
def two_columns(layout):
    """Split layout into two 50/50 aligned columns."""
    split = layout.split(factor=0.5, align=True)
    return split.column(align=True), split.column(align=True)


def card(layout, title: str, icon: str, locked: bool = False):
    """A consistent module card: box + icon header + optional lock badge."""
    box = layout.box()
    head = box.row(align=True)
    head.scale_y = 1.06
    head.label(text=title, icon=icon)
    if locked:
        head.label(text="已锁定", icon="LOCKED")
    return box


def settings_col(layout, enabled: bool = True):
    col = layout.column(align=True)
    col.enabled = bool(enabled)
    col.use_property_split = True
    col.use_property_decorate = False
    return col


def primary_row(layout, scale: float = 1.1):
    row = layout.row(align=True)
    row.scale_y = scale
    return row


def metric_tile(parent, label: str, value: str, icon: str):
    tile = parent.box()
    col = tile.column(align=True)
    top = col.row(align=True)
    top.label(text=str(label), icon=icon)
    val = col.row(align=True)
    val.label(text=str(value))


def metric_tiles(parent, items: list[dict]):
    """Draw metric tiles in one or more two-column rows (never fake data)."""
    if not items:
        return
    for i in range(0, len(items), 2):
        chunk = items[i:i + 2]
        if len(chunk) == 2:
            left, right = two_columns(parent)
            metric_tile(left, chunk[0]["label"], chunk[0]["value"], chunk[0].get("icon", "INFO"))
            metric_tile(right, chunk[1]["label"], chunk[1]["value"], chunk[1].get("icon", "INFO"))
        else:
            metric_tile(parent, chunk[0]["label"], chunk[0]["value"], chunk[0].get("icon", "INFO"))


def metric_strip(parent, items: list[dict]):
    if not items:
        return
    row = parent.row(align=True)
    for item in items:
        cell = row.column(align=True)
        metric_tile(cell, item["label"], item["value"], item.get("icon", "INFO"))


def collapsible_header(layout, props, prop_name: str, label: str,
                       icon: str | None = None) -> bool:
    """One-row disclosure header backed by a persisted UI BoolProperty."""
    opened = bool(getattr(props, prop_name, False))
    row = layout.row(align=True)
    row.scale_y = 1.06
    kwargs = {
        "text": label,
        "icon": "TRIA_DOWN" if opened else "TRIA_RIGHT",
        "emboss": False,
    }
    row.prop(props, prop_name, **kwargs)
    return opened


def section_title(layout, text: str, icon: str = "INFO"):
    row = layout.row(align=True)
    row.scale_y = 1.04
    row.label(text=text, icon=icon)
    return row
