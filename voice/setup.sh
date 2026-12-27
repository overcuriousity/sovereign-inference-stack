#!/usr/bin/env bash
# Install the live voice server into ~/speech-to-speech (CPU only, ~2.5 GB) and copy our files next to it.
# Can be repeated, for example after an interrupted download.
set -euo pipefail
cd "$(dirname "$0")"
DEST=$HOME/speech-to-speech
mkdir -p "$DEST"
[ -d "$DEST/.venv" ] || python3 -m venv "$DEST/.venv"
"$DEST/.venv/bin/pip" install -q -r requirements.txt
install -m 644 serve.py "$DEST/"
if [ -f thorsten.wav ]; then install -m 644 thorsten.wav "$DEST/"; fi      # the voice sample is not in the repo, docs/VOICE.md
mkdir -p "$HOME/tts" && install -m 644 ../tts/tts_common.py "$HOME/tts/"      # serve.py uses it

# The same three downloads that speech-to-speech 1.1.0 makes at its first start. Here, because serve.py goes offline as
# soon as ~/speech-to-speech/hf/hub exists, and because a start needs llama-swap with speech recognition and the voice.
HF_HOME=$DEST/hf TORCH_HOME=$DEST/torch "$DEST/.venv/bin/python" - <<'PY'
import nltk, torch
from huggingface_hub import hf_hub_download
hf_hub_download("pipecat-ai/smart-turn-v3", "smart-turn-v3.2-cpu.onnx")
torch.hub.load("snakers4/silero-vad:master", "silero_vad", trust_repo=True, skip_validation=True)
for name in ("punkt_tab", "averaged_perceptron_tagger_eng"):
    if not nltk.download(name):
        raise SystemExit(f"nltk: {name} failed")
PY
# The files the running server was tested with. A different one isn't necessarily wrong, but the first suspect if calls misbehave.
cd "$DEST" && sha256sum -c - <<'SUMS' || echo "a model differs from the one this was tested with"
07b3e9d41c520f59db3ca3f38fb944eb87e641bc3108ba14254f062b3fd9b24a  torch/hub/snakers4_silero-vad_master/src/silero_vad/data/silero_vad.jit
SUMS
sha256sum hf/hub/models--pipecat-ai--smart-turn-v3/snapshots/*/smart-turn-v3.2-cpu.onnx | grep -q ^2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f \
  || echo "Smart Turn differs from the one this was tested with"
echo "Installed. llama-swap starts it as voice-live."
[ -f "$DEST/thorsten.wav" ] || echo "STILL MISSING: the voice sample $DEST/thorsten.wav. Without it nothing is spoken, see docs/VOICE.md"
