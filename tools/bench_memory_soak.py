#!/usr/bin/env python3
"""Engine memory lifecycle soak for Cloth Studio AI Pro (v0.7.0 P0).

Runs four phases against a real cloth_engine process and records process RSS
(via /proc/<pid>/status on Linux, with protocol engine_memory as fallback):
  1. same-scale scene rebuild: CREATE_SCENE -> SET_SIMULATION -> START -> STOP
  2. big <-> small alternating scenes (high-watermark observation)
  3. mesh collider UPDATE_COLLIDERS rebuilds with alternating geometry sizes
  4. high-frequency UPDATE_COLLIDER_TRANSFORMS (no BVH rebuild)

Outputs a JSON report with per-phase samples and post-warmup linear RSS slopes.
The slope threshold is a calibrated warning gate, not a benchmark target.

Usage:
  python3 tools/bench_memory_soak.py --out docs/内存Soak_0.7.0.json
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
ADDON_DIR = ROOT / "blender_addon"
if str(ADDON_DIR) not in sys.path:
    sys.path.insert(0, str(ADDON_DIR))

from bridge import EngineClient  # noqa: E402

DEFAULT_ENGINE = ROOT / "blender_addon" / "bin" / "linux-x64" / "cloth_engine"


def make_grid(nx: int, ny: int, *, y_offset: float = 0.0, x_offset: float = 0.0):
    positions: List[float] = []
    for j in range(ny):
        for i in range(nx):
            x = -0.5 + i / (nx - 1) + x_offset
            y = 1.0
            z = 1.0 - j / (ny - 1)
            positions.extend([x, y + y_offset, z])
    triangles: List[int] = []
    for j in range(ny - 1):
        for i in range(nx - 1):
            a = j * nx + i
            b = a + 1
            c = a + nx
            d = c + 1
            triangles.extend([a, c, b, b, c, d])
    pins = [{"indices": [(ny - 1) * nx + i for i in range(nx)], "mode": "fixed"}]
    return positions, triangles, pins


def make_config(self_collision: bool = False) -> Dict[str, Any]:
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
            "shear_compliance": 0.0,
            "friction": 0.3,
            "thickness_m": 0.001,
        }],
        "collision": {
            "thickness_m": 0.002,
            "iterations": 1,
            "self_collision": bool(self_collision),
            "self_thickness_m": 0.004,
        },
    }


def _num(value) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    if not math.isfinite(val) or val < 0.0:
        return None
    return round(val, 3)


def sample_linux_process(pid: Optional[int]) -> Optional[Dict[str, float]]:
    if not pid:
        return None
    status_path = Path(f"/proc/{int(pid)}/status")
    try:
        text = status_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    rss_kb = 0
    hwm_kb = 0
    for line in text.splitlines():
        if line.startswith("VmRSS:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                rss_kb = int(parts[1])
        elif line.startswith("VmHWM:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                hwm_kb = int(parts[1])
    if rss_kb <= 0:
        return None
    return {
        "rss_mb": round(rss_kb / 1024.0, 3),
        "peak_mb": round(hwm_kb / 1024.0, 3) if hwm_kb > 0 else None,
    }


def sample_point(client: EngineClient, iteration: int, **extra) -> Dict[str, Any]:
    proc = getattr(client, "_proc", None)
    pid = getattr(proc, "pid", None)
    os_mem = sample_linux_process(pid)
    proto = client.engine_memory if isinstance(client.engine_memory, dict) else {}
    proto_rss = _num(proto.get("rss_mb"))
    proto_peak = _num(proto.get("peak_rss_mb"))
    if os_mem is not None:
        rss = _num(os_mem.get("rss_mb"))
        peak = _num(os_mem.get("peak_mb"))
        source = "os:/proc"
    else:
        rss = proto_rss
        peak = proto_peak
        source = "protocol"
    point: Dict[str, Any] = {
        "iter": int(iteration),
        "rss_mb": rss,
        "peak_mb": peak,
        "source": source,
        "protocol_rss_mb": proto_rss,
        "protocol_peak_mb": proto_peak,
    }
    point.update(extra)
    return point


def linear_slope(samples: List[Dict[str, Any]], warmup: int = 2) -> Dict[str, Any]:
    usable = [s for s in samples if s.get("rss_mb") is not None]
    post = usable[warmup:]
    if len(post) < 2:
        return {
            "warmup": warmup,
            "samples_used": len(post),
            "slope_mb_per_iter": None,
            "rss_first_mb": post[0]["rss_mb"] if post else None,
            "rss_last_mb": post[-1]["rss_mb"] if post else None,
            "delta_mb": None,
            "peak_max_mb": max((s.get("peak_mb") or 0.0 for s in usable), default=None),
        }
    xs = [float(s["iter"]) for s in post]
    ys = [float(s["rss_mb"]) for s in post]
    mx = sum(xs) / len(xs)
    my = sum(ys) / len(ys)
    denom = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / denom if denom > 0 else 0.0
    return {
        "warmup": warmup,
        "samples_used": len(post),
        "slope_mb_per_iter": round(slope, 4),
        "rss_first_mb": round(ys[0], 3),
        "rss_last_mb": round(ys[-1], 3),
        "delta_mb": round(ys[-1] - ys[0], 3),
        "peak_max_mb": max((s.get("peak_mb") or 0.0 for s in usable), default=None),
    }


def _start_and_stop(client: EngineClient, scene_id: str, nx: int, ny: int, cfg: Dict[str, Any]) -> Dict[str, Any]:
    positions, triangles, pins = make_grid(nx, ny)
    scene = client.create_scene(scene_id, positions, triangles, pins=pins, topology_version=1)
    applied = client.set_simulation(scene_id, cfg)
    ack = client.start()
    version, _ = client.frame_snapshot()
    packet = client.wait_frame_after(version, timeout=5.0)
    time.sleep(0.05)
    stop_ack = client.stop()
    return {
        "vertex_count": scene.get("vertex_count"),
        "triangle_count": scene.get("triangle_count"),
        "accepted": applied.get("accepted"),
        "start_state": ack.get("state"),
        "stop_state": stop_ack.get("state"),
        "frame_index": packet.frame_index if packet is not None else None,
    }


def phase_same_scale(client: EngineClient, iterations: int, pause_s: float,
                     nx: int, ny: int, cfg: Dict[str, Any]) -> Dict[str, Any]:
    samples: List[Dict[str, Any]] = []
    total_frames = 0
    for i in range(iterations):
        time.sleep(pause_s)
        info = _start_and_stop(client, f"soak_same_{i}", nx, ny, cfg)
        total_frames += max(1, int(info.get("frame_index") or 0))
        samples.append(sample_point(client, i, **info))
    return {
        "grid": [nx, ny],
        "iterations": iterations,
        "total_frames": total_frames,
        "samples": samples,
        "slope": linear_slope(samples, warmup=2),
    }


def phase_scene_switch(client: EngineClient, cycles: int, pause_s: float,
                       big_nx: int, big_ny: int, small_nx: int, small_ny: int,
                       cfg: Dict[str, Any]) -> Dict[str, Any]:
    # Always start on big, alternate big -> small -> big, and end on big.
    sequence: List[str] = []
    for _ in range(cycles):
        sequence.extend(["big", "small"])
    sequence.append("big")
    samples: List[Dict[str, Any]] = []
    for i, label in enumerate(sequence):
        time.sleep(pause_s)
        nx, ny = (big_nx, big_ny) if label == "big" else (small_nx, small_ny)
        info = _start_and_stop(client, f"soak_switch_{i}_{label}", nx, ny, cfg)
        samples.append(sample_point(client, i, scene=label, grid=[nx, ny], **info))
    big_rss = [s["rss_mb"] for s in samples if s.get("scene") == "big" and s.get("rss_mb") is not None]
    small_rss = [s["rss_mb"] for s in samples if s.get("scene") == "small" and s.get("rss_mb") is not None]
    return {
        "sequence": sequence,
        "big_grid": [big_nx, big_ny],
        "small_grid": [small_nx, small_ny],
        "samples": samples,
        "summary": {
            "big_rss_mb": big_rss,
            "small_rss_mb": small_rss,
            "last_big_rss_mb": big_rss[-1] if big_rss else None,
            "last_small_rss_mb": small_rss[-1] if small_rss else None,
            "note": "RSS staying high after shrinking is high-watermark retention, not proof of a leak; "
                    "only monotonic growth in same-scale rebuilds is treated as a leak signal.",
        },
    }


def phase_collider_mesh_update(client: EngineClient, iterations: int, pause_s: float,
                               cfg: Dict[str, Any]) -> Dict[str, Any]:
    positions, triangles, pins = make_grid(12, 12)
    cpos, ctris, _ = make_grid(10, 10, y_offset=-3.0)
    client.create_scene(
        "soak_collider_update",
        positions,
        triangles,
        pins=pins,
        mesh_colliders=[{"id": "collider", "positions": cpos, "triangles": ctris}],
    )
    client.set_simulation("soak_collider_update", cfg)
    client.start()
    version, _ = client.frame_snapshot()
    client.wait_frame_after(version, timeout=5.0)
    client.pause()

    samples: List[Dict[str, Any]] = []
    for i in range(iterations):
        if pause_s > 0.0:
            time.sleep(min(pause_s, 0.05))
        # Alternate 12x12 (144 verts / 242 tris) and 32x32 (1024 verts / 1922 tris).
        nx = ny = 12 if i % 2 == 0 else 32
        cpos, ctris, _ = make_grid(nx, ny, y_offset=-3.0, x_offset=(i % 5) * 0.01)
        resp = client.update_mesh_colliders([{"id": "collider", "positions": cpos, "triangles": ctris}])
        samples.append(sample_point(
            client, i,
            collider_vertices=len(cpos) // 3,
            collider_triangles=len(ctris) // 3,
            updated=resp.get("updated"),
        ))
        time.sleep(0.01)
    client.stop()
    return {
        "iterations": iterations,
        "samples": samples,
        "slope": linear_slope(samples, warmup=2),
    }


def phase_collider_transforms(client: EngineClient, iterations: int, sample_every: int,
                              cfg: Dict[str, Any]) -> Dict[str, Any]:
    positions, triangles, pins = make_grid(12, 12)
    cpos, ctris, _ = make_grid(20, 20, y_offset=-3.0)
    client.create_scene(
        "soak_collider_transform",
        positions,
        triangles,
        pins=pins,
        mesh_colliders=[{"id": "collider", "positions": cpos, "triangles": ctris}],
    )
    client.set_simulation("soak_collider_transform", cfg)
    client.start()
    version, _ = client.frame_snapshot()
    client.wait_frame_after(version, timeout=5.0)

    samples: List[Dict[str, Any]] = []
    sent = 0
    for i in range(iterations):
        t = i * 0.05
        tx = 0.15 * math.sin(t)
        ty = 0.05 * math.cos(t * 0.5)
        tz = 0.15 * math.sin(t * 0.75)
        matrix = [
            1.0, 0.0, 0.0, tx,
            0.0, 1.0, 0.0, ty,
            0.0, 0.0, 1.0, tz,
            0.0, 0.0, 0.0, 1.0,
        ]
        resp = client.update_collider_transforms([{"id": "collider", "matrix": matrix}])
        sent += 1
        if i % max(1, sample_every) == 0 or i == iterations - 1:
            samples.append(sample_point(client, i, transforms_sent=sent, updated=resp.get("updated")))
    final_version, _ = client.frame_snapshot()
    latest = client.latest_frame()
    client.stop()
    return {
        "iterations": iterations,
        "samples": samples,
        "slope": linear_slope(samples, warmup=2),
        "latest_frame_index": latest.frame_index if latest is not None else None,
        "latest_frame_version": final_version,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", default=str(DEFAULT_ENGINE))
    ap.add_argument("--out", default="")
    ap.add_argument("--iterations", type=int, default=8, help="same-scale rebuild iterations")
    ap.add_argument("--switch-cycles", type=int, default=2, help="big/small cycles (plus final big)")
    ap.add_argument("--collider-updates", type=int, default=10)
    ap.add_argument("--transforms", type=int, default=200)
    ap.add_argument("--transform-sample-every", type=int, default=10)
    ap.add_argument("--pause", type=float, default=0.55,
                    help="pause before same-scale/switch iterations so protocol sampling also refreshes")
    ap.add_argument("--big-grid", type=int, default=48)
    ap.add_argument("--small-grid", type=int, default=10)
    ap.add_argument("--same-grid", type=int, default=24)
    ap.add_argument("--warmup", type=int, default=2)
    # Calibrated from the 2027-01-01 Linux baseline (all phases measured 0.0 MB/iter;
    # RSS sampling resolution is 0.001 MB): allow up to 0.01 MB (~10 KB) per rebuild.
    ap.add_argument("--max-same-scale-slope", type=float, default=0.01,
                    help="fail threshold (MB/iteration) for same-scale rebuild RSS slope")
    ap.add_argument("--max-collider-update-slope", type=float, default=0.01,
                    help="fail threshold (MB/iteration) for collider mesh update RSS slope")
    args = ap.parse_args()

    engine = str(Path(args.engine).resolve())
    if not os.path.isfile(engine):
        print(f"engine not found: {engine}", file=sys.stderr)
        return 2
    tmpdir = tempfile.mkdtemp(prefix="csp_memory_soak_")
    client = EngineClient(engine, log_dir=os.path.join(tmpdir, "logs"), backend="cpu",
                          blender_version="soak")
    report: Dict[str, Any] = {
        "tool": "tools/bench_memory_soak.py",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "engine": engine,
        "params": {
            "iterations": args.iterations,
            "switch_cycles": args.switch_cycles,
            "collider_updates": args.collider_updates,
            "transforms": args.transforms,
            "transform_sample_every": args.transform_sample_every,
            "pause_s": args.pause,
            "same_grid": [args.same_grid, args.same_grid],
            "big_grid": [args.big_grid, args.big_grid],
            "small_grid": [args.small_grid, args.small_grid],
            "warmup": args.warmup,
        },
    }
    exit_code = 0
    try:
        caps = client.launch(timeout=20.0)
        report["engine_version"] = caps.get("engine_version")
        report["platform"] = caps.get("platform")
        report["active_backend"] = caps.get("active_backend")
        report["capabilities_engine_memory"] = caps.get("engine_memory")
        cfg = make_config(self_collision=False)
        baseline = sample_point(client, 0, label="post_handshake")
        report["baseline"] = baseline

        p1 = phase_same_scale(client, args.iterations, args.pause,
                              args.same_grid, args.same_grid, cfg)
        p1["slope"] = linear_slope(p1["samples"], warmup=args.warmup)
        print("[phase 1] same-scale rebuild:", json.dumps(p1["slope"], ensure_ascii=False), flush=True)

        p2 = phase_scene_switch(client, args.switch_cycles, args.pause,
                                args.big_grid, args.big_grid,
                                args.small_grid, args.small_grid, cfg)
        print("[phase 2] big/small switch:", json.dumps(p2["summary"], ensure_ascii=False), flush=True)

        p3 = phase_collider_mesh_update(client, args.collider_updates, args.pause, cfg)
        p3["slope"] = linear_slope(p3["samples"], warmup=args.warmup)
        print("[phase 3] collider mesh updates:", json.dumps(p3["slope"], ensure_ascii=False), flush=True)

        p4 = phase_collider_transforms(client, args.transforms, args.transform_sample_every, cfg)
        p4["slope"] = linear_slope(p4["samples"], warmup=args.warmup)
        print("[phase 4] collider transforms:", json.dumps(p4["slope"], ensure_ascii=False), flush=True)

        report["phases"] = {
            "same_scale_rebuild": p1,
            "scene_switch": p2,
            "collider_mesh_update": p3,
            "collider_transforms": p4,
        }
        checks = {}
        if args.max_same_scale_slope is not None:
            slope = p1["slope"].get("slope_mb_per_iter")
            checks["same_scale_slope_ok"] = (slope is not None and slope <= args.max_same_scale_slope)
            checks["max_same_scale_slope"] = args.max_same_scale_slope
        if args.max_collider_update_slope is not None:
            slope3 = p3["slope"].get("slope_mb_per_iter")
            checks["collider_update_slope_ok"] = (
                slope3 is not None and slope3 <= args.max_collider_update_slope)
            checks["max_collider_update_slope"] = args.max_collider_update_slope
        report["checks"] = checks
        report["ok"] = all(checks.values()) if checks else True
        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        if checks and not report["ok"]:
            exit_code = 3
    except Exception as exc:  # noqa: BLE001
        report["ok"] = False
        report["error"] = f"{type(exc).__name__}: {exc}"
        print(f"[FAIL] {type(exc).__name__}: {exc}", file=sys.stderr)
        exit_code = 2
    finally:
        try:
            client.close(graceful=True)
        except Exception:
            pass
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"wrote {out_path}")
    print("SOAK_OK=" + str(bool(report.get("ok"))))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
