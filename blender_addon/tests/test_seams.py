"""Regression test: seam constraints (rest length 0) stitch two cloth pieces together."""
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

from bridge.client import EngineClient, EngineError  # noqa: E402


def grid(nx, ny, x0, y0, z0, dx=0.05):
    pos, tris = [], []
    for j in range(ny):
        for i in range(nx):
            pos.extend((x0 + i * dx, y0, z0 + j * dx))
    for j in range(ny - 1):
        for i in range(nx - 1):
            a = j * nx + i
            b = a + 1
            c = a + nx
            d = c + 1
            tris.extend((a, b, d, a, d, c))
    return pos, tris


def main():
    engine = ROOT / "engine" / "build-linux" / "bin" / "cloth_engine"
    if not engine.is_file():
        print(f"[SKIP] engine not built: {engine}")
        return 0
    nx = ny = 8
    pa, ta = grid(nx, ny, -0.5, 1.0, 0.0)
    pb, tb = grid(nx, ny, 0.0, 1.0, 0.0)  # 0.15 m gap between facing edges
    n_a = nx * ny
    pos = pa + pb
    tris = ta + [t + n_a for t in tb]
    seams = []
    for j in range(ny):
        a = j * nx + (nx - 1)
        b = n_a + j * nx + 0
        seams.append({"a": a, "b": b, "compliance": 5e-5})
    cfg = {
        "dt": 1.0 / 60.0, "substeps": 4, "iterations": 8,
        "gravity": [0.0, -9.81, 0.0], "damping": 0.01, "preview_every": 1, "seed": 1,
        "materials": [{"id": "cotton", "density_kg_m2": 0.2, "stretch_compliance": 1e-5,
                       "bend_compliance": 1e-4, "friction": 0.4, "thickness_m": 0.001}],
        "collision": {"thickness_m": 0.002, "iterations": 1, "self_collision": False,
                      "self_thickness_m": 0.01},
        "output": {"positions": True, "velocities": False, "normals": False},
    }
    with tempfile.TemporaryDirectory(prefix="csp_seams_") as td:
        c = EngineClient(str(engine), log_dir=td, backend="cpu", blender_version="5.2.6")
        c.launch(timeout=10.0)
        try:
            # Invalid seam index must be rejected.
            bad = EngineClient(str(engine), log_dir=td, backend="cpu", blender_version="5.2.6")
            bad.launch(timeout=10.0)
            try:
                try:
                    bad.create_scene("bad", pos, tris, seams=[{"a": 0, "b": len(pos) // 3}])
                    raise AssertionError("out-of-range seam index was accepted")
                except EngineError as exc:
                    assert exc.code == "E_INVALID_MESH", exc.code
                    print("[PASS] invalid seam index rejected")
            finally:
                bad.close(graceful=True)
            resp = c.create_scene("seams", pos, tris, seams=seams)
            assert resp.get("seam_count") == len(seams), resp
            c.set_simulation("seams", cfg)
            c.start()
            pkt = None
            deadline = time.time() + 8.0
            while time.time() < deadline:
                p = c.latest_frame()
                if p is not None and p.frame_index >= 45:
                    pkt = p
                    break
                time.sleep(0.01)
            assert pkt is not None, "no frame reached"
            total = 0.0
            for sm in seams:
                a, b = sm["a"], sm["b"]
                dx = pkt.positions[a * 3] - pkt.positions[b * 3]
                dy = pkt.positions[a * 3 + 1] - pkt.positions[b * 3 + 1]
                dz = pkt.positions[a * 3 + 2] - pkt.positions[b * 3 + 2]
                total += math.sqrt(dx * dx + dy * dy + dz * dz)
            avg = total / len(seams)
            assert avg < 0.02, f"seams did not stitch: avg distance {avg:.4f} m"
            print(f"[PASS] seams stitch 8 boundary pairs: avg distance after {pkt.frame_index} frames = {avg:.6f} m")
        finally:
            c.close(graceful=True)
    print("SEAM_TESTS_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
