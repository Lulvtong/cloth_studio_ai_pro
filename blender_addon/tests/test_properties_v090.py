"""v0.9.0 动画碰撞修复项属性测试（P14-P18）.

每个本轮修复的缺陷对应一条带种子生成器的属性：

  P14 外向伪法线不变量：布料点已进入闭合碰撞壳内部（或贴在其内侧）时，
      碰撞投影必须把点推到壳的外侧并保留 thickness 间隙；旧版 previous-side
      规则会把点钉在壳内 2 mm 处。
  P15 自碰撞位移限幅不变量：多层严重重叠/挤压的布料开启自碰撞连续步进后，
      坐标始终有限、边长有界、不发生 100m 级坐标爆炸，并真实产生自碰撞接触。
  P16 固定点刚体拟合（Kabsch）不变量：锚点云发生任意旋转+平移时，所有固定点
      使用同一刚体变换跟随；固定点两两距离保持（腰口不被撕裂），且确实跟随
      旋转而不是仅跟随平移。
  P17 多壳重叠去穿模不变量：存在两个重叠闭合壳，布料点位于壳 A 内部但恰好
      在更近的壳 B 表面外侧（旧版只解最近三角形 B -> 漏检）；步进结束后
      必须位于所有闭合壳之外。
  P18 变形碰撞体 BVH 重建不变量：碰撞体经历大角度旋转/非刚性变形更新顶点后，
      碰撞查询仍能正确把布料挡在碰撞壳外（每帧重建 BVH 拓扑后近期表面正确）。
  P19 多壳局部逃逸位移上界不变量：同一碰撞网格里含重叠小壳 A/B 与一个 AABB
      穿过点但不包含该点的凹形圆环壳；旧版按 AABB 逐部件选候选，会跳过局部
      出口并跳到 9~10cm 外的圆环表面（真实 Konark 中曾跳到 0.35m，形成长条
      尖刺）。新版必须局部逐次投影/短射线逃逸，在保持弹出所有壳的同时把最大
      位移限制在局部穿透深度量级（<=6cm）。

用法：
  CSP_ENGINE=/path/to/cloth_engine python3 blender_addon/tests/test_properties_v090.py \
      [--engine /path/to/cloth_engine] [--json-out result.json]
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
ADDON_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for p in (str(ADDON_DIR), str(TESTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from bridge import EngineClient  # noqa: E402
from test_properties_v081 import base_cfg, get_frame_at_least, grid_patch, make_client  # noqa: E402
from test_runtime_collider_follow import _install_stubs  # noqa: E402


def default_engine() -> str:
    env = os.environ.get("CSP_ENGINE")
    if env:
        return env
    for rel in ("engine/build-linux/bin/cloth_engine", "engine/build-windows/bin/Release/cloth_engine.exe"):
        p = ROOT / rel
        if p.is_file():
            return str(p)
    raise RuntimeError("cloth_engine binary not found; pass --engine or set CSP_ENGINE")


# ---------------------------------------------------------------------------
# Closed outward-oriented box mesh (12 triangles, watertight)
# ---------------------------------------------------------------------------
def box_mesh(center=(0.0, 0.0, 0.0), half=(0.1, 0.1, 0.1)):
    cx, cy, cz = center
    hx, hy, hz = half
    # Explicit corner order: 0=(-,-,-) 1=(+,-,-) 2=(+,+,-) 3=(-,+,-)
    # 4=(-,-,+) 5=(+,-,+) 6=(+,+,+) 7=(-,+,+)
    V = [
        (cx - hx, cy - hy, cz - hz), (cx + hx, cy - hy, cz - hz),
        (cx + hx, cy + hy, cz - hz), (cx - hx, cy + hy, cz - hz),
        (cx - hx, cy - hy, cz + hz), (cx + hx, cy - hy, cz + hz),
        (cx + hx, cy + hy, cz + hz), (cx - hx, cy + hy, cz + hz),
    ]
    T = [
        (0, 2, 1), (0, 3, 2),      # z-
        (4, 5, 6), (4, 6, 7),      # z+
        (0, 1, 5), (0, 5, 4),      # y-
        (3, 7, 6), (3, 6, 2),      # y+
        (0, 4, 7), (0, 7, 3),      # x-
        (1, 2, 6), (1, 6, 5),      # x+
    ]
    return np.asarray(V, dtype=np.float64), np.asarray(T, dtype=np.int32)


def mesh_winding(points, verts, tris) -> np.ndarray:
    """Solid-angle winding number for small closed meshes; >0.5 == inside."""
    P = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    V = np.asarray(verts, dtype=np.float64).reshape(-1, 3)
    T = np.asarray(tris, dtype=np.int64).reshape(-1, 3)
    A = V[T[:, 0]]
    B = V[T[:, 1]]
    C = V[T[:, 2]]
    out = np.zeros(len(P), dtype=np.float64)
    for i, p in enumerate(P):
        r1 = A - p
        r2 = B - p
        r3 = C - p
        la = np.linalg.norm(r1, axis=1)
        lb = np.linalg.norm(r2, axis=1)
        lc = np.linalg.norm(r3, axis=1)
        num = np.sum(r1 * np.cross(r2, r3), axis=1)
        den = (la * lb * lc + np.sum(r1 * r2, axis=1) * lc
               + np.sum(r2 * r3, axis=1) * la + np.sum(r3 * r1, axis=1) * lb)
        out[i] = np.arctan2(num, den).sum() / (2.0 * math.pi)
    return out


def signed_volume(verts, tris) -> float:
    V = np.asarray(verts, dtype=np.float64).reshape(-1, 3)
    T = np.asarray(tris, dtype=np.int64).reshape(-1, 3)
    a, b, c = V[T[:, 0]], V[T[:, 1]], V[T[:, 2]]
    return float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6.0)


def point_box_sdf(p, center, half) -> float:
    p = np.asarray(p, dtype=np.float64)
    c = np.asarray(center, dtype=np.float64)
    h = np.asarray(half, dtype=np.float64)
    q = np.abs(p - c) - h
    outside = np.linalg.norm(np.maximum(q, 0.0))
    inside = min(0.0, float(q.max()))
    return float(outside + inside)


def small_patch(cx, cy, cz, size, nx=2, ny=2):
    pos, tris = grid_patch(nx, ny, cy, cz - size, cz + size, cx - size, cx + size)
    return pos, tris


# ---------------------------------------------------------------------------
# P14: outward pseudonormal ejection from the inside of a closed shell
# ---------------------------------------------------------------------------
def case_p14(engine: str, seed: int) -> dict:
    rng = random.Random(seed)
    hx = rng.uniform(0.06, 0.12)
    hy = rng.uniform(0.07, 0.13)
    hz = rng.uniform(0.06, 0.12)
    center = (rng.uniform(-0.2, 0.2), rng.uniform(0.5, 0.9), rng.uniform(-0.2, 0.2))
    half = (hx, hy, hz)
    BV, BT = box_mesh(center, half)
    assert signed_volume(BV, BT) > 0.0
    # Cloth 2x2 patch well inside the box (random fractional offset <= 35% half extents).
    px = center[0] + rng.uniform(-0.3, 0.3) * hx
    py = center[1] + rng.uniform(-0.3, 0.3) * hy
    pz = center[2] + rng.uniform(-0.3, 0.3) * hz
    size = min(hx, hy, hz) * 0.08
    pos, tris = small_patch(px, py, pz, size)
    P0 = np.asarray(pos, dtype=np.float64).reshape(-1, 3)
    wind0 = mesh_winding(P0, BV, BT)
    assert np.all(wind0 > 0.5), f"seed={seed}: patch must start inside shell: {wind0}"
    col_th = 0.002
    cfg = base_cfg(dt=1.0 / 60.0, substeps=4, iterations=8, self_collision=False, col_th=col_th)
    cfg["gravity"] = [0.0, 0.0, 0.0]
    with tempfile.TemporaryDirectory(prefix="csp_p14_") as tmp:
        c = make_client(engine, tmp)
        try:
            c.create_scene("p14", pos, tris, pins=[],
                           mesh_colliders=[{"id": "collection:box", "positions": BV.ravel().tolist(),
                                            "triangles": BT.ravel().tolist()}])
            c.set_simulation("p14", cfg)
            c.step(2)
            pkt = get_frame_at_least(c, 2)
            P = np.asarray(pkt.positions, dtype=np.float64).reshape(-1, 3)
            wind = mesh_winding(P, BV, BT)
            # Test independent distance to the box surface from inside/outside sdf.
            sdfs = [abs(point_box_sdf(p, center, half)) for p in P]
            finite = bool(np.all(np.isfinite(P)))
            ok = finite and bool(np.all(wind < 0.5)) and min(sdfs) >= col_th * 0.5
            details = {
                "inside_before": int(np.sum(wind0 > 0.5)),
                "inside_after": int(np.sum(wind >= 0.5)),
                "min_surface_clearance_m": round(float(min(sdfs)), 5),
                "max_patch_move_m": round(float(np.linalg.norm(P - P0, axis=1).max()), 4),
            }
            if not ok:
                raise AssertionError(f"P14 violated seed={seed}: {details}")
            return details
        finally:
            c.close(graceful=True)


# ---------------------------------------------------------------------------
# P15: self-collision per-substep displacement cap keeps stacked cloth finite
# ---------------------------------------------------------------------------
def stacked_layers(nx, ny, layers, spacing, size=0.18, y0=0.55, x0=0.0, z0=0.0):
    pos, tris = [], []
    per = nx * ny
    for layer in range(layers):
        y = y0 + layer * spacing
        layer_pos, layer_tris = grid_patch(nx, ny, y, z0 - size / 2, z0 + size / 2,
                                           x0 - size / 2, x0 + size / 2)
        base = len(pos) // 3
        pos.extend(layer_pos)
        tris.extend([base + t for t in layer_tris])
        assert len(layer_pos) // 3 == per
    return pos, tris


def case_p15(engine: str, seed: int) -> dict:
    rng = random.Random(seed)
    layers = rng.randint(4, 6)
    spacing = rng.uniform(0.001, 0.002)
    self_th = rng.uniform(0.004, 0.006)
    pos, tris = stacked_layers(6, 6, layers, spacing)
    rest = np.asarray(pos, dtype=np.float64).reshape(-1, 3)
    rest_edges = np.asarray(tris, dtype=np.int64).reshape(-1, 3)
    edge_pairs = np.concatenate([rest_edges[:, [0, 1]], rest_edges[:, [1, 2]], rest_edges[:, [2, 0]]])
    rest_len = np.linalg.norm(rest[edge_pairs[:, 0]] - rest[edge_pairs[:, 1]], axis=1)
    cfg = base_cfg(dt=1.0 / 60.0, substeps=4, iterations=8, self_collision=True,
                   self_th=self_th, col_th=0.002)
    cfg["gravity"] = [0.0, 0.0, 0.0]
    with tempfile.TemporaryDirectory(prefix="csp_p15_") as tmp:
        c = make_client(engine, tmp)
        try:
            c.create_scene("p15", pos, tris, pins=[], mesh_colliders=[])
            c.set_simulation("p15", cfg)
            total = 0
            max_ratio = 0.0
            max_span = 0.0
            self_contacts = 0
            finite = True
            last = None
            steps = 12
            for _ in range(steps):
                total += 1
                c.step(1)
                last = get_frame_at_least(c, total)
                P = np.asarray(last.positions, dtype=np.float64).reshape(-1, 3)
                finite = finite and bool(np.all(np.isfinite(P)))
                L = np.linalg.norm(P[edge_pairs[:, 0]] - P[edge_pairs[:, 1]], axis=1)
                max_ratio = max(max_ratio, float((L / np.maximum(rest_len, 1e-9)).max()))
                max_span = max(max_span, float(np.linalg.norm(P - P.mean(axis=0), axis=1).max()))
                st = dict(last.stats or {})
                self_contacts = max(self_contacts, int(st.get("self_collisions", 0) or 0))
            # New per-substep cap: displacement per substep bounded by self_thickness, so
            # within 12 steps (48 substeps) a vertex cannot travel to 10m+ explosions.
            max_travel = float(np.linalg.norm(np.asarray(last.positions).reshape(-1, 3) - rest, axis=1).max())
            max_allowed_travel = self_th * cfg["substeps"] * steps * 3.0 + 0.15
            ok = (finite and self_contacts > 0 and max_ratio <= 12.0 and
                  max_span <= 0.6 and max_travel <= max_allowed_travel)
            details = {
                "layers": layers, "self_th": round(self_th, 4),
                "self_contacts_max": self_contacts,
                "max_edge_ratio": round(max_ratio, 2),
                "max_span_m": round(max_span, 3),
                "max_travel_m": round(max_travel, 3),
                "allowed_travel_m": round(max_allowed_travel, 3),
                "finite": finite,
            }
            if not ok:
                raise AssertionError(f"P15 violated seed={seed}: {details}")
            return details
        finally:
            c.close(graceful=True)


# ---------------------------------------------------------------------------
# P16: weighted Kabsch rigid pin targets (no waistband tearing / follows rotation)
# ---------------------------------------------------------------------------
def _rot_matrix(axis, angle):
    axis = np.asarray(axis, dtype=np.float64)
    axis = axis / max(np.linalg.norm(axis), 1e-12)
    x, y, z = axis
    c, s = math.cos(angle), math.sin(angle)
    C = 1.0 - c
    return np.array([
        [c + x * x * C, x * y * C - z * s, x * z * C + y * s],
        [y * x * C + z * s, c + y * y * C, y * z * C - x * s],
        [z * x * C - y * s, z * y * C + x * s, c + z * z * C],
    ], dtype=np.float64)


def case_p16(seed: int) -> dict:
    rng = random.Random(seed)
    rt = _install_stubs()
    np_mod = np
    # Rest anchor cloud around a torso/hip cylinder; 12 anchors.
    anchors = []
    for k in range(12):
        ang = 2.0 * math.pi * k / 12.0
        r = rng.uniform(0.08, 0.16)
        h = rng.uniform(-0.20, 0.20)
        anchors.append((r * math.cos(ang), h, r * math.sin(ang)))
    A = np.asarray(anchors, dtype=np.float64)
    # 8 pins around the waistband ring, each bound to 3 nearby anchors with weights.
    pins = []
    bindings = []
    for k in range(8):
        ang = 2.0 * math.pi * k / 8.0
        pins.append((0.14 * math.cos(ang), 0.0, 0.14 * math.sin(ang)))
        idxs = rng.sample(range(len(A)), 3)
        bindings.append([("body", int(i), rng.uniform(0.4, 1.0)) for i in idxs])
    rest_pins = np.asarray(pins, dtype=np.float64)
    R = _rot_matrix((rng.uniform(-1, 1), rng.uniform(-1, 1), rng.uniform(-1, 1)),
                    rng.uniform(0.6, 1.6))
    t = np.array([rng.uniform(-0.2, 0.2), rng.uniform(0.1, 0.4), rng.uniform(-0.2, 0.2)])
    B = A @ R.T + t
    # Save globals then install test bindings.
    saved = {k: getattr(rt, k) for k in (
        "_pin_bindings", "_pin_rest_targets", "_pin_bound_names",
        "_collider_rest_positions", "_collider_current_positions")}
    try:
        rt._pin_bindings = bindings
        rt._pin_rest_targets = rest_pins.tolist()
        rt._pin_bound_names = {"body"}
        rt._collider_rest_positions = {"body": A.copy()}
        rt._collider_current_positions = {"body": B.copy()}
        targets = rt._compute_pin_targets({})
        assert targets is not None, "expected rigid pin targets"
        P = np.asarray(targets, dtype=np.float64)
        expected = rest_pins @ R.T + t
        max_err = float(np.linalg.norm(P - expected, axis=1).max())
        # Pairwise distance preservation (no tearing).
        dp = np.linalg.norm(rest_pins[:, None, :] - rest_pins[None, :, :], axis=2)
        dt = np.linalg.norm(P[:, None, :] - P[None, :, :], axis=2)
        pair_err = float(np.abs(dp - dt).max())
        # Translation-only would be far away from true rotated target.
        trans_only = rest_pins + (B.mean(axis=0) - A.mean(axis=0))
        rot_gain = float(np.linalg.norm(P - trans_only, axis=1).mean())
        # Old per-pin formula for comparison: each pin moves by its own anchors' weighted delta.
        old = []
        for k, anchors_k in enumerate(bindings):
            wsum = sum(w for _, _, w in anchors_k)
            move = np.zeros(3)
            for _, vi, w in anchors_k:
                move += (w / wsum) * (B[vi] - A[vi])
            old.append(rest_pins[k] + move)
        old = np.asarray(old, dtype=np.float64)
        old_pair_err = float(np.abs(dp - np.linalg.norm(old[:, None, :] - old[None, :, :], axis=2)).max())
        ok = max_err <= 2e-4 and pair_err <= 2e-4 and rot_gain > 0.05
        details = {
            "max_rigid_target_err_m": round(max_err, 6),
            "max_pair_distance_err_m": round(pair_err, 6),
            "translation_only_rot_gain_m": round(rot_gain, 4),
            "legacy_per_pin_pair_err_m": round(old_pair_err, 4),
        }
        if not ok:
            raise AssertionError(f"P16 violated seed={seed}: {details}")
        return details
    finally:
        for k, v in saved.items():
            setattr(rt, k, v)


# ---------------------------------------------------------------------------
# P17: multi-shell overlap union escape (inside A, just outside closer shell B)
# ---------------------------------------------------------------------------
def case_p17(engine: str, seed: int) -> dict:
    rng = random.Random(seed)
    # Shell A: large box.  Shell B: smaller box whose nearest face is within
    # 2.5..4.5 mm (> thickness 2 mm) of the cloth point, so the old nearest-only
    # resolver sees B from outside and misses that the point is inside A.
    A_center = np.array([0.0, 0.6, 0.0])
    A_half = np.array([0.10, 0.10, 0.10])
    gap = rng.uniform(0.0025, 0.0045)
    B_minx = A_center[0] + 0.05 + gap
    B_center = np.array([B_minx + 0.03, 0.6, 0.0])
    B_half = np.array([0.03, 0.025, 0.025])
    AV, AT = box_mesh(A_center, A_half)
    BV, BT = box_mesh(B_center, B_half)
    assert signed_volume(AV, AT) > 0 and signed_volume(BV, BT) > 0 and signed_volume(BV, BT) < signed_volume(AV, AT)
    px = A_center[0] + 0.05 - 0.0008
    py = 0.6 + rng.uniform(-0.004, 0.004)
    pz = rng.uniform(-0.004, 0.004)
    size = 0.0025
    # Two patches: patch 1 inside A only (just outside B); patch 2 inside A and B.
    pos1, tris1 = small_patch(px, py, pz, size)
    pos2, tris2 = small_patch(B_center[0] + 0.005, 0.6 - 0.003, 0.0, size)
    base = len(pos1) // 3
    pos = list(pos1) + list(pos2)
    tris = list(tris1) + [base + t for t in tris2]
    P0 = np.asarray(pos, dtype=np.float64).reshape(-1, 3)
    wA0 = mesh_winding(P0, AV, AT)
    wB0 = mesh_winding(P0, BV, BT)
    assert np.any((wA0 > 0.5) & (wB0 < 0.5)), f"seed={seed}: need point inside A only"
    assert np.any((wA0 > 0.5) & (wB0 > 0.5)), f"seed={seed}: need point inside both"
    col_th = 0.002
    cfg = base_cfg(dt=1.0 / 60.0, substeps=4, iterations=8, self_collision=False, col_th=col_th)
    cfg["gravity"] = [0.0, 0.0, 0.0]
    with tempfile.TemporaryDirectory(prefix="csp_p17_") as tmp:
        c = make_client(engine, tmp)
        try:
            c.create_scene(
                "p17", pos, tris, pins=[],
                mesh_colliders=[
                    {"id": "collection:A", "positions": AV.ravel().tolist(), "triangles": AT.ravel().tolist()},
                    {"id": "collection:B", "positions": BV.ravel().tolist(), "triangles": BT.ravel().tolist()},
                ])
            c.set_simulation("p17", cfg)
            c.step(2)
            pkt = get_frame_at_least(c, 2)
            P = np.asarray(pkt.positions, dtype=np.float64).reshape(-1, 3)
            wA = mesh_winding(P, AV, AT)
            wB = mesh_winding(P, BV, BT)
            inside_union = (wA > 0.5) | (wB > 0.5)
            finite = bool(np.all(np.isfinite(P)))
            ok = finite and not bool(np.any(inside_union))
            details = {
                "inside_A_only_before": int(np.sum((wA0 > 0.5) & (wB0 < 0.5))),
                "inside_both_before": int(np.sum((wA0 > 0.5) & (wB0 > 0.5))),
                "inside_union_after": int(np.sum(inside_union)),
                "max_move_m": round(float(np.linalg.norm(P - P0, axis=1).max()), 4),
            }
            if not ok:
                raise AssertionError(f"P17 violated seed={seed}: {details}")
            return details
        finally:
            c.close(graceful=True)


# ---------------------------------------------------------------------------
# P18: deformed mesh collider BVH rebuild correctness after large rotation
# ---------------------------------------------------------------------------
def case_p18(engine: str, seed: int) -> dict:
    rng = random.Random(seed)
    # Cloth grid resting just above a box platform; then platform rotates 35-70 deg
    # and translates upward 6-10 cm in one deform update (topology unchanged).
    size = 0.12
    y0 = 0.80
    pos, tris = grid_patch(5, 5, y0, -size / 2, size / 2, -size / 2, size / 2)
    half = (0.14, 0.04, 0.14)
    center = np.array([0.0, y0 - 0.045, 0.0])
    BV, BT = box_mesh(center, half)
    BV = BV.astype(np.float64)
    cfg = base_cfg(dt=1.0 / 60.0, substeps=4, iterations=8, self_collision=False, col_th=0.003)
    with tempfile.TemporaryDirectory(prefix="csp_p18_") as tmp:
        c = make_client(engine, tmp)
        try:
            c.create_scene("p18", pos, tris, pins=[],
                           mesh_colliders=[{"id": "collection:box", "positions": BV.ravel().tolist(),
                                            "triangles": BT.ravel().tolist()}])
            c.set_simulation("p18", cfg)
            total = 4
            c.step(total)
            pkt = get_frame_at_least(c, total)
            # Random rotation about z + translation; deform mesh vertices in world space.
            ang = rng.uniform(math.radians(35), math.radians(70))
            R = _rot_matrix((0.0, 0.0, 1.0), ang)
            shift = np.array([rng.uniform(-0.03, 0.03), rng.uniform(0.06, 0.10), rng.uniform(-0.03, 0.03)])
            BV2 = (BV - center) @ R.T + center + shift
            resp = c.update_collider_deform([{"id": "collection:box", "positions": BV2.astype(np.float32)}])
            assert resp.get("updated") == 1, resp
            total += 4
            c.step(4)
            pkt = get_frame_at_least(c, total)
            P = np.asarray(pkt.positions, dtype=np.float64).reshape(-1, 3)
            w = mesh_winding(P, BV2, BT)
            st = dict(pkt.stats or {})
            finite = bool(np.all(np.isfinite(P)))
            collisions = int(st.get("collisions", 0) or 0)
            ok = finite and bool(np.all(w < 0.5)) and collisions > 0
            details = {
                "rotation_deg": round(math.degrees(ang), 1),
                "shift_y_m": round(float(shift[1]), 3),
                "collisions": collisions,
                "inside_after": int(np.sum(w >= 0.5)),
                "finite": finite,
            }
            if not ok:
                raise AssertionError(f"P18 violated seed={seed}: {details}")
            return details
        finally:
            c.close(graceful=True)


def torus_mesh(center=(0.0, 0.0, 0.0), major=0.12, minor=0.02, nu=24, nv=8):
    """Closed watertight torus around the Y axis (center hole computed for winding tests)."""
    cx, cy, cz = center
    V = []
    for i in range(nu):
        th = 2.0 * math.pi * i / nu
        for j in range(nv):
            ph = 2.0 * math.pi * j / nv
            rad = major + minor * math.cos(ph)
            V.append((cx + rad * math.cos(th), cy + minor * math.sin(ph), cz + rad * math.sin(th)))
    T = []
    for i in range(nu):
        for j in range(nv):
            a = i * nv + j
            b = ((i + 1) % nu) * nv + j
            c = ((i + 1) % nu) * nv + (j + 1) % nv
            d = i * nv + (j + 1) % nv
            T.append((a, b, c))
            T.append((a, c, d))
    V = np.asarray(V, dtype=np.float64)
    T = np.asarray(T, dtype=np.int64)
    if signed_volume(V, T) < 0:
        T = T[:, [0, 2, 1]]
    return V, T.astype(np.int32)


def case_p19(engine: str, seed: int) -> dict:
    rng = random.Random(seed)
    cy = 0.6
    # Overlapping cube pair A/B: from the centre every nearest component face is
    # the +-x face, and projecting onto it lands inside the other cube. The local
    # union exit is via the +-y/+-z faces only 2 cm from the centre.
    AV, AT = box_mesh((-0.02, cy, 0.0), (0.03, 0.02, 0.02))
    BV, BT = box_mesh((0.02, cy, 0.0), (0.03, 0.02, 0.02))
    # Concave ring in the same mesh collider: its AABB contains the cloth point,
    # but the point is in the hole (outside the torus). Old component-candidate
    # scan projects to the ring surface ~9.8 cm away and accepts it, ignoring
    # the much closer 2 cm union exit.
    CV, CT = torus_mesh((0.0, cy, 0.0), 0.12, 0.02)
    assert signed_volume(AV, AT) > 0 and signed_volume(BV, BT) > 0 and signed_volume(CV, CT) > 0
    # Shift the small point patch randomly within the overlap so nearest component
    # face stays the +-x face but local exit distance stays 1.5..2 cm.
    offx = rng.uniform(-0.003, 0.003)
    offy = rng.uniform(-0.002, 0.002)
    offz = rng.uniform(-0.002, 0.002)
    pos, tris = small_patch(offx, cy + offy, offz, 0.002)
    P0 = np.asarray(pos, dtype=np.float64).reshape(-1, 3)
    wA0 = mesh_winding(P0, AV, AT)
    wB0 = mesh_winding(P0, BV, BT)
    wC0 = mesh_winding(P0, CV, CT)
    assert np.all(wA0 > 0.5) and np.all(wB0 > 0.5) and np.all(wC0 < 0.5), (
        f"seed={seed}: need point inside A and B, outside concave ring C")
    # Combine all three shells into ONE mesh collider (3 connected components).
    base_ab = len(AV)
    base_c = len(AV) + len(BV)
    V = np.vstack([AV, BV, CV])
    T = np.vstack([AT, BT + base_ab, CT + base_c])
    col_th = 0.002
    cfg = base_cfg(dt=1.0 / 60.0, substeps=4, iterations=8, self_collision=False, col_th=col_th)
    cfg["gravity"] = [0.0, 0.0, 0.0]
    with tempfile.TemporaryDirectory(prefix="csp_p19_") as tmp:
        c = make_client(engine, tmp)
        try:
            c.create_scene(
                "p19", pos, tris, pins=[],
                mesh_colliders=[{"id": "collection:AB_torus", "positions": V.ravel().tolist(), "triangles": T.ravel().tolist()}])
            c.set_simulation("p19", cfg)
            c.step(2)
            pkt = get_frame_at_least(c, 2)
            P = np.asarray(pkt.positions, dtype=np.float64).reshape(-1, 3)
            inside_union = ((mesh_winding(P, AV, AT) > 0.5) | (mesh_winding(P, BV, BT) > 0.5)
                            | (mesh_winding(P, CV, CT) > 0.5))
            move = np.linalg.norm(P - P0, axis=1)
            max_move = float(move.max())
            finite = bool(np.all(np.isfinite(P)))
            # Local exit distance is <= ~0.024 m; allow the single thickness and
            # numerical slack, but reject the old ~0.098 m ring-surface jump.
            ok = finite and not bool(np.any(inside_union)) and max_move <= 0.06
            details = {
                "inside_union_before": int(np.sum((wA0 > 0.5) | (wB0 > 0.5) | (wC0 > 0.5))),
                "inside_union_after": int(np.sum(inside_union)),
                "max_move_m": round(max_move, 4),
                "allowed_move_m": 0.06,
            }
            if not ok:
                raise AssertionError(f"P19 violated seed={seed}: {details}")
            return details
        finally:
            c.close(graceful=True)


def run_suite(engine: str, json_out: str | None) -> tuple[int, dict]:
    properties = [
        ("P14_outward_shell_ejection", "闭合壳内向伪法线投影把内部点推到壳外", [1, 4, 9, 16], case_p14, True),
        ("P15_self_collision_displacement_cap", "自碰撞限幅使多层折叠布料不发生坐标爆炸", [2, 5, 11], case_p15, True),
        ("P16_kabsch_rigid_pin_targets", "固定点加权Kabsch刚体跟随旋转且腰口不撕裂", [3, 7, 15, 21], case_p16, False),
        ("P17_multi_shell_union_escape", "重叠闭合壳内点全部弹出且不被最近外表面漏检", [1, 5, 8, 13], case_p17, True),
        ("P18_bvh_rebuild_deformed_collider", "大旋转变形碰撞体更新后布料仍被挡在壳外", [2, 6, 14], case_p18, True),
        ("P19_multi_shell_escape_displacement_bound", "重叠壳+凹形壳AABB场景按局部出口逃逸且不跳到远处", [1, 4, 9, 16], case_p19, True),
    ]
    results = []
    failures = 0
    for name, desc, seeds, fn, needs_engine in properties:
        cases = []
        for seed in seeds:
            try:
                metrics = fn(engine, seed) if needs_engine else fn(seed)
                cases.append({"seed": seed, "passed": True, "metrics": metrics})
                print(f"[PASS] {name} seed={seed} {metrics}", flush=True)
            except Exception as exc:  # noqa: BLE001
                failures += 1
                cases.append({"seed": seed, "passed": False, "error": f"{type(exc).__name__}: {exc}"})
                print(f"[FAIL] {name} seed={seed} {type(exc).__name__}: {exc}", flush=True)
        results.append({"property": name, "description": desc, "seeds": seeds,
                        "passed": all(c["passed"] for c in cases), "cases": cases})
    summary = {"engine": engine, "passed": failures == 0,
               "total_cases": sum(len(r["cases"]) for r in results), "failed_cases": failures,
               "properties": results}
    if json_out:
        Path(json_out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"PROPERTY_SUITE_V090_{'OK' if failures == 0 else 'FAILED'}: "
          f"{summary['total_cases'] - failures}/{summary['total_cases']} cases passed", flush=True)
    return (0 if failures == 0 else 1), summary


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", default=None)
    ap.add_argument("--json-out", default=None)
    args = ap.parse_args()
    engine = args.engine or default_engine()
    code, _ = run_suite(engine, args.json_out)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
