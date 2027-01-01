#!/usr/bin/env python3
"""A/B benchmark: dense closed character collider + skirt (CPU/OpenCL).

The body is a watertight, consistently-wound 28k-triangle cylinder matching the
triangle count of the real Konark character collider, and the skirt has ~704
vertices like the real Konark skirt. Run twice with CSP_ENGINE_BIN pointing at
a baseline and a candidate binary to compare the same scene:

  CSP_ENGINE_BIN=/path/to/baseline python3 tools/bench_dense_collider.py --out base.json
  CSP_ENGINE_BIN=/path/to/candidate python3 tools/bench_dense_collider.py --out opt.json
"""
from __future__ import annotations

import argparse
import json
import math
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


def make_body(seg=64, rings=220, r=0.25, y0=0.25, y1=1.12):
    pos, tris = [], []
    for j in range(rings + 1):
        y = y0 + (y1 - y0) * j / rings
        for i in range(seg):
            a = 2.0 * math.pi * i / seg
            pos.extend((r * math.cos(a), y, r * math.sin(a)))
    for j in range(rings):
        for i in range(seg):
            a = j * seg + i
            b = j * seg + (i + 1) % seg
            c = a + seg
            d = b + seg
            tris.extend((a, c, b, b, c, d))
    cb = len(pos) // 3
    pos.extend((0.0, y0, 0.0))
    ct = len(pos) // 3
    pos.extend((0.0, y1, 0.0))
    for i in range(seg):
        i2 = (i + 1) % seg
        # Both caps wound opposite to the side strip rings: closed, consistent.
        tris.extend((cb, i, i2, ct, rings * seg + i2, rings * seg + i))
    return pos, tris


def make_skirt(seg=64, rows=11, r0=0.24, r1=0.36, ytop=1.02, ybot=0.55):
    pos, tris = [], []
    for j in range(rows):
        y = ytop + (ybot - ytop) * j / (rows - 1)
        r = r0 + (r1 - r0) * j / (rows - 1)
        for i in range(seg):
            a = 2.0 * math.pi * i / seg
            pos.extend((r * math.cos(a), y, r * math.sin(a)))
    for j in range(rows - 1):
        for i in range(seg):
            a = j * seg + i
            b = j * seg + (i + 1) % seg
            c = a + seg
            d = b + seg
            tris.extend((a, b, d, a, d, c))
    return pos, tris


def median(v):
    return round(statistics.median(v), 4) if v else None


def mean(v):
    return round(statistics.mean(v), 4) if v else None


def p95(v):
    if not v:
        return None
    s = sorted(v)
    return round(s[min(len(s) - 1, int(0.95 * len(s)))], 4)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", type=int, default=120)
    ap.add_argument("--r0", type=float, default=0.24)
    ap.add_argument("--r1", type=float, default=0.36)
    ap.add_argument("--self-collision", type=int, default=1)
    ap.add_argument("--out", default="")
    ap.add_argument("--max-seconds", type=float, default=120.0)
    args = ap.parse_args()
    bp, bt = make_body()
    cp, ct = make_skirt(r0=args.r0, r1=args.r1)
    with tempfile.TemporaryDirectory(prefix="csp_dense_bench_") as tmp:
        c = t.launch(tmp)
        try:
            c.create_scene("dense_bench", cp, ct,
                           pins=[{"indices": list(range(64)), "mode": "fixed"}],
                           mesh_colliders=[{"id": "body", "positions": bp, "triangles": bt}],
                           topology_version=2)
            cfg = t.base_cfg(dt=1.0 / 60.0, substeps=4, iterations=8,
                             self_collision=bool(args.self_collision), self_th=0.004, col_th=0.002)
            c.set_simulation("dense_bench", cfg)
            c.start()
            rows = []
            t0 = time.perf_counter()
            while time.perf_counter() - t0 < args.max_seconds:
                time.sleep(0.004)
                pkt = c.latest_frame()
                if pkt is None:
                    continue
                if pkt.frame_index > 15:
                    st = pkt.stats or {}
                    rows.append({
                        "frame": int(pkt.frame_index),
                        "step_ms": float(st.get("step_ms", 0.0)),
                        "constraint_ms": float(st.get("constraint_ms", 0.0)),
                        "collision_ms": float(st.get("collision_ms", 0.0)),
                        "collisions": int(st.get("collisions", 0)),
                        "self_collisions": int(st.get("self_collisions", 0)),
                        "collision_max_depth": float(st.get("collision_max_depth", 0.0)),
                        "stable": bool(st.get("stable", False)),
                        "backend": st.get("backend"),
                        "gpu_used": bool(st.get("gpu_used", False)),
                    })
                if pkt.frame_index >= args.frames:
                    break
            step = [r["step_ms"] for r in rows]
            col = [r["collision_ms"] for r in rows]
            con = [r["constraint_ms"] for r in rows]
            summary = {
                "body": {"vertices": len(bp) // 3, "triangles": len(bt) // 3,
                         "closed_consistent": True},
                "cloth": {"vertices": len(cp) // 3, "triangles": len(ct) // 3},
                "samples": len(rows),
                "step_ms": {"median": median(step), "mean": mean(step), "p95": p95(step)},
                "constraint_ms": {"median": median(con), "mean": mean(con)},
                "collision_ms": {"median": median(col), "mean": mean(col), "p95": p95(col)},
                "collisions_median": median([r["collisions"] for r in rows]),
                "self_collisions_median": median([r["self_collisions"] for r in rows]),
                "stable_all": all(r["stable"] for r in rows) if rows else False,
                "max_collision_depth": max((r["collision_max_depth"] for r in rows), default=0.0),
                "backend": rows[-1]["backend"] if rows else None,
                "gpu_used_any": any(r["gpu_used"] for r in rows),
            }
            payload = {"summary": summary, "raw": rows}
            if args.out:
                Path(args.out).parent.mkdir(parents=True, exist_ok=True)
                Path(args.out).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({"summary": summary, "tree": str(Path(t.find_engine()))}, ensure_ascii=False))
            return 0
        finally:
            c.close(graceful=True)


if __name__ == "__main__":
    sys.exit(main())
