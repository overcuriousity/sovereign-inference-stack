# Build it yourself

From empty machines to the running stack. The steps were collected from a running installation. **They were never carried out from beginning to end on empty machines**, so expect small surprises, and please report them.

## What you need

| What | For |
|---|---|
| An AMD RX 6800 XT (16 GB) | everything here is built and measured for it. For another card, replace `gfx1030` in `scripts/`, measure the memory numbers (`capacities`, `pools`) in `llama-swap/config.yaml` again, and expect to choose other models. NVIDIA needs other builds altogether |
| Three hosts | sizes in [STACK.md](STACK.md#the-parts). Ubuntu 24.04 for the GPU host, Debian 13 for the others |
| Two names with certificates | `chat.example.com` for Open WebUI, `llm.example.com` for the gateway. Microphone and calls need HTTPS in the browser |
| Qdrant | address and API key. Version 1.21.0 worked. Open WebUI creates its collections itself |
| An OpenID provider | optional, for signing in |
| A firewall | the web host reaches the gateway, Qdrant and the internet. The gateway reaches port 8080 of the GPU host, and nobody else does |

If more proxies are in front, they must pass WebSockets, allow uploads of 100 MB, and tolerate long silence: reading a very long prompt sends nothing for minutes.

## 1. GPU host

1. Install Ubuntu Server 24.04. Create a user with sudo, add it to the groups `video` and `render`, and clone this repository as that user.
2. `cp local.env.example local.env`, then fill in the user's home and the host's name. The scripts put them into the config and the service.
3. `sudo scripts/install-packages.sh`: kernel, build tools, ffmpeg, Node, Go and ROCm 10.2.
4. `sudo scripts/install-system.sh` and reboot. llama-swap fails to start until step 9, that is expected. Then check:
   - `/sys/module/amdgpu/parameters/num_kcq` reads `2`;
   - `num_cp_queues` in `/sys/class/kfd/kfd/topology/nodes/1/properties` reads `14`.
5. Build the programs: `scripts/build-llama-cpp.sh`, `build-sd-cpp.sh`, `build-whisper-cpp.sh`, `build-llama-swap.sh`. Without an argument they build exactly the versions this was tested with ([BUILD.md](BUILD.md)).
6. Download the models: `scripts/fetch-all-models.sh` (152 GB, checked against the hashes in `models/manifest.tsv`). The whisper script has already fetched its own 3 GB. **Look at the licences of the models you use**, `qwen-image-2.1-turbo` for example is non-commercial.
7. Install the gateways and the voice server:
   - `mkdir -p ~/compat ~/tts && cp compat/compat_gateway.py ~/compat/ && cp tts/*.py ~/tts/`
   - Put a [voice sample](VOICE.md#the-voice-sample) at `voice/thorsten.wav`, then run `voice/setup.sh`
8. Create the folder for Qwen4's prompt cache and its cron line ([SYSTEM.md](SYSTEM.md#prompt-cache-on-disk-qwen4)).
9. `scripts/deploy-llama-swap-config.sh` installs the config and starts llama-swap. `curl -s localhost:8080/running` then shows the four models that load at startup.
10. Run the acceptance sweep. It swaps models in and out for 11 to 40 minutes and exits 0 only if every check passes:

        python3 -m venv --system-site-packages .venv && .venv/bin/pip install openai pyyaml pillow
        .venv/bin/python eval/acceptance.py --json results.json      # --only REGEX for a part

## 2. Gateway host

1. Debian 13 with nginx. Copy [`gateway-host/nginx-gateway.conf.example`](../gateway-host/nginx-gateway.conf.example) to `/etc/nginx/sites-available/`, set the name and the certificate's paths, link it in `sites-enabled`, `nginx -t`, reload.
2. Install inginx: download its [`install.sh`](https://github.com/overcuriousity/inginx/blob/main/install.sh), read it, and run it as root with `INGINX_VERSION=v2026.12.9 INGINX_NO_START=1`.
3. Put [`gateway-host/inginx.toml`](../gateway-host/inginx.toml) into `/var/lib/inginx`, then `systemctl start inginx`.
4. Open the setup address from `journalctl -u inginx | grep setup` and add the backend `http://gpu.example.com:8080/v1` with **one request at once**.
5. Set queues and priority as in [INGINX.md](INGINX.md#settings), and create a key for Open WebUI.
6. Check: with that key, `https://llm.example.com/v1/models` lists the models.

## 3. Web host

1. Debian 13 with nginx, and Docker from `download.docker.com` with the compose plugin. Clone this repository.
2. Copy [`webui-host/nginx-webui.conf.example`](../webui-host/nginx-webui.conf.example) to `/etc/nginx/sites-available/`, set the name and the certificate's paths, link it, reload.
3. In `webui-host/`: `cp .env.example .env && cp open-webui.env.example open-webui.env`, fill them in, `chmod 600` both.
4. `docker compose up -d`. SearXNG was tried with exactly these files; Open WebUI ran with the same settings, but was not started from this compose file yet.
5. The sandbox where the model runs commands: `DNS_SERVER=<your resolver> ./workspace/create.sh`. It blocks all private addresses except that resolver. Its key is then in `workspace/key.env`.
6. Open `https://chat.example.com`. The first account becomes admin. Go through the settings in [OPEN-WEBUI.md](OPEN-WEBUI.md#settings) and [VOICE.md](VOICE.md#settings-in-open-webui).

## 4. Check

1. A question, one that needs a web page, and one about an uploaded file.
2. An image, dictation, read-aloud.
3. A live call: speak, then interrupt the answer.

If something fails, [OPERATIONS.md](OPERATIONS.md#find-the-broken-part) finds the broken part.
