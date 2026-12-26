#!/usr/bin/env bash
# Fill in, validate and install llama-swap/config.yaml. llama-swap runs with -watch-config, so installing the file
# triggers a reload. NOTE: a reload restarts EVERY model in this fork (~40 s of downtime for the resident set).
set -euo pipefail
cd "$(dirname "$0")/.."
NEW=$(mktemp); trap 'rm -f "$NEW"' EXIT
scripts/render.sh llama-swap/config.yaml > "$NEW"
. ./local.env
DEST=$SERVICE_HOME/llama-swap/config.yaml
/usr/local/bin/llama-swap -validate -config "$NEW"
if [ -f "$DEST" ]; then
  if cmp -s "$NEW" "$DEST"; then echo "already installed"; exit; fi
  sudo cp -a "$DEST" "$DEST.bak-$(date +%Y%m%d-%H%M%S)"
fi
sudo install -D -o root -g root -m 664 "$NEW" "$DEST"
systemctl is-active --quiet llama-swap || { sudo systemctl reset-failed llama-swap; sudo systemctl start llama-swap; }     # first install
echo "installed; watch it reload: curl -s localhost:8080/running"
