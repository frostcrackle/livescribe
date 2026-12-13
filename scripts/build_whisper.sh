#!/usr/bin/env bash
# Build whisper-server with the Vulkan backend, without installing system packages.
# Vulkan and SPIR-V headers are vendored under .build/.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BUILD="$ROOT/.build"
JOBS="${JOBS:-$(nproc)}"
mkdir -p "$BUILD"
cd "$BUILD"

[ -d whisper.cpp ] || git clone --depth 1 https://github.com/ggml-org/whisper.cpp
[ -d Vulkan-Headers ] || git clone --depth 1 https://github.com/KhronosGroup/Vulkan-Headers
[ -d SPIRV-Headers ] || git clone --depth 1 https://github.com/KhronosGroup/SPIRV-Headers

if [ ! -f "$BUILD/spirv-prefix/share/cmake/SPIRV-Headers/SPIRV-HeadersConfig.cmake" ]; then
  cmake -S SPIRV-Headers -B SPIRV-Headers/build \
    -DCMAKE_INSTALL_PREFIX="$BUILD/spirv-prefix" \
    -DSPIRV_HEADERS_SKIP_EXAMPLES=ON
  cmake --install SPIRV-Headers/build
fi

cd whisper.cpp
cmake -B build \
  -DGGML_VULKAN=ON \
  -DWHISPER_BUILD_EXAMPLES=ON \
  -DWHISPER_BUILD_SERVER=ON \
  -DWHISPER_BUILD_TESTS=OFF \
  -DWHISPER_BUILD_IS_DEV=OFF \
  -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_PREFIX_PATH="$BUILD/spirv-prefix" \
  -DVulkan_INCLUDE_DIR="$BUILD/Vulkan-Headers/include" \
  -DVulkan_LIBRARY=/usr/lib/libvulkan.so
cmake --build build -j"$JOBS" --target whisper-server

echo
echo "built: $BUILD/whisper.cpp/build/bin/whisper-server"
