"""v0.2.2 engine tests: live mesh-collider updates + swept collision anti-tunneling."""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "blender_addon" / "tests"))
import test_physics_v2 as t  # noqa: E402


def quad_sheet(y: float, half: float = 0.6):
    pos = [-half, y, -half, half, y, -half, half, y, half, -half, y, half]
    tris = [0, 1, 2, 0, 2, 3]
    return pos, tris


def run_frames(c, target, timeout=15.0):
    deadline = time.perf_counter() + timeout
    pkt = None
    while time.perf_counter() < deadline:
        time.sleep(0.006)
        pkt = c.latest_frame()
        if pkt is not None and pkt.frame_index >= target:
            return pkt
    return pkt


def test_update_collider(tmp):
    c = t.launch(tmp)
    try:
        pos, tris = t.grid_patch(8, 8, 0.50, 0.0, 0.2, -0.1, 0.1)
        sheet_pos, sheet_tris = quad_sheet(0.40)
        mesh = {"id": "collection:mover", "positions": sheet_pos, "triangles": sheet_tris}
        c.create_scene("mover", pos, tris, mesh_colliders=[mesh])
        c.set_simulation("mover", t.base_cfg(self_collision=False))
        c.start()
        pkt = run_frames(c, 12)
        assert pkt is not None, "no frames"
        min_y0 = min(pkt.positions[1::3])
        assert min_y0 >= 0.40 - 0.01, f"cloth fell through initial collider: {min_y0}"
        # Move collider up by 0.15 m while simulation is RUNNING.
        moved = [v + (0.15 if i % 3 == 1 else 0.0) for i, v in enumerate(sheet_pos)]
        resp = c.update_mesh_colliders([{"id": "collection:mover", "positions": moved, "triangles": sheet_tris}])
        assert resp.get("updated") == 1, resp
        pkt = run_frames(c, pkt.frame_index + 25)
        assert pkt is not None
        min_y1 = min(pkt.positions[1::3])
        assert min_y1 > 0.50, f"cloth was not pushed up by moving collider: min_y={min_y1:.4f}"
        print(f"[PASS] moving collider: before_min_y={min_y0:.4f} after_min_y={min_y1:.4f} frame={pkt.frame_index}")
    finally:
        c.close(graceful=True)



def test_transform_update(tmp):
    """v0.2.2: rigid pose update (16 floats, no BVH rebuild) pushes cloth identically."""
    c = t.launch(tmp)
    try:
        pos, tris = t.grid_patch(8, 8, 0.50, 0.0, 0.2, -0.1, 0.1)
        sheet_pos, sheet_tris = quad_sheet(0.40)
        mesh = {"id": "collection:mover", "positions": sheet_pos, "triangles": sheet_tris}
        c.create_scene("transform", pos, tris, mesh_colliders=[mesh])
        c.set_simulation("transform", t.base_cfg(self_collision=False))
        c.start()
        pkt = run_frames(c, 12)
        assert pkt is not None
        min_y0 = min(pkt.positions[1::3])
        assert min_y0 >= 0.40 - 0.01, min_y0
        t0 = time.perf_counter()
        mat = [1, 0, 0, 0, 0, 1, 0, 0.15, 0, 0, 1, 0, 0, 0, 0, 1]
        mat_half = [1, 0, 0, 0, 0, 1, 0, 0.08, 0, 0, 1, 0, 0, 0, 0, 1]
        r1 = c.update_collider_transforms([{"id": "collection:mover", "matrix": mat_half}])
        r2 = c.update_collider_transforms([{"id": "collection:mover", "matrix": mat}])
        resp = r2
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert r1.get("updated") == 1 and resp.get("updated") == 1, (r1, resp)
        pkt = run_frames(c, pkt.frame_index + 25)
        min_y1 = min(pkt.positions[1::3])
        assert min_y1 > 0.50, f"transform-updated collider did not push cloth: {min_y1:.4f}"
        print(f"[PASS] transform-only collider update: {elapsed_ms:.2f} ms, before={min_y0:.4f} after={min_y1:.4f}")
    finally:
        c.close(graceful=True)

def test_no_tunneling_fast(tmp):
    c = t.launch(tmp)
    try:
        pos, tris = t.grid_patch(6, 6, 0.08, 0.0, 0.2, -0.1, 0.1)
        sheet_pos, sheet_tris = quad_sheet(0.0)
        mesh = {"id": "collection:floor_sheet", "positions": sheet_pos, "triangles": sheet_tris}
        c.create_scene("fast", pos, tris, mesh_colliders=[mesh])
        cfg = t.base_cfg(dt=0.02, substeps=2, iterations=6, self_collision=False, col_th=0.002)
        cfg["gravity"] = [0.0, -50.0, 0.0]
        c.set_simulation("fast", cfg)
        c.start()
        time.sleep(0.02)
        pkt = run_frames(c, 22, timeout=15.0)
        assert pkt is not None
        min_y = min(pkt.positions[1::3])
        assert min_y >= -0.01, f"fast cloth tunneled through mesh collider: min_y={min_y:.4f}"
        print(f"[PASS] swept mesh collision: frame={pkt.frame_index} min_y={min_y:.4f}")
    finally:
        c.close(graceful=True)


def main():
    with tempfile.TemporaryDirectory(prefix="csp_movetest_") as tmp:
        test_update_collider(tmp)
        test_transform_update(tmp)
        test_no_tunneling_fast(tmp)
    print("MOVING_COLLIDER_TESTS_OK")


if __name__ == "__main__":
    main()
