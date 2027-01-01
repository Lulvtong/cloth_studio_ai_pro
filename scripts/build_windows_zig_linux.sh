#!/usr/bin/env bash
# Cross-compile Windows x64 cloth_engine.exe from Linux using the Zig toolchain
# (no system mingw-w64 or Windows SDK required). This is the reproducible path
# used for v0.6.3+ through v0.8.0 release zips.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

OUT_DIR="engine/build-windows-zig/bin"
OUT="$OUT_DIR/cloth_engine.exe"
mkdir -p "$OUT_DIR" blender_addon/bin/windows-x64

# Keep Zig's cache off the FUSE-backed default cache dir when needed.
ZIG_CACHE_ROOT="${CSP_ZIG_CACHE_DIR:-${TMPDIR:-/tmp}/csp_zig_cache}"
mkdir -p "$ZIG_CACHE_ROOT"
export ZIG_GLOBAL_CACHE_DIR="$ZIG_CACHE_ROOT"
export ZIG_LOCAL_CACHE_DIR="$ZIG_CACHE_ROOT"

SOURCES=(
  engine/core/src/json.cpp
  engine/core/src/protocol.cpp
  engine/core/src/memory_info.cpp
  engine/physics/src/solver.cpp
  engine/cache/src/cache.cpp
  engine/gpu_cuda/src/gpu.cpp
  engine/gpu_opencl/src/opencl_accel.cpp
  engine/gpu_test/src/float_test_gpu.cpp
  engine/garment/src/garment.cpp
  engine/garment/src/dxf_spike.cpp
  engine/ipc/src/transport_common.cpp
  engine/ipc/src/transport_win.cpp
  engine/ipc/src/server.cpp
  engine/apps/cloth_engine/main.cpp
)
INCLUDES=(
  -Iengine/core/include
  -Iengine/physics/include
  -Iengine/ipc/include
  -Iengine/cache/include
  -Iengine/gpu/include
  -Iengine/gpu_cuda/include
  -Iengine/gpu_opencl/include
  -Iengine/gpu_test/include
  -Iengine/garment/include
)

python3 -m ziglang c++ \
  -target x86_64-windows-gnu \
  -static -O2 -std=c++20 \
  -Wall -Wextra -Wpedantic -fno-math-errno \
  -DNOMINMAX -DUNICODE -D_UNICODE '-DCSP_BUILD_GIT="0.9.5-zig"' \
  "${INCLUDES[@]}" "${SOURCES[@]}" \
  -o "$OUT"

if [ ! -f "$OUT" ]; then
  echo "cross-built exe not found: $OUT" >&2
  exit 1
fi
ls -lh "$OUT"
file "$OUT" || true
cp "$OUT" blender_addon/bin/windows-x64/cloth_engine.exe
echo "Windows cross-build staged: blender_addon/bin/windows-x64/cloth_engine.exe"
