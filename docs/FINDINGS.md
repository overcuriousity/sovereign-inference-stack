# Findings: problems, causes and fixes

Problems met while building this setup, how each was diagnosed, and what fixed it. Only the ones you may meet as well.

## 1. GPU processes hang for 2 minutes; GPU at 90% busy and 45 W while idle

- **Symptom.** Occasional requests to a small GPU model (embedder, reranker, decision model) hung until llama-swap's 120 s `requestTimeout` killed the process. One hang resolved after 70 s, exactly when llama-swap evicted the main model.
- **Hypotheses ruled out, by measurement:**
  - **GFXOFF wake-up:** 4 minutes idle, then 2 rounds × 4 models all answered in 9–450 ms.
  - **Lost interrupts in the VM:** the hangs followed process scheduling, not idleness.
  - **Fresh process start followed by a delay:** 5 clean cold starts.
  - **The CPU-only KFD processes:** unloading one changed nothing.
  - **MoE-cache userptr evictions:** total `evicted_ms` per process was only 8–29 ms.
- **Reproduction.** With 4 GPU processes resident, a request to the oldest process hangs, deterministically. During the hang the GPU sits at 89–91% busy, 2440 MHz and 45 W, while the other processes answer normally. Unloading any one GPU process releases the stuck request instantly.
- **Cause.** KFD had only 8 hardware compute queue slots (`num_cp_queues 8`), because amdgpu keeps 8 of gfx1030's 16 for kernel compute rings (`num_kcq`, default 8). Every llama.cpp process holds 2 compute queues (HIP 1 + ROCr 1), so 4 processes used all 8 and the HW scheduler starved one of them.
- **Fix.** `options amdgpu num_kcq=2` gives KFD 14 queues (`etc/modprobe.d/amdgpu-kcq.conf`, in the initramfs, needs a reboot). Afterwards 3/3 starvation rounds pass, and the GPU drops back to 0% and 5 W within 2 s. The llama-swap pool now allows `gpu: 6`.
- **Lesson.** Load tests with 4 processes passed; serving was already broken.

## 2. First preloaded model ran on the CPU after a reboot

- **Symptom.** After a reboot, embeddinggemma answered in 31 ms instead of 8 ms, with 16 MiB VRAM in use. Its log said `ggml_cuda_init: failed to initialize ROCm: no ROCm-capable device is detected`, followed by `no usable GPU found, --gpu-layers option will be ignored`.
- **Cause.** llama-swap started 2 s after boot, before amdgpu/KFD had finished initialising. llama.cpp silently falls back to the CPU.
- **Fix.**
  - `wait-gpu.conf`: an `ExecStartPre` waits up to 60 s for `/dev/kfd` and a KFD node with SIMDs.
  - `-dev ROCm0` on every GPU model, so a missing GPU fails the start instead of degrading silently.

## 3. Image generation from the llama-swap web UI: HTTP 403

- **Symptom.** A browser request from `http://gpu.example.com:8080/ui/` returned 403 after 775 ms, while scripted requests worked.
- **Cause.** sd-server's DNS-rebinding guard (`server_access.cpp`) rejects requests whose `Origin` is not its own listen address (127.0.0.1). Behind llama-swap, browser requests carry the proxy's origin.
- **Fix.** `--cors-origins http://gpu.example.com:8080,https://gpu.example.com:8080` on both image models.

## 4. Image editing failed; VRAM-capped image models thrashed RAM

**Edits returned 500.** A client's `/v1/images/edits` to `qwen-image-2.1-turbo` failed with "Qwen Image 2.1: missing
reference image slots". At load, sd-server had logged "no vision weights detected, vision disabled": Qwen-Image 2.1
needs the Qwen3-VL vision tower to read the input image. **Fix:** `--llm_vision mmproj-Qwen3VL-8B-Instruct-F16.gguf`
(from `Qwen/Qwen3-VL-8B-Instruct-GGUF`). Verified: a red circle comes back as a clean blue circle, both with a single
`image` field and with `image[]`.

**Z-Image cannot edit.** An edit request crashes its sd-server: `GGML_ASSERT(txt->ne[1] + img->ne[1] == pe->ne[3])` in
`src/model/diffusion/z_image.hpp:867`, which the client sees as HTTP 502 after ~8 s. `gpt-image-1` (the OpenAI id that
clients use for edits) was moved to Qwen-Image. llama-swap's `capabilities` block is metadata only and does not reject
the request.

**Memory reservations were wrong by 2×.** With `--max-vram 3.5` an sd-server keeps every weight that is not in VRAM in
its *own* RAM. Qwen-Image measured 14.4 GB RSS (anonymous) against a 7.2 GB reservation, so the router saw room that
did not exist, and the kernel swapped out idle services instead (swap 97% full). One edit
then took **886 s**. `--mmap` turned the weights into page cache (own RAM 1 GB), but on the 32 GB VM the kernel kept
dropping and re-reading them, so generation stalled for minutes instead. Resolution: the VM got 64 GiB, and both image
models now run on the whole GPU (no cap): Qwen-Image 27 s per image, 40 s per edit, 8.5 GB own RAM; Z-Image 22 s,
3.6 GB. Lesson: measure `RssAnon` of a process *under load* before setting `capacities.ram`.

**`--moe-cache-fit` overshoots its reservation.** The 512K variant sizes its expert cache to the VRAM that is free when
it starts and used 15,448 MiB against a 15,000 MiB reservation. Its reservation is now the whole pool.

## 5. 512K-context variant: `CUBLAS_STATUS_ALLOC_FAILED`

- **Cause.** At 512K, the q8 KV cache (6.9 GB) and the compute buffers (3.1 GB at ub 1024) leave little room. A fixed `--moe-cache-mib 2500` plus ub 2048 overflowed on the first long prompt.
- **Fix.** `--moe-cache-fit`, which sizes the expert cache from free VRAM minus a 1 GiB margin and chose 3,340 MiB on an empty GPU, plus `-b/-ub 1024`. Validated: needle at 148K and 400K tokens, peak 15.65 GB.

## 6. Shared-mode OOM with a tight fit margin

- **Symptom.** `-fitt 256` with ubatch 8192 crashed with a ROCm OOM during an 18.7K-token prefill while 3 other GPU processes were resident.
- **Fix.** The default margin (1024 MiB), `-ub 2048`, and in production an explicit `--moe-cache-mib`, so the footprint is deterministic and the capacity router's `vram` numbers stay true.

## 7. Cohere Transcribe rejects audio longer than ~30 s

- **Error.** `400: this encoder-decoder model takes a single media chunk, the audio may be too long`.
- **Cause.** A llama-server limitation (TODO: one task per media chunk).
- **Handling.** `whisper-1` (whisper.cpp large-v3) stays the default STT and handles long audio (62 s in 4.6 s). Cohere is documented as for short clips and dictation.

## 8. Speculative decoding only helps when all experts are on the GPU

MTP on the IQ2_S model, fully on the GPU, raised decode from 66 to 93 tok/s. MTP combined with the MoE cache (experts in RAM) collapsed to ~11 tok/s, because verification batches touch many experts that aren't cached. So only the `-fast` variant uses MTP.

## 9. Embedding file compatibility

- **The issue.** The gaianet `embeddinggemma-300m` Q4_K_M GGUF lacks the dense 768→3072→768 projection that the official sentence-transformers model has, so its vectors differ from the reference conversion.
- **What to do.** Stores built with one file need exactly that file, so `embeddinggemma:300m` stays byte-for-byte the same (sha256 in `models/manifest.tsv`). Check with `eval/embed_compat.py`.

## 10. sd-server and llama-server build and install issues

- **sd-server:** no RUNPATH to ROCm, fixed with `patchelf --set-rpath /opt/rocm/core-10.2/lib`. Its submodules must be initialised before configuring.
- **llama.cpp b1357x:** `cmake --install` misses `libllama-server-impl.so`, which has to be copied in by hand.

## 11. llama-swap fork behaviour worth knowing

- **Reloads.** A config reload (`-watch-config`) restarts **every** model, not only the changed ones: ~40 s for the resident set.
- **Evicted models.** Resident models that were evicted are not reloaded automatically; they come back on their next request.
- **Diagnostics:** `GET /api/metrics/activity` gives per-request source, model, status and duration; `/logs/stream/<model>` gives each upstream's log; `POST /api/models/unload/<id>` unloads a model.

## 12. The voice and Qwen4 hang together on the GPU

- **Symptom.** Mostly when the voice and Qwen4 start a job within about a second of each other, neither finishes. The GPU shows 99% load at 2425 MHz but only 45 to 60 W, and no token is written. Qwen4 has one slot, so every chat waits behind it. Without the workaround this lasted up to 10 minutes.
- **By hand.** Unloading the voice frees both: `curl -X POST localhost:8080/api/models/unload/qwen3-tts-engine`.
- **Not the queue shortage of section 1**, although it looks like it: 4 processes held 8 of the 14 compute queues.
- **It needs two engines computing at once.** In an hour of real calls, 5 of 154 voice jobs that overlapped with another model hung, and 0 of 118 that ran alone. No model has to be loading.
- **What is stuck** (reproduced with `eval/gpu-hang/`): both programs have valid jobs in their queues, and the card has stopped fetching them. The programs only wait in `hipStreamSynchronize`.
- **What triggers it most reliably:** a short request in a long chat, directly followed by a new short prompt, while the voice speaks. 2 hangs in 140 rounds; without this sequence 0 in 272.
- **What frees it:** any program that opens the card, because the driver then hands the card's scheduler a new list of queues.
- **Cause:** not proven. The scheduling of the queues points to the card's firmware (MEC 0x74 and SDMA 0x53 from Ubuntu's linux-firmware 20240318; upstream has 0x86 and 0x58) or the kernel driver, not to llama.cpp or the models. Newer firmware was not tried. If you try it, please report the result.
- **Workaround** (`unstick` in `tts/zonos_gateway.py`): if a sentence takes more than 2.5 s with the engine loaded, the gateway opens the card, then again about every second, and notes it in `~/tts/stuck.log`. A first version that tried only every few seconds freed two real hangs after 10 s. Sentences that are only slow trigger it too, without harm seen.
- **Safety net.** `requestTimeout: 20` of `qwen3-tts-engine`: llama-swap stops a voice that works longer than that on one sentence (normal is up to 7 s), and the gateway asks once more. Audio then comes after about 34 s. The gateway must not give up first, because llama-swap only stops the engine while a request is waiting.
- **The voice on the CPU is no way out:** 9.1 s for 8.0 s of audio on 6 threads, slower than real time.

## 13. Acceptance sweep: what single-model tests had missed

`eval/acceptance.py` exercises every model id, alias and parameter id in the config: 61 ids. It goes through llama-swap, uses the official OpenAI Python SDK, and sends client-shaped requests: SDK defaults, browser `Origin` headers, long inputs and every documented format. It checks the content of each answer rather than the status code, by transcribing TTS output back, checking that German stays German, looking for red in the generated apple and so on.

The first run found the following:

| Problem | Symptom | Fix |
|---|---|---|
| whisper `-l en` default | German audio without a `language` field came back **in English** (whisper translated it) | `-l auto` |
| whisper without `--convert` | browser webm/opus, ogg and m4a uploads → 400 | `--convert --tmp-dir /tmp` (ffmpeg) |
| Cohere Transcribe: one ≤30 s chunk, wav/mp3/flac, json only | 62 s → 400; webm → 400; text/srt/verbose_json → 400 | `compat/compat_gateway.py --stt` |
| FIM `/v1/completions` ignores `suffix` | editor plugins using the OpenAI API got plain continuation, not fill-in-the-middle | `compat/compat_gateway.py --fim` → `/infill` |
| `qwen4-35b-a3b-fast` load crash | HTTP 500 "upstream command exited prematurely" on the first request after a 1024² image while several small GPU models were resident | `-lm dio` (below) |

**The fast-model load crash.** llama-server aborted during weight upload with `ROCm error: an illegal memory access` in `hipMemcpyAsync(HostToDevice)`, and the kernel logged gfxhub/UTCL2 page faults on a *host* address of that process.

- **Observed:** it happened in 2 of 2 sweeps and in 1 of 3 cycles of `eval/repro_fast_load.sh`, which sets up the same state: Cohere, FIM, the embedder, bge-reranker and a 1024² Qwen-Image job resident, then a cold load of the fast model. The same alternation with only an image model resident never failed (0 of 12).
- **Not the cause:** memory pressure. 11 GB were free and 27 GB available.
- **Working explanation:** the GPU copies directly from the pageable, memory-mapped model file (SVM/userptr path). When llama-swap evicts several GPU processes at once, KFD's eviction and restore work races with those mappings.
- **Fix:** `-lm dio` reads the weights with direct I/O into pinned buffers, which avoids that path. Result: 0 of 6 failures and no page faults. A cold load takes 14–18 s instead of 6–16 s.
- **Scope:** only the fast model has it, since only it crashed and it is the largest and longest load. If another model ever shows the same signature, give it `-lm dio` too.

## 14. TTS endpoint unusable from OpenAI clients

- **Symptom.** A client sent OpenAI-style requests (`model: tts-hd`, `voice: shimmer`/`coral`, no `response_format`), and every one failed.
- **Causes:**
  1. `qwen3-tts`: 404, because that model id never existed.
  2. ZONOS: `unknown voice "coral"`, since llama-server knows only its 27 preset voices.
  3. ZONOS: `Only 'wav' and 'pcm' response_format are supported`. OpenAI's default is mp3.
  4. ZONOS: input longer than ~33 s of speech is **silently cut off**, still with HTTP 200. Only 5 of 19 sentences came out, and the cap is the model's maximum frame count.
- **Fix.**
  - `tts/zonos_gateway.py`, using only the Python standard library, sits in front of a hidden `zonos3-mini-engine`. It maps OpenAI voices by language and gender, chunks the text by sentences, concatenates the audio and encodes it with ffmpeg.
- **Verified through llama-swap:** long German text with the default MP3 is spoken in full (99% word coverage); opus, aac, flac and wav all work.
