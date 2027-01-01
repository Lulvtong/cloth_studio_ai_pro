"""M1 runtime GPU fallback warning regression (bridge/engine, no bpy required).

Uses the test-only `CSP_TEST_GPU_SIM=1` / `CSP_TEST_GPU_FAULT=...` hooks to:
  1. verify the simulated OpenCL path reports backend=opencl / gpu_used=true;
  2. inject a runtime `predict` failure and verify the engine emits a
     non-fatal W_BACKEND_FALLBACK WARNING, completes the step on CPU, keeps
     running, and does not emit duplicate warnings on later steps;
  3. inject an `init` failure and verify the solver-init fallback warning.

This is NOT a real OpenCL device test; real OpenCL semantics are covered by
tools/opencl_semantic_compare.py on machines with an OpenCL runtime.
Usage: python blender_addon/tests/test_runtime_fallback_warning.py [path/to/cloth_engine]
"""
from __future__ import annotations

import contextlib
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
TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from bridge import EngineClient  # noqa: E402
from test_bridge_e2e import make_grid  # noqa: E402


def resolve_engine() -> str:
    if len(sys.argv) > 1:
        return str(Path(sys.argv[1]).resolve())
    if os.environ.get("CSP_ENGINE"):
        return str(Path(os.environ["CSP_ENGINE"]).resolve())
    tag = "linux-x64" if not sys.platform.startswith("win") else "windows-x64"
    bundled = ADDON_DIR / "bin" / tag / ("cloth_engine.exe" if sys.platform.startswith("win") else "cloth_engine")
    if bundled.is_file():
        return str(bundled.resolve())
    return str((ROOT / "engine" / "build-linux" / "bin" / "cloth_engine").resolve())


@contextlib.contextmanager
def engine_env(**values):
    keys = ["CSP_TEST_GPU_SIM", "CSP_TEST_GPU_FAULT", "CSP_OPENCL_DEVICE"]
    old = {k: os.environ.get(k) for k in keys}
    try:
        for k in keys:
            os.environ.pop(k, None)
        for k, v in values.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = str(v)
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def make_cfg() -> dict:
    return {
        "dt": 1.0 / 60.0,
        "substeps": 2,
        "iterations": 4,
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


def prepare_scene(client: EngineClient, name: str = "fallback_scene") -> None:
    positions, triangles, pins = make_grid(6, 6)
    scene = client.create_scene(name, positions, triangles, pins=pins)
    assert scene["vertex_count"] == 36 and scene["triangle_count"] == 50, scene
    cfg = make_cfg()
    applied = client.set_simulation(name, cfg)
    assert applied["accepted"] is True, applied


def wait_warning(client: EngineClient, code: str, timeout: float = 3.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for item in client.warning_snapshot():
            if item.get("code") == code:
                return item
        time.sleep(0.02)
    raise AssertionError(f"WARNING {code} not received; events={client.warning_snapshot()}")


def launch(engine: str, backend: str) -> EngineClient:
    client = EngineClient(engine, log_dir=tempfile.mkdtemp(prefix="csp_fallback_log_"),
                          backend=backend, blender_version="5.2.0-test")
    caps = client.launch(timeout=15)
    assert caps["engine_version"] == "0.8.0", caps
    return client


def test_simulated_opencl_normal_path(engine: str) -> None:
    with engine_env(CSP_TEST_GPU_SIM="1"):
        client = launch(engine, "opencl")
        try:
            caps = client.capabilities
            assert caps.get("active_backend") == "opencl", caps
            assert "opencl" in caps.get("backends", []), caps
            prepare_scene(client)
            client.start()
            version, _ = client.frame_snapshot()
            packet = client.wait_frame_after(version, timeout=5.0)
            assert packet is not None, "no frame received"
            assert packet.stats.get("backend") == "opencl", packet.stats
            assert packet.stats.get("gpu_used") is True, packet.stats
            assert all(math.isfinite(v) for v in packet.positions), "non-finite positions"
            time.sleep(0.15)
            assert client.warning_snapshot() == [], client.warning_snapshot()
            client.pause()
            print("[PASS] simulated OpenCL path: backend=opencl, gpu_used=true, no warnings")
        finally:
            client.close()


def test_runtime_predict_fault_warning(engine: str) -> None:
    with engine_env(CSP_TEST_GPU_SIM="1", CSP_TEST_GPU_FAULT="predict:0:1"):
        client = launch(engine, "opencl")
        try:
            caps = client.capabilities
            assert caps.get("active_backend") == "opencl", caps
            prepare_scene(client)
            client.start()
            version, _ = client.frame_snapshot()
            packet = client.wait_frame_after(version, timeout=5.0)
            assert packet is not None, "no frame received after injected runtime fault"
            assert packet.stats.get("backend") == "cpu", packet.stats
            assert packet.stats.get("gpu_used") in (False, None), packet.stats
            assert all(math.isfinite(v) for v in packet.positions), "non-finite positions after fallback"
            event = wait_warning(client, "W_BACKEND_FALLBACK")
            assert event.get("severity") == "warning", event
            assert event.get("module") == "physics", event
            assert "回退 CPU" in event.get("message", ""), event
            assert event.get("suggestion"), event
            # The warning must be once-only and exposed through the queue API.
            client.pause()
            time.sleep(0.1)
            events = client.warning_snapshot()
            assert len([e for e in events if e.get("code") == "W_BACKEND_FALLBACK"]) == 1, events
            drained = client.take_warnings()
            assert len(drained) == 1 and "回退 CPU" in drained[0], drained
            assert client.take_warnings() == [], "take_warnings should clear the queue"

            # Later CPU steps must still work and must not emit more fallback warnings.
            state = client.state
            assert state == "PAUSED", state
            v2, _ = client.frame_snapshot()
            ack = client.step(1)
            assert ack.get("accepted") is True, ack
            p2 = client.wait_frame_after(v2, timeout=3.0)
            if p2 is not None:
                assert p2.stats.get("backend") == "cpu", p2.stats
                assert all(math.isfinite(v) for v in p2.positions)
            time.sleep(0.1)
            assert [e for e in client.warning_snapshot() if e.get("code") == "W_BACKEND_FALLBACK"] == [], \
                client.warning_snapshot()
            print("[PASS] runtime predict fault: W_BACKEND_FALLBACK emitted once, "
                  f"step completed on CPU, later step ok (frame={packet.frame_index})")
        finally:
            client.close()


def test_init_fault_warning(engine: str) -> None:
    with engine_env(CSP_TEST_GPU_SIM="1", CSP_TEST_GPU_FAULT="init:0:1"):
        client = launch(engine, "opencl")
        try:
            assert client.capabilities.get("active_backend") == "opencl", client.capabilities
            prepare_scene(client)
            client.start()
            event = wait_warning(client, "W_BACKEND_FALLBACK")
            assert "初始化失败" in event.get("message", ""), event
            assert "回退 CPU" in event.get("message", ""), event
            version, _ = client.frame_snapshot()
            packet = client.wait_frame_after(version, timeout=5.0)
            assert packet is not None, "no frame received after init fallback"
            assert packet.stats.get("backend") == "cpu", packet.stats
            assert packet.stats.get("gpu_used") in (False, None), packet.stats
            client.pause()
            print("[PASS] solver init fault: W_BACKEND_FALLBACK at init, simulation continues on CPU")
        finally:
            client.close()


def main() -> int:
    engine = resolve_engine()
    assert Path(engine).is_file(), f"engine not found: {engine}"
    test_simulated_opencl_normal_path(engine)
    test_runtime_predict_fault_warning(engine)
    test_init_fault_warning(engine)
    print("RUNTIME_FALLBACK_WARNING_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
