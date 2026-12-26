#!/usr/bin/env bash
# Install the system-level tuning from etc/ onto the host (run with sudo from the repo root).
# Idempotent. A reboot is needed for the amdgpu module option (num_kcq) to take effect.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root (sudo $0)"; exit 1; }
cd "$(dirname "$0")/.."
install -m 644 etc/modprobe.d/amdgpu-kcq.conf /etc/modprobe.d/
install -m 644 etc/udev/rules.d/60-inference-readahead.rules /etc/udev/rules.d/
install -m 644 etc/sysctl.d/99-inference.conf /etc/sysctl.d/
unit=$(scripts/render.sh etc/systemd/system/llama-swap.service)
printf '%s\n' "$unit" > /etc/systemd/system/llama-swap.service
install -d /etc/systemd/system/llama-swap.service.d
install -m 644 etc/systemd/system/llama-swap.service.d/*.conf /etc/systemd/system/llama-swap.service.d/
sysctl --system >/dev/null
udevadm control --reload && udevadm trigger --subsystem-match=block --action=change
systemctl daemon-reload
systemctl enable llama-swap
update-initramfs -u            # so that num_kcq applies whether amdgpu loads early or late
echo "llama-swap fails to start until its program and config are installed; deploy-llama-swap-config.sh starts it."
echo "Installed. Reboot, then check: cat /sys/module/amdgpu/parameters/num_kcq  (2)"
echo "and: grep num_cp_queues /sys/class/kfd/kfd/topology/nodes/1/properties  (14)"
