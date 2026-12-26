#!/usr/bin/env bash
# Build llama.cpp for the RX 6800 XT (gfx1030) with ROCm 10.2 and install it into a versioned prefix.
# Tested build: b13573 (commit 7a4bee930, 2026-12-21).
# usage: scripts/build-llama-cpp.sh [git-ref]      (default: the production build; origin/master for the newest)
set -euo pipefail
REF=${1:-7a4bee930df5bf4dac5b7370196a4ce458fef5de}
SRC=$HOME/llama-tools/llama.cpp
ROCM=/opt/rocm/core-10.2
[ -d "$SRC" ] || git clone https://github.com/ggml-org/llama.cpp "$SRC"
cd "$SRC" && git fetch --tags origin && git checkout --detach "$REF"
TAG=$(git describe --tags --always)                 # e.g. b13572-1-g7a4bee930: there is no tag b13573
PREFIX=$HOME/.local/opt/llama.cpp-$TAG

# GGML_HIP_NO_VMM      : RDNA2 + ROCm has no usable VMM; avoids the VMM pool path
# GGML_HIP_GRAPHS      : HIP graphs for the decode loop
# GGML_CUDA_FA_ALL_QUANTS: flash-attention kernels for every KV quant combination (q8_0 KV everywhere)
# CMAKE_INSTALL_RPATH   : llama.cpp sets none, so the installed programs would not find their own libraries and ROCm
# GGML_NATIVE          : AVX2/FMA/F16C tuned CPU backend for the Ryzen 7 5700X (no AVX-512)
cmake -S . -B build-rocm10 \
  -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_HIP_COMPILER=$ROCM/llvm/bin/clang \
  -DCMAKE_PREFIX_PATH=$ROCM \
  -DGGML_HIP=ON -DGPU_TARGETS=gfx1030 \
  -DGGML_HIP_NO_VMM=ON -DGGML_HIP_GRAPHS=ON \
  -DGGML_CUDA_FA_ALL_QUANTS=ON \
  -DGGML_NATIVE=ON \
  -DBUILD_SHARED_LIBS=ON \
  -DCMAKE_BUILD_WITH_INSTALL_RPATH=ON -DCMAKE_INSTALL_RPATH='$ORIGIN/../lib;'$ROCM/lib \
  -DCMAKE_INSTALL_PREFIX="$PREFIX"
cmake --build build-rocm10 -j"$(nproc)"
cmake --install build-rocm10
# cmake --install misses this library in b1357x; llama-server fails with "libllama-server-impl.so => not found"
cp -a build-rocm10/bin/libllama-server-impl.so* "$PREFIX/lib/" 2>/dev/null || true

# switch the ~/.local/bin/llama-* symlinks (llama-swap's PATH starts with ~/.local/bin)
mkdir -p "$HOME/.local/bin"
for b in "$PREFIX"/bin/llama-*; do ln -sfn "$b" "$HOME/.local/bin/$(basename "$b")"; done
# prompt cache files of the old version must not be loaded by the new one; the unload makes the old process write its last ones first
for m in qwen4-35b-a3b qwen4-35b-a3b-fast qwen4-35b-a3b-512k; do curl -s -m 90 -X POST localhost:8080/api/models/unload/$m || true; done
find "$HOME/llama-cache" -type f -name '*.cache' -delete 2>/dev/null || true
"$HOME/.local/bin/llama-server" --version
"$HOME/.local/bin/llama-server" --list-devices
echo "Installed $TAG to $PREFIX. Roll back by re-pointing the symlinks to an older ~/.local/opt/llama.cpp-*, then empty the prompt cache (docs/BUILD.md)."
