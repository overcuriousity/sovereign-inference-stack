# Open WebUI

Tested with Open WebUI 0.14.3. It is used unchanged and only configured. Install: [INSTALL.md](INSTALL.md#3-web-host).

## Containers

| Container | Job | Networks | Updated by |
|---|---|---|---|
| `open-webui` | the interface, port 3000 on localhost | `open-webui-net`, `workspace-net` | Watchtower, every 6 hours |
| `searxng` | web search | `open-webui-net` | you |
| `open-terminal` | sandbox where the model runs commands: 3 GB RAM, 4 CPUs, no access to private networks | `workspace-net` | you |
| `watchtower` | updates only `open-webui` | | you |

nginx on the same host serves port 443, allows uploads of 100 MB and keeps WebSockets open for 24 h.

## Where settings live

**In the database, not in the variables.** Most container variables only count at the first start. After that, `webui.db` in the volume wins, so change things in the admin page.
Sign-in (`OAUTH_*`) is the exception: there the variables count.

These variables must be set:

| Variable | Why |
|---|---|
| `WEB_LOADER_ENGINE=playwright` | without it the container has no browser for web pages. Every page then fails, and Qwen4 looped through 69 requests in one answer |
| `WEBUI_SECRET_KEY` | without a fixed one, everybody is signed out when the container is recreated |
| `VECTOR_DB`, `QDRANT_URI`, `QDRANT_API_KEY`, `WEBUI_URL`, `CORS_ALLOW_ORIGIN` | vector store, address |
| `OAUTH_*`, `OPENID_*` | only for sign-in through an OpenID provider |
| `ENABLE_LOCAL_WEB_FETCH=true` | only if Open WebUI must call webhooks at internal addresses, for example a chat bridge in the same Docker network. Side effect: the model's web tool can open internal addresses, too |

To change a variable: edit `open-webui.env`, then `docker compose up -d`.

## Settings

Put your gateway under *Connections*: `https://llm.example.com/v1` with the key from inginx. Then:

| Area | Setting |
|---|---|
| Default model | `qwen4-35b-a3b`, thinking "high" |
| Titles, tags, follow-ups, search queries | the chat's own model without thinking, so no other model has to load. Autocomplete off |
| Embedding | `embeddinggemma-2`, batch 16, prefixes `task: search result \| query: ` and `title: none \| text: ` |
| Splitting | 800 tokens, 100 overlap, Markdown headers on |
| Document search | hybrid (30% keywords), 40 results, `qwen3-reranker-0.6b` keeps 8 |
| Vector store | 768 dimensions |
| Web search | SearXNG at `http://searxng:8080/search?q=<query>`, 10 results. Pages open in Playwright with a limit of 5 s, because one stuck page can block an answer |
| Tool search | on, by embeddings, plus the everyday tools as always loaded: `search_calendar_events`, `manage_calendar_event`, `search_tasks`, `manage_task`, `search_notes`, `manage_note`, `search_chats`, `update_memory`, `manage_automation`. Typical answer 10 to 11 s, 15 s without these nine |
| Decision models | off, because they would push Qwen4 off the GPU |
| Code | runs in the browser (pyodide) |
| Sub-agents | on, up to 30 rounds, with the three Qwen4 models |
| Summarise long chats at | 147,000 tokens (`qwen4-35b-a3b`), 48,000 (fast), 390,000 (512K), 98,000 (Muse), 48,000 (Inkling), 24,000 (Varloop), 1,400 (Talkie) |
| Terminal | the sandbox: `http://open-terminal:8000` with the key from `workspace/key.env`. Give it only to people you trust |
| Audio | see [VOICE.md](VOICE.md#settings-in-open-webui) |
| Images | `qwen-image-2.1-turbo` or `z-image-turbo` |

**Changing the embedding model, its prefixes or the splitting** makes existing vectors useless until everything is embedded again.
A text of more than 4,096 tokens fails the whole request to the embedder.

**Switch off the entries of helper models** (embedders, speech, `…-engine`, aliases), so that the model list stays short.
Open WebUI has no field for the context size, so it helps to write it into the name or description of an entry.

## Filters

The filters are Open WebUI functions. Add each file under *Admin → Functions* and switch it on for the models named here.

| File | For | Does |
|---|---|---|
| [`voice_call_answers.py`](../openwebui/voice_call_answers.py) | all models | short answers in calls, see [VOICE.md](VOICE.md#the-filter-voice-call-answers) |
| [`announce_tools.py`](../voice/announce_tools.py) | an extra entry, see below | says what the model looks up, see [VOICE.md](VOICE.md#the-filter-announce-tool-calls) |
| [`loop_count.py`](../openwebui/loop_count.py) | the Varloop entry | slider for the number of loops |
| [`chat_only.py`](../openwebui/chat_only.py) | Talkie | removes tools, skills, memories, files and web search |

### An entry for calls

A second entry based on `qwen4-35b-a3b` with thinking "low" and the filter "Announce tool calls" says in one sentence what it looks up before a slow tool runs. That suits calls, where silence is confusing.
Tools that are found through tool search get no sentence of their own.

### Loop slider

One entry can stand for the five models `tml-d24-varloop:1` to `:5`:

1. Create an entry based on `tml-d24-varloop:3`, and give it a control named `loops` from 1 to 5 under Open WebUI's `model_controls`. The slider then appears behind "Model controls" next to the model name.
2. Switch on the filter `loop_count` for it. It picks the matching model.
3. **Leave the five models themselves on**, but hidden. If the one with 3 loops is off, the entry fails with "Model not found".
4. Switch off titles, tags and follow-ups for it, because they would reload the model with 3 loops.

A system prompt saved on the entry has no effect. The filter changes the model inside Open WebUI's request, so try it after an update.

### Talkie without tools

Talkie has only 2,048 tokens, and tool descriptions alone fill them. Switching off the entry's capabilities isn't enough, because Open WebUI still sends tools that someone picks in the "+" menu.
The filter `chat_only` removes them. Still sent: skills mentioned in the message, system prompts of the user, and earlier messages.
