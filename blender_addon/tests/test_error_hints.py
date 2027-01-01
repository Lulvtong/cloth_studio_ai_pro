"""Unit tests for the Chinese human-readable error hint layer (no bpy needed)."""
from __future__ import annotations

import re
import sys
from pathlib import Path

ADDON_DIR = Path(__file__).resolve().parents[1]
if str(ADDON_DIR) not in sys.path:
    sys.path.insert(0, str(ADDON_DIR))

from errors import humanize_error  # noqa: E402

CJK = re.compile(r"[\u4e00-\u9fff]")


def check(record, must_have_summary=None, must_have_action=None):
    assert set(record.keys()) == {"summary", "action", "detail"}, record
    assert CJK.search(record["summary"]), record
    assert CJK.search(record["action"]), record
    if must_have_summary:
        assert must_have_summary in record["summary"], record
    if must_have_action:
        assert must_have_action in record["action"], record


def test_known_cases():
    r = humanize_error(
        "E_INVALID_MESH",
        "vertex position contains NaN/Inf",
        "fix mesh",
    )
    check(r, "无效数值", "时间步")
    assert "[E_INVALID_MESH]" in r["detail"] and "NaN/Inf" in r["detail"] and "fix mesh" in r["detail"]

    r = humanize_error(
        "E_INVALID_CONFIG",
        "solver initialization failed: initial constraint length invalid",
        "reduce dt/substeps or check mesh quality",
    )
    check(r, "求解发散", "时间步")
    assert "solver initialization failed" in r["detail"]

    r = humanize_error("E_SOLVER_UNSTABLE", "solver failed: non-finite simulation state at vertex 12")
    check(r, "发散", "时间步")
    assert "non-finite" in r["detail"]

    r = humanize_error("E_INVALID_MESH_INDEX", "invalid mesh collider triangle at index 0: 3 >= 3")
    check(r, "拓扑", "网格拓扑")
    assert "E_INVALID_MESH_INDEX" in r["detail"]

    r = humanize_error("E_INVALID_MESH", "mesh collider triangle budget exceeded (2,000,000)", "simplify")
    check(r, "200 万", "简化")
    assert "2,000,000" in r["detail"]

    r = humanize_error("E_INVALID_CONFIG", "self_collision requires self_thickness_m > 0", "set thickness")
    check(r, "自碰撞厚度", "自碰撞厚度")
    assert "self_thickness_m > 0" in r["detail"]

    r = humanize_error("E_NO_CLOTH_OBJECT", "请先选择或创建布料对象/布料集合", "点击创建测试布料")
    check(r, "布料", "创建测试布料")
    assert "E_NO_CLOTH_OBJECT" in r["detail"]


def test_state_cases():
    r = humanize_error("E_INVALID_STATE", "bake is in progress", "wait for bake to finish or cancel it")
    check(r, "烘焙", "烘焙")

    r = humanize_error("E_INVALID_STATE", "no scene has been created", "send CREATE_SCENE first")
    check(r, "场景", "提交场景")

    r = humanize_error("E_INVALID_STATE", "simulation is paused", "send RESUME instead of START")
    check(r, "暂停", "继续")

    r = humanize_error("E_INVALID_STATE", "GRAB is only valid while RUNNING or PAUSED")
    check(r, "状态", "停止")

    r = humanize_error("E_INVALID_STATE", "cannot create scene while simulation is active",
                       "stop or reset first")
    check(r, "状态", "停止")


def test_cache_cases():
    r = humanize_error("E_CACHE_INCOMPLETE", "temporary .tmp cache file is not a valid final cache")
    check(r, "缓存", "重新烘焙")
    assert "E_CACHE_INCOMPLETE" in r["detail"]

    r = humanize_error("E_CACHE_CRC", "CRC mismatch for frame 7: expected 0x1, got 0x2")
    check(r, "缓存", "重新烘焙")
    assert "frame 7" in r["detail"]

    r = humanize_error("E_CACHE_INVALID", "cache is smaller than 128-byte header")
    check(r, "缓存", "重新烘焙")

    r = humanize_error("E_CACHE_MISSING_FRAME", "frame 9 is not in cache range 0..5")
    check(r, "缓存范围", "时间轴")
    assert "0..5" in r["detail"]

    r = humanize_error("E_CACHE_IO", "cannot open cache file: permission denied")
    check(r, "缓存", "权限")


def test_engine_cases():
    for code, message in [
        ("E_ENGINE_NOT_FOUND", "engine executable not found: /bad/cloth_engine"),
        ("E_ENGINE_CONNECT", "engine did not accept connection"),
        ("E_ENGINE_SPAWN", "failed to spawn engine"),
        ("E_IPC_CLOSED", "engine disconnected"),
    ]:
        r = humanize_error(code, message, "restart the engine")
        check(r, "引擎", "引擎")
        assert f"[{code}]" in r["detail"] and message in r["detail"]


def test_unknown_fallback():
    r = humanize_error("E_SOMETHING_NEW", "unexpected widget failure", "try again")
    check(r, "unexpected widget failure", "技术详情")
    assert "[E_SOMETHING_NEW]" in r["detail"]
    assert "unexpected widget failure" in r["detail"]
    assert "try again" in r["detail"]

    r2 = humanize_error("", "纯中文未知错误")
    check(r2, "纯中文未知错误", "技术详情")
    assert "纯中文未知错误" in r2["detail"]


def main():
    test_known_cases()
    test_state_cases()
    test_cache_cases()
    test_engine_cases()
    test_unknown_fallback()
    print("[PASS] error hints: mesh/config/state/cache/engine mappings + raw fallback")
    print("ERROR_HINTS_TESTS_OK")


if __name__ == "__main__":
    main()
