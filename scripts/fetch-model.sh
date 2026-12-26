#!/bin/bash
# usage: fetch-model.sh <hf-repo> <path-in-repo> [<sha256> [<commit>]]   -> ~/models/<repo>/<path>
set -e
repo="$1"; path="$2"; sum="$3"; rev="${4:-main}"; dest="$HOME/models/$repo/$path"
[ -f "$dest" ] && { echo "HAVE $repo/$path"; exit 0; }
mkdir -p "$(dirname "$dest")"
url="${HF_ENDPOINT:-https://huggingface.co}/$repo/resolve/$rev/$path"
for i in 1 2 3 4 5; do
  if curl -fL --retry 5 --retry-delay 5 -C - -s -o "$dest.part" "$url"; then
    if [ -n "$sum" ] && ! echo "$sum  $dest.part" | sha256sum -c --quiet -; then
      echo "WRONG CHECKSUM $repo/$path, kept as $dest.part. Delete that file before trying again."; exit 1
    fi
    mv "$dest.part" "$dest"; echo "OK $repo/$path $(du -h "$dest"|cut -f1)"; exit 0
  fi
  sleep 5
done
echo "FAIL $repo/$path"; exit 1
