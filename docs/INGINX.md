# The gateway: inginx

[inginx](https://github.com/overcuriousity/inginx) checks API keys, decides which request goes next, passes it to llama-swap and logs it.
Its [README](https://github.com/overcuriousity/inginx#readme) explains every option. This page covers the settings that suit one GPU, and why. Tested with v2026.12.9.

inginx only builds the queue. It knows nothing about GPUs, memory or model loading, so it works with any backend.

## Settings

| Setting | Value | Where | Why |
|---|---|---|---|
| `upstream_timeout_secs` | 1800 (default 300) | `inginx.toml` | long prompts send nothing until they are read; 300 s ended a real request |
| `upstream_stream_idle_secs` | 600 (default 120) | `inginx.toml` | reading 400,000 tokens takes about 6.5 min |
| Main queue, requests at once | 1 | *Backends* | one GPU, and Qwen4 has one slot |
| Extra queue, for example `speech`, limit 1 | the CPU models `zonos3-mini`, `cohere-transcribe-2.0-nano` | *Backends* → *Routes and queues* | they needn't wait for the GPU |
| Order "Priority" | `qwen4-35b-a3b`, `embeddinggemma-2` | *Backends* → *Routes and queues* | see below |
| Log retention | as you like, for example 30 days and 1 GB | *Settings* → retention | the log holds every request in full. The file never shrinks, freed space is reused |
| Route mapping `/v1/decisions` → `/v1/systemone`, bodies converted | `nemotron-3.5-decision-8b` | *Routes* | optional: lets clients of OpenAI's Decisions format use it |

One request may have 32 MiB by default, although nginx allows more. Raise `max_body_bytes` for bigger uploads.

## Queue rules

1. **Same model, same route.** Waiting requests for the running model go first, as a series, because switching costs a reload.
2. **A series ends** when none is left, or when a request for another model has waited 30 s. Then the models take turns.
3. **A key that has used the queue for 60 s** gives the next slot to another key that waits.
4. **Priority models go before all others** but never interrupt the running request.
5. **After a Priority request the slot is held for 3 s**, so that the next step of a tool conversation gets in before another model. A request that has waited 120 s is not held back any more.
6. **Live calls** (WebSockets) skip the queue.

Why these two models have priority: Qwen4 is what a person waits for. A search between two Qwen4 steps uses the embedder, and if that had
no priority, another model would slip in and push Qwen4 off the GPU.

**Known gap:** nothing guarantees a turn to a request without priority as long as Priority requests keep coming.

## nginx in front

[`gateway-host/nginx-gateway.conf.example`](../gateway-host/nginx-gateway.conf.example) listens on 443 and passes everything to `127.0.0.1:8080`, with 24 h timeouts and WebSocket headers.

- **HTTP/2 is off on purpose.** Another proxy in front may reuse one connection for a normal request and then a WebSocket. With HTTP/2 on, calls failed with "Voice connection failed" when another request had run within the last 15 s.
- **Test without a key:** on one connection, send `GET /probe-nope`, then a WebSocket upgrade to the same path. Both must give 404.
- **inginx also listens on port 8080 of all interfaces**, without TLS, and its admin login is reachable wherever nginx is. Block both with the firewall if that matters to you.

## Update

    sudo env VERSION=vYYYY.M.N bash gateway-host/inginx-update.sh update

The script tests the checksum, copies program, unit, `inginx.toml` and database to `/root/inginx-backup-<time>`, installs, tests, and goes back by itself if a test fails.
The restart cuts off running requests.

**Way back:** `sudo bash gateway-host/inginx-update.sh rollback /root/inginx-backup-<time>`. The database stays as it is. `--with-db` restores that too and loses everything since the backup.
The backups contain keys and the full log, so delete old ones.

## Reading the log

The web page's request log is the best first look at any problem: model, key, waiting time, GPU time, status and full contents.

- A row appears only when a request ends. A client that gives up while still waiting leaves none.
- If llama-swap is unreachable twice in a row, inginx suspends its models, and clients get `404 model_not_found`. It asks again every 30 s and recovers by itself.
