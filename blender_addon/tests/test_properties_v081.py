"""v0.8.1 修复项属性测试（property-based regression tests）.

每个在 v0.8.1 修复的缺陷都对应一个属性：测试用带种子的生成器产生多组输入/
参数，断言对当前代码必须成立的不变量，而不是只回放一个固定样例。

属性列表：
  P1 抓取拖拽不变量：真实裙子场景全质量拖拽 45 帧并松手后，抓取点跟随目标，
     且残余非邻接相交三角面对 < 0.50% 三角面（且全部坐标有限）。
  P2 边-边交叉不变量：两个三角形边相交、顶点在厚度外时，经 1 帧自碰撞后
     必须不再相交（覆盖 v0.8.1 新增的边-边 pass）。
  P3 自碰撞双层不变量：重写自碰撞网格/邻域戳记后，上层布不得穿过固定的
     下层布，且必须报告自碰撞接触。
  P4 抓取质量锁不变量：realtime_priority=true 时，抓取激活后的采样帧必须
     保持 quality_level=0 与配置的 substeps（不被自动降级为 2 子步）。
  P5 松手质量恢复不变量：松手后前 5 帧内必须至少出现一次全质量
     (quality_level=0, substeps=配置值)，即清除抓取导致的 slow 标记。
  P6 实时限帧不变量（含显式关闭）：realtime_priority=true 时帧间隔应贴近
     dt；realtime_priority=false 时不应被限帧（保持原测试行为）。
  P7 GPU 首步无抓取回归：OpenCL/测试 GPU 后端在从未抓取的场景上首步
     不崩溃、gpu_used=true、坐标有限（覆盖 grab_offset 数组未初始化缺陷；
     该缺陷是 v0.8.1 开发期引入并由 init 修复，v0.8.0 本身不复现）。
  P8 鼠标重绘节流不变量：RedrawThrottle 首事件必重绘、两次重绘间隔
     >=1/60s、任意 1s 窗口重绘 <=61 次（旧版每个 MOUSEMOVE 都 tag_redraw）。
  P9 显示平滑不变量：引擎以抖动间隔（18-46ms，等效 22-55 fps）送帧时，
     60Hz 显示插值/预测每 tick 都输出新姿态（不再冻结等待下一包），质心
     加速度抖动显著低于逐包跳变基线（<=35%），跟踪误差有界，急停后能收敛
     到精确目标；并校验 runtime 定时器已接入 DisplaySmoother。

用法：
  CSP_ENGINE=/path/to/cloth_engine python3 blender_addon/tests/test_properties_v081.py \
      [--engine /path/to/cloth_engine] [--json-out result.json]

说明：P1 夹具 fixtures/dress_hanging_scene.json.gz 是从用户真实工程
`裙子碰撞.blend` 导出的引擎输入（4645 顶点 / 8548 三角面 / 1 pin）。
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import random
import statistics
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
from redraw_throttle import RedrawThrottle  # noqa: E402
from display_smoothing import DisplaySmoother  # noqa: E402
from test_runtime_collider_follow import run_case as runtime_follow_case  # noqa: E402
from test_runtime_collider_follow import run_pin_band_case as runtime_pin_band_case  # noqa: E402
from test_runtime_collider_follow import run_client_encoding_case as client_encoding_case  # noqa: E402

FIXTURE = TESTS_DIR / "fixtures" / "dress_hanging_scene.json.gz"
ENGINE_BACKEND = "cpu"
USE_REAL_GPU_FOR_P7 = False


def default_engine() -> str:
    env = os.environ.get("CSP_ENGINE")
    if env:
        return env
    for rel in ("engine/build-linux/bin/cloth_engine", "engine/build-windows/bin/Release/cloth_engine.exe"):
        p = ROOT / rel
        if p.is_file():
            return str(p)
    raise RuntimeError("cloth_engine binary not found; pass --engine or set CSP_ENGINE")


def load_fixture() -> dict:
    with gzip.open(FIXTURE, "rt", encoding="utf-8") as f:
        return json.load(f)


def get_frame_at_least(c: EngineClient, frame_index: int, timeout: float = 5.0):
    deadline = time.time() + timeout
    pkt = c.latest_frame()
    while time.time() < deadline:
        if pkt is not None and pkt.frame_index >= frame_index:
            return pkt
        time.sleep(0.002)
        pkt = c.latest_frame()
    raise AssertionError(f"engine did not reach frame {frame_index} (latest={None if pkt is None else pkt.frame_index})")


def make_client(engine: str, tmp: str, backend: str | None = None) -> EngineClient:
    if backend is None:
        backend = ENGINE_BACKEND
    c = EngineClient(engine, log_dir=tmp, backend=backend, blender_version="5.2.6")
    c.launch(timeout=20.0)
    return c


# ---------------------------------------------------------------------------
# Triangle/triangle strict intersection checker (same semantics as the
# validation tool used for v0.8.1; non-adjacent pairs only).
# ---------------------------------------------------------------------------
def nonadjacent_intersections(positions, triangles) -> list[tuple[int, int]]:
    P = np.asarray(positions, dtype=np.float64).reshape(-1, 3)
    T = np.asarray(triangles, dtype=np.int64).reshape(-1, 3)

    def seg_tri(p0, p1, a, b, c):
        e1 = b - a
        e2 = c - a
        dv = p1 - p0
        h = np.cross(dv, e2)
        det = np.dot(e1, h)
        if abs(det) < 1e-12:
            return False
        f = 1.0 / det
        s = p0 - a
        u = f * np.dot(s, h)
        if u <= 1e-7 or u >= 1.0 - 1e-7:
            return False
        q = np.cross(s, e1)
        v = f * np.dot(dv, q)
        if v <= 1e-7 or u + v >= 1.0 - 1e-7:
            return False
        t = f * np.dot(e2, q)
        return 1e-7 < t < 1.0 - 1e-7

    def pt_in_tri(p, a, b, c, eps=1e-7):
        n = np.cross(b - a, c - a)
        ln = np.linalg.norm(n)
        if ln < 1e-14:
            return False
        n = n / ln
        if abs(np.dot(p - a, n)) > 1e-6:
            return False
        v0 = b - a
        v1 = c - a
        v2 = p - a
        d00 = v0 @ v0
        d01 = v0 @ v1
        d11 = v1 @ v1
        d20 = v2 @ v0
        d21 = v2 @ v1
        den = d00 * d11 - d01 * d01
        if abs(den) < 1e-18:
            return False
        u = (d11 * d20 - d01 * d21) / den
        v = (d00 * d21 - d01 * d20) / den
        return u > eps and v > eps and u + v < 1.0 - eps

    mn = P[T].min(axis=1)
    mx = P[T].max(axis=1)
    order = np.argsort(mn[:, 0])
    hits: list[tuple[int, int]] = []
    for oi, ti in enumerate(order):
        a = T[ti]
        A = (P[a[0]], P[a[1]], P[a[2]])
        for oj in range(oi + 1, len(order)):
            tj = order[oj]
            if mn[tj, 0] > mx[ti, 0] + 1e-9:
                break
            if np.any(mn[tj, 1:] > mx[ti, 1:] + 1e-9) or np.any(mn[ti, 1:] > mx[tj, 1:] + 1e-9):
                continue
            b = T[tj]
            if set(a.tolist()) & set(b.tolist()):
                continue
            B = (P[b[0]], P[b[1]], P[b[2]])
            hit = False
            for p0, p1 in ((A[0], A[1]), (A[1], A[2]), (A[2], A[0])):
                if seg_tri(p0, p1, B[0], B[1], B[2]):
                    hit = True
                    break
            if not hit:
                for p0, p1 in ((B[0], B[1]), (B[1], B[2]), (B[2], B[0])):
                    if seg_tri(p0, p1, A[0], A[1], A[2]):
                        hit = True
                        break
            if not hit:
                for x in A:
                    if pt_in_tri(x, B[0], B[1], B[2]):
                        hit = True
                        break
            if not hit:
                for x in B:
                    if pt_in_tri(x, A[0], A[1], A[2]):
                        hit = True
                        break
            if hit:
                hits.append((int(ti), int(tj)))
    return hits


def grid_patch(nx: int, ny: int, y: float, z0: float = 0.0, z1: float = 0.4,
               x0: float = -0.2, x1: float = 0.2):
    pos, tris = [], []
    for j in range(ny):
        for i in range(nx):
            x = x0 + (x1 - x0) * i / (nx - 1)
            z = z0 + (z1 - z0) * j / (ny - 1)
            pos.extend((x, y, z))
    for j in range(ny - 1):
        for i in range(nx - 1):
            a = j * nx + i
            b = a + 1
            c = a + nx
            d = c + 1
            tris.extend((a, b, d, a, d, c))
    return pos, tris


def base_cfg(dt=1.0 / 60.0, substeps=4, iterations=8, self_collision=False,
             self_th=0.01, col_th=0.002, realtime=False):
    return {
        "dt": dt, "substeps": substeps, "iterations": iterations,
        "gravity": [0.0, -9.81, 0.0], "damping": 0.01, "preview_every": 1, "seed": 1,
        "realtime_priority": realtime,
        "materials": [{"id": "cotton", "density_kg_m2": 0.2, "stretch_compliance": 1e-5,
                       "bend_compliance": 1e-4, "friction": 0.4, "thickness_m": 0.001}],
        "collision": {"thickness_m": col_th, "iterations": 1, "self_collision": self_collision,
                      "self_thickness_m": self_th},
        "output": {"positions": True, "velocities": False, "normals": False},
    }


# ---------------------------------------------------------------------------
# P1: real dress drag penetration invariant
# ---------------------------------------------------------------------------
def case_p1(engine: str, seed: int) -> dict:
    data = load_fixture()
    rng = random.Random(seed)
    vertex_seed = rng.choice([463, 1000, 2181])
    lift = rng.uniform(2.15, 2.25)
    lateral = rng.uniform(0.22, 0.28)
    depth = rng.uniform(0.08, 0.12)
    steps = 45
    warm = 20
    cfg = dict(data["config"])
    cfg["realtime_priority"] = False  # deterministic full-quality manual stepping
    cfg["substeps"] = 4
    cfg["output"] = dict(cfg["output"])
    with tempfile.TemporaryDirectory(prefix="csp_p1_") as tmp:
        c = make_client(engine, tmp)
        try:
            c.create_scene("scene", data["positions"], data["triangles"], pins=data["pins"],
                           collision_objects=data["collisions"], shears=data["shears"], seams=data["seams"])
            c.set_simulation("scene", cfg)
            c.step(warm)
            pkt = get_frame_at_least(c, warm)
            P = np.asarray(pkt.positions, dtype=np.float64).reshape(-1, 3)
            cp = P[vertex_seed].copy()
            dist = np.linalg.norm(P - cp, axis=1)
            inds = [int(i) for i in np.where(dist <= 0.08)[0][:128]]
            if vertex_seed not in inds:
                inds = [vertex_seed]
            offsets = [float(v) for idx in inds for v in (P[idx] - cp)]
            target = None
            for s in range(steps):
                t = (s + 1) / steps
                target = [cp[0] + lateral * t, cp[1] + lift * t, cp[2] + depth * t]
                c.grab(inds, target, offsets)
                c.step(1)
            pkt = get_frame_at_least(c, warm + steps)
            max_follow_err = 0.0
            for k, idx in enumerate(inds):
                want = [target[j] + offsets[k * 3 + j] for j in range(3)]
                got = pkt.positions[idx * 3: idx * 3 + 3]
                max_follow_err = max(max_follow_err, math.sqrt(sum((a - b) ** 2 for a, b in zip(want, got))))
            finite = all(math.isfinite(v) for v in pkt.positions)
            drag_hits = nonadjacent_intersections(pkt.positions, data["triangles"])
            c.release_grab()
            c.step(5)
            pkt2 = get_frame_at_least(c, warm + steps + 5)
            release_hits = nonadjacent_intersections(pkt2.positions, data["triangles"])
            ntri = len(data["triangles"]) // 3
            ratio_limit = 0.0050
            ok = (finite and max_follow_err <= 0.02 and
                  len(drag_hits) <= ratio_limit * ntri and len(release_hits) <= ratio_limit * ntri)
            details = {
                "vertex_seed": vertex_seed, "lift": round(lift, 4), "lateral": round(lateral, 4),
                "depth": round(depth, 4), "grab_patch": len(inds),
                "follow_err": round(max_follow_err, 6), "finite": bool(finite),
                "drag_pairs": len(drag_hits), "release_pairs": len(release_hits),
                "limit_pairs": math.floor(ratio_limit * ntri),
                "sample_drag_pairs": drag_hits[:5],
            }
            if not ok:
                raise AssertionError(f"P1 violated: {details}")
            return details
        finally:
            c.close(graceful=True)


# ---------------------------------------------------------------------------
# P2: edge-edge crossing resolved within one frame
# ---------------------------------------------------------------------------
def random_rotation(rng: random.Random) -> np.ndarray:
    u1, u2, u3 = rng.random(), rng.random(), rng.random()
    x = math.sqrt(1 - u1) * math.sin(2 * math.pi * u2)
    y = math.sqrt(1 - u1) * math.cos(2 * math.pi * u2)
    z = math.sqrt(u1) * math.sin(2 * math.pi * u3)
    w = math.sqrt(u1) * math.cos(2 * math.pi * u3)
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ])


def case_p2(engine: str, seed: int) -> dict:
    rng = random.Random(seed)
    a = rng.uniform(0.045, 0.06)
    th = rng.uniform(0.04, 0.05)
    tri1 = np.array([[-a / 2, 0.0, 0.0], [a / 2, 0.0, 0.0], [0.0, a * 0.866, 0.0]])
    yc = a * 0.25
    h = th + 0.03
    tri2 = np.array([[0.0, yc, h], [0.0, yc, -h], [a * 0.25, -a * 0.35, h * 0.8]])
    R = random_rotation(rng)
    t = np.array([rng.uniform(-2, 2), rng.uniform(-2, 2), rng.uniform(-2, 2)])
    tri1 = tri1 @ R.T + t
    tri2 = tri2 @ R.T + t
    pos = [float(v) for v in tri1.reshape(-1)] + [float(v) for v in tri2.reshape(-1)]
    tris = [0, 1, 2, 3, 4, 5]
    cfg = base_cfg(dt=1.0 / 60.0, substeps=1, iterations=1, self_collision=True, self_th=th)
    cfg["gravity"] = [0.0, 0.0, 0.0]
    cfg["damping"] = 0.0
    with tempfile.TemporaryDirectory(prefix="csp_p2_") as tmp:
        c = make_client(engine, tmp)
        try:
            initial_hits = nonadjacent_intersections(pos, tris)
            c.create_scene("edge", pos, tris, pins=[])
            c.set_simulation("edge", cfg)
            c.step(1)
            pkt = get_frame_at_least(c, 1)
            after_hits = nonadjacent_intersections(pkt.positions, tris)
            ok = len(initial_hits) == 1 and len(after_hits) == 0
            details = {"tri_edge": round(a, 4), "self_thickness": round(th, 4),
                       "initial_pairs": len(initial_hits), "after_1step_pairs": len(after_hits),
                       "self_contacts": int((pkt.stats or {}).get("self_collisions", 0))}
            if not ok:
                raise AssertionError(f"P2 violated: {details}")
            return details
        finally:
            c.close(graceful=True)


# ---------------------------------------------------------------------------
# P3: two-layer self collision under randomized grid sizes/thicknesses
# ---------------------------------------------------------------------------
def case_p3(engine: str, seed: int) -> dict:
    rng = random.Random(seed)
    nx = rng.randint(5, 7)
    ny = rng.randint(5, 7)
    top_y = rng.uniform(0.28, 0.40)
    self_th = rng.uniform(0.01, 0.02)
    p_bot, t_bot = grid_patch(nx, ny, 0.0)
    p_top, t_top = grid_patch(nx, ny, top_y)
    n = nx * ny
    pos = p_bot + p_top
    tris = t_bot + [i + n for i in t_top]
    pins = [{"indices": list(range(n)), "mode": "fixed"}]
    cfg = base_cfg(dt=1.0 / 60.0, substeps=4, iterations=8, self_collision=True,
                   self_th=self_th, col_th=0.002)
    with tempfile.TemporaryDirectory(prefix="csp_p3_") as tmp:
        c = make_client(engine, tmp)
        try:
            c.create_scene("layers", pos, tris, pins=pins)
            c.set_simulation("layers", cfg)
            max_self = 0
            min_top = 1e9
            for k in range(60):
                c.step(1)
                pkt = get_frame_at_least(c, k + 1)
                min_top = min(min_top, min(pkt.positions[3 * n + 1::3]))
                max_self = max(max_self, int((pkt.stats or {}).get("self_collisions", 0)))
            finite = all(math.isfinite(v) for v in pkt.positions)
            ok = finite and max_self > 0 and min_top > -0.002
            details = {"grid": [nx, ny], "top_y": round(top_y, 3), "self_th": round(self_th, 4),
                       "min_top_y": round(min_top, 5), "max_self_contacts": max_self, "finite": bool(finite)}
            if not ok:
                raise AssertionError(f"P3 violated: {details}")
            return details
        finally:
            c.close(graceful=True)


def _run_realtime_dress_session(engine: str, seed: int, *, drag_iters: int = 20,
                                warm_frames: int = 8, sample_release: bool = False):
    data = load_fixture()
    rng = random.Random(seed)
    vertex_seed = rng.choice([463, 1000, 2181])
    lift = rng.uniform(1.8, 2.2)
    lateral = rng.uniform(0.18, 0.25)
    depth = rng.uniform(0.06, 0.10)
    cfg = dict(data["config"])
    cfg["realtime_priority"] = True
    tmp = tempfile.TemporaryDirectory(prefix="csp_rt_")
    c = make_client(engine, tmp.name)
    try:
        c.create_scene("scene", data["positions"], data["triangles"], pins=data["pins"],
                       collision_objects=data["collisions"], shears=data["shears"], seams=data["seams"])
        c.set_simulation("scene", cfg)
        c.start()
        # wait for warm frames
        deadline = time.time() + 8.0
        seen = set()
        while time.time() < deadline and len(seen) < warm_frames:
            p = c.latest_frame()
            if p is not None:
                seen.add(p.frame_index)
            time.sleep(0.002)
        p = get_frame_at_least(c, max(seen) if seen else 1)
        P = np.asarray(p.positions, dtype=np.float64).reshape(-1, 3)
        cp = P[vertex_seed].copy()
        dist = np.linalg.norm(P - cp, axis=1)
        inds = [int(i) for i in np.where(dist <= 0.08)[0][:128]]
        if vertex_seed not in inds:
            inds = [vertex_seed]
        offsets = [float(v) for idx in inds for v in (P[idx] - cp)]
        samples = []
        ack_frame = 0
        for s in range(drag_iters):
            t = (s + 1) / drag_iters
            target = [cp[0] + lateral * t, cp[1] + lift * t, cp[2] + depth * t]
            c.grab(inds, target, offsets)
            if s == 0:
                lp = c.latest_frame()
                ack_frame = lp.frame_index if lp is not None else 0
            time.sleep(0.016)
            lp = c.latest_frame()
            if lp is not None:
                st = lp.stats or {}
                samples.append((lp.frame_index, st.get("quality_level"), st.get("substeps"),
                                float(st.get("step_ms", 0.0))))
        release_samples = []
        if sample_release:
            before = c.latest_frame()
            before_idx = before.frame_index if before is not None else 0
            c.release_grab()
            deadline = time.time() + 2.0
            last_idx = before_idx
            while time.time() < deadline and len(release_samples) < 10:
                lp = c.latest_frame()
                if lp is not None and lp.frame_index > last_idx:
                    last_idx = lp.frame_index
                    st = lp.stats or {}
                    release_samples.append((lp.frame_index, st.get("quality_level"), st.get("substeps"),
                                            float(st.get("step_ms", 0.0))))
                time.sleep(0.002)
        return {
            "vertex_seed": vertex_seed, "lift": round(lift, 3), "lateral": round(lateral, 3),
            "ack_frame": ack_frame, "samples": samples, "release_samples": release_samples,
        }
    finally:
        c.close(graceful=True)
        tmp.cleanup()


# ---------------------------------------------------------------------------
# P4: quality stays at level 0 / full substeps while grabbing
# ---------------------------------------------------------------------------
def case_p4(engine: str, seed: int) -> dict:
    session = _run_realtime_dress_session(engine, seed)
    ack_frame = session["ack_frame"]
    # Ignore samples from frames that were already in flight when GRAB was ACKed.
    active = [s for s in session["samples"] if s[0] > ack_frame + 1]
    vals = sorted(set((s[1], s[2]) for s in active))
    ok = len(active) >= 6 and all(q == 0 and sub == 4 for _, q, sub, _ in active)
    details = {
        "vertex_seed": session["vertex_seed"], "lift": session["lift"], "lateral": session["lateral"],
        "samples_considered": len(active), "q_sub_pairs": vals,
        "median_step_ms": round(statistics.median([s[3] for s in active]), 2) if active else None,
    }
    if not ok:
        raise AssertionError(f"P4 violated: {details}")
    return details


# ---------------------------------------------------------------------------
# P5: release clears slow flag and gives full quality at least transiently
# ---------------------------------------------------------------------------
def case_p5(engine: str, seed: int) -> dict:
    session = _run_realtime_dress_session(engine, seed, drag_iters=12, sample_release=True)
    rel = session["release_samples"]
    first5 = rel[:5]
    ok = len(first5) >= 3 and any(q == 0 and sub == 4 for _, q, sub, _ in first5)
    details = {
        "vertex_seed": session["vertex_seed"], "release_frames": [(i, q, sub) for i, q, sub, _ in rel[:8]],
        "first5_full_quality_frames": sum(1 for _, q, sub, _ in first5 if q == 0 and sub == 4),
    }
    if not ok:
        raise AssertionError(f"P5 violated: {details}")
    return details


# ---------------------------------------------------------------------------
# P6: realtime pacing invariant (+ explicit opt-out)
# ---------------------------------------------------------------------------
def _observe_frame_span(c: EngineClient, k_frames: int, timeout: float = 8.0) -> float:
    seen = 0
    last_index = None
    t_first = None
    t_last = None
    deadline = time.time() + timeout
    while time.time() < deadline and seen < k_frames:
        pkt = c.latest_frame()
        if pkt is not None and pkt.frame_index != last_index:
            last_index = pkt.frame_index
            now = time.perf_counter()
            if t_first is None:
                t_first = now
            t_last = now
            seen += 1
        time.sleep(0.001)
    if seen < k_frames or t_first is None or t_last is None:
        raise AssertionError(f"only observed {seen}/{k_frames} frames")
    return t_last - t_first


def case_p6(engine: str, seed: int) -> dict:
    rng = random.Random(seed)
    size = rng.randint(6, 8)
    dt = rng.choice([1.0 / 60.0, 1.0 / 90.0, 1.0 / 120.0])
    k_frames = rng.randint(10, 14)
    realtime = seed % 3 != 2  # most cases realtime=True, plus opt-out cases
    pos, tris = grid_patch(size, size, 1.0, 0.0, 0.4, -0.2, 0.2)
    cfg = base_cfg(dt=dt, substeps=2, iterations=4, self_collision=False, realtime=realtime)
    with tempfile.TemporaryDirectory(prefix="csp_p6_") as tmp:
        # Pacing is a server scheduling property; always measure it on CPU so a
        # slow GPU kernel cannot mask the unthrottled-loop behaviour.
        c = make_client(engine, tmp, backend="cpu")
        try:
            c.create_scene("pacing", pos, tris, pins=[{"indices": list(range((size - 1) * size, size * size)),
                                                       "mode": "fixed"}])
            c.set_simulation("pacing", cfg)
            c.start()
            elapsed = _observe_frame_span(c, k_frames)
            expected = (k_frames - 1) * dt
            ratio = elapsed / expected if expected > 0 else 0.0
            if realtime:
                ok = (elapsed >= 0.75 * expected) and (elapsed <= 2.5 * expected + 0.08)
            else:
                ok = elapsed <= 0.60 * expected
            details = {"realtime_priority": realtime, "test_backend": "cpu", "dt": round(dt, 5), "grid": [size, size],
                       "k_frames": k_frames, "elapsed_s": round(elapsed, 4),
                       "expected_s": round(expected, 4), "ratio": round(ratio, 3)}
            if not ok:
                raise AssertionError(f"P6 violated: {details}")
            return details
        finally:
            c.close(graceful=True)


# ---------------------------------------------------------------------------
# P7: OpenCL / test-GPU backend first step without any grab (no crash)
# ---------------------------------------------------------------------------
def case_p7(engine: str, seed: int) -> dict:
    rng = random.Random(seed)
    size = rng.randint(6, 8)
    pos, tris = grid_patch(size, size, 1.0, 0.0, 0.4, -0.2, 0.2)
    cfg = base_cfg(dt=1.0 / 60.0, substeps=2, iterations=4, self_collision=True, self_th=0.01)
    old_env = os.environ.get("CSP_TEST_GPU_SIM")
    if USE_REAL_GPU_FOR_P7:
        os.environ.pop("CSP_TEST_GPU_SIM", None)
    else:
        os.environ["CSP_TEST_GPU_SIM"] = "1"
    try:
        with tempfile.TemporaryDirectory(prefix="csp_p7_") as tmp:
            c = make_client(engine, tmp, backend="opencl")
            try:
                caps = c.capabilities
                c.create_scene("gpu_first", pos, tris, pins=[{"indices": list(range((size - 1) * size, size * size)),
                                                               "mode": "fixed"}])
                c.set_simulation("gpu_first", cfg)
                c.step(2)
                pkt = get_frame_at_least(c, 2)
                finite = all(math.isfinite(v) for v in pkt.positions)
                st = pkt.stats or {}
                ok = (caps.get("active_backend") == "opencl" and st.get("backend") == "opencl" and
                      bool(st.get("gpu_used")) and finite)
                details = {"grid": [size, size], "active_backend": caps.get("active_backend"),
                           "frame_backend": st.get("backend"), "gpu_used": bool(st.get("gpu_used")),
                           "real_opencl_hardware": bool(USE_REAL_GPU_FOR_P7),
                           "frame": pkt.frame_index, "finite": bool(finite)}
                if not ok:
                    raise AssertionError(f"P7 violated: {details}")
                return details
            finally:
                c.close(graceful=True)
    finally:
        if old_env is None:
            os.environ.pop("CSP_TEST_GPU_SIM", None)
        else:
            os.environ["CSP_TEST_GPU_SIM"] = old_env


# ---------------------------------------------------------------------------
# P8: plugin grab MOUSEMOVE redraw throttle
# ---------------------------------------------------------------------------
def case_p8(seed: int) -> dict:
    rng = random.Random(seed)
    events: list[float] = []
    t = rng.uniform(0.0, 5.0)
    # dense burst: 1000 Hz mouse for ~1.2s
    for _ in range(rng.randint(900, 1300)):
        events.append(t)
        t += rng.uniform(0.0005, 0.0015)
    # sparse tail
    for _ in range(rng.randint(50, 150)):
        events.append(t)
        t += rng.uniform(0.001, 0.035)
    events.sort()
    throttle = RedrawThrottle(1.0 / 60.0)
    allowed = [x for x in events if throttle.allow(x)]
    gaps_ok = all(b - a >= (1.0 / 60.0) - 1e-9 for a, b in zip(allowed, allowed[1:]))
    max_per_sec = 0
    j = 0
    for i in range(len(allowed)):
        while allowed[i] - allowed[j] > 1.0 + 1e-12:
            j += 1
        max_per_sec = max(max_per_sec, i - j + 1)
    source = (ADDON_DIR / "operators" / "main.py").read_text(encoding="utf-8")
    wired = "RedrawThrottle" in source and "_grab_redraw_throttle" in source
    legacy_redraw_calls = len(events)
    ok = bool(allowed) and allowed[0] == events[0] and gaps_ok and max_per_sec <= 61 and wired
    details = {"events": len(events), "allowed_redraws": len(allowed),
               "legacy_unthrottled_redraws": legacy_redraw_calls, "max_allowed_per_1s": max_per_sec,
               "min_gap_s": round(min((b - a for a, b in zip(allowed, allowed[1:])), default=0.0), 5),
               "first_event_allowed": bool(allowed and allowed[0] == events[0]), "wired_in_operator": wired}
    if not ok:
        raise AssertionError(f"P8 violated: {details}")
    return details


# ---------------------------------------------------------------------------
# P9: 60 Hz display smoothing between jittery solver packets
# ---------------------------------------------------------------------------
def case_p9(seed: int) -> dict:
    rng = random.Random(seed)
    n = 128
    idx = np.arange(n, dtype=np.float64)
    base = np.stack([idx * 0.012, np.zeros(n), np.sin(idx * 0.11) * 0.04], axis=1)
    speed = rng.uniform(1.8, 3.2)
    direction = np.array([rng.uniform(0.1, 0.3), 1.0, rng.uniform(0.0, 0.2)])
    direction /= np.linalg.norm(direction)
    ripple = 0.006
    phase = rng.uniform(0.0, 6.28)

    def truth(t: float) -> np.ndarray:
        d = speed * t
        wave = np.sin(idx * 0.06 + t * 4.0 + phase)[:, None] * ripple
        return (base + direction[None, :] * d + wave).astype(np.float32).ravel()

    # Jittery engine packet schedule equivalent to 22-55 fps.
    packet_times = [0.02]
    tt = 0.02
    while tt < 1.6:
        tt += rng.uniform(0.018, 0.046)
        if tt < 1.6:
            packet_times.append(tt)
    dt_tick = 1.0 / 60.0
    ticks = 66
    smoother = DisplaySmoother()
    raw_frames, smooth_frames, truth_frames = [], [], []
    last_raw = None
    last_smooth = None
    packet_i = 0
    smooth_update_ticks = 0
    for k in range(ticks):
        t = 0.02 + k * dt_tick
        while packet_i < len(packet_times) and packet_times[packet_i] <= t + 1e-9:
            pt = packet_times[packet_i]
            smoother.push(truth(pt), packet_i + 1, pt)
            last_raw = truth(pt)
            packet_i += 1
        out = smoother.sample(t)
        if out is not None:
            last_smooth = out.copy()
            smooth_update_ticks += 1
        if last_raw is None or last_smooth is None:
            raise AssertionError("P9: smoother did not emit an initial display pose")
        raw_frames.append(last_raw.copy())
        smooth_frames.append(last_smooth.copy())
        truth_frames.append(truth(t))
    raw = np.asarray(raw_frames, dtype=np.float64).reshape(ticks, n, 3)
    smooth = np.asarray(smooth_frames, dtype=np.float64).reshape(ticks, n, 3)
    truth_arr = np.asarray(truth_frames, dtype=np.float64).reshape(ticks, n, 3)

    def frozen_fraction(frames: np.ndarray) -> float:
        disp = np.linalg.norm(np.diff(frames, axis=0), axis=2)
        # A tick is a frozen frame when no vertex moved appreciably.
        return float(np.mean(np.max(disp, axis=1) < 1e-6))

    def centroid_jerk(frames: np.ndarray) -> float:
        cen = frames.mean(axis=1)
        acc = np.diff(cen, axis=0, n=2)
        return float(np.sqrt(np.mean(np.sum(acc * acc, axis=1))))

    raw_frozen = frozen_fraction(raw)
    smooth_frozen = frozen_fraction(smooth)
    raw_jerk = centroid_jerk(raw)
    smooth_jerk = centroid_jerk(smooth)
    track_err = np.linalg.norm(smooth - raw, axis=2)
    track_mean = float(track_err.mean())
    track_max = float(track_err.max())
    smooth_updates = smooth_update_ticks / float(ticks)
    finite = bool(np.all(np.isfinite(smooth)))

    # Settle + teleport checks: after packets stop, output must converge and
    # then stop emitting; a teleport (> snap distance) snaps immediately.
    last_t = 0.02 + (ticks - 1) * dt_tick
    final_target = truth(packet_times[packet_i - 1]).copy()
    settle_samples = 0
    t = last_t
    for _ in range(60):
        t += dt_tick
        out = smoother.sample(t)
        if out is None:
            break
        settle_samples += 1
    settle_err = float(np.max(np.abs(smoother._display - final_target))) if smoother._display is not None else 1e9
    jump = final_target.copy()
    jump[0:3] += np.array([0.8, 0.0, 0.0], dtype=np.float32)
    resets = smoother.push(jump, packet_i + 1, t + dt_tick)
    snapped = smoother.sample(t + dt_tick)
    teleport_err = float(np.max(np.abs(snapped - jump))) if snapped is not None else 1e9

    runtime_src = (ADDON_DIR / "runtime.py").read_text(encoding="utf-8")
    wired = ("DisplaySmoother" in runtime_src and "_display_smoother.sample(" in runtime_src
             and "_display_smoother.push(" in runtime_src and "reset_display_smoothing()" in runtime_src)
    # A moving target should have a much higher smoothness ratio than the raw
    # packet-hold baseline; thresholds are deliberately generous for jitter seeds.
    ok = (finite and raw_frozen > 0.15 and smooth_frozen <= 0.05 and
          smooth_updates >= 0.90 and smooth_jerk <= 0.35 * raw_jerk and
          track_mean <= 0.08 and track_max <= 0.16 and
          settle_err <= 1e-4 and settle_samples <= 50 and resets and teleport_err <= 1e-4 and wired)
    details = {
        "speed_mps": round(speed, 3), "packets": len(packet_times), "ticks": ticks,
        "raw_frozen_fraction": round(raw_frozen, 3), "smooth_frozen_fraction": round(smooth_frozen, 3),
        "raw_centroid_jerk": round(raw_jerk, 5), "smooth_centroid_jerk": round(smooth_jerk, 5),
        "jerk_ratio": round(smooth_jerk / max(raw_jerk, 1e-12), 3),
        "smooth_update_fraction": round(smooth_updates, 3),
        "track_mean_m": round(track_mean, 4), "track_max_m": round(track_max, 4),
        "settle_ticks": settle_samples, "settle_error": round(settle_err, 7),
        "teleport_snapped": bool(resets and teleport_err <= 1e-4), "wired_in_runtime": wired,
    }
    if not ok:
        raise AssertionError(f"P9 violated: {details}")
    return details


# ---------------------------------------------------------------------------
# P10: animated mesh collider positions + pin targets update atomically
# ---------------------------------------------------------------------------
def case_p10(engine: str, seed: int) -> dict:
    rng = random.Random(seed)
    nx, ny = 6, 6
    pos, tris = grid_patch(nx, ny, 0.50, 0.0, 0.25, -0.15, 0.15)
    pin_indices = list(range(nx))  # one edge row stays attached to the "waist"
    rest = np.asarray(pos, dtype=np.float64).reshape(-1, 3)
    rest_pins = rest[pin_indices].copy()
    sheet_init_y = rng.uniform(0.32, 0.37)
    sheet_half = 0.6
    sheet_pos = [-sheet_half, sheet_init_y, -sheet_half,
                 sheet_half, sheet_init_y, -sheet_half,
                 sheet_half, sheet_init_y, sheet_half,
                 -sheet_half, sheet_init_y, sheet_half]
    sheet_tris = [0, 1, 2, 0, 2, 3]
    col_th = rng.uniform(0.003, 0.006)
    lat_total = rng.uniform(0.10, 0.16) * rng.choice([-1.0, 1.0])
    up_total = rng.uniform(0.05, 0.08)
    pin_lift = rng.uniform(0.01, 0.025)
    steps = 8
    cfg = base_cfg(dt=1.0 / 60.0, substeps=3, iterations=6, self_collision=False, col_th=col_th)
    cfg["gravity"] = [0.0, -9.81, 0.0]
    with tempfile.TemporaryDirectory(prefix="csp_p10_") as tmp:
        c = make_client(engine, tmp)
        try:
            c.create_scene("p10", pos, tris, pins=[{"indices": pin_indices, "mode": "fixed"}],
                           mesh_colliders=[{"id": "collection:mover", "positions": sheet_pos,
                                            "triangles": sheet_tris}])
            c.set_simulation("p10", cfg)
            total = 6
            c.step(total)
            pkt = get_frame_at_least(c, total)
            P0 = np.asarray(pkt.positions, dtype=np.float64).reshape(-1, 3)
            centroid0 = P0.mean(axis=0)
            max_pin_err = 0.0
            max_tunnel = 0.0
            min_clear = 9.0
            last_pkt = pkt
            for s in range(1, steps + 1):
                t = s / float(steps)
                y_sheet = sheet_init_y + up_total * t
                moved = [v + (y_sheet - sheet_init_y if i % 3 == 1 else 0.0)
                         for i, v in enumerate(sheet_pos)]
                targets = []
                for k in range(len(pin_indices)):
                    targets.extend((rest_pins[k, 0] + lat_total * t,
                                    rest_pins[k, 1] + pin_lift * t,
                                    rest_pins[k, 2]))
                resp = c.update_collider_deform([{"id": "collection:mover", "positions": moved}], targets)
                assert resp.get("updated") == 1 and resp.get("pin_count") == len(pin_indices), resp
                total += 2
                c.step(2)
                pkt = get_frame_at_least(c, total)
                last_pkt = pkt
                P = np.asarray(pkt.positions, dtype=np.float64).reshape(-1, 3)
                want = np.asarray(targets, dtype=np.float64).reshape(-1, 3)
                err = float(np.linalg.norm(P[pin_indices] - want, axis=1).max())
                max_pin_err = max(max_pin_err, err)
                # Sheet is below cloth: nothing may end up below the sheet surface.
                # Plane contact uses thickness, so allowed minimum is y_sheet - tolerance.
                min_y = float(P[:, 1].min())
                max_tunnel = max(max_tunnel, y_sheet - min_y)
                n_above = int(np.sum(P[:, 1] >= y_sheet + col_th - 0.004))
                min_clear = min(min_clear, float(min_y - y_sheet))
                assert n_above >= len(pin_indices) + 1, f"seed={seed} step={s}: cloth below collider {n_above}"
            P_end = np.asarray(last_pkt.positions, dtype=np.float64).reshape(-1, 3)
            centroid_shift = float(abs(P_end.mean(axis=0)[0] - centroid0[0]))
            pin_shift = float(abs(lat_total))
            follow_ratio = centroid_shift / max(pin_shift, 1e-9)
            finite = bool(np.all(np.isfinite(P_end)))
            ok = (finite and max_pin_err <= 0.008 and follow_ratio >= 0.25 and
                  max_tunnel <= col_th + 0.006 and min_clear >= -0.006)
            details = {
                "lat_total": round(lat_total, 4), "up_total": round(up_total, 4),
                "col_th": round(col_th, 5), "pins": len(pin_indices),
                "max_pin_err": round(max_pin_err, 6),
                "centroid_follow_ratio": round(follow_ratio, 3),
                "min_clearance_m": round(min_clear, 5),
                "max_tunnel_m": round(max_tunnel, 5),
            }
            if not ok:
                raise AssertionError(f"P10 violated: {details}")
            return details
        finally:
            c.close(graceful=True)


def case_p11(seed: int) -> dict:
    return runtime_follow_case(seed)


def case_p12(seed: int) -> dict:
    return runtime_pin_band_case(seed)


def case_p13(seed: int) -> dict:
    return client_encoding_case(seed)


# ---------------------------------------------------------------------------
# Property runner
# ---------------------------------------------------------------------------
def run_suite(engine: str, json_out: str | None, backend: str = "cpu",
              real_gpu: bool = False) -> tuple[int, dict]:
    global ENGINE_BACKEND, USE_REAL_GPU_FOR_P7
    ENGINE_BACKEND = backend
    USE_REAL_GPU_FOR_P7 = bool(real_gpu)
    properties = [
        ("P1_grab_drag_penetration", "真实裙子拖拽抓取跟随且残余相交<0.50%", [11, 29, 47], case_p1),
        ("P2_edge_edge_crossing", "边-边交叉1帧内消解", [0, 1, 2, 3, 4], case_p2),
        ("P3_self_collision_layers", "双层自碰撞不穿透", [5, 17], case_p3),
        ("P4_grab_quality_lock", "抓取期间保持q0/4子步", [7, 23], case_p4),
        ("P5_release_quality_recovery", "松手后前5帧出现全质量", [13, 31], case_p5),
        ("P6_realtime_pacing", "实时限帧/关闭后不限帧", [3, 5, 6, 8, 9], case_p6),
        ("P7_gpu_first_step_no_grab", "GPU首步无抓取不崩溃", [2, 8], case_p7),
        ("P8_mouse_redraw_throttle", "MOUSEMOVE重绘<=61次/秒", [4, 19, 41], case_p8),
        ("P9_display_smoothing_60hz", "引擎抖动帧下60Hz显示连续且跟踪有界", [3, 7, 19], case_p9),
        ("P10_animated_collider_pin_atomic", "动画网格碰撞体位置+固定点目标原子更新后布料跟随且不穿透", [3, 7, 11], case_p10),
        ("P11_runtime_collider_follow", "播放中碰撞体逐帧同步调度、固定点跟随变形与刚体位移", [2, 5, 11], case_p11),
        ("P12_auto_pin_waistband_band", "自动固定覆盖整圈倾斜腰头带且迁移旧4点快照", [1, 4, 9], case_p12),
        ("P13_client_2d_array_encoding", "真实客户端将(N,3)/(P,3) ndarray编码为3N/3P浮点并正确声明顶点/固定点数", [1, 3, 8], case_p13),
    ]
    results = []
    failures = 0
    for name, desc, seeds, fn in properties:
        cases = []
        for seed in seeds:
            try:
                if name in ("P8_mouse_redraw_throttle", "P9_display_smoothing_60hz", "P11_runtime_collider_follow", "P12_auto_pin_waistband_band", "P13_client_2d_array_encoding"):
                    metrics = fn(seed)
                else:
                    metrics = fn(engine, seed)
                cases.append({"seed": seed, "passed": True, "metrics": metrics})
                print(f"[PASS] {name} seed={seed} {metrics}", flush=True)
            except Exception as exc:  # noqa: BLE001
                failures += 1
                cases.append({"seed": seed, "passed": False, "error": f"{type(exc).__name__}: {exc}"})
                print(f"[FAIL] {name} seed={seed} {type(exc).__name__}: {exc}", flush=True)
        results.append({"property": name, "description": desc, "seeds": seeds,
                        "passed": all(c["passed"] for c in cases), "cases": cases})
    summary = {"engine": engine, "backend": backend, "real_gpu_hook": bool(real_gpu),
               "engine_version": None, "passed": failures == 0,
               "total_cases": sum(len(r["cases"]) for r in results), "failed_cases": failures,
               "properties": results}
    if json_out:
        Path(json_out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"PROPERTY_SUITE_{'OK' if failures == 0 else 'FAILED'}: "
          f"{summary['total_cases'] - failures}/{summary['total_cases']} cases passed", flush=True)
    return (0 if failures == 0 else 1), summary


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", default=None)
    ap.add_argument("--json-out", default=None)
    ap.add_argument("--backend", default="cpu", choices=["cpu", "opencl"])
    ap.add_argument("--real-gpu", action="store_true",
                    help="P7 uses the real OpenCL device instead of the CSP_TEST_GPU_SIM hook")
    args = ap.parse_args()
    engine = args.engine or default_engine()
    code, _ = run_suite(engine, args.json_out, backend=args.backend, real_gpu=args.real_gpu)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
