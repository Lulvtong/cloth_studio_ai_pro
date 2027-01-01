"""Real OpenCL vs CPU semantic comparison for Cloth Studio AI Pro (M1).

Runs the same deterministic stepped scene on the real OpenCL backend and the
CPU reference solver, then reports position differences. On hosts without an
OpenCL runtime/device (e.g. the cloud Linux build machine) it writes a JSON
report with status="skipped" and a clear reason, and exits 0. It never uses
the test-only FloatCpuGpuBackend as a substitute for real OpenCL.

Usage:
  python3 tools/opencl_semantic_compare.py --out docs/OpenCL语义对照_0.8.0.json
  python3 tools/opencl_semantic_compare.py --engine path/to/cloth_engine \
      --steps 30 --substeps 4 --iterations 8 --threshold 0.05 --device 0
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ADDON_DIR = ROOT / "blender_addon"
for p in (str(ADDON_DIR), str(ADDON_DIR / "tests")):
    if p not in sys.path:
        sys.path.insert(0, p)

from bridge import EngineClient  # noqa: E402
from test_bridge_e2e import make_grid  # noqa: E402


def default_engine() -> str:
    tag = "linux-x64" if not sys.platform.startswith("win") else "windows-x64"
    bundled = ADDON_DIR / "bin" / tag / ("cloth_engine.exe" if sys.platform.startswith("win") else "cloth_engine")
    if bundled.is_file():
        return str(bundled)
    return str(ROOT / "engine" / "build-linux" / "bin" / "cloth_engine")


def probe_gpu(engine: str) -> tuple[int, dict]:
    proc = subprocess.run([engine, "--probe-gpu"], capture_output=True, text=True, timeout=30)
    data = {}
    for line in proc.stdout.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                data = json.loads(line)
                break
            except Exception:
                pass
    return proc.returncode, data


def scene_config(substeps: int, iterations: int) -> dict:
    return {
        "dt": 1.0 / 60.0,
        "substeps": substeps,
        "iterations": iterations,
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


def run_stepped(engine: str, backend: str, steps: int, substeps: int, iterations: int,
                log_dir: str, device: int | None) -> dict:
    old_dev = os.environ.get("CSP_OPENCL_DEVICE")
    os.environ.pop("CSP_TEST_GPU_SIM", None)
    os.environ.pop("CSP_TEST_GPU_FAULT", None)
    if device is not None:
        os.environ["CSP_OPENCL_DEVICE"] = str(device)
    else:
        os.environ.pop("CSP_OPENCL_DEVICE", None)
    client = EngineClient(engine, log_dir=log_dir, backend=backend, blender_version="5.2.0-test")
    try:
        caps = client.launch(timeout=20)
        active = caps.get("active_backend")
        if backend == "opencl" and active != "opencl":
            raise RuntimeError(f"OpenCL backend unavailable: caps active_backend={active!r}")
        positions, triangles, pins = make_grid(11, 11)
        client.create_scene("semantic_compare", positions, triangles, pins=pins)
        applied = client.set_simulation("semantic_compare", scene_config(substeps, iterations))
        if not applied.get("accepted"):
            raise RuntimeError(f"set_simulation rejected: {applied}")
        remaining = steps
        ack = None
        while remaining > 0:
            n = min(remaining, 64)
            ack = client.step(n)
            if not ack.get("accepted"):
                raise RuntimeError(f"STEP rejected: {ack}")
            remaining -= n
        packet = client.latest_frame()
        if packet is None:
            raise RuntimeError("no FRAME_RESULT received from STEP")
        return {
            "status": "ok",
            "caps": caps,
            "frame_index": packet.frame_index,
            "stats": packet.stats,
            "positions": list(packet.positions),
            "warnings": client.warning_snapshot(),
        }
    finally:
        try:
            client.close()
        except Exception:
            pass
        if old_dev is None:
            os.environ.pop("CSP_OPENCL_DEVICE", None)
        else:
            os.environ["CSP_OPENCL_DEVICE"] = old_dev


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", default=default_engine())
    ap.add_argument("--out", default="")
    ap.add_argument("--steps", type=int, default=30)
    ap.add_argument("--substeps", type=int, default=4)
    ap.add_argument("--iterations", type=int, default=8)
    ap.add_argument("--threshold", type=float, default=0.05,
                    help="max allowed max-abs position difference in metres (default 0.05 m)")
    ap.add_argument("--device", type=int, default=None)
    args = ap.parse_args()

    engine = str(Path(args.engine).resolve())
    report = {
        "tool": "tools/opencl_semantic_compare.py",
        "engine": engine,
        "steps": args.steps,
        "substeps": args.substeps,
        "iterations": args.iterations,
        "threshold_m": args.threshold,
        "device_index": args.device,
        "status": "skipped",
        "reason": "",
        "probe": {},
        "results": {},
    }

    if not Path(engine).is_file():
        report["status"] = "failed"
        report["reason"] = f"engine not found: {engine}"
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if args.out:
            Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2))
        return 1

    probe_code, probe = probe_gpu(engine)
    report["probe"] = probe
    opencl_devices = [d for d in probe.get("devices", []) if str(d.get("backend", "")).lower() == "opencl"]
    if not opencl_devices:
        report["reason"] = (
            "no OpenCL device/runtime found (--probe-gpu exit "
            f"{probe_code}); real OpenCL vs CPU semantic comparison skipped; "
            "FloatCpuGpuBackend test harness is NOT a substitute for real OpenCL"
        )
        report["results"]["cpu"] = {"status": "not_run"}
        report["results"]["opencl"] = {"status": "not_run"}
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if args.out:
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"wrote {args.out}")
        return 0

    tmp = tempfile.mkdtemp(prefix="csp_semantic_")
    try:
        cpu = run_stepped(engine, "cpu", args.steps, args.substeps, args.iterations,
                          os.path.join(tmp, "cpu"), args.device)
        ocl = run_stepped(engine, "opencl", args.steps, args.substeps, args.iterations,
                          os.path.join(tmp, "opencl"), args.device)
    except Exception as exc:
        report["status"] = "failed"
        report["reason"] = f"{type(exc).__name__}: {exc}"
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if args.out:
            Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return 1

    if len(cpu["positions"]) != len(ocl["positions"]):
        report["status"] = "failed"
        report["reason"] = f"position length mismatch: cpu={len(cpu['positions'])} opencl={len(ocl['positions'])}"
    else:
        max_abs = 0.0
        sum_sq = 0.0
        n = len(cpu["positions"])
        for a, b in zip(cpu["positions"], ocl["positions"]):
            if not (math.isfinite(a) and math.isfinite(b)):
                report["status"] = "failed"
                report["reason"] = "non-finite position in comparison"
                break
            d = abs(a - b)
            if d > max_abs:
                max_abs = d
            sum_sq += d * d
        if report["status"] != "failed":
            rms = math.sqrt(sum_sq / max(1, n))
            report["results"] = {
                "cpu": {"frame_index": cpu["frame_index"], "backend": cpu["stats"].get("backend"),
                        "gpu_used": cpu["stats"].get("gpu_used")},
                "opencl": {"frame_index": ocl["frame_index"], "backend": ocl["stats"].get("backend"),
                           "gpu_used": ocl["stats"].get("gpu_used"),
                           "device": (ocl["caps"].get("gpu_device") or "")},
                "max_abs_diff_m": max_abs,
                "rms_diff_m": rms,
                "passed": bool(max_abs <= args.threshold and ocl["stats"].get("backend") == "opencl"),
            }
            report["status"] = "passed" if report["results"]["passed"] else "failed"
            if report["status"] == "failed":
                report["reason"] = (f"max_abs_diff_m={max_abs:.6g} exceeds threshold={args.threshold} "
                                    f"or opencl backend not active")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"wrote {args.out}")
    return 0 if report["status"] in ("passed", "skipped") else 1


if __name__ == "__main__":
    sys.exit(main())
