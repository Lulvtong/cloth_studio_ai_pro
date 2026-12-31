"""Regression test: anisotropic warp/weft stretch prototype (P0-06)."""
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


def strip_scene():
    nx, ny = 20, 4
    dx = 0.05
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
    pins = [{"indices": [j * nx for j in range(ny)], "mode": "fixed"}]
    return nx, ny, dx, pos, tris, pins


def run(engine: str, warp_dir, warp: float, weft: float, anisotropic: bool):
    nx, ny, dx, pos, tris, pins = strip_scene()
    cfg = {
        "dt": 1.0 / 60.0, "substeps": 4, "iterations": 8,
        "gravity": [200.0, 0.0, 0.0], "damping": 0.05, "preview_every": 1, "seed": 1,
        "materials": [{
            "id": "aniso", "density_kg_m2": 5.0, "stretch_compliance": 1e-5,
            "bend_compliance": 1e-4, "shear_compliance": 5e-5,
            "anisotropic": anisotropic, "warp_compliance": warp, "weft_compliance": weft,
            "warp_dir": list(warp_dir), "friction": 0.4, "thickness_m": 0.001,
        }],
        "collision": {"thickness_m": 0.002, "iterations": 1, "self_collision": False,
                      "self_thickness_m": 0.01},
        "output": {"positions": True, "velocities": False, "normals": False},
        "realtime_priority": False,
    }
    with tempfile.TemporaryDirectory(prefix="csp_aniso_") as td:
        c = EngineClient(engine, log_dir=td, backend="cpu", blender_version="5.2.6")
        c.launch(timeout=10.0)
        try:
            c.create_scene("aniso", pos, tris, pins=pins)
            c.set_simulation("aniso", cfg)
            c.start()
            pkt = None
            deadline = time.time() + 10.0
            while time.time() < deadline:
                p = c.latest_frame()
                if p is not None and p.frame_index >= 30:
                    pkt = p
                    break
                time.sleep(0.005)
            assert pkt is not None
            total, count = 0.0, 0
            for j in range(ny):
                for i in range(nx - 1):
                    a = j * nx + i
                    b = a + 1
                    l = sum((pkt.positions[a * 3 + k] - pkt.positions[b * 3 + k]) ** 2 for k in range(3)) ** 0.5
                    total += l / dx
                    count += 1
            return total / count, float((pkt.stats or {}).get("stretch_max_ratio", 9.0))
        finally:
            c.close(graceful=True)


def main():
    engine = ROOT / "engine" / "build-linux" / "bin" / "cloth_engine"
    if not engine.is_file():
        print(f"[SKIP] engine not built: {engine}")
        return 0
    # Invalid warp_dir must be rejected when anisotropic material is sent.
    nx, ny, dx, pos, tris, pins = strip_scene()
    with tempfile.TemporaryDirectory(prefix="csp_aniso_bad_") as td:
        c = EngineClient(str(engine), log_dir=td, backend="cpu", blender_version="5.2.6")
        c.launch(timeout=10.0)
        try:
            c.create_scene("bad", pos, tris)
            try:
                c.set_simulation("bad", {"materials": [{"warp_dir": [0.0, 0.0, 0.0]}]})
                raise AssertionError("zero warp_dir accepted")
            except EngineError as exc:
                assert exc.code == "E_INVALID_CONFIG", exc.code
        finally:
            c.close(graceful=True)
    stiff_avg, stiff_max = run(str(engine), (1, 0, 0), 1e-7, 5e-2, True)
    loose_avg, loose_max = run(str(engine), (0, 0, 1), 1e-7, 5e-2, True)
    iso_avg, iso_max = run(str(engine), (1, 0, 0), 1e-5, 1e-5, False)
    print(f"[PASS] warp-X avg_ratio={stiff_avg:.4f} max={stiff_max:.4f}; "
          f"warp-Z avg_ratio={loose_avg:.4f} max={loose_max:.4f}; isotropic avg_ratio={iso_avg:.4f} max={iso_max:.4f}")
    assert stiff_avg < loose_avg * 0.99, (stiff_avg, loose_avg)
    assert stiff_max < loose_max, (stiff_max, loose_max)
    print("ANISOTROPY_TESTS_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
