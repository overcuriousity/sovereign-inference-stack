# Operations

Read [the rules that prevent damage](STACK.md#rules-that-prevent-damage) first.

## Find the broken part

Go from the model towards the user. The first check that fails names the part.

| # | On | Check | Good |
|---|---|---|---|
| 1 | GPU host | `curl -s localhost:8080/running` | lists `qwen4-35b-a3b` and others as `ready` |
| 2 | Gateway host | `systemctl is-active inginx nginx` | `active` twice |
| 3 | Gateway host | `curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/v1/models` | `401` (it runs and asks for a key) |
| 4 | Web host | `curl -s -o /dev/null -w '%{http_code}\n' https://llm.example.com/v1/models` | `401` |
| 5 | Web host | `docker ps` | all containers "Up" |
| 6 | Browser | inginx → *Dashboard* | a request runs, the queue moves |

If 3 works and 4 doesn't, the cause is a proxy in between, DNS or the certificate.

## Symptoms

| What you see | Likely cause | What to do |
|---|---|---|
| Answers start after 5 to 20 s | another model pushed Qwen4 off the GPU | normal. inginx's queue view shows the switch |
| Answers wait for minutes | a long prompt or a looping answer holds the one slot | *Dashboard* in inginx shows who. Stop that answer |
| Everything on the GPU stands still, ~99% load at 45 to 60 W | the [voice hang](VOICE.md#the-voice-hang) | normally ends by itself. Otherwise `curl -X POST localhost:8080/api/models/unload/qwen3-tts-engine` |
| "Voice connection failed" | GPU host or gateway down, or HTTP/2 in the gateway's nginx | checks 1 to 4, then [nginx in front](INGINX.md#nginx-in-front) |
| A call connects, but answers never come | the question to the chat model waits or fails | inginx's log, then `/logs/stream/voice-live` on the GPU host |
| `404 model_not_found` | llama-swap was unreachable and inginx suspended the models, or the key may not use the model | *Backends* in inginx. Recovers within about 30 s once llama-swap answers |
| `504 upstream_timeout` | a model was silent for 30 min | `/logs/stream/<model>` on the GPU host |
| `429` | more than 256 requests wait in one queue, or a wrong key failed 20 times | inginx's log |
| Uploading files fails with 400 | a text of more than 4,096 tokens for the embedder | make the pieces smaller in Open WebUI |
| Document search is empty or fails | Open WebUI doesn't reach Qdrant, or the embedder fails | `docker logs open-webui`, then ask Qdrant's address several times. A `503` "No server is available" comes from a proxy, not from Qdrant |
| The model says it can't open web pages, many tool calls | the browser is missing in the container | `WEB_LOADER_ENGINE=playwright`, then recreate it |
| A model runs, but very slowly | it fell back to the CPU, or too many GPU processes | [FINDINGS.md](FINDINGS.md) sections 1 and 2 |

## Logs

| Part | Where |
|---|---|
| Every model request, with contents | inginx's request log in its web page |
| inginx itself | `journalctl -u inginx` |
| llama-swap | `journalctl -u llama-swap` |
| One model | `curl localhost:8080/logs/stream/<model>` on the GPU host |
| Recent model requests, with duration | `curl localhost:8080/api/metrics/activity` on the GPU host |
| Voice hangs | `~/tts/stuck.log` on the GPU host |
| Open WebUI | `docker logs open-webui` |

## Restarts

After a reboot everything returns by itself. llama-swap waits for the GPU and loads Qwen4, embedder, reranker and `voice-live`.

| Restart | Command | Interrupts |
|---|---|---|
| One model | `curl -X POST localhost:8080/api/models/unload/<model>`. It loads again when needed | requests to that model |
| All models | `sudo systemctl restart llama-swap` | everything, 20 to 40 s |
| inginx | `sudo systemctl restart inginx` | all running requests |
| Open WebUI | `docker restart open-webui` | running chats and calls |

## Updates

| Part | How | Afterwards |
|---|---|---|
| Open WebUI | by itself: Watchtower installs the newest `main` every 6 hours, **including big version jumps**. For fixed versions, name one in `compose.yaml` and leave Watchtower out | see [below](#after-an-open-webui-update) |
| SearXNG, sandbox | `docker compose pull && docker compose up -d`, `workspace/create.sh` | web search, a terminal command |
| inginx | [INGINX.md](INGINX.md#update) | one chat |
| Model settings | edit `llama-swap/config.yaml`, then `scripts/deploy-llama-swap-config.sh`. It keeps the old file as `config.yaml.bak-<time>` | `/running` shows the models again after 20 to 40 s |
| llama.cpp, sd.cpp, whisper.cpp | the build script with a newer commit. **Empty the prompt cache at every llama.cpp change** ([BUILD.md](BUILD.md)) | `eval/acceptance.py` |
| llama-swap | `scripts/build-llama-swap.sh <commit>` (keeps the old program as `llama-swap.bak`), restart the service | `/running`, one chat |
| Gateways and voice | copy the files again ([INSTALL.md](INSTALL.md#1-gpu-host), step 7), then unload the model that uses them | read-aloud, a call |

### After an Open WebUI update

Live calls and the filters were built for and tested with 0.14.3. After a version jump, try a question, a web page, a file from a knowledge base, and a call that you interrupt.
The filter that [announces tool calls](VOICE.md#the-filter-announce-tool-calls) relies on Open WebUI's internals and breaks most easily.

**Going back to an older Open WebUI** may fail, because a new version can change the database. Only a copy of the volume from before is a safe way back.

## Backups

The GPU host holds nothing unique. What you can't recreate:

| Host | What | How to copy it |
|---|---|---|
| Web host | volume `open-webui`: accounts, chats, files, all settings | stop the container, then copy the whole volume. While it runs, `webui.db` alone is not enough, because recent changes are in `webui.db-wal` |
| Web host | `.env`, `open-webui.env` (above all `WEBUI_SECRET_KEY`), `workspace/key.env`, volume `open-terminal` | |
| Gateway host | `/var/lib/inginx`: keys, settings, the log with every request | stop inginx, or use SQLite's backup function |
| Qdrant | snapshots of the collections `open-webui_…` | or embed everything again from the files, slowly |

These contain secrets and conversations. To move to new hosts, restore them before the first start and never run old and new Open WebUI on the same data.
Settings in the database win over variables, so change addresses in the admin page, too.

## Known limits

- **One request at a time** on the GPU. A 189,500-token prompt blocks everyone for about 3 minutes.
- **No guaranteed turn** for requests without priority while Priority requests keep coming ([INGINX.md](INGINX.md#queue-rules)).
- **The first answer after a pause** can take up to 30 s if Qwen4 has to load, read a long chat and search the web.
- **`voice-live` is written for speech-to-speech 1.1.0** and refuses to start with another version.
