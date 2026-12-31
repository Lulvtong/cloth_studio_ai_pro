"""Four-scale cloth engine benchmark harness (P0-07 / P0-09).

Generates square cloth grids at the task-document scales (10k / 50k / 150k / 300k
vertices), runs the standalone engine over IPC on CPU (or OpenCL when available
on the target machine), and records raw per-frame step_ms and total wall time.

Usage:
  python3 tools/bench_engine_scales.py --out docs/bench_scales.json
  python3 tools/bench_engine_scales.py --scales small,medium --frames 6 --out /tmp/b.json
  python3 tools/bench_engine_scales.py --backend opencl --out docs/bench_scales_opencl.json

The JSON records the exact scene/config contract and raw samples so results are
reproducible; this script does not assert a speedup threshold.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ADDON_DIR = ROOT / "blender_addon"
if str(ADDON_DIR) not in sys.path:
    sys.path.insert(0, str(ADDON_DIR))

from bridge.client import EngineClient  # noqa: E402

SCALES = {
    "small": 10_000,
    "medium": 50_000,
    "large": 150_000,
    "complex": 300_000,
}


def make_grid(target_vertices: int, spacing: float = 0.01):
    side = max(2, int(math.ceil(math.sqrt(target_vertices))))
    nx = ny = side
    n = nx * ny
    pos = []
    for j in range(ny):
        y = 1.0
        z0 = j * spacing
        for i in range(nx):
            pos.extend((i * spacing, y, z0))
    tris = []
    for j in range(ny - 1):
        for i in range(nx - 1):
            a = j * nx + i
            b = a + 1
            c = a + nx
            d = c + 1
            tris.extend((a, b, d, a, d, c))
    return nx, ny, pos, tris


def run_scale(engine: str, scale: str, target: int, backend: str, frames: int,
              substeps: int, iterations: int, timeout_s: float, spacing: float) -> dict:
    nx, ny, pos, tris = make_grid(target, spacing)
    pins = [{"indices": list(range(0, nx)), "mode": "fixed"}]
    cfg = {
        "dt": 1.0 / 60.0,
        "substeps": substeps,
        "iterations": iterations,
        "gravity": [0.0, -9.81, 0.0],
        "damping": 0.01,
        "preview_every": 1,
        "seed": 1,
        "materials": [{
            "id": "bench", "density_kg_m2": 0.2, "stretch_compliance": 1e-5,
            "bend_compliance": 1e-4, "shear_compliance": 5e-5, "friction": 0.4,
            "thickness_m": 0.001,
        }],
        "collision": {"thickness_m": 0.002, "iterations": 1, "self_collision": False,
                      "self_thickness_m": 0.01},
        "output": {"positions": True, "velocities": False, "normals": False},
        "realtime_priority": False,
    }
    rec = {
        "scale": scale,
        "target_vertices": target,
        "grid": [nx, ny],
        "vertex_count": nx * ny,
        "triangle_count": len(tris) // 3,
        "backend_requested": backend,
        "config": cfg,
    }
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="csp_bench_") as td:
        c = EngineClient(engine, log_dir=td, backend=backend, blender_version="5.2.6")
        try:
            c.launch(timeout=30.0)
            t_launch = time.perf_counter() - t0
            t1 = time.perf_counter()
            resp = c.create_scene(f"bench_{scale}", pos, tris, pins=pins)
            t_scene = time.perf_counter() - t1
            t2 = time.perf_counter()
            c.set_simulation(f"bench_{scale}", cfg)
            c.start()
            t_start = time.perf_counter() - t2
            step_ms = []
            frame_ms = []
            last_f = -1
            deadline = time.time() + timeout_s
            t_first = None
            first_wall = None
            while time.time() < deadline:
                p = c.latest_frame()
                if p is not None and p.frame_index != last_f:
                    now = time.perf_counter()
                    if first_wall is None:
                        first_wall = now - t0
                        t_first = now
                    else:
                        frame_ms.append((now - t_first) * 1000.0)
                        t_first = now
                    last_f = p.frame_index
                    step_ms.append(float((p.stats or {}).get("step_ms", 0.0)))
                    if len(step_ms) >= frames:
                        break
                time.sleep(0.002)
            rec.update({
                "ok": len(step_ms) >= frames,
                "launch_s": t_launch,
                "scene_create_s": t_scene,
                "set_sim_start_s": t_start,
                "first_frame_wall_s": first_wall,
                "frames_collected": len(step_ms),
                "step_ms_samples": step_ms,
                "frame_interval_ms_samples": frame_ms,
                "step_ms_median": sorted(step_ms)[len(step_ms) // 2] if step_ms else None,
                "step_ms_min": min(step_ms) if step_ms else None,
                "step_ms_max": max(step_ms) if step_ms else None,
                "stats_last": p.stats if p is not None else {},
                "scene_response": {k: resp.get(k) for k in ("vertex_count", "triangle_count", "seam_count", "shear_count")},
            })
        except Exception as exc:
            rec.update({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        finally:
            try:
                c.close(graceful=True)
            except Exception:
                pass
    rec["wall_total_s"] = time.perf_counter() - t0
    return rec


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", default=str(ROOT / "blender_addon" / "bin" / "linux-x64" / "cloth_engine"))
    ap.add_argument("--backend", default="cpu")
    ap.add_argument("--scales", default="small,medium,large,complex")
    ap.add_argument("--frames", type=int, default=6)
    ap.add_argument("--substeps", type=int, default=1)
    ap.add_argument("--iterations", type=int, default=2)
    ap.add_argument("--spacing", type=float, default=0.01)
    ap.add_argument("--timeout", type=float, default=120.0)
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    names = [s.strip() for s in args.scales.split(",") if s.strip()]
    results = []
    for name in names:
        if name not in SCALES:
            print(f"unknown scale: {name}", file=sys.stderr)
            return 2
        r = run_scale(args.engine, name, SCALES[name], args.backend, args.frames,
                      args.substeps, args.iterations, args.timeout, args.spacing)
        results.append(r)
        if r.get("ok"):
            print(f"[{name}] verts={r['vertex_count']} tris={r['triangle_count']} "
                  f"step_ms median={r['step_ms_median']:.2f} min={r['step_ms_min']:.2f} "
                  f"max={r['step_ms_max']:.2f} first_frame_wall={r['first_frame_wall_s']:.2f}s")
        else:
            print(f"[{name}] FAILED: {r.get('error', 'timeout')}")
    payload = {
        "engine": args.engine,
        "backend": args.backend,
        "frames_requested": args.frames,
        "substeps": args.substeps,
        "iterations": args.iterations,
        "spacing_m": args.spacing,
        "results": results,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"wrote {args.out}")
    return 0 if all(r.get("ok") for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
