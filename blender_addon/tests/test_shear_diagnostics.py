"""Regression test: quad shear constraints and quality diagnostics fields."""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

ADDON_DIR = Path(__file__).resolve().parents[1]
ROOT = ADDON_DIR.parent
if str(ADDON_DIR) not in sys.path:
    sys.path.insert(0, str(ADDON_DIR))

from bridge.client import EngineClient, EngineError  # noqa: E402


def grid(nx, ny, dx=0.05):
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
    return pos, tris


def main():
    engine = ROOT / "engine" / "build-linux" / "bin" / "cloth_engine"
    if not engine.is_file():
        print(f"[SKIP] engine not built: {engine}")
        return 0
    nx = ny = 6
    pos, tris = grid(nx, ny)
    # Quads split as (a,b,d)+(a,d,c): unused shear diagonal is b-c... a=(0,0), b=(1,0), c=(0,1), d=(1,1) -> unused b-c
    shears = []
    for j in range(ny - 1):
        for i in range(nx - 1):
            a = j * nx + i
            b = a + 1
            c = a + nx
            dx = pos[b * 3] - pos[c * 3]
            dz = pos[b * 3 + 2] - pos[c * 3 + 2]
            shears.append({"a": b, "b": c, "rest": (dx * dx + dz * dz) ** 0.5, "compliance": 5e-5})
    pins = [{"indices": [0, nx - 1], "mode": "fixed"}]
    cfg = {
        "dt": 1.0 / 60.0, "substeps": 2, "iterations": 6,
        "gravity": [0.0, -9.81, 0.0], "damping": 0.01, "preview_every": 1, "seed": 1,
        "materials": [{"id": "cotton", "density_kg_m2": 0.2, "stretch_compliance": 1e-5,
                       "bend_compliance": 1e-4, "shear_compliance": 5e-5, "friction": 0.4,
                       "thickness_m": 0.001}],
        "collision": {"thickness_m": 0.002, "iterations": 1, "self_collision": False,
                      "self_thickness_m": 0.01},
        "output": {"positions": True, "velocities": False, "normals": False},
    }
    with tempfile.TemporaryDirectory(prefix="csp_shear_") as td:
        c = EngineClient(str(engine), log_dir=td, backend="cpu", blender_version="5.2.6")
        c.launch(timeout=10.0)
        try:
            bad = EngineClient(str(engine), log_dir=td, backend="cpu", blender_version="5.2.6")
            bad.launch(timeout=10.0)
            try:
                try:
                    bad.create_scene("bad", pos, tris, shears=[{"a": 0, "b": 1, "rest": 0.0}])
                    raise AssertionError("zero-rest shear accepted")
                except EngineError as exc:
                    assert exc.code == "E_INVALID_MESH", exc.code
            finally:
                bad.close(graceful=True)
            resp = c.create_scene("shear", pos, tris, pins=pins, shears=shears)
            assert resp.get("shear_count") == len(shears), resp
            c.set_simulation("shear", cfg)
            c.start()
            pkt = None
            deadline = time.time() + 8.0
            while time.time() < deadline:
                p = c.latest_frame()
                if p is not None and p.frame_index >= 20:
                    pkt = p
                    break
                time.sleep(0.01)
            assert pkt is not None
            st = pkt.stats or {}
            assert int(st.get("shear_constraint_count", 0)) == len(shears), st
            assert int(st.get("stretch_constraint_count", 0)) == (nx - 1) * ny + nx * (ny - 1) + (nx - 1) * (ny - 1), st
            assert abs(float(st.get("stretch_mean_ratio", 0.0)) - 1.0) < 0.05, st
            assert float(st.get("seam_max_error", -1.0)) == 0.0, st
            assert bool(st.get("stable", False)) is True, st
            print(f"[PASS] shear constraints active: shear={len(shears)}, stretch_mean_ratio={float(st['stretch_mean_ratio']):.4f}, "
                  f"stretch_max={float(st['stretch_max_ratio']):.4f}, stable={st['stable']}")
        finally:
            c.close(graceful=True)
    print("SHEAR_DIAGNOSTICS_TESTS_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
