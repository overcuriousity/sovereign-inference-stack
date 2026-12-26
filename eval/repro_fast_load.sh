#!/bin/bash
# Needs the speech clips that the first run of acceptance.py makes in fixtures/.
# Reproduces the qwen4-35b-a3b-fast load crash (docs/FINDINGS.md): several small GPU models + a 1024² image resident,
# then a cold load of the fast LLM. usage: repro_fast_load.sh N label   (needs sudo for dmesg)
N=${1:-3}; L=${2:-run}; F=$(cd "$(dirname "$0")" && pwd)/fixtures
f0=$(sudo dmesg | grep -c 'page fault'); ok=0; bad=0
for i in $(seq $N); do
  curl -s -m 300 -o /dev/null localhost:8080/v1/audio/transcriptions -F file=@$F/en.flac -F model=cohere-transcribe-2.0
  curl -s -m 300 -o /dev/null localhost:8080/infill -H 'Content-Type: application/json' -d '{"model":"fim","input_prefix":"def a():\n    ","input_suffix":"\n","n_predict":8}'
  curl -s -m 300 -o /dev/null localhost:8080/v1/embeddings -H 'Content-Type: application/json' -d '{"model":"embeddinggemma:300m","input":"x"}'
  curl -s -m 300 -o /dev/null localhost:8080/v1/embeddings -H 'Content-Type: application/json' -d '{"model":"qwen3-embedding-0.6b","input":"x"}'
  curl -s -m 300 -o /dev/null -w "$L $i image %{http_code} %{time_total}s\n" localhost:8080/v1/images/generations -H 'Content-Type: application/json' -H "Origin: http://gpu.example.com:8080" -d '{"model":"qwen-image-2.1-turbo","prompt":"a red apple","size":"1024x1024"}'
  r=$(curl -s localhost:8080/running | python3 -c 'import json,sys;print(",".join(m["model"] for m in json.load(sys.stdin)["running"]))')
  c=$(curl -s -m 300 -o /dev/null -w '%{http_code} %{time_total}s' localhost:8080/v1/chat/completions -H 'Content-Type: application/json' -d '{"model":"qwen4-35b-a3b-fast:nothink","messages":[{"role":"user","content":"hi"}],"max_tokens":8}')
  echo "$L $i fast $c   (resident before: $r)"; case "$c" in 200*) ok=$((ok+1));; *) bad=$((bad+1));; esac
done
f1=$(sudo dmesg | grep -c 'page fault'); echo "$L RESULT ok=$ok failed=$bad new_page_fault_lines=$((f1-f0))"
