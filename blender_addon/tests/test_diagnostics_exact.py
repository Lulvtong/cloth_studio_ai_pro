"""Regression guard for CPU performance optimizations:
- diagnostics metrics still match an independent recomputation from returned positions;
- repeated identical runs are deterministic (cached constraint constants / diagnostics split).
"""
from __future__ import annotations

import math
import sys
import tempfile
import time
from pathlib import Path

ADDON_DIR = Path(__file__).resolve().parents[1]
ROOT = ADDON_DIR.parent
if str(ADDON_DIR) not in sys.path:
    sys.path.insert(0, str(ADDON_DIR))

from bridge.client import EngineClient  # noqa: E402


def make_scene():
    nx, ny, dx = 8, 4, 0.05
    pos, tris = [], []
    for j in range(ny):
        for i in range(nx):
            pos.extend((i * dx, 1.0, j * dx))
    for j in range(ny - 1):
        for i in range(nx - 1):
            a = j * nx + i
            b = a + 1
            c = a + nx
            d = c + 1
            tris.extend((a, b, d, a, d, c))
    return nx, ny, dx, pos, tris


def run_once(engine: str, frames: int):
    nx, ny, dx, rest_pos, tris = make_scene()
    pins = [{"indices": list(range(nx)), "mode": "fixed"}]
    cfg = {
        "dt": 1.0 / 60.0, "substeps": 2, "iterations": 4,
        "gravity": [0.0, -9.81, 0.0], "damping": 0.01, "preview_every": 1, "seed": 1,
        "materials": [{"id": "diag", "density_kg_m2": 0.2, "stretch_compliance": 1e-5,
                       "bend_compliance": 1e-4, "shear_compliance": 5e-5,
                       "friction": 0.4, "thickness_m": 0.001}],
        "collision": {"thickness_m": 0.002, "iterations": 1, "self_collision": False,
                      "self_thickness_m": 0.01},
        "output": {"positions": True, "velocities": False, "normals": False},
        "realtime_priority": False,
    }
    with tempfile.TemporaryDirectory(prefix="csp_diag_exact_") as td:
        c = EngineClient(engine, log_dir=td, backend="cpu", blender_version="5.2.6")
        c.launch(timeout=10.0)
        try:
            c.create_scene("diag", rest_pos, tris, pins=pins)
            c.set_simulation("diag", cfg)
            # Manual stepping gives exactly `frames` simulated steps regardless
            # of engine wall-clock speed (free-running sampling could overshoot
            # by several frames on a faster binary and break determinism).
            c.step(frames)
            pkt = None
            deadline = time.time() + 8.0
            while time.time() < deadline:
                p = c.latest_frame()
                if p is not None and p.frame_index >= frames:
                    pkt = p
                    break
                time.sleep(0.004)
            assert pkt is not None, "timeout waiting for frames"
            assert pkt.frame_index == frames, (pkt.frame_index, frames)
            return list(pkt.positions), dict(pkt.stats or {})
        finally:
            c.close(graceful=True)


def metrics(rest_pos, pos, tris):
    nx, ny, dx = 8, 4, 0.05
    n = nx * ny
    edges = {}
    for t in range(len(tris) // 3):
        tri = tris[t * 3:t * 3 + 3]
        for k in range(3):
            u, v, opp = tri[k], tri[(k + 1) % 3], tri[(k + 2) % 3]
            key = (min(u, v), max(u, v))
            rec = edges.get(key)
            if rec is None:
                edges[key] = [opp, None]
            elif rec[1] is None and rec[0] != opp:
                rec[1] = opp

    def dist(p, a, b):
        return math.sqrt(sum((p[a * 3 + k] - p[b * 3 + k]) ** 2 for k in range(3)))

    ratios = []
    max_err = 0.0
    for (u, v) in edges:
        rest = dist(rest_pos, u, v)
        ln = dist(pos, u, v)
        ratios.append(ln / rest)
        max_err = max(max_err, abs(ln - rest))
    for _key, rec in edges.items():
        a, b = rec
        if b is None:
            continue
        rest = dist(rest_pos, a, b)
        max_err = max(max_err, abs(dist(pos, a, b) - rest))
    return {
        "stretch_max_ratio": max(ratios),
        "stretch_min_ratio": min(ratios),
        "stretch_mean_ratio": sum(ratios) / len(ratios),
        "constraint_max_error": max_err,
    }


def main():
    engine = ROOT / "engine" / "build-linux" / "bin" / "cloth_engine"
    if not engine.is_file():
        print(f"[SKIP] engine not built: {engine}")
        return 0
    _nx, _ny, _dx, rest_pos, tris = make_scene()
    pos1, st1 = run_once(str(engine), 4)
    pos2, st2 = run_once(str(engine), 4)
    assert len(pos1) == len(pos2) == len(rest_pos)
    max_pos_diff = max(abs(a - b) for a, b in zip(pos1, pos2))
    assert max_pos_diff <= 1e-6, f"nondeterministic positions: {max_pos_diff}"
    assert st1.get("step_ms") is not None
    for key in ("stretch_constraint_count", "shear_constraint_count", "seam_constraint_count"):
        assert st1.get(key) == st2.get(key), (key, st1.get(key), st2.get(key))

    want = metrics(rest_pos, pos1, tris)
    for key, expected in want.items():
        got = float(st1[key])
        tol = 3e-5 if "ratio" in key else 1e-4
        assert abs(got - expected) < tol, (key, got, expected)
    print(f"[PASS] diagnostics exact: max_ratio={st1['stretch_max_ratio']:.5f} "
          f"mean_ratio={st1['stretch_mean_ratio']:.5f} "
          f"constraint_max_error={st1['constraint_max_error']:.5f} "
          f"determinism_max_pos_diff={max_pos_diff:.2e}")
    print("DIAGNOSTICS_EXACT_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
