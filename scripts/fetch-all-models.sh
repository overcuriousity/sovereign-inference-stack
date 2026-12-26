#!/usr/bin/env bash
# Download every model in models/manifest.tsv into ~/models/<repo>/<path>, in the listed version and with a checksum test.
# Resumable, skips existing files. With --check: only test the files that are there (reads all 152 GB).
set -euo pipefail
cd "$(dirname "$0")/.."
if [ "${1:-}" = --check ]; then
  grep -vE '^\s*(#|$)' models/manifest.tsv | awk -F'\t' '{print $5 "  " $1 "/" $2}' | (cd "$HOME/models" && sha256sum -c -)
  exit
fi
grep -vE '^\s*(#|$)' models/manifest.tsv | while IFS=$'\t' read -r repo path _size _used sum rev; do
  scripts/fetch-model.sh "$repo" "$path" "$sum" "$rev"
done
