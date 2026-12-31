#!/usr/bin/env bash
# Build cloth_engine for Linux x64 and stage it into the Blender add-on bundle.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

cmake -S engine -B engine/build-linux -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build engine/build-linux
./engine/build-linux/bin/cloth_engine --version
./engine/build-linux/bin/cloth_engine --self-test

mkdir -p blender_addon/bin/linux-x64
cp engine/build-linux/bin/cloth_engine blender_addon/bin/linux-x64/cloth_engine
chmod +x blender_addon/bin/linux-x64/cloth_engine
echo "Linux engine built and staged: blender_addon/bin/linux-x64/cloth_engine"
