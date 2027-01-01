"""Weighted native vertex-group pin tests (engine 0.9.5 + runtime geometry)."""
from __future__ import annotations

import importlib
import json
import math
import os
import pathlib
import sys
import tempfile
import time
import types

ADDON_DIR = pathlib.Path(__file__).resolve().parents[1]
ROOT = ADDON_DIR.parent
sys.path.insert(0, str(ADDON_DIR))

from bridge import EngineClient, EngineError  # noqa: E402

results = []


def check(name, cond, detail=""):
    results.append({"name": name, "ok": bool(cond), "detail": detail})
    print(("[PASS] " if cond else "[FAIL] ") + name + (f": {detail}" if detail else ""))
    if not cond:
        raise SystemExit(1)


def grid(nx=5, ny=5):
    pos, tris = [], []
    for j in range(ny):
        for i in range(nx):
            pos.extend([-0.2 + i * 0.1, 0.0, -0.1 * j])
    for j in range(ny - 1):
        for i in range(nx - 1):
            a = j * nx + i; b = a + 1; c = a + nx; d = c + 1
            tris.extend([a, c, b, b, c, d])
    return pos, tris


def run_pin_case(engine, weights=None, use_legacy=False):
    pos, tris = grid()
    top = [4 * 5 + i for i in range(5)]
    if use_legacy:
        pins = [{"indices": top, "mode": "fixed"}]
    elif weights is None:
        pins = [{"indices": top, "weights": [1.0] * 5, "mode": "fixed"}]
    else:
        pins = [{"indices": top, "weights": weights, "mode": "fixed"}]
    tmp = tempfile.mkdtemp(prefix="csp_wpin_")
    client = EngineClient(str(engine), log_dir=os.path.join(tmp, "logs"), backend="cpu",
                          blender_version="5.2.6")
    caps = client.launch(timeout=15)
    check("engine_version_0_9_5", caps["engine_version"] == "0.9.5", caps["engine_version"])
    client.create_scene("p", pos, tris, pins=pins, topology_version=1)
    cfg = {
        "dt": 1 / 60, "substeps": 4, "iterations": 8, "gravity": [0, -9.81, 0],
        "damping": 0.0, "preview_every": 1, "seed": 1,
        "materials": [{"id": "m", "density_kg_m2": 0.2, "stretch_compliance": 1e-5,
                       "bend_compliance": 1e-4, "friction": 0.0, "thickness_m": 0.001}],
        "collision": {"thickness_m": 0.0, "iterations": 1, "self_collision": False},
    }
    client.set_simulation("p", cfg)
    client.start()
    time.sleep(0.05)
    client.pause()
    version, pkt = client.frame_snapshot()
    while pkt is None or pkt.frame_index < 20:
        time.sleep(0.01)
        version, pkt = client.frame_snapshot()
    arr = pkt.positions
    ys = [abs(arr[i * 3 + 1]) for i in top]
    avg = sum(ys) / len(ys)
    client.close(graceful=True)
    return avg, pkt.frame_index


def main():
    engine = ADDON_DIR / "bin" / "linux-x64" / "cloth_engine"
    free, f1 = run_pin_case(engine, weights=[0.0] * 5)
    full, f2 = run_pin_case(engine, weights=[1.0] * 5)
    legacy, f3 = run_pin_case(engine, use_legacy=True)
    half, f4 = run_pin_case(engine, weights=[0.5] * 5)
    check("free_zero_weight", free > 0.1, {"avg_y": free, "frame": f1})
    check("full_weight_fixed", full < 1e-6, {"avg_y": full, "frame": f2})
    check("legacy_missing_weights_equals_full", abs(legacy - full) < 1e-6,
          {"legacy": legacy, "full": full, "frame": f3})
    check("half_weight_partial_real_effect",
          full + 1e-4 < half < free * 0.5,
          {"half": half, "full": full, "free": free, "frame": f4})

    # Protocol validation: malformed / out-of-range weights are rejected.
    tmp = tempfile.mkdtemp(prefix="csp_wpin_bad_")
    client = EngineClient(str(engine), log_dir=os.path.join(tmp, "logs"), backend="cpu",
                          blender_version="5.2.6")
    client.launch(timeout=15)
    pos, tris = grid()
    for bad, label in [
        ({"indices": [0, 1], "weights": [1.0]}, "length_mismatch"),
        ({"indices": [0], "weights": [1.5]}, "above_one"),
        ({"indices": [0], "weights": [-0.1]}, "below_zero"),
        ({"indices": [0], "weights": ["x"]}, "non_numeric"),
    ]:
        try:
            client.create_scene("bad", pos, tris, pins=[bad])
            check(f"reject_{label}", False, "accepted invalid weights")
        except EngineError as exc:
            check(f"reject_{label}", exc.code == "E_INVALID_MESH", exc.code)
    client.close(graceful=True)

    # Pure runtime geometry tests (no Blender needed): top region is geometric
    # and invariant to vertex order / local Z assumption.
    bpy = types.ModuleType("bpy")
    bpy.app = types.SimpleNamespace(version=(5, 2, 0), background=True, timers=None)
    bpy.path = types.SimpleNamespace(abspath=lambda p: p)
    sys.modules["bpy"] = bpy
    pkg = types.ModuleType("csa_pin_test")
    pkg.__path__ = [str(ADDON_DIR)]
    pkg.__version__ = "0.11.0"
    sys.modules["csa_pin_test"] = pkg
    runtime = importlib.import_module("csa_pin_test.runtime")
    coords = [(i * 0.1, j * 0.1, 0.0) for j in range(5) for i in range(5)]
    idx = runtime.compute_pin_region_indices(coords, None, ratio=0.30)
    pts1 = {coords[i] for i in idx}
    rev = list(reversed(coords))
    pts2 = {rev[i] for i in runtime.compute_pin_region_indices(rev, None, ratio=0.30)}
    check("flat_back_edge_order_invariant", pts1 == pts2 and all(p[1] <= 0.11 for p in pts1),
          {"pinned": len(pts1)})
    vz = [(0.0, y, z) for y in (0, 1) for z in (0, 0.25, 0.5, 0.75, 1.0)]
    top_pts = {vz[i] for i in runtime.compute_pin_region_indices(vz, None, ratio=0.30)}
    check("vertical_world_up_top_band", top_pts and all(p[2] >= 0.7 for p in top_pts),
          sorted({p[2] for p in top_pts}))
    # Object rotated 90deg about X: local Y becomes world Z (top); selects high local Y.
    R90 = [[1, 0, 0, 0], [0, 0, -1, 0], [0, 1, 0, 0], [0, 0, 0, 1]]
    rotated = {coords[i] for i in runtime.compute_pin_region_indices(coords, R90, ratio=0.30)}
    check("rotated_object_uses_world_up_not_local_z",
          rotated and all(p[1] >= 0.3 for p in rotated),
          sorted({p[1] for p in rotated}))
    # Tilted 60deg around Y: top world-Z vertex is included.
    ang = math.radians(60); c, s = math.cos(ang), math.sin(ang)
    R60 = [[c, 0, s, 0], [0, 1, 0, 0], [-s, 0, c, 0], [0, 0, 0, 1]]
    tilted_pts = [(x, 0.0, z) for z in (0, 0.2, 0.4, 0.6, 0.8, 1.0) for x in (-0.5, 0.5)]
    picked = {tilted_pts[i] for i in runtime.compute_pin_region_indices(tilted_pts, R60, ratio=0.30)}
    top_pt = max(tilted_pts, key=lambda p: -s * p[0] + c * p[2])
    check("tilted_object_top_included", top_pt in picked, {"top_pt": top_pt, "count": len(picked)})

    out = ROOT / "docs" / "evidence" / "v011_weighted_pins_linux.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({
        "engine": "0.9.5", "platform": "linux-x64", "cases": {
            "free_weight0_avg_y": free, "full_weight1_avg_y": full,
            "legacy_no_weights_avg_y": legacy, "half_weight05_avg_y": half,
            "frames": [f1, f2, f3, f4]}, "passed": len(results), "results": results,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"WEIGHTED_PINS_OK {len(results)}/{len(results)}")


if __name__ == "__main__":
    main()
