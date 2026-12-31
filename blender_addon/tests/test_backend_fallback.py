"""Regression test: CUDA request falls back to CPU; invalid backend fails fast."""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

ADDON_DIR = Path(__file__).resolve().parents[1]
ROOT = ADDON_DIR.parent
if str(ADDON_DIR) not in sys.path:
    sys.path.insert(0, str(ADDON_DIR))

from bridge.client import EngineClient, EngineError  # noqa: E402


def main():
    engine = ROOT / "engine" / "build-linux" / "bin" / "cloth_engine"
    if not engine.is_file():
        print(f"[SKIP] engine not built: {engine}")
        return 0
    with tempfile.TemporaryDirectory(prefix="csp_backend_") as td:
        c = EngineClient(str(engine), log_dir=td, backend="cuda", blender_version="5.2.6")
        caps = c.launch(timeout=5.0)
        assert caps.get("active_backend") == "cpu", caps
        assert c.connected
        c.close()
        print("[PASS] backend=cuda falls back to CPU without exiting")

        t0 = time.monotonic()
        bad = EngineClient(str(engine), log_dir=td, backend="invalid", blender_version="5.2.6")
        try:
            bad.launch(timeout=5.0)
            raise AssertionError("invalid backend was accepted")
        except EngineError as exc:
            elapsed = time.monotonic() - t0
            assert exc.code == "E_ENGINE_EXIT", exc.code
            assert elapsed < 3.0, elapsed
            assert "unsupported backend" in exc.message, exc.message
            print(f"[PASS] invalid backend fails fast ({elapsed:.2f}s) with E_ENGINE_EXIT + log tail")
    print("BACKEND_FALLBACK_TESTS_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
