#!/usr/bin/env bash
# Cross-compile Windows x64 cloth_engine.exe from Linux with mingw-w64 (optional CI path).
# The primary Windows build remains scripts/build_windows.ps1 with MSVC + optional CUDA.
# When system mingw-w64 is unavailable, use scripts/build_windows_zig_linux.sh instead.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

cmake -S engine -B engine/build-windows-mingw -G Ninja \
  -DCMAKE_TOOLCHAIN_FILE="$ROOT/engine/cmake/mingw-w64-toolchain.cmake" \
  -DCMAKE_BUILD_TYPE=Release
cmake --build engine/build-windows-mingw

EXE="engine/build-windows-mingw/bin/cloth_engine.exe"
if [ ! -f "$EXE" ]; then
  echo "cross-built exe not found: $EXE" >&2
  exit 1
fi
ls -lh "$EXE"
file "$EXE" || true

mkdir -p blender_addon/bin/windows-x64
cp "$EXE" blender_addon/bin/windows-x64/cloth_engine.exe
echo "Windows cross-build staged: blender_addon/bin/windows-x64/cloth_engine.exe"
