"""Reproducible Linux CPU benchmark for the optimized self-collision solver (v0.2.1).

Usage: python3 tools/bench_self_collision.py
"""
from __future__ import annotations

import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender_addon" / "tests"))
import test_physics_v2 as t  # noqa: E402


def run_case(name, pos, tris, pins, frames=30):
    with tempfile.TemporaryDirectory(prefix="csp_bench_") as tmp:
        c = t.launch(tmp)
        try:
            c.create_scene(name, pos, tris, pins=[{"indices": pins, "mode": "fixed"}])
            c.set_simulation(name, t.base_cfg(dt=0.02, substeps=4, iterations=8, self_collision=True, self_th=0.004, col_th=0.002))
            c.start()
            step_ms, col_ms, self_hits = [], [], []
            deadline = time.perf_counter() + 60.0
            while time.perf_counter() < deadline:
                time.sleep(0.005)
                pkt = c.latest_frame()
                if pkt is None:
                    continue
                if pkt.frame_index > 5:
                    st = pkt.stats or {}
                    step_ms.append(float(st.get("step_ms", 0.0)))
                    col_ms.append(float(st.get("collision_ms", 0.0)))
                    self_hits.append(int(st.get("self_collisions", 0)))
                if pkt.frame_index >= frames:
                    break
            print(
                f"{name}: verts={len(pos)//3} tris={len(tris)//3} frames={len(step_ms)} "
                f"step_ms median={statistics.median(step_ms):.2f} mean={statistics.mean(step_ms):.2f} "
                f"max={max(step_ms):.2f} collision_ms median={statistics.median(col_ms):.2f} "
                f"self_contacts_max={max(self_hits) if self_hits else 0}"
            )
        finally:
            c.close(graceful=True)


def main():
    # 1) Flat 74x74 sheet (5476 verts / 10658 tris), no contacts, self-collision on.
    pos, tris = t.grid_patch(74, 74, 0.3, -0.5, 0.5, -0.5, 0.5)
    run_case("single_sheet_74x74", pos, tris, [0, 73])
    # 2) Two layers 37x74 = 5476 verts / 10512 tris, 0.006 apart, all four corners pinned.
    pos2, tris2 = [], []
    nx, ny = 37, 74
    n = nx * ny
    for layer, y in enumerate((0.30, 0.306)):
        p, tr = t.grid_patch(nx, ny, y, -0.5, 0.5, -0.5, 0.5)
        pos2.extend(p)
        tris2.extend(v + layer * n for v in tr)
    run_case("two_layer_37x74", pos2, tris2, [0, nx - 1, (ny - 1) * nx, n - 1, n, n + nx - 1, n + (ny - 1) * nx, 2 * n - 1])


if __name__ == "__main__":
    main()
