"""End-to-end test of the Python bridge against a real cloth_engine process.

Runs outside Blender on Linux/Windows. Does not require bpy.
Usage: python blender_addon/tests/test_bridge_e2e.py [path/to/cloth_engine]
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

ADDON_DIR = Path(__file__).resolve().parents[1]
if str(ADDON_DIR) not in sys.path:
    sys.path.insert(0, str(ADDON_DIR))

from bridge import EngineClient, EngineError  # noqa: E402
from cache import CspcReader  # noqa: E402


def make_grid(nx: int, ny: int, pin_top: bool = True):
    positions = []
    for j in range(ny):
        for i in range(nx):
            x = -0.5 + i / (nx - 1)
            y = 1.0
            z = 1.0 - j / (ny - 1)
            positions.extend([x, y, z])
    triangles = []
    for j in range(ny - 1):
        for i in range(nx - 1):
            a = j * nx + i
            b = a + 1
            c = a + nx
            d = c + 1
            triangles.extend([a, c, b, b, c, d])
    pins = []
    if pin_top:
        pins.append({"indices": [(ny - 1) * nx + i for i in range(nx)], "mode": "fixed"})
    return positions, triangles, pins


def main() -> int:
    engine = sys.argv[1] if len(sys.argv) > 1 else str(ADDON_DIR / "bin" / "linux-x64" / "cloth_engine")
    if not os.path.isfile(engine):
        engine = str(ADDON_DIR.parent / "engine" / "build-linux" / "bin" / "cloth_engine")
    tmp = tempfile.mkdtemp(prefix="csp_e2e_")
    log_dir = os.path.join(tmp, "logs")
    cache_path = os.path.join(tmp, "cloth.cspc")
    positions, triangles, pins = make_grid(11, 11)

    client = EngineClient(engine, log_dir=log_dir, blender_version="5.2.0-test")
    caps = client.launch(timeout=15)
    assert caps["engine_version"] == "0.8.0", caps
    assert "cpu" in caps["backends"], caps
    mem = caps.get("engine_memory")
    assert isinstance(mem, dict) and "rss_mb" in mem and "peak_rss_mb" in mem, caps
    if sys.platform.startswith(("linux", "win")):
        assert isinstance(mem["rss_mb"], (int, float)) and mem["rss_mb"] > 0.0, mem
        assert isinstance(mem["peak_rss_mb"], (int, float)), mem
        assert mem["peak_rss_mb"] >= mem["rss_mb"] - 1e-6, mem
    assert isinstance(client.engine_memory, dict), client.engine_memory
    print("[PASS] handshake:", caps["engine_version"], caps["platform"], caps["backends"],
          f"rss={mem.get('rss_mb')}MB peak={mem.get('peak_rss_mb')}MB")

    scene = client.create_scene(
        "e2e_cloth",
        positions,
        triangles,
        pins=pins,
        collision_objects=[
            {"id": "ground", "type": "plane", "point": [0.0, 0.2, 0.0], "normal": [0.0, 1.0, 0.0]},
            {"id": "ball", "type": "sphere", "center": [0.0, 0.1, 0.5], "radius": 0.12},
        ],
        topology_version=3,
    )
    assert scene["vertex_count"] == 121 and scene["triangle_count"] == 200, scene
    assert scene["topology_version"] == 3
    print("[PASS] create_scene:", scene)

    cfg = {
        "dt": 1.0 / 60.0,
        "substeps": 4,
        "iterations": 8,
        "gravity": [0.0, -9.81, 0.0],
        "damping": 0.01,
        "preview_every": 1,
        "seed": 1,
        "materials": [{
            "id": "cotton",
            "density_kg_m2": 0.2,
            "stretch_compliance": 0.0,
            "bend_compliance": 1e-4,
            "friction": 0.3,
            "thickness_m": 0.001,
        }],
        "collision": {"thickness_m": 0.002, "iterations": 1, "self_collision": False},
    }
    applied = client.set_simulation("e2e_cloth", cfg)
    assert applied["accepted"] is True and applied["iterations"] == 8
    print("[PASS] set_simulation:", applied)

    ack = client.start()
    assert ack["accepted"] is True and ack["state"] == "RUNNING", ack
    version, _ = client.frame_snapshot()
    packet = client.wait_frame_after(version, timeout=5.0)
    assert packet is not None, "no frame received"
    assert packet.vertex_count == 121 and len(packet.positions) == 363
    assert all(abs(v) < 1e6 for v in packet.positions)
    frame_mem = packet.stats.get("engine_memory")
    assert isinstance(frame_mem, dict) and "rss_mb" in frame_mem and "peak_rss_mb" in frame_mem, packet.stats
    for key in ("rss_mb", "peak_rss_mb"):
        val = frame_mem.get(key)
        assert val is None or (isinstance(val, (int, float)) and val >= 0.0), frame_mem
    top_y = packet.positions[((11 - 1) * 11 + 5) * 3 + 1]
    bottom_y = packet.positions[5 * 3 + 1]
    print(f"[PASS] frame_result: frame={packet.frame_index} top_y={top_y:.4f} bottom_y={bottom_y:.4f}")

    # Wait a few frames and confirm free fall direction while pinned edge stays fixed.
    time.sleep(0.15)
    latest = client.latest_frame()
    assert latest is not None and latest.frame_index >= packet.frame_index
    assert abs(latest.positions[((11 - 1) * 11 + 5) * 3 + 1] - 1.0) < 2e-3
    assert latest.positions[5 * 3 + 1] < 0.99
    print(f"[PASS] motion: frame={latest.frame_index} bottom_y={latest.positions[5*3+1]:.4f} stable={latest.stats.get('stable')}")

    # Duplicate-safe pause / step / resume / stop.
    pause = client.pause()
    assert pause["state"] == "PAUSED", pause
    # Same command_seq again must be treated as duplicate (ack duplicate=true).
    dup_resp = client.call("PAUSE", {"job_id": client.job_id, "command_seq": client._command_seq})
    assert dup_resp.get("duplicate") is True, dup_resp
    # Repeating PAUSE while already PAUSED is an idempotent no-op.
    pause2 = client.pause()
    assert pause2.get("accepted") is True and client.state == "PAUSED", pause2
    step_ack = client.step(2)
    assert step_ack["accepted"] is True
    client.resume()
    # Repeating RESUME while already RUNNING is an idempotent no-op (v0.2.0).
    resume2 = client.resume()
    assert resume2.get("accepted") is True and client.state == "RUNNING", resume2
    print("[PASS] control: pause, duplicate-seq ignored, idempotent PAUSE/RESUME, step 2")
    client.stop()
    assert client.wait_for_state(["STOPPED"], timeout=2.0) == "STOPPED"
    stop2 = client.stop()
    assert stop2.get("accepted") is True and client.state == "STOPPED", stop2

    # Reset then bake 0..5 frames from rest.
    client.reset()
    assert client.stop().get("accepted") is True and client.state == "READY"
    client.set_simulation("e2e_cloth", cfg)
    bake = client.bake(cache_path, 0, 5, overwrite=True, reset=True, fps_num=60, fps_den=1)
    assert bake["completed"] is True and bake["frame_count"] == 6, bake
    print("[PASS] bake:", bake)
    with CspcReader(cache_path) as reader:
        assert reader.frame_range == (0, 5), reader.header
        f0, t0 = reader.read_frame(0)
        f5, t5 = reader.read_frame(5)
        assert len(f0) == 363 and len(f5) == 363 and abs(t5 - 5 / 60.0) < 1e-9
        assert f0[5 * 3 + 1] == 1.0
        assert f5[5 * 3 + 1] < f0[5 * 3 + 1]
        assert reader.has_frame(3) and not reader.has_frame(6)
        print(f"[PASS] cspc: frame0 bottom_y={f0[5*3+1]:.4f}, frame5 bottom_y={f5[5*3+1]:.4f}, header={reader.header['engine_version']}/{reader.header['cache_version']}")

    # Invalid mesh must produce structured error, engine stays alive.
    try:
        client.create_scene("bad", [0.0, 0.0, 0.0], [0, 1, 2])
        raise AssertionError("invalid mesh accepted")
    except EngineError as exc:
        assert exc.code == "E_INVALID_MESH_INDEX", exc
        print("[PASS] invalid mesh rejected:", exc.code)

    client.close()
    assert not client.connected
    print("[PASS] shutdown clean")
    print("E2E_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
