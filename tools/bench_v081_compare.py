"""v0.8.1 empirical benchmark: old (v0.8.0) vs new (v0.8.1) engine.

Measures on the same host, scene and drag script:
  1. fixed-quality deterministic drag (paused manual step, q0/4 substeps):
     step_ms, collision_ms, non-adjacent intersecting triangle pairs after drag/release;
  2. realtime_priority=true interactive drag: quality level actually used, step/collision
     timing, GRAB ack latency, residual intersections;
  3. realtime pacing: small cloth frame throughput with realtime_priority true/false.

Usage:
  python3 tools/bench_v081_compare.py --old-engine /path/0.8.0 --new-engine /path/0.8.1 \
      --out docs/evidence/v081_benchmark_linux_cpu.json
"""
from __future__ import annotations

import argparse
import json
import math
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
for p in (str(ROOT / "blender_addon"), str(ROOT / "blender_addon" / "tests")):
    if p not in sys.path:
        sys.path.insert(0, p)

from bridge import EngineClient  # noqa: E402
from test_properties_v081 import (  # noqa: E402
    base_cfg, grid_patch, load_fixture, nonadjacent_intersections,
)


def get_frame(c: EngineClient, target: int, timeout: float = 5.0):
    deadline = time.time() + timeout
    pkt = c.latest_frame()
    while time.time() < deadline:
        if pkt is not None and pkt.frame_index >= target:
            return pkt
        time.sleep(0.002)
        pkt = c.latest_frame()
    raise RuntimeError(f"frame {target} not reached (latest={None if pkt is None else pkt.frame_index})")


def engine_version(path: str) -> str:
    try:
        out = subprocess.check_output([path, "--version"], text=True, timeout=10)
        return out.splitlines()[0].strip()
    except Exception as exc:  # noqa: BLE001
        return f"unknown ({exc})"


def open_client(engine: str, tmp: str, backend: str) -> EngineClient:
    c = EngineClient(engine, log_dir=tmp, backend=backend, blender_version="5.2.6")
    c.launch(timeout=20.0)
    return c


def measure_fixed_quality_drag(engine: str, backend: str) -> dict:
    data = load_fixture()
    cfg = dict(data["config"])
    cfg["realtime_priority"] = False
    cfg["substeps"] = 4
    cfg["output"] = dict(cfg["output"])
    warm, steps = 20, 45
    seed = 463
    with tempfile.TemporaryDirectory(prefix="csp_bench_fixed_") as tmp:
        c = open_client(engine, tmp, backend)
        try:
            c.create_scene("scene", data["positions"], data["triangles"], pins=data["pins"],
                           collision_objects=data["collisions"], shears=data["shears"], seams=data["seams"])
            c.set_simulation("scene", cfg)
            step_ms, col_ms, selfs = [], [], []
            for k in range(warm):
                c.step(1)
                pkt = get_frame(c, k + 1)
                st = pkt.stats or {}
                step_ms.append(float(st.get("step_ms", 0.0)))
                col_ms.append(float(st.get("collision_ms", 0.0)))
                selfs.append(int(st.get("self_collisions", 0)))
            pkt = get_frame(c, warm)
            P = np.asarray(pkt.positions, dtype=np.float64).reshape(-1, 3)
            cp = P[seed].copy()
            dist = np.linalg.norm(P - cp, axis=1)
            inds = [int(i) for i in np.where(dist <= 0.08)[0][:128]]
            if seed not in inds:
                inds = [seed]
            offsets = [float(v) for idx in inds for v in (P[idx] - cp)]
            drag_step, drag_col, drag_self = [], [], []
            for s in range(steps):
                t = (s + 1) / steps
                target = [cp[0] + 0.25 * t, cp[1] + 2.2 * t, cp[2] + 0.1 * t]
                c.grab(inds, target, offsets)
                c.step(1)
                pkt = get_frame(c, warm + s + 1)
                st = pkt.stats or {}
                drag_step.append(float(st.get("step_ms", 0.0)))
                drag_col.append(float(st.get("collision_ms", 0.0)))
                drag_self.append(int(st.get("self_collisions", 0)))
            drag_hits = nonadjacent_intersections(pkt.positions, data["triangles"])
            c.release_grab()
            c.step(5)
            pkt2 = get_frame(c, warm + steps + 5)
            release_hits = nonadjacent_intersections(pkt2.positions, data["triangles"])
            return {
                "warm_step_ms_median": round(statistics.median(step_ms), 2),
                "warm_collision_ms_median": round(statistics.median(col_ms), 2),
                "warm_self_contacts_median": int(statistics.median(selfs)),
                "drag_step_ms_median": round(statistics.median(drag_step), 2),
                "drag_step_ms_max": round(max(drag_step), 2),
                "drag_collision_ms_median": round(statistics.median(drag_col), 2),
                "drag_collision_ms_max": round(max(drag_col), 2),
                "drag_self_contacts_median": int(statistics.median(drag_self)),
                "drag_step_ms_samples": [round(v, 2) for v in drag_step],
                "drag_intersecting_pairs": len(drag_hits),
                "release_intersecting_pairs": len(release_hits),
                "grab_patch": len(inds),
            }
        finally:
            c.close(graceful=True)


def measure_realtime_drag(engine: str, backend: str) -> dict:
    data = load_fixture()
    cfg = dict(data["config"])
    cfg["realtime_priority"] = True
    seed = 463
    drag_iters = 24
    with tempfile.TemporaryDirectory(prefix="csp_bench_rt_") as tmp:
        c = open_client(engine, tmp, backend)
        try:
            c.create_scene("scene", data["positions"], data["triangles"], pins=data["pins"],
                           collision_objects=data["collisions"], shears=data["shears"], seams=data["seams"])
            c.set_simulation("scene", cfg)
            c.start()
            seen = set()
            t0 = time.time()
            warm = []
            while time.time() - t0 < 8 and len(seen) < 12:
                pkt = c.latest_frame()
                if pkt is not None and pkt.frame_index not in seen:
                    seen.add(pkt.frame_index)
                    st = pkt.stats or {}
                    warm.append((st.get("quality_level"), st.get("substeps"), float(st.get("step_ms", 0.0))))
                time.sleep(0.002)
            pkt = c.latest_frame()
            P = np.asarray(pkt.positions, dtype=np.float64).reshape(-1, 3)
            cp = P[seed].copy()
            dist = np.linalg.norm(P - cp, axis=1)
            inds = [int(i) for i in np.where(dist <= 0.08)[0][:128]]
            if seed not in inds:
                inds = [seed]
            offsets = [float(v) for idx in inds for v in (P[idx] - cp)]
            step_ms, col_ms, ack_ms, q_sub = [], [], [], []
            for s in range(drag_iters):
                t = (s + 1) / drag_iters
                target = [cp[0] + 0.25 * t, cp[1] + 2.2 * t, cp[2] + 0.1 * t]
                ta = time.perf_counter()
                c.grab(inds, target, offsets)
                ack_ms.append((time.perf_counter() - ta) * 1000.0)
                time.sleep(0.016)
                lp = c.latest_frame()
                if lp is not None:
                    st = lp.stats or {}
                    step_ms.append(float(st.get("step_ms", 0.0)))
                    col_ms.append(float(st.get("collision_ms", 0.0)))
                    q_sub.append((st.get("quality_level"), st.get("substeps")))
            ver, pkt = c.frame_snapshot()
            pkt = c.wait_frame_after(ver, timeout=2.0) or pkt
            drag_hits = nonadjacent_intersections(pkt.positions, data["triangles"])
            drag_frame = pkt.frame_index
            c.release_grab()
            rel = []
            time.sleep(0.02)
            last = -1
            deadline = time.time() + 1.0
            while time.time() < deadline and len(rel) < 8:
                lp = c.latest_frame()
                if lp is not None and lp.frame_index > last:
                    last = lp.frame_index
                    st = lp.stats or {}
                    rel.append((lp.frame_index, st.get("quality_level"), st.get("substeps"),
                                float(st.get("step_ms", 0.0))))
                time.sleep(0.002)
            if last < 0:
                lp = c.latest_frame()
                if lp is not None:
                    last = lp.frame_index
            return {
                "warm_q_sub_tail": [(q, sub) for q, sub, _ in warm[-4:]],
                "warm_step_ms_median": round(statistics.median([x[2] for x in warm]), 2),
                "drag_q_sub_tail": q_sub[-4:],
                "drag_step_ms_median": round(statistics.median(step_ms), 2),
                "drag_step_ms_max": round(max(step_ms), 2),
                "drag_collision_ms_median": round(statistics.median(col_ms), 2),
                "drag_collision_ms_max": round(max(col_ms), 2),
                "grab_ack_ms_median": round(statistics.median(ack_ms), 2),
                "drag_frame": drag_frame,
                "drag_intersecting_pairs": len(drag_hits),
                "release_q_sub_first6": [(q, sub) for _, q, sub, _ in rel[:6]],
                "release_step_ms_samples": [round(x[3], 2) for x in rel[:6]],
            }
        finally:
            c.close(graceful=True)


def measure_pacing(engine: str) -> dict:
    size, dt, k_frames = 7, 1.0 / 60.0, 24
    pos, tris = grid_patch(size, size, 1.0, 0.0, 0.4, -0.2, 0.2)
    out = {}
    for rt in (True, False):
        cfg = base_cfg(dt=dt, substeps=2, iterations=4, self_collision=False, realtime=rt)
        with tempfile.TemporaryDirectory(prefix="csp_bench_pace_") as tmp:
            c = open_client(engine, tmp, "cpu")
            try:
                c.create_scene("pacing", pos, tris,
                               pins=[{"indices": list(range((size - 1) * size, size * size)), "mode": "fixed"}])
                c.set_simulation("pacing", cfg)
                c.start()
                seen = 0
                last = None
                t_first = t_last = None
                deadline = time.time() + 10.0
                while time.time() < deadline and seen < k_frames:
                    pkt = c.latest_frame()
                    if pkt is not None and pkt.frame_index != last:
                        last = pkt.frame_index
                        now = time.perf_counter()
                        if t_first is None:
                            t_first = now
                        t_last = now
                        seen += 1
                    time.sleep(0.001)
                elapsed = (t_last - t_first) if t_first is not None and t_last is not None else float("nan")
                out["realtime" if rt else "unpaced"] = {
                    "frames": seen,
                    "elapsed_s": round(elapsed, 4),
                    "effective_fps": round((seen - 1) / elapsed, 1) if elapsed and elapsed > 0 else None,
                    "expected_s_at_dt": round((k_frames - 1) * dt, 4),
                }
            finally:
                c.close(graceful=True)
    return out


def run_all(engine: str, backend: str) -> dict:
    return {
        "version": engine_version(engine),
        "fixed_quality_drag": measure_fixed_quality_drag(engine, backend),
        "realtime_priority_drag": measure_realtime_drag(engine, backend),
        "pacing_small_scene": measure_pacing(engine),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--old-engine", required=True)
    ap.add_argument("--new-engine", required=True)
    ap.add_argument("--backend", default="cpu")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    result = {
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "host": platform.platform(),
        "backend": args.backend,
        "python": platform.python_version(),
        "old": run_all(args.old_engine, args.backend),
        "new": run_all(args.new_engine, args.backend),
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
