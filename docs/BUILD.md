# Runtimes and builds

The scripts build the revisions below unless another one is given as an argument. Tested with gcc 13.3, cmake 3.28.3, Go 1.27.3, Node 22.

All GPU runtimes are built from source against ROCm 10.2 for **gfx1030 only**. Single-target builds compile faster and produce smaller binaries.

| Runtime | Tested revision | Build dir | Installed to | Script |
|---|---|---|---|---|
| llama.cpp | build 13573 (`7a4bee930`, 2026-12-21; there is no tag b13573, and its folder is named `llama.cpp-b13572`) | `~/llama-tools/llama.cpp/build-rocm10` | `~/.local/opt/llama.cpp-<tag>`, symlinked as `~/.local/bin/llama-*` | `scripts/build-llama-cpp.sh` |
| stable-diffusion.cpp | `43c763e` (2026-12-24) | `~/llama-tools/stable-diffusion.cpp/build-hip` | `~/.local/opt/sd.cpp-<rev>`, symlinked as `~/.local/bin/sd-server` | `scripts/build-sd-cpp.sh` |
| whisper.cpp | `96ec4d98` (2026-11-23) | `~/whisper.cpp/build` | used in place | `scripts/build-whisper-cpp.sh` |
| llama-swap (fork) | `v285-60-g768a62` of github.com/overcuriousity/llama-swap | `~/llama-swap/llama-swap` | `/usr/local/bin/llama-swap` | `scripts/build-llama-swap.sh` |

## llama.cpp CMake flags

```
-DCMAKE_BUILD_TYPE=Release
-DGGML_HIP=ON -DGPU_TARGETS=gfx1030
-DCMAKE_HIP_COMPILER=/opt/rocm/core-10.2/llvm/bin/clang
-DGGML_HIP_NO_VMM=ON            # no VMM on RDNA2/ROCm: use the legacy pool
-DGGML_HIP_GRAPHS=ON            # HIP graphs for the decode loop
-DGGML_CUDA_FA_ALL_QUANTS=ON    # FA kernels for all K/V quant pairs (q8_0 KV is used everywhere)
-DGGML_NATIVE=ON                # AVX2/FMA/F16C for the Ryzen 7 5700X; CPU repack for Q4_0 (LFM3 QAD)
-DBUILD_SHARED_LIBS=ON
-DCMAKE_BUILD_WITH_INSTALL_RPATH=ON
-DCMAKE_INSTALL_RPATH='$ORIGIN/../lib;/opt/rocm/core-10.2/lib'   # without it the installed programs don't find their libraries
```

Notes on installing:

- **Missing library.** `cmake --install` in b1357x does not install `libllama-server-impl.so`, and llama-server then fails with `libllama-server-impl.so => not found`. The build script copies it in by hand.
- **Rollback.** Each version gets its own prefix. To roll back, re-point the `~/.local/bin/llama-*` symlinks to an older prefix, then empty the prompt cache (next point).
- **Empty the prompt cache at every version change, up or down.** The files in `~/llama-cache` carry no llama-server version, so a new build would load old ones. The build script does this; after a rollback, or any other way of changing the version, do it by hand:

      for m in qwen4-35b-a3b qwen4-35b-a3b-fast qwen4-35b-a3b-512k; do curl -X POST localhost:8080/api/models/unload/$m; done
      find ~/llama-cache -name '*.cache' -delete

### Features this config relies on (b13572+)

- **Qwen4 architecture:** `--ple <ngram.gguf>` for the n-gram/PLE table, read lazily from SSD.
- **MoE expert cache:** `-cmoe` puts all experts in RAM, then `--moe-cache-mib N` caches the hot ones in VRAM, or `--moe-cache-fit` sizes the cache from free VRAM.
- **Speculative decoding:** `--spec-type draft-mtp --spec-draft-n-max 3`, using Qwen4's built-in MTP head.
- **Reasoning effort:** the `reasoning_effort` request field (`off|low|high|xhigh`).
- **Decision endpoint:** `/v1/systemone` with decision models.
- **Audio:** `/v1/audio/transcriptions` for encoder-decoder STT (Cohere Transcribe) and `/v1/audio/speech` for ZONOS3.
- **Embeddings:** multimodal input to `/v1/embeddings` as `{"content":[{"type":"image_url",...}]}`.
- **Device pinning:** `-dev ROCm0` (see `--list-devices`).

## stable-diffusion.cpp

- **Flags:** `-DSD_HIPBLAS=ON -DGPU_TARGETS=gfx1030 -DCMAKE_HIP_COMPILER=…/llvm/bin/clang`.
- **Submodules:** the `ggml`, `thirdparty/libwebp` and `thirdparty/libwebm` submodules must be initialised. Otherwise configure fails with "ggml has no CMakeLists.txt".
- **RUNPATH:** the binaries come without a RUNPATH to ROCm (`libhipblas.so.3: cannot open shared object file`). The fix is `patchelf --set-rpath /opt/rocm/core-10.2/lib` on `sd-server` and `sd-cli`.
- **Rollback:** older versions stay in `~/.local/opt`; re-point the `~/.local/bin/sd-server` and `sd-cli` symlinks. The next image request uses it, no llama-swap reload needed.
- **Server flags used:**
  - No `--max-vram` cap: image models get the whole GPU (see DECISIONS).
  - `--cors-origins http://gpu.example.com:8080,https://gpu.example.com:8080` lets the llama-swap web UI call it (see FINDINGS).

## whisper.cpp

The same HIP flags as llama.cpp. The model is `models/ggml-large-v3.bin`, and llama-swap proxies to `whisper-server` on the fixed port 9233 with `--request-path /v1/audio/transcriptions --inference-path ""`.
