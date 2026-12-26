# Models, configuration and benchmarks

All measurements were taken on this machine (RX 6800 XT 16 GB, gfx1030, ROCm 10.2, llama.cpp b13572/b13573), through
llama-swap unless noted. Model files are listed in `models/manifest.tsv`, and the flags in `llama-swap/config.yaml`.

## Routing: capacity router

```yaml
routing.router.use: capacity
pools: { vram: 15700 MiB, ram: 54000 MiB, gpu: 6 }   # gpu = concurrent HIP processes (2 HW queues each, 14 available)
```

- **Requirements:** each model declares `capacities: {vram, ram, gpu}`, measured as the process footprint including the HIP context.
- **Coexistence:** any combination that fits every pool runs concurrently.
- **Eviction:** when a request needs room, the router evicts the idle set with the lowest total `evict_cost`.

**Policy:** keep the GPU fully used. Swapping models is fine; what is minimised is **how often a request
has to wait for a cold load**. With 64 GiB RAM every model file stays in the page cache, so reloads are short:

| Reload (file in page cache) | Wait |
|---|---|
| main LLM (`qwen4-35b-a3b`, load + first reply) | 4.5–4.8 s |
| embeddinggemma-2 | 2.3 s |
| embeddinggemma:300m | 1.3 s |
| qwen3-reranker | 1.3 s |

`evict_cost` values:

| evict_cost | Models |
|---|---|
| 1000 | embeddinggemma-2 |
| 200 | qwen3-reranker |
| 150 | qwen3-tts-engine (the voice) |
| 100 | main LLM, CPU-resident voice-live |
| 1–40 | everything else on demand |

The **resident set** is preloaded at startup (`hooks.on_startup.preload`): qwen4 at 192K, embeddinggemma-2 and
qwen3-reranker on the GPU (12.4 of 15.7 GB reserved), plus voice-live on the CPU. That is the RAG stack: LLM, embedder
and reranker never push each other out. The remaining 3.3 GB are for the voice, which loads with the first spoken sentence.

Everything else loads on demand. Because main (100) < reranker (200) < embedder (1000), an on-demand GPU model
(embeddinggemma:300m, FIM, STT, nemotron) pushes out **the main LLM** (one 4.5 s reload later) and leaves the
embedder and reranker alone (which would mean two reloads on the next RAG call). Verified by the sweep test
"residency: decision burst leaves embeddinggemma-2 + reranker loaded".

Notes:

- **Reloads restart everything.** A config reload restarts every model, and llama-swap does not reload evicted resident models by itself; they come back on their next request.
- **Whole-GPU jobs.** The image models and the 512K variant reserve the whole pool (15,700 MiB) and push out every GPU model. After an image job, the RAG set came back in ~11 s in total (embed 4.9 s incl. unloading the image model, rerank 1.5 s, LLM 4.7 s).
- **Fast variant.** 14.9 GB, pushes out the rest of the GPU set; embeddinggemma:300m still fits next to it.
- **RAG without waits needs exactly this trio:** `rag-llm`/`main` (normal Qwen4) + `embeddinggemma-2` + `reranker`.
  RAG with `fast-chat` does not fit (14.9 + 2.3 + 1.15 GB): every query would cost up to three cold loads, the fast
  model alone 14–18 s. RAG that embeds with `embeddinggemma:300m` (or the generic `embedding` alias) pushes out the
  main LLM on each query until those stores are embedded again with embeddinggemma-2.

## Main LLM: Qwen4-35B-A3B

Qwen4-35B-A3B was released 2026-12-03 under Apache-2.0. Its architecture:

- **Layers:** 40 in total, 30 Gated DeltaNet and 10 sparse full-attention (2 KV heads × 256).
- **Experts:** 256, of which 8 are active (~3B active parameters).
- **N-gram/PLE table:** 20.5B parameters, read from SSD and never placed in VRAM.
- **Extras:** a built-in MTP head and 1M native context.

The KV cache costs only about 11 KB/token at q8_0.

Quantization is ISTA-DASLab's GSQ-RCO:

| Quant | Size on GPU | Benchmark recovery vs BF16 |
|---|---|---|
| IQ3_XXS | 14.0 GB | 100.2% |
| IQ2_S | 11.9 GB | 95.3% |

### Variants

| id | Setup | VRAM | Decode | Prefill | Notes |
|---|---|---|---|---|---|
| `qwen4-35b-a3b` (default) | IQ3_XXS, `-cmoe --moe-cache-mib 950`, **192K** ctx q8 KV, mmproj, ub 2048 | 9.4 GB with an image | **38 tok/s** | ~1,120 tok/s | shares the GPU with embeddinggemma-2, the reranker and `qwen3-tts-engine` |
| `qwen4-35b-a3b-fast` | IQ2_S fully on GPU + MTP (3 draft tokens), 64K ctx, `-lm dio` (see FINDINGS) | 14.9 GB | **89 tok/s** (draft acceptance ~50%) | ~1,830 tok/s | evicts reranker, decision and main |
| `qwen4-35b-a3b-512k` | IQ3_XXS, `-cmoe --moe-cache-fit`, 512K ctx q8 KV, ub 1024 | 15.45 GB (reserves the whole pool) | — | ~1,050 tok/s at 400K | needle found at **400K tokens** (6.5 min) |

**Context vs. expert cache (same flags, only `-c` changed):** 128K = 10,724 MiB, 256K = 13,580 MiB,
384K = 16,184 MiB, i.e. ~2.8 GB per extra 128K tokens (~22 KB/token including compute buffers). Shrinking the expert
cache from 4,300 to 3,000 MiB cost ~4% decode (47.6 → 45.5 tok/s). With embeddinggemma-2 and the reranker resident, 192K
was chosen over more expert cache.

**Small expert cache for the voice.** 4,300 MiB (12.2 GB in total, 48 tok/s) leaves no room for `qwen3-tts-engine`,
so every spoken answer would swap Qwen4 out. Measured with an image, reading / writing: 950 MiB and ub 2048 1,121 / 38 tok/s,
600 MiB 1,107 / 34, 950 MiB with ub 1024 862 / 37. A 189,500-token
prompt takes 180 s and blocks the model for everyone else meanwhile (one slot).

**Other measurements:**

- **Ceiling:** IQ3_XXS fully on GPU (8K context, no mmproj) reaches 62.8 tok/s.
- **IQ2_S without MTP:** 66 tok/s.
- **MTP depth:** depth 2 gives 73.6 tok/s at 65% acceptance; depth 3 gives 92.9 tok/s at 51%.
- **MTP combined with the MoE cache:** collapses to ~11 tok/s, so MTP stays off for the default variant.
- **Partial CPU expert offload** (`-ncmoe`): 3–5 tok/s, unusable.

**Functional tests** (`eval/llm_eval.py`), all PASS through llama-swap on both the default and the fast variant:

- tools: parallel calls at effort off and low, follow-up turn, `tool_choice=required`;
- `json_schema` (strict, German text) and `json_object`;
- `reasoning_effort` off (0 reasoning characters), low and high;
- vision;
- needle at 74K tokens (default) and at 148K/400K tokens (512K variant).

**Sampling.** Thinking mode uses temp 1.0, top_p 0.95, top_k 20. Non-thinking mode uses temp 0.7, top_p 0.8, top_k 20, presence_penalty 1.5; the `:nothink` ids set these as "if undefined" values.

**ids:** `qwen4-35b-a3b` plus `:nothink`, `:low` and `:xhigh`. Aliases are `main`, `qwen4`, `vision`, `coder` and `rag-llm`, plus ids of older models, so that clients which still ask for them keep working. Remove those if you don't need them.

## Agent / hard coding: Muse Glimmer 1.5 30B

`muse-glimmer-1.5-30b` (`glimmer`; `:high`, `:low` set `reasoning_effort`, default `xhigh`). Meta, released
2026-12-18, Apache-2.0. **Dense** 29.6B (52 layers, 3 local : 1 global attention, 2,048-token window), image and video
input, 1M+ native context, knowledge cutoff 2026-02-28. Quant: ISTA-DASLab GSQ-RCO IQ3_XXS (99.7% of the BF16 task
average on AIME25/GPQA/LCB), Q8_0 vision projector, DFlash-2 draft (`--spec-type draft-dflash --spec-draft-n-max 15`).

Meta's card (xhigh, BF16) against Qwen4-35B-A3B: AA Intelligence Index 34 vs 25, DeepSWE 74.1 vs 63.0, Terminal-Bench
34.9 vs 21.2, OSWorld 32.1 vs 17.2, MMMU Pro 80 vs 76, ~3× fewer output tokens per task; Qwen4 is ahead on
AA-Omniscience (2.0 vs −5.9).

**Why on demand with the whole GPU:** a dense model does ~9× the compute per token of Qwen4 (3B active), so prompt
reading is ~4× slower. As main/RAG model that would make RAG several times slower, and with vision it does not fit next
to the RAG trio. It reserves 15,700 MiB, so loading it pushes out every GPU model; ttl 600 s.

Measured through llama-swap, Qwen4 with the larger expert cache of 4,300 MiB:

| | Glimmer 1.5 | Qwen4 main |
|---|---|---|
| Load + first reply | 9.4 s | 4.5 s |
| Prompt reading | 290–306 tok/s | ~1,290 tok/s |
| Generation, prose | 23–34 tok/s | 47 tok/s |
| Generation, code (with draft) | 49.8 tok/s (35% of draft tokens accepted) | — |
| 29K-token prompt, total | 94 s | — |
| Image question | 6.3 s | — |

VRAM (MiB): weights 9,465 (the 2.69 GB token embedding stays in RAM), KV at 128K 946, draft 1,844 + 260 layer
inputs, vision 2,248, compute buffers. With `-ub 1024` the compute buffers (574 main + 932 draft) left ~50 MiB free and
the first image crashed while rocBLAS initialised (`cublas_handle()` abort in `mtmd` encode); `-ub 512` fixed it.

## Models with unusual technology

These are here for how they work, not as better assistants. All run on demand, leave room for `embeddinggemma-2`, and push out the other
GPU models. Unloaded after 10 minutes without use.

| id | What is special | Context | VRAM | Reading | Writing |
|---|---|---|---|---|---|
| `inkling-2-mini` (`inkling`) | Thinking Machines, looped transformer: the middle 12 of 24 layers run three times per token. 26B MoE, images, tools | 64K | 13.6 GB | 765 tok/s | 64-88 tok/s |
| `tml-d24-varloop:1` to `:5` | its research sibling with a selectable number of loops | 32K | 13.7 GB | 1,390 / 704 / 469 tok/s with 1 / 3 / 5 loops | about 60 / 47 / 35 / 30 / 24 tok/s with 1 to 5 loops |
| `talkie-1930-13b` (`talkie`) | its base model read only English text from before 1931 | 2K | 12.8 GB | 730 tok/s | 31-35 tok/s |

- **Loops:** llama.cpp fixes the number when the model loads (`--override-kv inkling2_loop.loop.count=int:N`), so each number is an entry of its own over
  the same file, and changing it means a reload (3-4 s from RAM, 20 s the first time). In Open WebUI it is a slider ([OPEN-WEBUI.md](OPEN-WEBUI.md#loop-slider)).
  Trained mostly with 3 loops. `--moe-cache-fit` took 14,460 MiB, too much next to the embedder, so the expert cache has a fixed size per entry.
- **Inkling without its draft model** gets 96K context (`-ub 512`), but writes 53-55 tok/s.
- **Thinking can't be switched off completely:** with `reasoning_effort: none` both still think briefly, and a limit of 200-250 tokens can end before the answer.
- **Not an upgrade over Qwen4:** general benchmark scores are no better, and languages other than English are weaker (model card).
- **Talkie gets facts wrong**, and 2,048 tokens leave no room for tools or documents.
- **Not tested:** contexts beyond about 7,000 tokens, tool calls with varloop.

## Embeddings

| id | Model | Dim | VRAM | Latency | Notes |
|---|---|---|---|---|---|
| `embeddinggemma-2` (`embedding-multimodal`) | Q8_0 + mmproj (text, image, audio in one space) | 768 | 1.7 GB (measured 1,718 MiB; 2,320 with 8K, 1,466 with 2K) | 23 ms/query warm; 168 ms for 2 images and 2 texts | **resident** ; the one to use for new vector stores. Image input: `{"content":[{"type":"image_url","image_url":{"url":"data:…"}}]}` |
| `embeddinggemma:300m` (`embeddinggemma`, `embedding`) | gaianet Q4_K_M, mean pooling, 2048 ctx, ub 2048 | 768 | 0.6 GB | **8 ms**/query warm; 1.3 s cold load | only for vector stores that were built with it. Pushes out the main LLM. A new installation can leave it out |

**Input limit of `embeddinggemma-2`: 4,096 tokens per text** (8,192 would take 600 MiB more, which the voice needs). A longer text fails
the whole request with a 400, it is not cut. Many texts per request are fine (16 × 800 tokens in 0.6 s).

The generic `embedding` alias stays on embeddinggemma:300m on purpose: clients that use it have stores in that vector space.

CPU fallback measured for reference: embeddinggemma:300m on the CPU needs 17 ms/query and 0.33 s per 500-token chunk, with cosine 0.9997 against the GPU vectors (8 threads). Not used: the 300m model stays on the GPU on demand.

`eval/embed_compat.py`:

- `--save` records reference vectors on a known-good build; `--check` verifies after a llama.cpp update.
- With two ids as arguments it compares their vector spaces.

## Rerankers

| id | Model | Quality | VRAM | Latency |
|---|---|---|---|---|
| `qwen3-reranker-0.6b` (`reranker`, `rerank`, `bge-reranker-v2-m3`) | Q8_0, 4K ctx, q8 KV | MTEB-R 65.8 / MMTEB-R 66.4 | 1.15 GB | 26–53 ms (2–15 docs); 0.7–1.0 s for 24–30 chunks (~12.6K tokens) |

**bge-reranker-v2-m3** (MTEB-R 57.0) is weaker. Its id is an alias for Qwen3. Clients made for bge should know two differences:

- **Score scale.** bge returned raw logits (−10 … +8) and Qwen3 returns probabilities (0–1). A client that reads score *gaps* must convert the scores to log-odds first. In one client that looks for such a gap, it cut at 6 with bge, at 2 with raw Qwen3 scores, and at 6 again after the conversion. The fix belongs in the client, not the server.
- **Context.** 4K per query + document pair instead of 8K. A longer document fails the whole request with a 400, since llama-server cannot truncate rerank inputs. 8K would cost 250 MiB more VRAM in a pool that is already full.

## Decisions (`/v1/systemone`)

| id | Model | VRAM | Latency | Notes |
|---|---|---|---|---|
| `nemotron-3.5-decision-8b` (`decision`, `clef-flash:9b-q8_0-8192`) | Q4_K_M, text only | 7.5 GB | 288–512 ms warm | Decision Index 56.5; 3/3 pass. Every call pushes out the main LLM |

h2o-lightning-4b (Decision Index 59.0, 57–270 ms, 3.1 GB, also images) was tried, too. At 192K context it pushes out the main LLM just as nemotron does.

## Speech-to-text

| id | Model | Device | Speed | Notes |
|---|---|---|---|---|
| `whisper` (`whisper-1`, `openai/whisper`) | whisper.cpp large-v3, `-l auto --convert` | GPU 3.8 GB | 62 s clip in 4.6 s | default; long audio, 99 languages, timestamps (srt, vtt, verbose_json) |
| `cohere-transcribe-2.0` (`stt`) | Q8_0 + mmproj, behind `compat/compat_gateway.py --stt` | GPU 2.9 GB | 21–53× real time | best WER (DE FLEURS 2.45 vs 3.77); 14 languages |
| `cohere-transcribe-2.0-nano` (`stt-cpu`) | Q8_0, behind the same gateway | CPU | 13–21× real time | small errors ("Corley" for "quarterly") |

All three accept any audio container: browser webm/opus, ogg, m4a, mp3, flac and wav. They also accept any length and every OpenAI `response_format` (json, text, verbose_json, srt, vtt).

- **whisper:** whisper-server's default language is `en`. Without `-l auto`, German audio sent without a `language` field came back **translated into English**. Without `--convert`, webm, ogg and m4a uploads were rejected with a 400.
- **Cohere:** llama-server takes one media chunk of at most ~30 s ("this encoder-decoder model takes a single media chunk"), only wav/mp3/flac, and only `json`. The gateway decodes the upload with ffmpeg and cuts long audio at the quietest 50 ms before 28 s. It transcribes the pieces in order, joins them, and builds text/verbose_json/srt/vtt with per-piece timestamps. The model itself runs as the hidden `cohere-transcribe-2.0[-nano]-engine`.

## Text-to-speech (`/v1/audio/speech`, OpenAI-compatible)

Both TTS models accept OpenAI request shapes:

- **Voices:** the OpenAI voice names (`alloy`, `ash`, `ballad`, `coral`, `echo`, `fable`, `nova`, `onyx`, `sage`, `shimmer`, `verse`, `marin`, `cedar`) as well as each engine's own voice names.
- **Formats:** `response_format` mp3 (the default, as with OpenAI), opus, aac, flac, wav and pcm.
- **Length:** input of any length.

| id | Engine | Speed | Voices |
|---|---|---|---|
| `zonos3-mini` (`tts-hd`, `tts`) | ZONOS3-Mini Q8_0 on the CPU, behind `tts/zonos_gateway.py` | ~3.5× real time (82 s of speech in 24 s) | natural; 43 languages, 27 voices plus cloning (`speaker_ref_b64`), 44.1 kHz. An OpenAI voice becomes a ZONOS voice for the detected language and the voice's gender: native voices for de/en/fr/it/es/pt/zh/ko/hi/te, otherwise a neutral voice. ZONOS speaks every language with any voice (whisper round-trip verified for pl, nl and en with a German voice). ZONOS names (`Liesel_de_F_1` …) are used as given; the list is at `GET /upstream/zonos3-mini/voices` |

| `qwen3-tts` | Qwen3-TTS 1.7B Q4_K_M on the GPU (`qwen3-tts-engine`), behind the same gateway with `--speaker` | ~3.2× real time (56 s of German speech in 17 s) | the read-aloud voice for chats and the voice of answers in calls: Thorsten, whatever voice is asked for. de, en, zh, ja, ko, fr, ru, pt, es, it; other languages are read as German. Signs and units ("-4 °C") are written out first |

`qwen3-tts` fits next to Qwen4, embedder and reranker, but pushes out `qwen4-35b-a3b-fast`, `-512k`, Muse Glimmer and the image models.

**Why the ZONOS gateway exists.** llama-server alone:

- answers 400 to OpenAI voice names;
- supports only wav and pcm;
- **stops after the model's maximum frame count (~33 s of audio) and still returns HTTP 200.** Only 5 of 19 sentences were spoken.

The gateway, which needs only the Python standard library, splits the text into sentence chunks of at most 260 characters and sends them one by one to the hidden `zonos3-mini-engine`. llama-swap's `/upstream` route still loads and evicts that engine. The gateway joins the chunks with 180 ms pauses and encodes the result with ffmpeg; `speed` is applied with ffmpeg's atempo filter, and an optional `lang` field is passed through to the engine.

Verified through llama-swap: a German paragraph of 1,223 characters was spoken in full (whisper word coverage 99%, ending with the last sentence), for `tts-hd`+`shimmer` and `zonos3-mini`+`coral` with the default MP3 format.

## Live voice calls (`/v1/realtime`)

`voice-live` is an OpenAI Realtime WebSocket for Open WebUI's Realtime call mode (0.12.0 or newer). It is Hugging Face
speech-to-speech 1.1.0 (`voice/setup.sh`, installed in `~/speech-to-speech`) on the CPU with `cohere-transcribe-2.0-nano`
for listening and `qwen3-tts` for speaking. `voice/serve.py` replaces its language model with a bridge: every sentence
becomes a call of Open WebUI's `generate_chat_completion`, and the whole answer is read out.

A small CPU model for small talk (Gemma 4 E2B) made short replies about 1 to 2 s faster, but needed special rules for what to hand over.

Measured with `voice/call_test.py` (synthetic speech, same messages as Open WebUI 0.14.3, Qwen4 loaded):

| Time after the user stops speaking | Now | With small model |
|---|---|---|
| Answer to small talk | 2.4-3.6 s (6 s if Qwen4 has to load) | 1.6 s |
| Answer to a question | the chat model's own time plus 1.2-2.5 s | plus 0.7-1.8 s |

- **Everything goes to the chat model**, also "Danke" and "Stopp", and shows up in the chat. A new sentence replaces the answer that is being worked on (Open WebUI cancels it), so a cough heard as a word does, too.
- **No canned sentence while the chat model works.** Only a model with the filter "Announce tool calls" says what it looks up ([VOICE.md](VOICE.md#the-filter-announce-tool-calls)). Questions that got no answer yet reach the bridge joined, one per line, so it hands over the last line only.
- **Thinking "low" is the better setting for calls.** With a calendar and a web search on offer and small talk before the question, Qwen4 used the tool in 8 of 12 tries without thinking and in 12 of 12 with "low".
- **What is spoken:** everything except code, links and emojis. A table row is read as its cells, units are written out.
- **Own changes to speech-to-speech** (`patch()` in `serve.py`, for version 1.1.0 only): German sentence ends, talking while the chat model works, and no error events, because Open WebUI ends the call on any of them.
- **While `qwen4-35b-a3b-fast`, an image model or another model for the whole GPU works**, the voice waits for it.
- **Voices compared** (time to first sound with the model loaded): ZONOS3-Mini 0.54 s on 4 CPU threads, Qwen3-TTS 0.9-1.9 s, Reverb-TTS 0.43 s (GPU, CC BY-NC), VoxCPM2 0.5 s and S2 Pro 0.55 s (GPU). Qwen3-TTS sounded best in German. Reference clips of 13-15 s made S2 Pro generate endless silence, 6-7 s worked.
- **Qwen4, the voice, embeddinggemma-2 and the reranker fit together**, so a call and a tool search need no swap. With a 4.3 GB expert cache for Qwen4, a spoken answer swaps it out.
- **Tried to make room and rejected:** Qwen4's image encoder on the CPU (20 s instead of 3 s per image), the embedder on the CPU (20 ms per short query, but 3.4 s instead of 0.09 s for 1,800 tokens), Qwen3-TTS on the CPU (slower than real time).
- **torch is pinned to 2.11**, since newer versions dropped `torch.jit.load`, which Silero VAD needs.
- **Native speech-to-speech models, checked in December 2026 from their documentation, not run:** LFM3-Audio runs in llama.cpp but holds voice chats in English only; Haru-4B lists German but needs about 12 GB, documents no AMD support and has no function calling; NVIDIA VoiceChat 11B is English only.

## Image generation and editing (sd-server, `/v1/images/generations`, `/v1/images/edits`)

Both models run on the **whole GPU** (reserve 15,700 MiB, push out every GPU model):

| id | Model | Generate 1024² (8 steps) | Edit | Own RAM | License |
|---|---|---|---|---|---|
| `z-image-turbo` (`image`, `dall-e-3`) | Z-Image-Turbo Q8_0 + Qwen3-4B-Instruct encoder + ae VAE | **22 s** warm, 33 s cold | ✗ (crashes, see FINDINGS) | 3.6 GB | Apache-2.0 |
| `qwen-image-2.1-turbo` (`gpt-image-1`) | Qwen-Image-2.1-Turbo Q8_0 + Qwen3-VL-8B encoder + **Qwen3-VL-8B mmproj (`--llm_vision`)**, `--sigmas qwen-image-2.1-turbo` | **27 s** warm, 42 s cold | **40 s** | 8.5 GB | **non-commercial** |

- **Editing** needs `--llm_vision`; without it every edit fails with "missing reference image slots". The edit endpoint accepts `image` and `image[]` (both tested), plus `mask`.
- **`gpt-image-1` points to Qwen-Image** because OpenAI's gpt-image-1 supports edits and Z-Image does not.
- **Why not VRAM-capped:** with `--max-vram 3.5` the image models streamed their weights from RAM. Qwen-Image then held 14.4 GB of its own RAM (reserved: 7.2 GB), pushed other services into swap, and one edit took 886 s on the 32 GB VM. Capped timings were 28–34 s per image and 70–90 s per edit. Both models render readable text in images.

## Code

- **Autocomplete:** `qwen2.5-coder-1.5b-fim` (`fim`) is the base model Q8_0 with `--cache-reuse 256`. It needs 240 ms for 64 tokens, warm. It serves `/infill` (llama.vim / llama.vscode) and also `/v1/completions` with a `suffix` (OpenAI / Continue style), streamed or not. llama-server ignores `suffix` and continues the prefix as plain text, so `compat/compat_gateway.py --fim` sends those requests to `/infill` and answers in the OpenAI completions format. Every other request is passed through unchanged, and the model itself runs as the hidden `qwen2.5-coder-1.5b-fim-engine`.
- **Code chat:** the `coder` alias goes to the main LLM.
