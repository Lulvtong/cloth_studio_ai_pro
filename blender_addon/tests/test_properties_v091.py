"""v0.9.1 属性测试（P20）：固定点自动恢复不变量.

真实录屏复现：工程里保存着 enable_pins=False（界面显示“未固定，布料自由下落”），
但“固定点跟随角色动画”仍为 True；用户点“一键准备并开始”后场景以 pins=[] 提交，
人物播放 Mixamo 动作时裙子直接自由下落、被拉成长条尖刺并掉到地面。

  P20 固定点自动恢复真值表：
      - 未固定 + 跟随角色开 + 非显式自由下落  -> 自动恢复固定点（返回 True 且 enable_pins=True）
      - 未固定 + 显式自由下落测试模式          -> 保持自由下落（返回 False 且 enable_pins 不变）
      - 未固定 + 跟随角色关                    -> 不自动恢复（回到世界坐标固定语义）
      - 已固定                                 -> 不触发恢复、保持 True

运行（无需 Blender）：
  python3 blender_addon/tests/test_properties_v091.py
"""
from __future__ import annotations

import json
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ADDON_DIR = ROOT / "blender_addon"
TESTS_DIR = Path(__file__).resolve().parent
for p in (str(ADDON_DIR), str(TESTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from test_runtime_collider_follow import _install_stubs  # noqa: E402


def case_p20() -> dict:
    runtime = _install_stubs()
    assert hasattr(runtime, "auto_restore_character_pins"), "runtime.auto_restore_character_pins missing"
    cases = [
        # name, enable_pins, follow, free_fall_test, expected_return, expected_enable_after
        ("legacy_unpinned_follow_on", False, True, False, True, True),
        ("explicit_free_fall", False, True, True, False, False),
        ("unpinned_follow_off", False, False, False, False, False),
        ("already_pinned", True, True, False, False, True),
        ("pinned_free_fall_flag_stale", True, True, True, False, True),
    ]
    results = []
    for name, en, fol, ff, exp_ret, exp_en in cases:
        props = types.SimpleNamespace(enable_pins=en, pin_follow_collider=fol, free_fall_test=ff)
        ret = bool(runtime.auto_restore_character_pins(props))
        ok = (ret == exp_ret) and (bool(props.enable_pins) == exp_en)
        results.append({"case": name, "returned": ret, "enable_pins_after": bool(props.enable_pins), "passed": ok})
        if not ok:
            raise AssertionError(f"P20 violated {name}: returned={ret} enable_pins={props.enable_pins}, expected ret={exp_ret} enable={exp_en}")
    return {"cases": results, "all_passed": all(r["passed"] for r in results)}


def main() -> int:
    try:
        metrics = case_p20()
        print(f"[PASS] P20_auto_restore_character_pins {metrics['all_passed']} cases", flush=True)
        print("PROPERTY_SUITE_V091_OK: 1/1 property passed", flush=True)
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] P20_auto_restore_character_pins {type(exc).__name__}: {exc}", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
