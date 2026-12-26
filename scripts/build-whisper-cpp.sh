#!/usr/bin/env bash
# Build whisper.cpp (whisper-server) for gfx1030 / ROCm 10.2 in place (~/whisper.cpp/build).
# llama-swap runs build/bin/whisper-server directly.
# usage: scripts/build-whisper-cpp.sh [git-ref]      (default: the tested build of 2026-11-23, v1.9.6)
set -euo pipefail
REF=${1:-96ec4d9823e9d0211944172da35f9f29134af990}
SRC=$HOME/whisper.cpp
ROCM=/opt/rocm/core-10.2
[ -d "$SRC" ] || git clone https://github.com/ggml-org/whisper.cpp "$SRC"
cd "$SRC" && git fetch --tags origin && git checkout --detach "$REF"
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release \
  -DGGML_HIP=ON -DGPU_TARGETS=gfx1030 -DGGML_HIP_NO_VMM=ON -DGGML_HIP_GRAPHS=ON \
  -DCMAKE_HIP_COMPILER=$ROCM/llvm/bin/clang -DCMAKE_PREFIX_PATH=$ROCM \
  -DGGML_NATIVE=ON -DBUILD_SHARED_LIBS=ON
cmake --build build -j"$(nproc)"
[ -f models/ggml-large-v3.bin ] || ./models/download-ggml-model.sh large-v3
echo '64d182b440b98d5203c4f9bd541544d84c605196c4f7b845dfa11fb23594d1e2  models/ggml-large-v3.bin' | sha256sum -c -
