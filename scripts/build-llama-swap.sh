#!/usr/bin/env bash
# Build our llama-swap fork with web interface and install it to /usr/local/bin (asks for sudo). Needs Go and Node 22.
# Tested with v285-60-g768a62.
# usage: scripts/build-llama-swap.sh [git-ref]
set -euo pipefail
REF=${1:-768a62cf8c0d956c951043ad328cbad0191b2865}
SRC=$HOME/llama-swap/llama-swap
export PATH=$PATH:/usr/local/go/bin
[ -d "$SRC" ] || git clone https://github.com/overcuriousity/llama-swap "$SRC"
cd "$SRC" && git fetch --tags origin && git checkout --detach "$REF"
make native
[ -f /usr/local/bin/llama-swap ] && sudo cp -a /usr/local/bin/llama-swap /usr/local/bin/llama-swap.bak
sudo install -m 755 build/llama-swap-linux-amd64 /usr/local/bin/llama-swap
/usr/local/bin/llama-swap -version
echo "Installed. A running service keeps the old program until: sudo systemctl restart llama-swap (restarts every model)"
