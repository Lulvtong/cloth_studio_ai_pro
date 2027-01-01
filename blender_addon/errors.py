"""Chinese human-readable error hints for Cloth Studio AI Pro.

Pure Python (no bpy dependency) so it can be unit-tested outside Blender.
The raw ``[code] message | 建议: suggestion`` string is always preserved in
``detail``; callers show ``summary`` + ``action`` in the UI and keep
``detail`` for the Diagnostics panel / JSON export.
"""
from __future__ import annotations

import re
from typing import Dict

_NAN_INF_RE = re.compile(r"\bnan\b|\bnan/|\binf\b|\binf/|non-finite|not finite|nonfinite")


def _make_detail(code: str, message: str, suggestion: str) -> str:
    text = f"[{code}] {message}" if code else message
    if suggestion:
        text += f" | 建议: {suggestion}"
    return text


def _result(code: str, message: str, suggestion: str, summary: str, action: str) -> Dict[str, str]:
    return {
        "summary": summary,
        "action": action,
        "detail": _make_detail(code, message, suggestion),
    }


def _humanize_invalid_state(message_l: str) -> tuple[str, str]:
    if "bake" in message_l:
        return (
            "当前有烘焙任务正在进行，这个操作与烘焙状态冲突。",
            "等待烘焙完成，或先取消烘焙后再操作。",
        )
    if (
        "scene or simulation" in message_l
        or "no scene" in message_l
        or "scene is not initialized" in message_l
        or "not ready" in message_l
        or "without scene" in message_l
        or "config is missing" in message_l
    ):
        return (
            "场景或模拟参数还没有准备好。",
            "先点击“提交场景与参数”或“一键准备并开始”，等状态就绪后再操作。",
        )
    if "paused" in message_l:
        return (
            "模拟当前处于暂停状态，这个操作需要先继续或停止。",
            "点击“继续”恢复模拟，或先“停止”后再执行这个操作。",
        )
    if "stop the simulation" in message_l:
        return (
            "当前操作需要先停止模拟。",
            "先点击“停止”，等模拟结束后再执行这个操作。",
        )
    if (
        "running" in message_l
        or "active" in message_l
        or "in progress" in message_l
        or "only valid while" in message_l
        or "cannot pause" in message_l
        or "cannot resume" in message_l
        or "cannot reset" in message_l
        or "cannot change simulation" in message_l
        or "cannot create scene" in message_l
    ):
        return (
            "当前模拟状态不允许执行这个操作。",
            "先停止模拟（或等待当前动作结束），再执行这个操作。",
        )
    return (
        "当前状态不允许执行这个操作。",
        "先停止当前任务、等待烘焙结束，或重新提交场景后再试。",
    )


def humanize_error(code: str, message: str = "", suggestion: str = "") -> Dict[str, str]:
    """Map an engine/cache error to ``{summary, action, detail}`` in Chinese.

    Match order: exact code + message keyword -> code family rule -> raw
    fallback (keeps the original message and code in ``detail``).
    """
    code = str(code or "").strip()
    message = str(message or "").strip()
    suggestion = str(suggestion or "").strip()
    ml = message.lower()
    msg = message

    # ---- cache file errors -------------------------------------------------
    if code == "E_CACHE_INCOMPLETE":
        return _result(
            code, message, suggestion,
            "缓存文件不完整（烘焙中断、缺少完成标记，或仍是 .tmp 临时文件）。",
            "重新烘焙生成完整缓存；不要把手动改名的 .tmp 当作 .cspc 使用。",
        )
    if code == "E_CACHE_CRC":
        return _result(
            code, message, suggestion,
            "缓存文件的某一帧校验失败，帧数据已损坏。",
            "重新烘焙覆盖缓存；在重新烘焙前不要继续回放这份损坏的缓存。",
        )
    if code == "E_CACHE_INVALID":
        return _result(
            code, message, suggestion,
            "缓存文件头、索引或帧范围无效，无法读取。",
            "重新烘焙生成新的 .cspc 缓存；不要手动修改缓存文件。",
        )
    if code == "E_CACHE_MISSING_FRAME":
        return _result(
            code, message, suggestion,
            "当前时间轴帧不在缓存范围内。",
            "把时间轴移到缓存帧范围之内，或重新烘焙覆盖需要的帧。",
        )
    if code == "E_CACHE_VERSION":
        return _result(
            code, message, suggestion,
            "缓存版本与当前插件不兼容。",
            "重新烘焙生成与当前版本匹配的缓存文件。",
        )
    if code == "E_CACHE_IO":
        return _result(
            code, message, suggestion,
            "读取或写入缓存文件失败。",
            "检查缓存路径是否存在、磁盘权限和剩余空间后重试。",
        )

    # ---- mesh / solver / parameter cases (keywords first) ------------------
    if code in ("E_INVALID_MESH", "E_INVALID_MESH_INDEX", "E_INVALID_CONFIG", "E_SOLVER_UNSTABLE"):
        if (
            code == "E_SOLVER_UNSTABLE"
            or _NAN_INF_RE.search(ml) is not None
            or "solver failed" in ml
            or "solver initialization failed" in ml
            or "solver init failed" in ml
            or "solver reset failed" in ml
            or ("invalid number" in ml and code == "E_INVALID_MESH")
            or "无效数值" in msg
        ):
            return _result(
                code, message, suggestion,
                "布料网格或模拟参数异常，出现了无效数值或求解发散。",
                "检查布料网格是否含 NaN/退化顶点；适当减小时间步、增加子步，或降低重力/柔量后重试。",
            )
        if (
            "triangle budget" in ml
            or "2,000,000" in message
            or "2000000" in message
            or "200 万" in message
        ):
            return _result(
                code, message, suggestion,
                "碰撞体或布料三角面数超过引擎预算 200 万。",
                "简化碰撞网格或拆分碰撞集合/布料集合，再重新提交场景。",
            )
        if code == "E_INVALID_MESH_INDEX" or any(
            k in ml
            for k in (
                "invalid mesh collider triangle",
                "invalid updated mesh collider triangle",
                "index out of range",
                "invalid pin",
                "invalid seam",
                "invalid shear",
                "invalid mesh collider",
                "degenerate",
                "bvh",
                "topology",
                "out of range",
            )
        ):
            return _result(
                code, message, suggestion,
                "碰撞体或布料拓扑有错误（例如索引越界、退化三角面或坏面）。",
                "在 Blender 中检查并修复网格拓扑（删除坏面、合并重复顶点、重新三角化）后重新提交场景。",
            )
        if (
            "self_thickness" in ml
            or "self_collision requires" in ml
            or "自碰撞厚度" in msg
        ):
            return _result(
                code, message, suggestion,
                "开启自碰撞时，自碰撞厚度必须大于 0。",
                "在 4 · Collision 碰撞面板把“自碰撞厚度”设为大于 0（例如 0.004 m），再重新提交场景。",
            )

    # ---- code-family rules -------------------------------------------------
    if code == "E_INVALID_MESH_INDEX":
        return _result(
            code, message, suggestion,
            "碰撞体或布料拓扑有错误（例如索引越界、退化三角面或坏面）。",
            "在 Blender 中检查并修复网格拓扑（删除坏面、合并重复顶点、重新三角化）后重新提交场景。",
        )
    if code == "E_INVALID_MESH":
        return _result(
            code, message, suggestion,
            "布料或碰撞体网格数据无效。",
            "检查网格是否存在坏面、重复顶点或非有限坐标，修复并重新三角化后重新提交场景。",
        )
    if code == "E_INVALID_CONFIG":
        return _result(
            code, message, suggestion,
            "模拟参数或配置无效。",
            "检查物理、材质与碰撞参数是否在允许范围内（例如 dt、子步、厚度），然后重新提交场景。",
        )
    if code == "E_SOLVER_UNSTABLE":
        return _result(
            code, message, suggestion,
            "求解器发散了，模拟结果出现无效数值。",
            "适当减小时间步、增加子步，或降低重力/柔量；必要时关闭自碰撞后重试。",
        )
    if code == "E_INVALID_STATE":
        summary, action = _humanize_invalid_state(ml)
        return _result(code, message, suggestion, summary, action)

    # ---- engine / IPC ------------------------------------------------------
    if code in ("E_ENGINE_NOT_FOUND", "E_ENGINE_SPAWN", "E_ENGINE_CONNECT", "E_ENGINE_EXIT"):
        return _result(
            code, message, suggestion,
            "引擎未找到、未启动或连接失败。",
            "确认安装包平台与当前系统一致，检查扩展自带 cloth_engine 是否存在且可执行，然后重新点击“启动并连接引擎”；仍失败请导出诊断信息。",
        )
    if code in ("E_IPC_CLOSED", "E_NOT_CONNECTED"):
        return _result(
            code, message, suggestion,
            "与引擎的连接已断开。",
            "点击“启动并连接引擎”重新连接；若正在模拟，请重新提交场景后再开始。",
        )
    if code in ("E_PROTOCOL_VERSION", "E_AUTH_TOKEN", "E_INVALID_MESSAGE"):
        return _result(
            code, message, suggestion,
            "插件与引擎的版本或会话不匹配。",
            "重新安装同一版本的完整安装包并重启 Blender，不要混用不同版本的插件与引擎。",
        )
    if code == "E_TIMEOUT":
        return _result(
            code, message, suggestion,
            "引擎响应超时。",
            "等待当前操作结束，或先停止模拟后重试；若持续超时，请导出诊断信息。",
        )
    if code == "E_BUSY":
        return _result(
            code, message, suggestion,
            "引擎正忙，暂时无法处理这个请求。",
            "等待当前动作结束或先停止模拟，然后再重试。",
        )
    if code == "E_BAKE_IO":
        return _result(
            code, message, suggestion,
            "写入烘焙缓存失败。",
            "检查缓存目录是否存在、是否有写入权限以及磁盘剩余空间，然后重新烘焙。",
        )
    if code == "E_BAKE_RANGE":
        return _result(
            code, message, suggestion,
            "烘焙帧范围无效。",
            "把烘焙结束帧设为不小于起始帧，然后重新烘焙。",
        )
    if code == "E_NO_CLOTH_OBJECT":
        return _result(
            code, message, suggestion,
            "还没有指定要模拟的布料对象或布料集合。",
            "点击“创建测试布料”，或在 2 · Cloth 布料与场景面板选择/新建布料集合并加入网格后再试。",
        )
    if code == "E_INTERNAL":
        return _result(
            code, message, suggestion,
            "引擎内部发生异常。",
            "重试一次；若仍失败，请点击“导出诊断信息”并附上日志。",
        )

    # ---- raw fallback: never swallow an unknown error ----------------------
    if msg:
        summary = f"操作未完成：{msg}"
    elif code:
        summary = f"操作未完成（错误码 {code}）。"
    else:
        summary = "操作未完成（未知错误）。"
    return _result(
        code, message, suggestion,
        summary,
        "查看下方技术详情；如果仍无法解决，请点击“导出诊断信息”并保留日志。",
    )
