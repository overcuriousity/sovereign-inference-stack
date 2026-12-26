#!/bin/bash
# (Re)creates the workspace. Files in /home/user (volume "open-terminal") are kept.
# usage: DNS_SERVER=192.0.2.53 ./create.sh      the resolver the container may ask; all other private addresses are blocked
set -eu
cd "$(dirname "$0")"
: "${DNS_SERVER:?address of the DNS server, for example from /etc/resolv.conf}"
[ -f key.env ] || (umask 077; echo "OPEN_TERMINAL_API_KEY=$(openssl rand -hex 32)" > key.env)
docker network inspect workspace-net >/dev/null 2>&1 || docker network create workspace-net >/dev/null
docker network inspect workspace-net -f '{{range $k,$v := .Containers}}{{$v.Name}} {{end}}' | grep -qw open-webui || docker network connect workspace-net open-webui
if docker container inspect open-terminal >/dev/null 2>&1; then docker rm -f open-terminal >/dev/null; fi
docker run -d --name open-terminal --hostname workspace --restart unless-stopped \
  --network workspace-net --user root --cap-add NET_ADMIN --cap-drop NET_RAW --cap-drop MKNOD \
  --memory 3g --memory-swap 3g --cpus 4 --pids-limit 1024 --shm-size 256m \
  --log-opt max-size=10m --log-opt max-file=2 \
  --env-file key.env -e OPEN_TERMINAL_ENABLE_AGENTS=false -e DNS_SERVER="$DNS_SERVER" \
  -v open-terminal:/home/user -v "$PWD/start.sh:/start.sh:ro" \
  --entrypoint /bin/bash ghcr.io/open-webui/open-terminal:latest /start.sh
