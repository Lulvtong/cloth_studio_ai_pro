"""Reproducible Linux CPU benchmark for the self-collision solver.

Usage:
  python3 tools/bench_self_collision.py
  CSP_ENGINE_BIN=/path/to/cloth_engine python3 tools/bench_self_collision.py --out out.json
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender_addon" / "tests"))
import test_physics_v2 as t  # noqa: E402

if os.environ.get("CSP_ENGINE_BIN"):
    t.find_engine = lambda: os.environ["CSP_ENGINE_BIN"]


def run_case(name, pos, tris, pins, frames=30):
    raw = []
    with tempfile.TemporaryDirectory(prefix="csp_bench_") as tmp:
        c = t.launch(tmp)
        try:
            c.create_scene(name, pos, tris, pins=[{"indices": pins, "mode": "fixed"}])
            c.set_simulation(name, t.base_cfg(dt=0.02, substeps=4, iterations=8, self_collision=True, self_th=0.004, col_th=0.002))
            c.start()
            deadline = time.perf_counter() + 60.0
            while time.perf_counter() < deadline:
                time.sleep(0.005)
                pkt = c.latest_frame()
                if pkt is None:
                    continue
                if pkt.frame_index > 5:
                    st = pkt.stats or {}
                    raw.append({
                        "frame": int(pkt.frame_index),
                        "step_ms": float(st.get("step_ms", 0.0)),
                        "collision_ms": float(st.get("collision_ms", 0.0)),
                        "self_collisions": int(st.get("self_collisions", 0)),
                        "stable": bool(st.get("stable", False)),
                    })
                if pkt.frame_index >= frames:
                    break
            step_ms = [r["step_ms"] for r in raw]
            col_ms = [r["collision_ms"] for r in raw]
            self_hits = [r["self_collisions"] for r in raw]
            summary = {
                "name": name,
                "verts": len(pos) // 3,
                "tris": len(tris) // 3,
                "frames": len(step_ms),
                "step_ms_median": statistics.median(step_ms) if step_ms else None,
                "step_ms_mean": statistics.mean(step_ms) if step_ms else None,
                "step_ms_max": max(step_ms) if step_ms else None,
                "collision_ms_median": statistics.median(col_ms) if col_ms else None,
                "self_contacts_max": max(self_hits) if self_hits else 0,
                "stable_all": all(r["stable"] for r in raw) if raw else False,
            }
            print(
                f"{name}: verts={summary['verts']} tris={summary['tris']} frames={summary['frames']} "
                f"step_ms median={summary['step_ms_median']:.2f} mean={summary['step_ms_mean']:.2f} "
                f"max={summary['step_ms_max']:.2f} collision_ms median={summary['collision_ms_median']:.2f} "
                f"self_contacts_max={summary['self_contacts_max']}"
            )
            return summary, raw
        finally:
            c.close(graceful=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    # 1) Flat 74x74 sheet (5476 verts / 10658 tris), no contacts, self-collision on.
    pos, tris = t.grid_patch(74, 74, 0.3, -0.5, 0.5, -0.5, 0.5)
    s1, r1 = run_case("single_sheet_74x74", pos, tris, [0, 73])
    # 2) Two layers 37x74 = 5476 verts / 10512 tris, 0.006 apart, all four corners pinned.
    pos2, tris2 = [], []
    nx, ny = 37, 74
    n = nx * ny
    for layer, y in enumerate((0.30, 0.306)):
        p, tr = t.grid_patch(nx, ny, y, -0.5, 0.5, -0.5, 0.5)
        pos2.extend(p)
        tris2.extend(v + layer * n for v in tr)
    s2, r2 = run_case("two_layer_37x74", pos2, tris2,
                      [0, nx - 1, (ny - 1) * nx, n - 1, n, n + nx - 1,
                       n + (ny - 1) * nx, 2 * n - 1])
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps({"engine": str(t.find_engine()), "summary": [s1, s2],
                                              "raw": {"single_sheet_74x74": r1, "two_layer_37x74": r2}},
                                             ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
