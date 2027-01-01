"""Render side-by-side visual evidence for v0.8.1 from real engine positions.

This is a software-rendered visualization of the actual engine output (not a
Blender UI screen recording): both engines run the same deterministic paused
real-dress drag (seed 463, 45 frames, q0/4 substeps) and the resulting sorted
triangle meshes are drawn with OpenCV's painter algorithm.

Outputs (to --out-dir):
  v081_old_vs_new_end.png   still at end of drag (side by side)
  v081_old_vs_new_release.png still 5 frames after release
  v081_drag_compare.mp4     side-by-side frame sequence during drag/release
  v081_visual_metrics.json  frame counts + final non-adjacent intersection pairs
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import tempfile
import time
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
for p in (str(ROOT / "blender_addon"), str(ROOT / "blender_addon" / "tests")):
    if p not in sys.path:
        sys.path.insert(0, p)
from bridge import EngineClient  # noqa: E402
from test_properties_v081 import load_fixture, nonadjacent_intersections  # noqa: E402


def get_frame(c: EngineClient, target: int, timeout: float = 5.0):
    deadline = time.time() + timeout
    pkt = c.latest_frame()
    while time.time() < deadline:
        if pkt is not None and pkt.frame_index >= target:
            return pkt
        time.sleep(0.002)
        pkt = c.latest_frame()
    raise RuntimeError(f"frame {target} not reached")


def capture_drag(engine: str, fixture: dict) -> dict:
    cfg = dict(fixture["config"])
    cfg["realtime_priority"] = False
    cfg["substeps"] = 4
    cfg["output"] = dict(cfg["output"])
    warm, steps, release_steps = 20, 45, 5
    seed = 463
    frames, phases, frame_indices = [], [], []
    with tempfile.TemporaryDirectory(prefix="csp_vis_") as tmp:
        c = EngineClient(engine, log_dir=tmp, backend="cpu", blender_version="5.2.6")
        c.launch(timeout=20.0)
        try:
            c.create_scene("scene", fixture["positions"], fixture["triangles"], pins=fixture["pins"],
                           collision_objects=fixture["collisions"], shears=fixture["shears"], seams=fixture["seams"])
            c.set_simulation("scene", cfg)
            c.step(warm)
            pkt = get_frame(c, warm)
            P = np.asarray(pkt.positions, dtype=np.float32).reshape(-1, 3)
            frames.append(P.copy()); phases.append("start"); frame_indices.append(pkt.frame_index)
            cp = P[seed].copy()
            dist = np.linalg.norm(P - cp, axis=1)
            inds = [int(i) for i in np.where(dist <= 0.08)[0][:128]]
            if seed not in inds:
                inds = [seed]
            offsets = [float(v) for idx in inds for v in (P[idx] - cp)]
            for s in range(steps):
                t = (s + 1) / steps
                target = [float(cp[0] + 0.25 * t), float(cp[1] + 2.2 * t), float(cp[2] + 0.1 * t)]
                c.grab(inds, target, offsets)
                c.step(1)
                pkt = get_frame(c, warm + s + 1)
                frames.append(np.asarray(pkt.positions, dtype=np.float32).reshape(-1, 3).copy())
                phases.append("drag"); frame_indices.append(pkt.frame_index)
            drag_final = np.asarray(pkt.positions, dtype=np.float32).reshape(-1, 3).copy()
            drag_hits = nonadjacent_intersections(drag_final, fixture["triangles"])
            c.release_grab()
            for k in range(release_steps):
                c.step(1)
                pkt = get_frame(c, warm + steps + k + 1)
                frames.append(np.asarray(pkt.positions, dtype=np.float32).reshape(-1, 3).copy())
                phases.append("release"); frame_indices.append(pkt.frame_index)
            release_hits = nonadjacent_intersections(frames[-1], fixture["triangles"])
            return {
                "frames": np.stack(frames), "phases": phases, "frame_indices": frame_indices,
                "drag_pairs": len(drag_hits), "release_pairs": len(release_hits),
                "drag_pair_list": drag_hits, "release_pair_list": release_hits,
                "drag_pairs_sample": drag_hits[:8],
            }
        finally:
            c.close(graceful=True)


def camera_basis(eye, target, up=(0.0, 1.0, 0.0)):
    eye = np.asarray(eye, dtype=np.float64)
    target = np.asarray(target, dtype=np.float64)
    up = np.asarray(up, dtype=np.float64)
    fwd = target - eye
    fwd /= np.linalg.norm(fwd)
    right = np.cross(fwd, up)
    right /= np.linalg.norm(right)
    cam_up = np.cross(right, fwd)
    return eye, fwd, right, cam_up


def make_projection(P: np.ndarray, triangles: np.ndarray, width: int, height: int):
    eye, fwd, right, cam_up = camera_basis((2.9, 4.4, 5.2), (0.0, 3.55, -1.0))
    rel = P.astype(np.float64) - eye
    x = rel @ right
    y = rel @ cam_up
    depth = rel @ fwd
    # fit x/y to canvas preserving aspect
    xmin, xmax = -3.35, 3.35
    ymin, ymax = -3.75, 3.55
    scale = min(width / (xmax - xmin), height / (ymax - ymin))
    sx = (x - (xmin + xmax) / 2.0) * scale + width / 2.0
    sy = height / 2.0 - (y - (ymin + ymax) / 2.0) * scale
    return np.stack([sx, sy], axis=1), depth


def render_mesh(P: np.ndarray, triangles: np.ndarray, width: int, height: int,
                highlight_pairs=None) -> np.ndarray:
    # background: soft light studio gradient
    yy = np.linspace(0, 1, height, dtype=np.float32)[:, None]
    bg = np.zeros((height, width, 3), dtype=np.uint8)
    bg[..., 0] = (236 - 22 * yy).astype(np.uint8)
    bg[..., 1] = (238 - 18 * yy).astype(np.uint8)
    bg[..., 2] = (242 - 12 * yy).astype(np.uint8)
    img = bg.copy()
    uv, depth = make_projection(P, triangles, width, height)
    tri_uv = uv[triangles]
    tri_P = P[triangles].astype(np.float64)
    normals = np.cross(tri_P[:, 1] - tri_P[:, 0], tri_P[:, 2] - tri_P[:, 0])
    nlen = np.linalg.norm(normals, axis=1, keepdims=True)
    normals = normals / np.maximum(nlen, 1e-12)
    light = np.array([-0.35, 0.55, 0.75])
    light = light / np.linalg.norm(light)
    shade = 0.42 + 0.58 * np.abs(normals @ light)
    z = depth[triangles].mean(axis=1)
    order = np.argsort(z)[::-1]  # far to near (camera looks toward -z; larger depth = farther)
    # base cloth pink #f2b8c6 with shading
    base = np.array([198, 178, 244], dtype=np.float32)  # BGR approx pink
    for oi in order:
        poly = np.round(tri_uv[oi]).astype(np.int32)
        s = float(shade[oi])
        col = tuple(int(max(0, min(255, c * s))) for c in base)
        cv2.fillConvexPoly(img, poly, col, lineType=cv2.LINE_AA)
    if highlight_pairs:
        # Mark triangles involved in residual non-adjacent intersections.
        drawn = set()
        for ta, tb in highlight_pairs:
            for ti in (ta, tb):
                if ti in drawn:
                    continue
                drawn.add(ti)
                poly = np.round(tri_uv[ti]).astype(np.int32).reshape(-1, 1, 2)
                cv2.polylines(img, [poly], True, (30, 30, 235), 2, cv2.LINE_AA)
    return img


def font(size: int):
    candidates = [
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Medium.ttc",
        "/usr/share/fonts/truetype/arphic/uming.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for path in candidates:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def compose_panel(left: np.ndarray, right: np.ndarray, title_l: str, title_r: str,
                  footer: str, out_path: str, width_each: int = 760, height: int = 900):
    canvas = Image.new("RGB", (width_each * 2, height + 96 + 58), (250, 250, 252))
    canvas.paste(Image.fromarray(cv2.cvtColor(left, cv2.COLOR_BGR2RGB)), (0, 96))
    canvas.paste(Image.fromarray(cv2.cvtColor(right, cv2.COLOR_BGR2RGB)), (width_each, 96))
    d = ImageDraw.Draw(canvas)
    f_title = font(40)
    f_small = font(22)
    d.rectangle([0, 0, width_each * 2, 96], fill=(30, 34, 44))
    d.text((32, 22), title_l, font=f_title, fill=(255, 176, 190))
    d.text((width_each + 32, 22), title_r, font=f_title, fill=(148, 235, 190))
    d.rectangle([0, height + 96, width_each * 2, height + 96 + 58], fill=(244, 244, 248))
    d.text((24, height + 108), footer, font=f_small, fill=(40, 44, 54))
    d.line([(width_each, 0), (width_each, height + 96)], fill=(255, 255, 255), width=4)
    canvas.save(out_path)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--old-engine", required=True)
    ap.add_argument("--new-engine", required=True)
    ap.add_argument("--out-dir", default=str(ROOT / "docs" / "evidence"))
    args = ap.parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    fixture = load_fixture()
    triangles = np.asarray(fixture["triangles"], dtype=np.int64).reshape(-1, 3)
    print("capturing old...", flush=True)
    old = capture_drag(args.old_engine, fixture)
    print("capturing new...", flush=True)
    new = capture_drag(args.new_engine, fixture)
    n = min(len(old["frames"]), len(new["frames"]))
    W, H = 760, 900
    # end-of-drag still
    end_idx = 1 + 45 - 1  # last drag frame after 45 steps; frames[0] is start
    old_end_img = render_mesh(old["frames"][end_idx], triangles, W, H, old["drag_pair_list"])
    new_end_img = render_mesh(new["frames"][end_idx], triangles, W, H, new["drag_pair_list"])
    compose_panel(old_end_img, new_end_img,
                  "v0.8.0 旧版（拖动结束）", "v0.8.1 新版（拖动结束）",
                  f"真实裙子场景 · 同一种子 463 · 45 帧拖拽 · 全质量 q0/4 子步 | 红框 = 残余非邻接相交三角面 | "
                  f"旧版 {old['drag_pairs']} 对 → 新版 {new['drag_pairs']} 对",
                  str(out_dir / "v081_old_vs_new_end.png"), W, H)
    # release still
    rel_idx = 1 + 45 + 5 - 1
    old_rel_img = render_mesh(old["frames"][rel_idx], triangles, W, H, old["release_pair_list"])
    new_rel_img = render_mesh(new["frames"][rel_idx], triangles, W, H, new["release_pair_list"])
    compose_panel(old_rel_img, new_rel_img,
                  "v0.8.0 旧版（松手 5 帧后）", "v0.8.1 新版（松手 5 帧后）",
                  f"红框 = 松手 5 帧后残余非邻接相交三角面 | "
                  f"旧版 {old['release_pairs']} 对 → 新版 {new['release_pairs']} 对",
                  str(out_dir / "v081_old_vs_new_release.png"), W, H)
    # video: include 10 frames before/after? use all frames captured
    frames_dir = Path(tempfile.mkdtemp(prefix="csp_video_"))
    for i in range(n):
        phase = old["phases"][i]
        if phase == "drag":
            step_no = i
        elif phase == "start":
            step_no = 0
        else:
            step_no = 45 + (i - 46)
        hi_old = old["drag_pair_list"] if i == end_idx else (old["release_pair_list"] if phase == "release" else None)
        hi_new = new["drag_pair_list"] if i == end_idx else (new["release_pair_list"] if phase == "release" else None)
        lo = render_mesh(old["frames"][i], triangles, W, H, hi_old)
        ln = render_mesh(new["frames"][i], triangles, W, H, hi_new)
        phase_cn = {"start": "准备", "drag": "抓取拖拽", "release": "松手回落"}[phase]
        footer = f"帧 {i:02d}/{n-1} | 阶段：{phase_cn} | 拖动残余相交：旧 {old['drag_pairs']} 对 / 新 {new['drag_pairs']} 对 | 松手后：旧 {old['release_pairs']} 对 / 新 {new['release_pairs']} 对"
        compose_panel(lo, ln, "v0.8.0 旧版（修复前）", "v0.8.1 新版（修复后）",
                      footer, str(frames_dir / f"f_{i:03d}.png"), W, H)
        if i % 10 == 0:
            print(f"rendered {i}/{n}", flush=True)
    mp4 = out_dir / "v081_drag_compare.mp4"
    import subprocess
    subprocess.run([
        "ffmpeg", "-y", "-loglevel", "error", "-framerate", "12",
        "-i", str(frames_dir / "f_%03d.png"),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20", "-movflags", "+faststart", str(mp4)
    ], check=True)
    metrics = {
        "scene": "dress_hanging_scene.json.gz (real user dress, 4645 verts / 8548 tris)",
        "mode": "deterministic paused manual steps q0/4 substeps, seed 463, 45 drag frames + 5 release frames",
        "old": {"drag_pairs": old["drag_pairs"], "release_pairs": old["release_pairs"],
                "drag_pairs_sample": old["drag_pairs_sample"]},
        "new": {"drag_pairs": new["drag_pairs"], "release_pairs": new["release_pairs"],
                "drag_pairs_sample": new["drag_pairs_sample"]},
        "frames": n, "video": str(mp4), "note": "software-rendered from engine vertex positions (OpenCV painter); not a Blender viewport capture",
    }
    (out_dir / "v081_visual_metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
