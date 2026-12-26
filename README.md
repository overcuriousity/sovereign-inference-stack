# Private AI stack on one graphics card

Chat with tools, web search and documents, images, dictation, read-aloud and live voice calls, all on your own machines with **one 16 GB consumer card** (AMD RX 6800 XT).
This repository holds the configuration, build scripts, system tuning, tests and the manual to build the same.

- **[docs/STACK.md](docs/STACK.md)**: the parts and how they work together. Start here.
- **[docs/INSTALL.md](docs/INSTALL.md)**: build it yourself, step by step.
- **[docs/OPERATIONS.md](docs/OPERATIONS.md)**: something is broken, updates, backups.

| Part | Job |
|---|---|
| [Open WebUI](https://github.com/open-webui/open-webui) | the interface |
| [inginx](https://github.com/overcuriousity/inginx) | gateway: API keys, queue, priority, log |
| [llama-swap (fork)](https://github.com/overcuriousity/llama-swap) | loads and unloads models so that they share the card |
| llama.cpp, stable-diffusion.cpp, whisper.cpp | run the models |
| SearXNG, Qdrant, open-terminal | web search, vector store, sandbox |

## What it does on this card

Loaded all the time, next to each other: the chat model, the embedder and the reranker. The voice joins them with the first spoken sentence.

| Role | Model | Measured |
|---|---|---|
| Chat: thinking, tools, images, 192K context | Qwen4-35B-A3B, 3-bit, experts partly in RAM | 38 tokens/s, reads ~1,120 tokens/s |
| Fast chat, 64K context | the same model, 2-bit, all on the card | 89 tokens/s |
| Embeddings and reranking | EmbeddingGemma 2, Qwen3-Reranker-0.6B | 23 ms and 26 to 53 ms |
| Voice, dictation | Qwen3-TTS, Cohere Transcribe 2.0 nano (CPU) | ~3.2x and 13 to 21x real time |
| Live calls | speech-to-speech with its own bridge to the chat model | 2.4 s of silence before small talk, about 10 s with a tool |
| Images | Z-Image-Turbo, Qwen-Image-2.1-Turbo | 22 s and 27 s for 1024x1024 |

All models with flags, memory and benchmarks: [docs/MODELS.md](docs/MODELS.md).

## Tested with

| | |
|---|---|
| GPU host | virtual machine with the GPU passed through, Ryzen 7 5700X (8 vCPUs, AVX2), 64 GB RAM, 250 GB SSD |
| GPU | AMD Radeon RX 6800 XT 16 GB, **gfx1030 (RDNA2)** |
| System | Ubuntu 24.04.5, kernel 7.0.0-44 (HWE), driver from the kernel, ROCm 10.2 |
| State | December 2026 |

Another card needs other builds, measured numbers and probably other models ([docs/INSTALL.md](docs/INSTALL.md#what-you-need)).

## The findings that cost the most time

Details are in [docs/FINDINGS.md](docs/FINDINGS.md).

- **`amdgpu.num_kcq=2`.** The kernel leaves ROCm only 8 of the card's 16 compute queues, and each GPU process uses 2. With 4 processes the oldest one starves and hangs for minutes. With this option ROCm gets 14.
- **`GPU_MAX_HW_QUEUES=1`.** Without it, 2 GPU processes already overload the scheduler (48 W idle, 42% slower).
- **Wait for the GPU at boot**, or the first model silently runs on the CPU.
- **Two engines computing at once can hang the card.** The voice adapter notices and frees it.
- **Never change the file of an embedding model** while vector stores depend on it.

## What is where

```
local.env.example    your home folder and host name; the scripts put them into the config
llama-swap/          config.yaml: all models, routing, aliases
etc/                 system files of the GPU host, at their /etc paths
scripts/             packages, system, builds, downloads, config install
models/manifest.tsv  every model file: source, size, sha256
compat/, tts/        small adapters that make speech and code completion fit OpenAI's API
voice/               live voice calls
openwebui/           filters for Open WebUI
webui-host/          Open WebUI, SearXNG, sandbox, nginx
gateway-host/        inginx settings, update script, nginx
eval/                acceptance test for every model id, benchmarks
docs/                the manual
```

## Licences

Everything in this repository is under the [Apache License 2.0](LICENSE), except the voice sample below. Models have their own licences. `qwen-image-2.1-turbo` is **non-commercial**. The voice sample `voice/thorsten.wav` comes from the dataset
[Thorsten-Voice](https://huggingface.co/datasets/Thorsten-Voice/TV-44kHz-Full) (CC0).
