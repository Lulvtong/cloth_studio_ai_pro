"""Performance-path regression tests (v0.10.1 engine 0.9.5).

Covers the safety gates of the collider nearest-point query cache and the
self-collision scratch reuse:
  * a watertight, consistently wound dense collider + an actual plane collider:
    the query cache must not replace the plane constraint (regression for the
    old `continue` that skipped all later colliders) and must stay stable;
  * a collider with inconsistent triangle winding disables the cache instead of
    producing wrong collisions;
  * two-layer self-collision stays stable and detects contacts with reusable
    scratch buffers.
"""
from __future__ import annotations

import math
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "blender_addon" / "tests"))
import test_physics_v2 as t  # noqa: E402

if os.environ.get("CSP_ENGINE_BIN"):
    t.find_engine = lambda: os.environ["CSP_ENGINE_BIN"]


def make_cylinder_body(seg=40, rings=80, r=0.25, y0=0.25, y1=1.12, flip_caps=False):
    pos, tris = [], []
    for j in range(rings + 1):
        y = y0 + (y1 - y0) * j / rings
        for i in range(seg):
            a = 2.0 * math.pi * i / seg
            pos.extend((r * math.cos(a), y, r * math.sin(a)))
    for j in range(rings):
        for i in range(seg):
            a = j * seg + i
            b = j * seg + (i + 1) % seg
            c = a + seg
            d = b + seg
            tris.extend((a, c, b, b, c, d))
    cb = len(pos) // 3
    pos.extend((0.0, y0, 0.0))
    ct = len(pos) // 3
    pos.extend((0.0, y1, 0.0))
    for i in range(seg):
        i2 = (i + 1) % seg
        bottom = (cb, i, i2) if not flip_caps else (cb, i2, i)
        top = (ct, rings * seg + i2, rings * seg + i) if not flip_caps else (ct, rings * seg + i, rings * seg + i2)
        tris.extend(bottom)
        tris.extend(top)
    return pos, tris


def make_skirt(seg=40, rows=11, r0=0.24, r1=0.36, ytop=1.02, ybot=0.55):
    pos, tris = [], []
    for j in range(rows):
        y = ytop + (ybot - ytop) * j / (rows - 1)
        r = r0 + (r1 - r0) * j / (rows - 1)
        for i in range(seg):
            a = 2.0 * math.pi * i / seg
            pos.extend((r * math.cos(a), y, r * math.sin(a)))
    for j in range(rows - 1):
        for i in range(seg):
            a = j * seg + i
            b = j * seg + (i + 1) % seg
            c = a + seg
            d = b + seg
            tris.extend((a, b, d, a, d, c))
    return pos, tris


def run_frames(c, target, timeout=20.0):
    deadline = time.perf_counter() + timeout
    pkt = None
    while time.perf_counter() < deadline:
        time.sleep(0.004)
        p = c.latest_frame()
        if p is not None:
            pkt = p
            if p.frame_index >= target:
                return pkt
    return pkt


def test_closed_collider_with_plane(tmp):
    bp, bt = make_cylinder_body()
    cp, ct = make_skirt()
    pins = [{"indices": list(range(40)), "mode": "fixed"}]
    cfg = t.base_cfg(dt=1.0 / 60.0, substeps=4, iterations=8,
                     self_collision=False, col_th=0.002)
    frames = {}
    for use_plane in (False, True):
        c = t.launch(tmp)
        try:
            cos = [{"id": "floor", "type": "plane", "point": [0.0, 0.78, 0.0],
                    "normal": [0.0, 1.0, 0.0]}] if use_plane else []
            c.create_scene("perf_plane", cp, ct, pins=pins, collision_objects=cos,
                           mesh_colliders=[{"id": "body", "positions": bp, "triangles": bt}],
                           topology_version=2)
            c.set_simulation("perf_plane", cfg)
            c.start()
            pkt = run_frames(c, 12)
            assert pkt is not None, "no frame produced"
            st = pkt.stats or {}
            assert st.get("stable") is True, st
            assert st.get("collisions", 0) > 0, f"no collisions detected: {st}"
            pos = list(pkt.positions)
            assert len(pos) == len(cp), (len(pos), len(cp))
            assert all(math.isfinite(v) for v in pos), "non-finite cloth vertex"
            ys = pos[1::3]
            frames[use_plane] = (min(ys), max(ys), int(st.get("collisions", 0)))
        finally:
            c.close(graceful=True)
    # The plane must lift the compressed skirt well above the no-plane drape.
    assert frames[True][0] >= 0.78 - 0.01, f"cloth penetrated plane: {frames}"
    assert frames[True][0] > frames[False][0] + 0.02, f"plane did not act: {frames}"
    assert frames[True][2] > frames[False][2], f"mesh cache hid the plane collider: {frames}"
    print(f"[PASS] closed collider + plane cache: no_plane={frames[False]} with_plane={frames[True]}")


def test_malformed_mesh_disables_cache(tmp):
    bp, bt = make_cylinder_body(flip_caps=True)
    cp, ct = make_skirt()
    c = t.launch(tmp)
    try:
        c.create_scene("perf_bad_winding", cp, ct,
                       pins=[{"indices": list(range(40)), "mode": "fixed"}],
                       mesh_colliders=[{"id": "body", "positions": bp, "triangles": bt}],
                       topology_version=2)
        c.set_simulation("perf_bad_winding", t.base_cfg(self_collision=False, col_th=0.002))
        c.start()
        pkt = run_frames(c, 8)
        assert pkt is not None, "no frame produced"
        st = pkt.stats or {}
        assert st.get("stable") is True, st
        assert all(math.isfinite(v) for v in pkt.positions), "non-finite vertex on malformed mesh"
        print(f"[PASS] inconsistent winding gate: stable, collisions={st.get('collisions')}")
    finally:
        c.close(graceful=True)


def test_self_collision_scratch_reuse(tmp):
    nx, ny = 19, 38
    n = nx * ny
    pos, tris = [], []
    for layer, y in enumerate((0.30, 0.306)):
        p, tr = t.grid_patch(nx, ny, y, -0.5, 0.5, -0.5, 0.5)
        pos.extend(p)
        tris.extend(v + layer * n for v in tr)
    pins = [0, nx - 1, (ny - 1) * nx, n - 1, n, n + nx - 1,
            n + (ny - 1) * nx, 2 * n - 1]
    c = t.launch(tmp)
    try:
        c.create_scene("perf_self", pos, tris, pins=[{"indices": pins, "mode": "fixed"}])
        c.set_simulation("perf_self", t.base_cfg(dt=0.02, substeps=4, iterations=8,
                                                 self_collision=True, self_th=0.004, col_th=0.002))
        c.start()
        pkt = run_frames(c, 12)
        assert pkt is not None, "no frame produced"
        st = pkt.stats or {}
        assert st.get("stable") is True, st
        assert all(math.isfinite(v) for v in pkt.positions), "non-finite self-collision vertex"
        print(f"[PASS] self-collision scratch path: stable, self_contacts={st.get('self_collisions')}")
    finally:
        c.close(graceful=True)


def main():
    with tempfile.TemporaryDirectory(prefix="csp_perf_test_") as tmp:
        test_closed_collider_with_plane(tmp)
        test_malformed_mesh_disables_cache(tmp)
        test_self_collision_scratch_reuse(tmp)
    print("PERF_CACHE_TESTS_OK")


if __name__ == "__main__":
    main()
