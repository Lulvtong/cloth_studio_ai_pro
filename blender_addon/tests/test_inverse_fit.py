"""Regression test: iterative inverse fit reduces rest-shape target error."""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

ADDON_DIR = Path(__file__).resolve().parents[1]
ROOT = ADDON_DIR.parent
if str(ADDON_DIR) not in sys.path:
    sys.path.insert(0, str(ADDON_DIR))

from bridge.client import EngineClient  # noqa: E402


def main():
    engine = ROOT / "engine" / "build-linux" / "bin" / "cloth_engine"
    if not engine.is_file():
        print(f"[SKIP] engine not built: {engine}")
        return 0
    nx, ny = 10, 10
    pos, tris = [], []
    for j in range(ny):
        for i in range(nx):
            pos.extend((0.1 * (i - 5), 1.0, 0.1 * (j - 5)))
    for j in range(ny - 1):
        for i in range(nx - 1):
            a = j * nx + i
            b = a + 1
            c = a + nx
            d = c + 1
            tris.extend((a, b, d, a, d, c))
    cfg = {
        "dt": 1.0 / 60.0, "substeps": 4, "iterations": 8,
        "gravity": [0.0, -9.81, 0.0], "damping": 0.01, "preview_every": 1, "seed": 1,
        "materials": [{"id": "cotton", "density_kg_m2": 0.2, "stretch_compliance": 1e-5,
                       "bend_compliance": 1e-4, "friction": 0.4, "thickness_m": 0.001}],
        "collision": {"thickness_m": 0.002, "iterations": 1, "self_collision": False,
                      "self_thickness_m": 0.01},
        "output": {"positions": True, "velocities": False, "normals": False},
    }
    with tempfile.TemporaryDirectory(prefix="csp_inv_") as td:
        c = EngineClient(str(engine), log_dir=td, backend="auto", blender_version="5.2.6")
        c.launch(timeout=10.0)
        try:
            c.create_scene("inv", pos, tris)
            c.set_simulation("inv", cfg)
            t0 = time.monotonic()
            payload, sim, rest = c.inverse_fit(pos, iterations=6, steps=8,
                                               learning_rate=0.5, timeout=120.0)
            elapsed = time.monotonic() - t0
            initial = float(payload["initial_rms_error"])
            final = float(payload["rms_error"])
            assert final < initial * 0.2, payload
            mean_rest_y = sum(rest[1::3]) / len(rest[1::3])
            assert mean_rest_y > 1.0, f"expected pre-raised rest above target, got {mean_rest_y}"
            print(f"[PASS] inverse fit: 6 iters, rms {initial*1000:.1f} -> {final*1000:.1f} mm, "
                  f"rest mean y={mean_rest_y:.4f}, {elapsed*1000:.1f} ms")
        finally:
            c.close(graceful=True)
    print("INVERSE_FIT_TESTS_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
