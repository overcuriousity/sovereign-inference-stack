#!/usr/bin/env bash
# Build stable-diffusion.cpp (sd-server, sd-cli) for gfx1030 / ROCm 10.2.
# usage: scripts/build-sd-cpp.sh [git-ref]      (default: the tested build of 2026-12-24; origin/master for the newest)
set -euo pipefail
REF=${1:-43c763e8e1ea88b6fa50a0fa32d420c58ae027ff}
SRC=$HOME/llama-tools/stable-diffusion.cpp
ROCM=/opt/rocm/core-10.2
[ -d "$SRC" ] || git clone https://github.com/leejet/stable-diffusion.cpp "$SRC"
cd "$SRC" && git fetch origin && git checkout --detach "$REF"
# the build fails with "ggml has no CMakeLists.txt" unless the submodules are present
git submodule update --init --recursive ggml thirdparty/libwebp thirdparty/libwebm
REV=$(git rev-parse --short HEAD)
cmake -S . -B build-hip -DCMAKE_BUILD_TYPE=Release \
  -DSD_HIPBLAS=ON -DGPU_TARGETS=gfx1030 \
  -DCMAKE_HIP_COMPILER=$ROCM/llvm/bin/clang -DCMAKE_PREFIX_PATH=$ROCM \
  -DGGML_HIP_NO_VMM=ON
cmake --build build-hip -j"$(nproc)"
PREFIX=$HOME/.local/opt/sd.cpp-$REV
mkdir -p "$PREFIX/bin"
cp build-hip/bin/sd-server build-hip/bin/sd-cli "$PREFIX/bin/"
# unlike llama.cpp, the binaries get no RUNPATH to ROCm ("libhipblas.so.3: cannot open shared object file")
for f in "$PREFIX"/bin/*; do patchelf --set-rpath $ROCM/lib "$f"; done
mkdir -p "$HOME/.local/bin"
ln -sfn "$PREFIX/bin/sd-server" "$HOME/.local/bin/sd-server"
ln -sfn "$PREFIX/bin/sd-cli" "$HOME/.local/bin/sd-cli"
ldd "$PREFIX/bin/sd-server" | grep 'not found' && exit 1 || echo "sd.cpp $REV installed to $PREFIX"
