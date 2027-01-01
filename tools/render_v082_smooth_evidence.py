"""Capture a live realtime grab stream and render v0.8.2 display-smoothing evidence.

Unlike a synthetic timer trace, this runs the real cloth_engine 0.8.2 on the
user's dress fixture (4645 verts / 8548 triangles) in realtime grab mode,
samples `frame_snapshot()` on a 60 Hz timer, and records the timestamps at
which packets actually become visible to the add-on.

From that single captured packet stream we replay two display policies:
  * old / raw: apply a pose only when a new engine packet arrives (hold in between)
  * new / smooth: DisplaySmoother, the 60 Hz display layer shipped in v0.8.2
and render the same mesh from both at 60 fps side by side.

Outputs:
  docs/evidence/v082_drag_smooth_compare.mp4
  docs/evidence/v082_drag_smooth_still.png
  docs/evidence/v082_display_capture.json
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
for rel in ("", "blender_addon", "blender_addon/tests", "tools"):
    p = str(ROOT / rel) if rel else str(ROOT)
    if p not in sys.path:
        sys.path.insert(0, p)

from bridge import EngineClient  # noqa: E402
from display_smoothing import DisplaySmoother  # noqa: E402
from test_properties_v081 import load_fixture  # noqa: E402
from render_v081_visual_evidence import (  # noqa: E402
    compose_panel, font, render_mesh,
)

FPS = 60.0
TICKS = 96
DRAG_DURATION = 1.0  # seconds; 60 ticks of dragging then release/coast


def capture(engine: str, fixture: dict) -> dict:
    cfg = dict(fixture["config"])
    cfg["realtime_priority"] = True
    cfg["output"] = dict(cfg["output"])
    seed = 463
    with tempfile.TemporaryDirectory(prefix="csp_v082_cap_") as tmp:
        c = EngineClient(engine, log_dir=tmp, backend="cpu", blender_version="5.2.6")
        c.launch(timeout=20.0)
        try:
            c.create_scene("scene", fixture["positions"], fixture["triangles"], pins=fixture["pins"],
                           collision_objects=fixture["collisions"], shears=fixture["shears"],
                           seams=fixture["seams"])
            c.set_simulation("scene", cfg)
            c.start()
            # Warm up until a few frames exist (or 5 s guard).
            deadline = time.time() + 5.0
            pkt = None
            while time.time() < deadline:
                pkt = c.latest_frame()
                if pkt is not None and pkt.frame_index >= 18:
                    break
                time.sleep(0.01)
            if pkt is None:
                raise RuntimeError("engine produced no warm frame")
            P = np.asarray(pkt.positions, dtype=np.float32).reshape(-1, 3)
            cp = P[seed].copy()
            dist = np.linalg.norm(P - cp, axis=1)
            inds = [int(i) for i in np.where(dist <= 0.08)[0][:128]]
            if seed not in inds:
                inds = [seed]
            offsets = [float(v) for idx in inds for v in (P[idx] - cp)]

            stop_drag = threading.Event()
            grab_errors: list[str] = []

            def grab_loop(t0: float) -> None:
                try:
                    last_send = 0.0
                    released = False
                    while not stop_drag.is_set():
                        elapsed = time.perf_counter() - t0
                        if elapsed >= DRAG_DURATION:
                            if not released:
                                c.release_grab()
                                released = True
                            time.sleep(0.005)
                            continue
                        now = time.perf_counter()
                        if now - last_send >= 0.014:
                            t = max(0.0, min(1.0, elapsed / DRAG_DURATION))
                            target = [float(cp[0] + 0.30 * t), float(cp[1] + 2.35 * t),
                                      float(cp[2] + 0.12 * t)]
                            c.grab(inds, target, offsets)
                            last_send = now
                        time.sleep(0.002)
                    if not released:
                        c.release_grab()
                except Exception as exc:  # surface in JSON
                    grab_errors.append(f"{type(exc).__name__}: {exc}")

            # Packet stream as first observed by a 60 Hz main-thread timer.
            t0 = time.perf_counter() + 0.02
            warm_frame = int(pkt.frame_index)
            packets = [{"t": -0.02, "frame": warm_frame,
                        "pos": np.asarray(pkt.positions, dtype=np.float32).reshape(-1).copy(),
                        "step_ms": float((pkt.stats or {}).get("step_ms", 0.0))}]
            tick_times: list[float] = []
            tick_packet_idx: list[int] = []
            tick_raw: list[np.ndarray] = []
            last_frame = warm_frame
            current = packets[0]["pos"]

            th = threading.Thread(target=grab_loop, args=(t0,), daemon=True)
            th.start()
            for k in range(TICKS):
                target_time = t0 + k / FPS
                while True:
                    now = time.perf_counter()
                    if now >= target_time:
                        break
                    if target_time - now > 0.0015:
                        time.sleep(0.0007)
                lp = c.latest_frame()
                if lp is not None and int(lp.frame_index) != last_frame:
                    last_frame = int(lp.frame_index)
                    current = np.asarray(lp.positions, dtype=np.float32).reshape(-1).copy()
                    packets.append({"t": now - t0, "frame": last_frame, "pos": current,
                                    "step_ms": float((lp.stats or {}).get("step_ms", 0.0))})
                tick_times.append(now - t0)
                tick_packet_idx.append(len(packets) - 1)
                tick_raw.append(current.copy())
            cam_end = max(DRAG_DURATION + 0.25, tick_times[-1] + 0.05)
            while time.perf_counter() - t0 < cam_end:
                time.sleep(0.01)
            stop_drag.set()
            th.join(timeout=2.0)
            return {
                "packets": packets, "tick_times": tick_times, "tick_packet_idx": tick_packet_idx,
                "tick_raw": tick_raw, "grab_errors": grab_errors, "grab_patch": len(inds),
            }
        finally:
            c.close(graceful=True)


def replay_smoother(cap: dict) -> tuple[list[np.ndarray], list[int]]:
    sm = DisplaySmoother()
    packets = cap["packets"]
    tick_times = cap["tick_times"]
    pi = 0
    last_out = None
    frames: list[np.ndarray] = []
    updated: list[int] = []
    # initial warm packet already visible before the first tick
    sm.push(packets[0]["pos"], packets[0]["frame"], packets[0]["t"])
    pi = 1
    for ti, t in enumerate(tick_times):
        while pi < len(packets) and packets[pi]["t"] <= t + 1e-9:
            sm.push(packets[pi]["pos"], packets[pi]["frame"], packets[pi]["t"])
            pi += 1
        out = sm.sample(t)
        if out is not None:
            last_out = out.copy()
            updated.append(1)
        else:
            updated.append(0)
        frames.append(last_out.copy())
    return frames, updated


def compute_metrics(cap: dict, smooth: list[np.ndarray], smooth_updates: list[int]) -> dict:
    packets = cap["packets"]
    tick_times = cap["tick_times"]
    raw = cap["tick_raw"]
    drag_mask = [t <= DRAG_DURATION for t in tick_times]
    drag_ticks = sum(drag_mask)
    # Raw display changes when the observed packet index changes.
    raw_updates = [1 if i > 0 and cap["tick_packet_idx"][i] != cap["tick_packet_idx"][i - 1] else 0
                   for i in range(len(tick_times))]
    raw_drag_updates = sum(raw_updates[i] for i in range(1, len(tick_times)) if drag_mask[i])
    smooth_drag_updates = sum(smooth_updates[i] for i in range(1, len(tick_times)) if drag_mask[i])
    raw_frozen = 1.0 - raw_drag_updates / max(1, drag_ticks - 1)
    smooth_frozen = 1.0 - smooth_drag_updates / max(1, drag_ticks - 1)

    def centroid_jerk(seq):
        cen = np.array([np.asarray(p, dtype=np.float64).reshape(-1, 3).mean(axis=0)
                        for p in seq[:drag_ticks]])
        acc = np.diff(cen, axis=0, n=2)
        return float(np.sqrt(np.mean(np.sum(acc * acc, axis=1))))

    raw_jerk = centroid_jerk(raw)
    smooth_jerk = centroid_jerk(smooth)
    errs = np.array([np.linalg.norm(np.asarray(smooth[i], dtype=np.float64).reshape(-1, 3) -
                                    np.asarray(raw[i], dtype=np.float64).reshape(-1, 3), axis=1).mean()
                     for i in range(drag_ticks)])
    # Inter-arrival times of observed packets during drag.
    pt = [packets[i]["t"] for i in range(1, len(packets)) if packets[i]["t"] <= DRAG_DURATION]
    intervals = np.diff([-0.02] + pt) if pt else np.array([])
    steps = [p["step_ms"] for p in packets[1:] if p["step_ms"] > 0]
    return {
        "duration_s": round(tick_times[-1], 3),
        "ticks": len(tick_times),
        "drag_ticks": drag_ticks,
        "packets_observed": len(packets),
        "packets_during_drag": len(pt),
        "packet_interval_ms_median": round(float(np.median(intervals) * 1000), 2) if len(intervals) else None,
        "packet_interval_ms_p90": round(float(np.percentile(intervals, 90) * 1000), 2) if len(intervals) else None,
        "engine_step_ms_median": round(float(np.median(steps)), 2) if steps else None,
        "raw_update_fraction": round(raw_drag_updates / max(1, drag_ticks - 1), 3),
        "raw_frozen_fraction": round(raw_frozen, 3),
        "smooth_update_fraction": round(smooth_drag_updates / max(1, drag_ticks - 1), 3),
        "smooth_frozen_fraction": round(smooth_frozen, 3),
        "raw_centroid_jerk": round(raw_jerk, 5),
        "smooth_centroid_jerk": round(smooth_jerk, 5),
        "jerk_ratio": round(smooth_jerk / max(raw_jerk, 1e-12), 3),
        "smooth_vs_latest_packet_mean_m": round(float(errs.mean()), 4),
        "smooth_vs_latest_packet_max_m": round(float(errs.max()), 4),
        "grab_patch": cap["grab_patch"],
        "grab_errors": cap["grab_errors"],
    }


def make_chart(bench_path: str, metrics: dict, out_path: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import font_manager

    # Chinese font if available
    for fp in ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
               "/usr/share/fonts/opentype/noto/NotoSansCJK-Medium.ttc"):
        if Path(fp).is_file():
            try:
                font_manager.fontManager.addfont(fp)
                plt.rcParams["font.family"] = font_manager.FontProperties(fname=fp).get_name()
                break
            except Exception:
                pass
    plt.rcParams["axes.unicode_minus"] = False
    bench = json.loads(Path(bench_path).read_text(encoding="utf-8"))
    old_f = bench["old"]["fixed_quality_drag"]
    new_f = bench["new"]["fixed_quality_drag"]
    old_r = bench["old"]["realtime_priority_drag"]
    new_r = bench["new"]["realtime_priority_drag"]
    fig, axes = plt.subplots(2, 2, figsize=(13, 8), dpi=130)
    fig.suptitle("Cloth Studio AI Pro v0.8.2 · 拖拽流畅度实证（Linux CPU，真实裙子 4645 顶点）",
                 fontsize=15, fontweight="bold")

    ax = axes[0][0]
    labels = ["逐包显示\n(旧)", "60Hz显示平滑\n(新)"]
    raw_updates = metrics["raw_update_fraction"] * 100
    sm_updates = metrics["smooth_update_fraction"] * 100
    bars = ax.bar(labels, [raw_updates, sm_updates], color=["#c96a7a", "#48a878"], width=0.55)
    ax.set_ylim(0, 110)
    ax.set_ylabel("拖动期间显示刷新占比 (%)")
    ax.set_title("60Hz 定时器实际刷新率\n（同一实时抓取包流）")
    for b, v in zip(bars, [raw_updates, sm_updates]):
        ax.text(b.get_x() + b.get_width() / 2, v + 2, f"{v:.1f}%", ha="center", fontsize=11)

    ax = axes[0][1]
    labels = ["逐包显示\n(旧)", "60Hz显示平滑\n(新)"]
    vals = [metrics["raw_centroid_jerk"], metrics["smooth_centroid_jerk"]]
    bars = ax.bar(labels, vals, color=["#c96a7a", "#48a878"], width=0.55)
    ax.set_ylabel("质心位移二阶差分 RMS (m/帧²)")
    ax.set_title(f"显示抖动（越低越顺滑）· 降低 {(1 - metrics['jerk_ratio']) * 100:.1f}%")
    for b, v in zip(bars, vals):
        ax.text(b.get_x() + b.get_width() / 2, v + max(vals) * 0.02, f"{v:.4f}", ha="center", fontsize=11)

    ax = axes[1][0]
    x = np.arange(2)
    w = 0.36
    ax.bar(x - w / 2, [old_f["drag_step_ms_median"], old_r["drag_step_ms_median"]],
           w, label="v0.8.1 旧引擎", color="#c96a7a")
    ax.bar(x + w / 2, [new_f["drag_step_ms_median"], new_r["drag_step_ms_median"]],
           w, label="v0.8.2 新引擎", color="#48a878")
    ax.axhline(16.7, color="#555", ls="--", lw=1, label="60 fps 预算 16.7ms")
    ax.set_xticks(x)
    ax.set_xticklabels(["固定全质量拖拽", "实时抓取拖拽"])
    ax.set_ylabel("单步耗时中位数 (ms)")
    ax.set_title("引擎单步耗时：边网格自碰撞优化（仍受 CPU 自碰撞限制）")
    ax.legend(fontsize=8)
    for i, v in enumerate([old_f["drag_step_ms_median"], new_f["drag_step_ms_median"]]):
        ax.text(i - w / 2, v + 0.7, f"{v:.2f}", ha="center", fontsize=9)
    for i, v in enumerate([old_r["drag_step_ms_median"], new_r["drag_step_ms_median"]]):
        ax.text(i + w / 2, v + 0.7, f"{v:.2f}", ha="center", fontsize=9)

    ax = axes[1][1]
    labels = ["旧引擎\n残余相交对", "新引擎\n残余相交对", "旧显示\n冻结帧占比", "新显示\n冻结帧占比"]
    vals = [old_f["drag_intersecting_pairs"], new_f["drag_intersecting_pairs"],
            metrics["raw_frozen_fraction"] * 100, metrics["smooth_frozen_fraction"] * 100]
    colors = ["#c96a7a", "#48a878", "#c96a7a", "#48a878"]
    ax.bar(labels, vals, color=colors, width=0.6)
    ax.set_title("穿模与卡顿：残余相交对 / 冻结帧占比")
    ax.set_ylabel("对数 / (%)")
    for i, v in enumerate(vals):
        ax.text(i, v + max(vals) * 0.02, f"{v:.0f}" if i < 2 else f"{v:.1f}%", ha="center", fontsize=9)
    fig.tight_layout(rect=[0, 0, 1, 0.95])
    fig.savefig(out_path)
    plt.close(fig)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", required=True)
    ap.add_argument("--bench-json", required=True)
    ap.add_argument("--out-dir", default=str(ROOT / "docs" / "evidence"))
    ap.add_argument("--render", action="store_true")
    args = ap.parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    engine = str(Path(args.engine).resolve())
    fixture = load_fixture()
    triangles = np.asarray(fixture["triangles"], dtype=np.int64).reshape(-1, 3)
    print("capturing live realtime grab stream...", flush=True)
    cap = capture(engine, fixture)
    print(f"observed {len(cap['packets'])} packets / {len(cap['tick_times'])} ticks", flush=True)
    smooth, supd = replay_smoother(cap)
    metrics = compute_metrics(cap, smooth, supd)
    print(json.dumps(metrics, ensure_ascii=False, indent=2), flush=True)
    (out_dir / "v082_display_capture.json").write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    make_chart(args.bench_json, metrics, out_dir / "v082_perf_compare.png")
    if not args.render:
        return 0
    W, H = 560, 660
    still_dir = Path(tempfile.mkdtemp(prefix="csp_v082_frames_"))
    smooth_jerk = metrics["smooth_centroid_jerk"]
    raw_jerk = metrics["raw_centroid_jerk"]
    n = len(cap["tick_times"])
    for i in range(n):
        raw_img = render_mesh(np.asarray(cap["tick_raw"][i], dtype=np.float64).reshape(-1, 3),
                              triangles, W, H)
        sm_img = render_mesh(np.asarray(smooth[i], dtype=np.float64).reshape(-1, 3),
                             triangles, W, H)
        phase = "抓取拖拽" if cap["tick_times"][i] <= DRAG_DURATION else "松手回落"
        footer = (f"t={cap['tick_times'][i]:.2f}s | {phase} | 已收引擎包 {cap['tick_packet_idx'][i]} | "
                  f"显示抖动 RMS：旧 {raw_jerk:.4f} / 新 {smooth_jerk:.4f} m/帧²")
        compose_panel(raw_img, sm_img,
                      "v0.8.1 旧：逐包跳变",
                      "v0.8.2 新：60Hz 平滑",
                      footer, str(still_dir / f"f_{i:03d}.png"), W, H)
        if i == 55:
            Image.open(still_dir / f"f_{i:03d}.png").save(out_dir / "v082_drag_smooth_still.png")
        if i % 12 == 0:
            print(f"rendered {i}/{n}", flush=True)
    mp4 = out_dir / "v082_drag_smooth_compare.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-loglevel", "error", "-framerate", "60",
        "-i", str(still_dir / "f_%03d.png"),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20", "-movflags", "+faststart", str(mp4)
    ], check=True)
    metrics["video"] = str(mp4)
    metrics["still"] = str(out_dir / "v082_drag_smooth_still.png")
    metrics["note"] = ("live cloth_engine 0.8.2 realtime grab captured on a simulated 60 Hz timer; "
                       "both panels render the same captured packet stream; software-rendered mesh "
                       "(OpenCV painter), not a Blender viewport recording")
    (out_dir / "v082_display_capture.json").write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    print("done", mp4, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
