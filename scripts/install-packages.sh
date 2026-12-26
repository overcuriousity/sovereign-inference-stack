#!/usr/bin/env bash
# Everything the builds and gateways need on a fresh Ubuntu Server 24.04 (run with sudo): kernel, tools, Node 22, Go, ROCm 10.2.
# Collected from a running machine (docs/SYSTEM.md); the script itself was not run on an empty one yet.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root (sudo $0)"; exit 1; }
GPU=${GPU:-gfx1030}        # RX 6800 XT. Another card also needs changes in scripts/build-*.sh and llama-swap/config.yaml
export DEBIAN_FRONTEND=noninteractive
install -d /etc/apt/keyrings
apt-get update
apt-get install -y curl gnupg ca-certificates

# AMD's key, fingerprint D0F004A0025A1145C7807FCD0701EAC4D5E02107
curl -fsSL https://stable.repo.amd.com/rocm/gpg/packages.gpg | gpg --dearmor --yes -o /etc/apt/keyrings/amdrocm.gpg
gpg --show-keys --with-colons /etc/apt/keyrings/amdrocm.gpg | grep -q '^fpr:.*D0F004A0025A1145C7807FCD0701EAC4D5E02107:' \
  || { echo "AMD's signing key has changed, check it before going on"; exit 1; }
cat > /etc/apt/sources.list.d/amdrocm-stable.sources <<'SRC'
Types: deb
URIs: https://stable.repo.amd.com/rocm/core/packages/ubuntu2404/
Suites: stable
Components: main
Architectures: amd64
Signed-By: /etc/apt/keyrings/amdrocm.gpg
SRC

curl -fsSL https://deb.nodesource.com/gpgkey/nodesource.gpg.key | gpg --dearmor --yes -o /etc/apt/keyrings/nodesource.gpg
cat > /etc/apt/sources.list.d/nodesource.sources <<'SRC'
Types: deb
URIs: https://deb.nodesource.com/node_22.x
Suites: nodistro
Components: main
Architectures: amd64
Signed-By: /etc/apt/keyrings/nodesource.gpg
SRC

apt-get update
apt-get install -y linux-generic-hwe-24.04 build-essential cmake git jq patchelf ffmpeg python3-venv libssl-dev cron nodejs
apt-get install -y --no-install-recommends \
  amdrocm-core-dev10.2-"$GPU" amdrocm-blas10.2-"$GPU" amdrocm-blas-dev10.2 amdrocm-amdsmi10.2

# Go, for llama-swap. Any version from 1.21 on fetches the one that go.mod asks for.
if [ ! -x /usr/local/go/bin/go ]; then
  V=go1.27.3.linux-amd64.tar.gz
  curl -fsSL -o "/tmp/$V" "https://go.dev/dl/$V"
  tar -C /usr/local -xzf "/tmp/$V" && rm "/tmp/$V"
fi
echo "Done. Next: scripts/install-system.sh, then reboot."
