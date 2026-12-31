"""Benchmark interactive responsiveness: full quality vs realtime-priority mode.

Synthetic scene matches the user's stress case in scale: 4 cloth parts with
10,000 vertices / 19,208 triangles, a 500x500 mesh collider (500,000 tris),
self collision on, substeps=4, iterations=8, collision iterations=4.

Usage: python3 tools/bench_realtime_response.py [path/to/cloth_engine]
"""
from __future__ import annotations

import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender_addon"))
sys.path.insert(0, str(ROOT / "blender_addon" / "tests"))
from bridge import EngineClient  # noqa: E402
from test_physics_v2 import find_engine, grid_patch  # noqa: E402


def make_scene(c: EngineClient):
    pos_parts, tri_parts = [], []
    base = 0
    # 4 x 50x50 = 10,000 vertices / 19,208 triangles, overlapping flat sheets.
    for k in range(4):
        p, tr = grid_patch(50, 50, 2.0, 0.2 + k * 0.15, 0.0, -1.0, 1.0)
        pos_parts.extend(p)
        tri_parts.extend(i + base for i in tr)
        base += len(p) // 3
    cpos, ctris = grid_patch(500, 500, 0.0, -2.0, 2.0, -2.0, 2.0)
    c.create_scene("realtime_bench", pos_parts, tri_parts,
                   mesh_colliders=[{"id": "body", "positions": cpos, "triangles": ctris}])
    cfg = {
        "dt": 1.0 / 60.0, "substeps": 4, "iterations": 8,
        "gravity": [0.0, -9.81, 0.0], "damping": 0.01, "preview_every": 1, "seed": 1,
        "materials": [{"id": "cotton", "density_kg_m2": 0.2, "stretch_compliance": 1e-5,
                       "bend_compliance": 1e-4, "friction": 0.4, "thickness_m": 0.001}],
        "collision": {"thickness_m": 0.1, "iterations": 4, "self_collision": True,
                      "self_thickness_m": 0.01},
        "output": {"positions": True, "velocities": False, "normals": False},
    }
    return cfg, pos_parts


def collect_frames(c: EngineClient, count: int, timeout: float = 20.0):
    rows, last = [], -1
    deadline = time.perf_counter() + timeout
    while len(rows) < count and time.perf_counter() < deadline:
        pkt = c.latest_frame()
        if pkt is not None and pkt.frame_index > last:
            last = pkt.frame_index
            rows.append((time.perf_counter(), pkt))
        else:
            time.sleep(0.002)
    return rows


def measure_grab_latency(c: EngineClient, vertex: int, base_x: float, offset: float):
    target = [base_x + offset, 2.0, 0.2]
    t0 = time.perf_counter()
    c.grab([vertex], target, [0.0, 0.0, 0.0])
    t_ack = time.perf_counter()
    deadline = t_ack + 5.0
    t_seen = None
    while time.perf_counter() < deadline:
        pkt = c.latest_frame()
        if pkt is not None:
            x = pkt.positions[vertex * 3]
            if abs(x - target[0]) < 1e-4 and abs(pkt.positions[vertex * 3 + 1] - target[1]) < 1e-4:
                t_seen = time.perf_counter()
                break
        time.sleep(0.001)
    c.release_grab()
    return (t_ack - t0) * 1000.0, ((t_seen - t0) * 1000.0 if t_seen is not None else -1.0)


def run_mode(engine: str, realtime: bool):
    with tempfile.TemporaryDirectory() as tmp:
        c = EngineClient(engine, log_dir=tmp, backend="cpu", blender_version="5.2.6")
        c.launch(timeout=15.0)
        try:
            cfg, pos = make_scene(c)
            cfg["realtime_priority"] = realtime
            c.set_simulation("realtime_bench", cfg)
            c.start()
            warm = collect_frames(c, 3 if realtime else 2)
            rows = collect_frames(c, 24 if realtime else 6)
            frames = rows
            stats = [pkt.stats or {} for _, pkt in frames]
            periods_ms = [(frames[i][0] - frames[i - 1][0]) * 1000.0 for i in range(1, len(frames))]
            step_ms = [float(s.get("step_ms", 0.0)) for s in stats]
            quality = [int(s.get("quality_level", 0) or 0) for s in stats]
            eff = {
                "substeps": int(stats[-1].get("substeps", 0) or 0),
                "iterations": int(stats[-1].get("iterations", 0) or 0),
                "collision_iterations": int(stats[-1].get("collision_iterations", 0) or 0),
                "slice_stride": int(stats[-1].get("slice_stride", 1) or 1),
            }
            # Grab vertex 25 of part 0 (row 0, col 25), near x=0, y=2, z=0.2.
            v = 25
            base_x = pos[v * 3]
            grab_rows = []
            for k in range(4 if realtime else 2):
                grab_rows.append(measure_grab_latency(c, v, base_x, 0.15 + 0.02 * k))
                time.sleep(0.08)
            return {
                "realtime": realtime,
                "step_ms_median": statistics.median(step_ms),
                "frame_period_ms_median": statistics.median(periods_ms) if periods_ms else None,
                "quality_levels": quality,
                "effective": eff,
                "self_collisions_last": int(stats[-1].get("self_collisions", 0) or 0),
                "grab_ack_ms": [round(a, 1) for a, _ in grab_rows],
                "grab_to_frame_ms": [round(b, 1) for _, b in grab_rows],
            }
        finally:
            c.close(graceful=True)


def main() -> int:
    engine = sys.argv[1] if len(sys.argv) > 1 else str(find_engine())
    full = run_mode(engine, False)
    rt = run_mode(engine, True)
    print("FULL   :", full)
    print("REALTIME:", rt)
    if not rt["frame_period_ms_median"] or not full["frame_period_ms_median"]:
        print("REALTIME_BENCH_FAIL: no frames")
        return 1
    speedup = full["frame_period_ms_median"] / rt["frame_period_ms_median"]
    print(f"REALTIME_BENCH_OK speedup={speedup:.1f}x")
    return 0


if __name__ == "__main__":
    sys.exit(main())
