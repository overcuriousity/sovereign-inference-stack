# The stack: overview

A private AI stack on one consumer graphics card: chat with tools and web search, documents, images, dictation, read-aloud and live voice calls.
Nothing leaves your machines except web searches.

| Read this | For |
|---|---|
| This page | the parts and how a request travels |
| [INSTALL.md](INSTALL.md) | **building it yourself**, from empty machines, in order |
| [OPERATIONS.md](OPERATIONS.md) | something is broken, updates, backups, known limits |
| [OPEN-WEBUI.md](OPEN-WEBUI.md) | settings of the interface, filters, web search, sandbox |
| [INGINX.md](INGINX.md) | the gateway: keys, queue, priority, timeouts |
| [VOICE.md](VOICE.md) | live calls, read-aloud, dictation |
| [MODELS.md](MODELS.md) | which model does what, memory, speeds |
| [SYSTEM.md](SYSTEM.md), [BUILD.md](BUILD.md) | tuning of the GPU machine, building the programs |
| [FINDINGS.md](FINDINGS.md) | problems met on the way, with cause and fix |
| [DECISIONS.md](DECISIONS.md) | why it is built like this |

## The parts

```mermaid
flowchart LR
  browser["Browser, phone"]
  other["Other clients"]

  subgraph webui["Web host"]
    owui["Open WebUI"]
    search["SearXNG"]
    box["Sandbox<br/>(open-terminal)"]
  end

  subgraph gateway["Gateway host"]
    inginx["nginx, then inginx<br/>(keys, queue, log)"]
  end

  subgraph gpu["GPU host"]
    swap["llama-swap :8080"]
    voice["voice-live"]
    models["Qwen4, embedder, reranker,<br/>speech, images"]
  end

  qdrant["Qdrant"]

  browser --> owui
  owui --> search
  owui --> box
  owui --> qdrant
  owui --> inginx
  other --> inginx
  inginx --> swap
  swap --> models
  swap --> voice
  voice -->|speech to text, text to speech| swap
```

| Host | Runs | Size that worked |
|---|---|---|
| Web host | Docker: Open WebUI 0.14.3, SearXNG, sandbox, Watchtower. nginx in front | 8 CPUs, 8 GB RAM, 32 GB disk |
| Gateway host | [inginx](https://github.com/overcuriousity/inginx) behind nginx | 4 CPUs, 8 GB RAM, 15 GB disk |
| GPU host | [llama-swap (fork)](https://github.com/overcuriousity/llama-swap) with llama.cpp, stable-diffusion.cpp, whisper.cpp | 8 CPUs, 64 GB RAM, 250 GB SSD, RX 6800 XT 16 GB |
| Anywhere | Qdrant, the vector store | |

The names in these pages are examples: `chat.example.com` is Open WebUI, `llm.example.com` the gateway, `gpu.example.com` the GPU host.

**Can it be fewer machines?** The three hosts were separate virtual machines and containers here. One machine should do as well if you change the ports (inginx, llama-swap and SearXNG
all use 8080), but that wasn't tried. The gateway is optional: Open WebUI can talk to llama-swap directly, without keys, priorities and log.

## Paths of a request

- **Chat:** browser → nginx → Open WebUI → gateway → llama-swap → model. The gateway lets one request at a time through to the GPU.
- **Live call:** Open WebUI opens a WebSocket `/v1/realtime?model=voice-live` along the same path. `voice-live` turns speech into text and hands each sentence back to Open WebUI, which asks the chat model like in a normal chat. The answer is then spoken.
- **Live calls bypass the gateway's queue.** `voice-live` calls speech recognition and the voice directly on the GPU host. The question to the chat model does queue.

## Which model does what

| Task | Model | Where |
|---|---|---|
| Chat, tools, images as input, titles and tags | `qwen4-35b-a3b` (192K) | GPU + RAM, normally loaded |
| Fast chat, 64K | `qwen4-35b-a3b-fast` | whole GPU, on demand |
| Very long documents, 512K | `qwen4-35b-a3b-512k` | whole GPU, on demand |
| Hard coding and agent work | `muse-glimmer-1.5-30b` | whole GPU, on demand |
| Unusual technology | `inkling-2-mini`, `tml-d24-varloop:1` to `:5`, `talkie-1930-13b` | on demand, push out Qwen4 |
| Search in documents, memories and tools | `embeddinggemma-2`, then `qwen3-reranker-0.6b` | GPU, normally loaded |
| Decisions (`/v1/systemone`) | `nemotron-3.5-decision-8b` | GPU, on demand, pushes out Qwen4 |
| Read-aloud and the voice in calls | `qwen3-tts` | GPU, loads with the first sentence |
| Dictation and listening in calls | `cohere-transcribe-2.0-nano` | CPU |
| Images | `qwen-image-2.1-turbo` (also edits, **non-commercial licence**), `z-image-turbo` | whole GPU, on demand |

Qwen4, embedder, reranker and voice fit together. Everything else on the GPU pushes something out. A pushed-out Qwen4 needs 3 to 5 s to load, and then has to get the
conversation back, which the [prompt cache on disk](SYSTEM.md#prompt-cache-on-disk-qwen4) shortens a lot.

## Where conversations are stored

Deleting a chat in Open WebUI removes it only there. Text can also be in:

| Place | What | Removed |
|---|---|---|
| Open WebUI's volume | chats, files, memories | by the user |
| Qdrant | text pieces of files, knowledge and memories | probably with the file or memory (not checked) |
| inginx's database | **every request and answer in full**, all clients | by its retention limits |
| Prompt cache on the GPU host | readable chat text | after 7 days unused, or at the size limit |
| llama-swap | details of the last 1,000 requests, in memory | at restart |

## Rules that prevent damage

1. **Never run two Open WebUI containers on the same volume.** They can corrupt the database.
2. **llama-swap has no keys and runs as root.** Let only the gateway reach port 8080 of the GPU host.
3. **Installing the llama-swap config restarts every model** (20 to 40 s).
4. **Empty Qwen4's prompt cache at every llama.cpp version change** ([BUILD.md](BUILD.md)).
5. **Changing the embedding model, its file or its prefixes** makes existing vectors useless.
6. **Leave HTTP/2 off in the gateway's nginx** if another proxy is in front of it ([INGINX.md](INGINX.md#nginx-in-front)).
7. **Never run `inginx --version`.** The program ignores the option and starts a second server.
