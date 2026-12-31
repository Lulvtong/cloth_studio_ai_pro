"""v0.2.0 engine tests: mesh collider, cloth self-collision, mouse grab/swing.

Run: python3 blender_addon/tests/test_physics_v2.py
"""
from __future__ import annotations

import math
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ADDON_DIR = Path(__file__).resolve().parents[1]
if str(ADDON_DIR) not in sys.path:
    sys.path.insert(0, str(ADDON_DIR))

from bridge import EngineClient, EngineError  # noqa: E402


def find_engine():
    for rel in ("engine/build-linux/bin/cloth_engine", "engine/build-windows/bin/Release/cloth_engine.exe"):
        p = ROOT / rel
        if p.is_file():
            return str(p)
    raise RuntimeError("cloth_engine binary not found")


def grid_patch(nx, ny, y, z0=0.0, z1=0.4, x0=-0.2, x1=0.2):
    pos, tris = [], []
    for j in range(ny):
        for i in range(nx):
            x = x0 + (x1 - x0) * i / (nx - 1)
            z = z0 + (z1 - z0) * j / (ny - 1)
            pos.extend((x, y, z))
    for j in range(ny - 1):
        for i in range(nx - 1):
            a = j * nx + i
            b = a + 1
            c = a + nx
            d = c + 1
            tris.extend((a, b, d, a, d, c))
    return pos, tris


def base_cfg(dt=1.0 / 60.0, substeps=4, iterations=8, self_collision=False, self_th=0.01, col_th=0.002):
    return {
        "dt": dt, "substeps": substeps, "iterations": iterations,
        "gravity": [0.0, -9.81, 0.0], "damping": 0.01, "preview_every": 1, "seed": 1,
        "materials": [{"id": "cotton", "density_kg_m2": 0.2, "stretch_compliance": 1e-5,
                       "bend_compliance": 1e-4, "friction": 0.4, "thickness_m": 0.001}],
        "collision": {"thickness_m": col_th, "iterations": 1, "self_collision": self_collision,
                      "self_thickness_m": self_th},
        "output": {"positions": True, "velocities": False, "normals": False},
    }


def launch(tmp):
    client = EngineClient(find_engine(), log_dir=tmp, backend="auto", blender_version="5.2.6")
    client.launch(timeout=15.0)
    return client


def test_mesh_collider(tmp):
    c = launch(tmp)
    try:
        pos, tris = grid_patch(8, 8, 1.0, -0.2, 0.2, -0.2, 0.2)
        box = {
            "id": "box_top", "positions": [
                -0.6, 0.3, -0.6, 0.6, 0.3, -0.6, 0.6, 0.3, 0.6, -0.6, 0.3, 0.6,
                -0.6, 0.0, -0.6, 0.6, 0.0, -0.6, 0.6, 0.0, 0.6, -0.6, 0.0, 0.6,
            ], "triangles": [
                0, 1, 2, 0, 2, 3,  # top
                4, 6, 5, 4, 7, 6,  # bottom
                0, 4, 5, 0, 5, 1,  # -z side
                1, 5, 6, 1, 6, 2,
                2, 6, 7, 2, 7, 3,
                3, 7, 4, 3, 4, 0,
            ],
        }
        resp = c.create_scene("mesh_drop", pos, tris, collision_objects=[], mesh_colliders=[box], topology_version=2)
        assert resp["vertex_count"] == 64, resp
        c.set_simulation("mesh_drop", base_cfg(self_collision=False))
        c.start()
        min_y = 1e9
        max_collisions = 0
        for _ in range(150):
            time.sleep(0.004)
            pkt = c.latest_frame()
            if pkt is not None:
                ys = pkt.positions[1::3]
                min_y = min(min_y, min(ys))
                max_collisions = max(max_collisions, int(pkt.stats.get("collisions", 0)))
                if pkt.frame_index >= 120:
                    break
        # Let the frame loop catch up.
        ver, pkt = c.frame_snapshot()
        pkt = c.wait_frame_after(ver, timeout=2.0)
        ys = pkt.positions[1::3]
        rest_min = min(ys)
        assert rest_min >= 0.3 + 0.002 - 0.004, f"cloth penetrated mesh collider: min_y={rest_min}"
        assert rest_min <= 0.3 + 0.05, f"cloth did not settle on mesh collider: min_y={rest_min}"
        assert max_collisions > 0, "no mesh collision contacts reported"
        print(f"[PASS] mesh collider: frame={pkt.frame_index} min_y={rest_min:.4f} collisions={max_collisions}")
    finally:
        c.close(graceful=True)


def two_layer_scene(nx=6, ny=6, top_y=0.35, self_on=True, self_th=0.01):
    pos, tris = [], []
    # bottom patch at y=0 (vertex ids 0..nx*ny-1), top patch at y=top_y
    p_bot, t_bot = grid_patch(nx, ny, 0.0)
    p_top, t_top = grid_patch(nx, ny, top_y)
    n = nx * ny
    pos = p_bot + p_top
    tris = t_bot + [i + n for i in t_top]
    pins = [{"indices": list(range(n)), "mode": "fixed"}]
    cfg = base_cfg(self_collision=self_on, self_th=self_th, col_th=0.002)
    return pos, tris, pins, cfg


def test_self_collision(tmp):
    # Baseline without self-collision: top patch falls through the pinned bottom patch.
    c = launch(tmp)
    try:
        pos, tris, pins, cfg = two_layer_scene(self_on=False)
        c.create_scene("self_off", pos, tris, pins=pins)
        c.set_simulation("self_off", cfg)
        c.start()
        time.sleep(0.3)
        ver, pkt = c.frame_snapshot()
        pkt = c.wait_frame_after(ver, timeout=2.0)
        # Run until at least 90 frames.
        deadline = time.monotonic() + 4.0
        while pkt.frame_index < 100 and time.monotonic() < deadline:
            ver, pkt = c.frame_snapshot()
            got = c.wait_frame_after(ver, timeout=0.3)
            if got is not None:
                pkt = got
        n = 6 * 6
        off_top_min = min(pkt.positions[3 * n + 1::3])
        assert off_top_min < -0.05, f"self_collision=false should pass through, got {off_top_min}"
        print(f"[PASS] self-collision off baseline: top_min_y={off_top_min:.4f} frame={pkt.frame_index}")
        c.stop()
    finally:
        c.close(graceful=True)

    c = launch(tmp)
    try:
        pos, tris, pins, cfg = two_layer_scene(self_on=True, self_th=0.01)
        c.create_scene("self_on", pos, tris, pins=pins)
        c.set_simulation("self_on", cfg)
        c.start()
        n = 6 * 6
        top_min = 1e9
        max_self = 0
        deadline = time.monotonic() + 8.0
        last_frame = -1
        while time.monotonic() < deadline and last_frame < 120:
            ver, pkt = c.frame_snapshot()
            got = c.wait_frame_after(ver, timeout=0.3)
            if got is not None:
                pkt = got
            if pkt is not None:
                last_frame = pkt.frame_index
                top_min = min(top_min, min(pkt.positions[3 * n + 1::3]))
                max_self = max(max_self, int(pkt.stats.get("self_collisions", 0)))
            time.sleep(0.005)
        ver, pkt = c.frame_snapshot()
        pkt = c.wait_frame_after(ver, timeout=1.0) or pkt
        top_min = min(top_min, min(pkt.positions[3 * n + 1::3]))
        top_max = max(pkt.positions[3 * n + 1::3])
        print(f"[DEBUG] self on: frame={pkt.frame_index} top_min={top_min:.4f} top_max={top_max:.4f} max_self={max_self}")
        assert max_self > 0, "self collision contacts were never reported"
        assert top_min > -0.001, f"top layer penetrated pinned bottom layer: top_min={top_min}"
        assert top_min < 0.08, f"top layer did not approach bottom layer: top_min={top_min}"
        print(f"[PASS] self-collision on: frame={pkt.frame_index} top_min_y={top_min:.4f} top_max_y={top_max:.4f} self_contacts={max_self}")
    finally:
        c.close(graceful=True)


def test_grab_and_swing(tmp):
    c = launch(tmp)
    try:
        nx = ny = 9
        pos, tris = grid_patch(nx, ny, 1.0, 0.0, 0.5, -0.25, 0.25)
        # Pin the top row (last j row, ids (ny-1)*nx .. ny*nx-1)
        pinned = list(range((ny - 1) * nx, nx * ny))
        c.create_scene("grab_cloth", pos, tris, pins=[{"indices": pinned, "mode": "fixed"}])
        c.set_simulation("grab_cloth", base_cfg(self_collision=False))
        c.start()
        time.sleep(0.2)
        ver, pkt = c.frame_snapshot()
        pkt = c.wait_frame_after(ver, timeout=1.0)
        # Grab bottom-center 3x3 patch (j=0..2, i=3..5)
        indices = []
        for j in range(3):
            for i in range(3, 6):
                indices.append(j * nx + i)
        offsets = []
        for idx in indices:
            offsets.extend((pos[idx * 3] - (-0.25), pos[idx * 3 + 1] - 1.0, pos[idx * 3 + 2] - 0.25))
        start_target = [-0.25, 1.0, 0.25]  # bottom center bottom of cloth in engine coords (grid y=1.0,z 0..0.5)
        c.grab(indices, start_target, offsets)
        # Drag sideways +x and upward over ~40 frames; track grabbed vertices.
        max_follow_err = 0.0
        moved_ok = False
        for step in range(45):
            t = (step + 1) / 45.0
            target = [-0.25 + 0.5 * t, 1.0 + 0.35 * t, 0.25]
            c.grab(indices, target, offsets)
            time.sleep(0.018)
            pkt = c.latest_frame()
            if pkt is None:
                continue
            for k, idx in enumerate(indices):
                want = (target[0] + offsets[k * 3], target[1] + offsets[k * 3 + 1], target[2] + offsets[k * 3 + 2])
                got = (pkt.positions[idx * 3], pkt.positions[idx * 3 + 1], pkt.positions[idx * 3 + 2])
                err = math.sqrt(sum((a - b) ** 2 for a, b in zip(want, got)))
                max_follow_err = max(max_follow_err, err)
                if abs(got[0] - (-0.25)) > 0.25:
                    moved_ok = True
        ver, pkt_before = c.frame_snapshot()
        pkt_before = c.wait_frame_after(ver, timeout=1.0) or pkt_before
        before_x = [pkt_before.positions[i * 3] for i in indices]
        c.release_grab()
        # Let the cloth swing after release; positions must keep evolving without NaN.
        time.sleep(0.35)
        ver, pkt_after = c.frame_snapshot()
        pkt_after = c.wait_frame_after(ver, timeout=1.0) or pkt_after
        after_x = [pkt_after.positions[i * 3] for i in indices]
        dx = max(abs(a - b) for a, b in zip(after_x, before_x))
        finite = all(math.isfinite(v) for v in pkt_after.positions)
        assert moved_ok, "grabbed vertices did not follow drag target"
        assert max_follow_err < 0.02, f"grabbed patch did not follow target: max_err={max_follow_err:.4f}"
        assert pkt_after.frame_index > pkt_before.frame_index + 5, "simulation stopped updating after release"
        assert dx > 0.005, f"cloth did not swing after release: dx={dx:.5f}"
        assert finite, "non-finite positions after grab/release"
        print(f"[PASS] grab/swing: follow_err={max_follow_err:.5f} post_release_dx={dx:.4f} "
              f"frames {pkt_before.frame_index}->{pkt_after.frame_index}")
    finally:
        c.close(graceful=True)


def main():
    with tempfile.TemporaryDirectory(prefix="csp_v2_") as tmp:
        test_mesh_collider(tmp)
        test_self_collision(tmp)
        test_grab_and_swing(tmp)
    print("PHYSICS_V2_TESTS_OK")


if __name__ == "__main__":
    main()
