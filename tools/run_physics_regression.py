"""Automated physics regression runner (P0-08).

Runs the engine self-test and all Python regression tests against the given
engine binary, records per-check status/duration and writes a JSON report.

Usage:
  python3 tools/run_physics_regression.py --out docs/physics_regression.json
  python3 tools/run_physics_regression.py --skip-blender
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ENGINE = ROOT / "blender_addon" / "bin" / "linux-x64" / "cloth_engine"
PY_TESTS = [
    "test_physics_v2.py",
    "test_perf_caches.py",
    "test_moving_collider.py",
    "test_bridge_e2e.py",
    "test_backend_fallback.py",
    "test_protocol_cache.py",
    "test_inverse_fit.py",
    "test_seams.py",
    "test_shear_diagnostics.py",
    "test_anisotropy.py",
    "test_diagnostics_exact.py",
    "test_error_hints.py",
    "test_garment_schema.py",
    "test_dxf_cdt_spike.py",
    "test_runtime_fallback_warning.py",
]


def run_one(cmd, timeout_s: float):
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=timeout_s)
        out = (proc.stdout or "") + (proc.stderr or "")
        return {
            "cmd": cmd,
            "exit_code": proc.returncode,
            "ok": proc.returncode == 0,
            "duration_s": round(time.perf_counter() - t0, 3),
            "tail": out.strip().splitlines()[-4:],
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "cmd": cmd,
            "exit_code": None,
            "ok": False,
            "duration_s": round(time.perf_counter() - t0, 3),
            "tail": [f"TIMEOUT after {timeout_s}s"],
        }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", default=str(DEFAULT_ENGINE))
    ap.add_argument("--out", default="")
    ap.add_argument("--timeout", type=float, default=120.0)
    ap.add_argument("--skip-blender", action="store_true")
    args = ap.parse_args()
    checks = []
    engine = str(args.engine)
    checks.append({"name": "cloth_engine_self_test", **run_one([engine, "--self-test"], args.timeout)})
    for name in PY_TESTS:
        path = ROOT / "blender_addon" / "tests" / name
        checks.append({"name": name, **run_one([sys.executable, str(path)], args.timeout)})
    if not args.skip_blender:
        blender = Path("/home/user/.cache/csp_test/blender-5.2.6-linux-x64/blender")
        if blender.is_file():
            env = dict(**__import__("os").environ)
            env["BLENDER_USER_RESOURCES"] = env.get(
                "CSP_BLENDER_USER_RESOURCES", "/tmp/csp_regression_blender_profile_0.8.0")
            cmd = [str(blender), "--background", "--python", str(ROOT / "tools" / "blender_smoke_test.py"),
                   "--", "--mode", "source", "--out", "/tmp/csp_regression_smoke.json"]
            t0 = time.perf_counter()
            try:
                proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                                      timeout=max(args.timeout, 180.0), env=env)
                out = (proc.stdout or "") + (proc.stderr or "")
                ok = proc.returncode == 0 and "SMOKE_OK=True" in out
                checks.append({"name": "blender_smoke_test", "cmd": cmd, "exit_code": proc.returncode,
                               "ok": ok, "duration_s": round(time.perf_counter() - t0, 3),
                               "tail": [l for l in out.splitlines() if "[SMOKE]" in l][-5:]})
            except subprocess.TimeoutExpired:
                checks.append({"name": "blender_smoke_test", "cmd": cmd, "exit_code": None, "ok": False,
                               "duration_s": round(time.perf_counter() - t0, 3), "tail": ["TIMEOUT"]})
        else:
            checks.append({"name": "blender_smoke_test", "ok": None, "skipped": True,
                           "tail": [f"blender not found: {blender}"]})
    all_ok = all(c.get("ok") in (True, None) for c in checks)
    report = {"engine": engine, "all_ok": all_ok, "checks": checks}
    for c in checks:
        mark = "SKIP" if c.get("skipped") else ("PASS" if c.get("ok") else "FAIL")
        print(f"[{mark}] {c['name']} ({c.get('duration_s', 0)}s)")
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"wrote {args.out}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
