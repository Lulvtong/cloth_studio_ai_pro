#!/usr/bin/env python3
"""Package the Blender extension zip per platform (Windows x64 primary, Linux x64 dev/CI).

Usage:
  python scripts/package_addon.py [--out dist] [--version 0.11.0]
Outputs:
  dist/ClothStudioAIPro_<version>_windows-x64.zip
  dist/ClothStudioAIPro_<version>_linux-x64.zip
"""
from __future__ import annotations

import argparse
import re
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "blender_addon"
DOC = ROOT / "docs" / "使用说明.md"
LICENSE = ROOT / "LICENSE"

FILES_ROOT = ["__init__.py", "properties.py", "runtime.py", "errors.py", "redraw_throttle.py", "display_smoothing.py"]
DIRS = ["bridge", "cache", "operators", "panels", "ui"]
SKIP_NAMES = {"__pycache__", "tests"}
SKIP_SUFFIXES = {".pyc", ".pyo"}


def copy_tree(src: Path, dst: Path) -> None:
    for item in src.rglob("*"):
        rel = item.relative_to(src)
        if any(part in SKIP_NAMES for part in rel.parts):
            continue
        if item.suffix in SKIP_SUFFIXES:
            continue
        target = dst / rel
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)


def build_platform(platform: str, out_dir: Path, version: str) -> Path:
    exe_name = "cloth_engine.exe" if platform == "windows-x64" else "cloth_engine"
    exe_src = ADDON / "bin" / platform / exe_name
    if not exe_src.is_file():
        raise FileNotFoundError(f"missing engine binary for {platform}: {exe_src} (build it first)")

    with tempfile.TemporaryDirectory(prefix="csp_pkg_") as td:
        stage = Path(td)
        for name in FILES_ROOT:
            shutil.copy2(ADDON / name, stage / name)
        for d in DIRS:
            copy_tree(ADDON / d, stage / d)
        manifest = (ADDON / "blender_manifest.toml").read_text(encoding="utf-8")
        manifest = re.sub(r'^version\s*=\s*".*?"', f'version = "{version}"', manifest, flags=re.M)
        manifest = re.sub(r'^platforms\s*=\s*\[.*?\]', f'platforms = ["{platform}"]', manifest, flags=re.M | re.S)
        (stage / "blender_manifest.toml").write_text(manifest, encoding="utf-8")
        bin_dst = stage / "bin" / platform / exe_name
        bin_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(exe_src, bin_dst)
        if platform != "windows-x64":
            bin_dst.chmod(0o755)
        if DOC.is_file():
            shutil.copy2(DOC, stage / "使用说明.md")
        if LICENSE.is_file():
            shutil.copy2(LICENSE, stage / "LICENSE")
        # Optional short readme
        readme = ROOT / "docs" / "使用说明.md"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"ClothStudioAIPro_{version}_{platform}.zip"
        with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            for p in sorted(stage.rglob("*")):
                if p.is_file():
                    arc = p.relative_to(stage).as_posix()
                    zi = zipfile.ZipInfo.from_file(p, arc)
                    zi.compress_type = zipfile.ZIP_DEFLATED
                    if arc == f"bin/{platform}/{exe_name}" and platform != "windows-x64":
                        zi.external_attr = (0o100755 & 0xFFFF) << 16
                    with open(p, "rb") as fh:
                        zf.writestr(zi, fh.read())
        return out_path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "dist"))
    ap.add_argument("--version", default="0.11.0")
    ap.add_argument("--platform", choices=["windows-x64", "linux-x64", "all"], default="all")
    args = ap.parse_args()
    out_dir = Path(args.out)
    platforms = ["windows-x64", "linux-x64"] if args.platform == "all" else [args.platform]
    built = []
    for plat in platforms:
        try:
            p = build_platform(plat, out_dir, args.version)
            built.append(p)
            print(f"[OK] {p} ({p.stat().st_size/1024/1024:.2f} MB)")
        except FileNotFoundError as exc:
            print(f"[SKIP] {plat}: {exc}", file=sys.stderr)
    if not built:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
