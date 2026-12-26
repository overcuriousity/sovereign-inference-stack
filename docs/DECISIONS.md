# Design decisions

Why the stack is built like this. Other choices can fit your use better.

## The whole stack

| Decision | Why |
|---|---|
| Open WebUI and llama-swap are only configured. Queue features live in the gateway | updates stay easy, and the queue works for every client |
| The gateway knows nothing about GPUs or memory | it stays independent of what is behind it; llama-swap decides which models fit together |
| One request at a time on the GPU queue | one card, and Qwen4 has one slot. A second slot was not tested |
| Priority for `qwen4-35b-a3b` and `embeddinggemma-2`, with a hold of 3 s | people wait for these, and fewer models are swapped within a conversation |
| One Qwen4 with 192K loaded all the time, plus a fast and a 512K variant on demand | voice, embedder and reranker fit next to it |
| Open WebUI uses no decision models | they would push Qwen4 off the GPU |
| Calls send every sentence to the chat model | simpler than an extra small model with rules for what it may answer, at the price of 1 to 2 s |
| Whole answers are spoken, without a canned "one moment" | a canned sentence at every turn gets tiresome. A filter lets the model say what it looks up instead |
| Tool search on, with nine everyday tools always loaded | without these nine an extra search round costs about 4 s; with all tools loaded the first prompt has 16,400 instead of 5,200 tokens |
| Prompt cache on disk for the Qwen4 entries, deleted after 7 days without use | 4 instead of 14 s after being pushed out, much more for long chats. The price is readable chat text on the GPU host |
| llama-swap runs as root, on all interfaces, without keys | simple, but only acceptable behind a firewall that lets nobody but the gateway through |
| Open WebUI updates itself | convenient, with the risk of [big version jumps](OPERATIONS.md#after-an-open-webui-update) |

## Inference backend: llama.cpp (HIP) rather than vLLM or SGLang

Neither vLLM nor SGLang was benchmarked on this card. The decision follows from the hardware's constraints and the documented backend support. Every llama.cpp number in this repo is measured.

1. **GPU support.** The RX 6800 XT is RDNA2 (gfx1030). vLLM and SGLang on ROCm target the MI200/MI300 datacenter cards and RDNA3/4. Their fast attention, MoE and quantization kernels need matrix instructions (WMMA/MFMA) that RDNA2 lacks, so gfx1030 would mean an unsupported self-built stack on fallback kernels. llama.cpp's HIP backend has gfx1030-tuned MMQ and flash-attention kernels.
2. **VRAM.** Qwen4-35B-A3B in vLLM's 4-bit formats (AWQ, GPTQ) needs ~18–20 GB, more than the card has. llama.cpp provides two things that make the model fit:
   - **GGUF i-quants:** IQ3_XXS GSQ-RCO keeps 100% of BF16 quality at 14 GB.
   - **The MoE expert cache:** hot experts in VRAM, the rest in RAM.

   Together they give 38 tok/s with 192K context next to embedder, reranker and voice, or 89 tok/s fully on the GPU.
3. **A shared GPU with swapping.** vLLM reserves a fixed share of VRAM and takes long to start (graph capture, compilation). It's built for one model serving many concurrent users. llama-server starts in 1–15 s and uses only what it needs, which is what llama-swap's capacity router depends on.
4. **Workload.** Usage is low-concurrency, so single-stream latency and prefill speed matter more than batched throughput.
5. **Breadth.** One binary serves chat, tools, vision, embeddings (including multimodal), rerank, `/v1/systemone`, STT, TTS, FIM and the CPU models. That means one build, one flag vocabulary and one log format.

**Exceptions:**

- **stable-diffusion.cpp** for images; it's the same ggml base.
- **whisper.cpp** for long-form STT.

## Strata (Niko1221/Strata) evaluated, not adopted

Strata's own docs list RDNA2 as "not tested on a real card". A community RX 6900 XT run needed 7 local gfx1030 patches and reported KFD GPU pauses. Its central idea, keeping hot MoE experts on the GPU and the rest in RAM, is available natively in llama.cpp as the MoE cache (`-cmoe --moe-cache-mib/--moe-cache-fit`).

## llama-swap routing: capacity router rather than groups or matrix

- **Groups** can't express "embedder, reranker and decision model always, the main LLM usually, and evict the cheapest when an image is requested".
- **The capacity router** expresses exactly that, with measured `vram`, `ram` and `gpu` costs and per-model `evict_cost`.

## GPU scheduling policy

- **Goal:** keep the GPU fully used; swapping models is acceptable. The metric to minimise is how often a request waits for a cold load.
- **64 GB RAM** keeps every model file in the page cache, which makes reloads cheap (main LLM 4.5 s).
- **Whole GPU for big jobs:** image models and the 512K variant take the whole GPU instead of running VRAM-capped next to the LLM. Capping made them stream weights from RAM (slower, and 14 GB of RAM per image model).
- **Resident = the RAG stack:** main LLM (192K), embeddinggemma-2, Qwen3-Reranker. Decision models, STT, FIM and images load on demand.
- **Eviction order** (`evict_cost`): an on-demand model pushes out the main LLM (one reload) rather than the embedder and reranker (two reloads on the next RAG call).
- **192K context** over a decision model in memory all the time: that would have left 128K.

## Model selection highlights

| Role | Choice | Reason |
|---|---|---|
| Main LLM | Qwen4-35B-A3B | newest open hybrid-thinking MoE (December 2026), Apache-2.0, vision, 1M context, tiny KV cache |
| Agent / hard coding | Muse Glimmer 1.5 30B, on demand with the whole GPU | stronger than Qwen4 on agentic coding, computer use and vision (Meta's card), but dense: ~4× slower prompt reading, so not the main model |
| Unusual technology | Inkling 2 Mini, TML varloop, Talkie 1930, on demand | interesting for how they work, not better assistants. DeepSeek V4.1 Flash doesn't fit: the smallest build is 233 GB |
| Decisions | Nemotron 3.5 Decision 8B | one is enough, because any of them pushes out the main LLM |
| Reranker | Qwen3-Reranker-0.6B | MTEB-R 65.8 vs 57.0 for bge-v2-m3 |
| Embeddings | embeddinggemma-2, always loaded | text, images and audio in one space. `embeddinggemma:300m` is there only for vector stores that were built with it |
| Voice | Qwen3-TTS | best German among those compared, and it fits next to Qwen4 |
| Images | Z-Image-Turbo by default; Qwen-Image-2.1 for editing and `gpt-image-1` | Z-Image is Apache-2.0 and fast but cannot edit. Qwen-Image-2.1 is better and edits, but is non-commercial |
| STT | whisper large-v3 by default, plus Cohere Transcribe 2.0 | whisper has 99 languages and exact timestamps, Cohere is more accurate in its 14 |
