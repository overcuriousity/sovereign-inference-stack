#!/usr/bin/env python3
"""OpenAI-compatible /v1/audio/speech gateway in front of a ZONOS3 or Qwen3-TTS llama-server (stdlib only).

llama-server's ZONOS endpoint alone is not usable by OpenAI clients:
  * it only knows its 27 preset voices (OpenAI names like "coral" -> HTTP 400)
  * it only returns wav/pcm (OpenAI's default response_format mp3 -> HTTP 400)
  * it stops after the model's max frames (~33 s of audio) and returns HTTP 200 with the rest of the text missing
This gateway maps OpenAI voices to a ZONOS voice for the detected language and gender, splits long input
into sentence chunks, synthesises them one by one, joins the audio and encodes it (mp3/opus/aac/flac/wav/pcm).

The engine is reached through llama-swap (default http://127.0.0.1:8080/upstream/zonos3-mini-engine), so
llama-swap still loads/evicts it like any other model.

With --speaker the engine is Qwen3-TTS, which has no voices of its own: it clones the voice of that WAV file, which goes
along with every engine call, and the "voice" of the request is ignored.
"""
from __future__ import annotations

import argparse
import base64
import glob
import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tts_common as tc  # noqa: E402

# Native ZONOS3-Mini preset voices per language: (female, male)
NATIVE = {
    "de": ("Liesel_de_F_1", "Wolfgang_de_M_1"),
    "en": ("Savannah_en-American_F_1", "Wyatt_en-American_M_1"),
    "fr": (None, "Gaspard_fr_M_1"),
    "it": ("Ginevra_it_F_1", "Lorenzo_it_M_1"),
    "es": ("Ximena_es_F_1", "Rodrigo_es_M_1"),
    "pt": ("Leonor_pt_F_1", "Thiago_pt_M_1"),
    "zh": ("Meilin_zh-energetic_F_1", "Haoran_zh-energetic_M_1"),
    "ko": ("Seoyeon_ko_F_1", "Minjun_ko_M_1"),
    "hi": ("Ananya_hi_F_1", "Arjun_hi_M_1"),
    "te": ("Sravya_te_F_1", "Chaitanya_te_M_1"),
}
# English text: give each OpenAI voice its own ZONOS voice
OPENAI_EN = {
    "alloy": "Savannah_en-American_F_1", "coral": "Imogen_en-British_F_1", "nova": "Savannah_en-American_F_1",
    "sage": "Imogen_en-British_F_1", "shimmer": "Savannah_en-American_F_1", "marin": "Imogen_en-British_F_1",
    "ash": "Wyatt_en-American_M_1", "echo": "Rupert_en-British_M_1", "fable": "Cillian_en-Irish_M_1",
    "onyx": "Thaddeus_en-announcervoice_M_1", "ballad": "Rupert_en-British_M_1", "verse": "Wyatt_en-American_M_1",
    "cedar": "Cillian_en-Irish_M_1",
}
# languages without a native voice of that gender: neutral voice (ZONOS speaks all 43 languages with any voice)
FALLBACK = {"f": "Imogen_en-British_F_1", "m": "Rupert_en-British_M_1"}

QWEN3_LANGS = {"de", "en", "zh", "ja", "ko", "fr", "ru", "pt", "es", "it"}

ARGS: argparse.Namespace
SPEAKER: dict[str, str] = {}   # --speaker: the voice sample and its text
_voices: set[str] = set()
_voices_lock = threading.Lock()
_engine_lock = threading.Lock()


def engine_voices() -> set[str]:
    global _voices
    with _voices_lock:
        if not _voices:
            with urllib.request.urlopen(ARGS.engine + "/props", timeout=300) as r:
                _voices = set(json.load(r).get("voices") or [])
        return _voices


def resolve_voice(voice: str, lang: str) -> str:
    v = (voice or "").strip()
    if v in engine_voices():
        return v
    key = v.lower()
    if key in ("", "default"):
        key = "alloy"
    if key in ("female", "f", "male", "m"):
        gender = key[0]
    elif key in tc.OPENAI_VOICES:
        gender = tc.OPENAI_VOICES[key]
        if lang == "en":
            return OPENAI_EN[key]
    else:
        raise ValueError(
            f"unknown voice {voice!r}: use an OpenAI voice ({', '.join(sorted(tc.OPENAI_VOICES))}) "
            f"or a ZONOS voice ({', '.join(sorted(engine_voices()))})")
    native = NATIVE.get(lang, (None, None))[0 if gender == "f" else 1]
    return native or FALLBACK[gender]


GPU = "/sys/class/drm/card*/device/"
OPEN_CARD = """import ctypes as c; h = c.CDLL("/opt/rocm/core/lib/libamdhip64.so.7"); p = c.c_void_p(); n = c.c_size_t(4096)
h.hipMalloc(c.byref(p), n); h.hipMemset(p, 0, n); h.hipDeviceSynchronize()"""


def unstick(done: threading.Event) -> None:
    """Sometimes the card stops fetching jobs, and a sentence (normally about 1 s, at most 2.3 s) never ends. A new program on
    the card frees it, sometimes only at the second try (docs/FINDINGS.md 12). Waiting for the engine to load does not count.
    Each time is noted in stuck.log."""
    swap, name = ARGS.engine.split("/upstream/")
    start, wait, tries = time.time(), 2.5, []
    while not done.wait(wait):
        with urllib.request.urlopen(swap + "/running", timeout=5) as r:
            if not any(m["model"] == name and m["state"] == "ready" for m in json.load(r)["running"]):
                wait = 2.5
                continue
        load, watt = (int(open(glob.glob(GPU + f)[0]).read()) for f in ("gpu_busy_percent", "hwmon/hwmon*/power1_average"))
        tries.append(f"{time.time() - start:.1f} s ({load}% {watt / 1e6:.0f} W)")
        subprocess.run([sys.executable, "-c", OPEN_CARD], timeout=10)
        wait = 0.9
    if tries:
        with open(Path(__file__).with_name("stuck.log"), "a") as f:
            print(time.strftime("%F %T"), f"sentence took {time.time() - start:.1f} s, opened the card at", ", ".join(tries), file=f)


def ask_engine(body: bytes) -> bytes:
    """The engine's WAV. One request at a time, so that llama-swap's requestTimeout, which stops an engine that hangs,
    counts only its own work. After such a stop (or a crash) the sentence is asked for once more, which starts it again."""
    req = urllib.request.Request(ARGS.engine + "/v1/audio/speech", body, {"Content-Type": "application/json"})
    with _engine_lock:
        for last in (False, True):
            done = threading.Event()
            threading.Thread(target=unstick, args=(done,), daemon=True).start()
            try:
                with urllib.request.urlopen(req, timeout=600) as r:
                    return r.read()
            except OSError as e:
                if last or isinstance(e, urllib.error.HTTPError) and e.code < 500:
                    raise
                print(f"engine failed ({e}), trying again", flush=True)
            finally:
                done.set()


def synthesize(text: str, voice: str, lang: str, extra: dict) -> tuple[bytes, int]:
    frames, rate, gap = [], None, None
    for chunk in tc.split_text(text, ARGS.max_chars):
        body = {"input": chunk, "lang": lang, "response_format": "wav", **({"voice": voice} if voice else {}), **extra}
        pcm, sr, ch, width = tc.wav_to_pcm(ask_engine(json.dumps(body).encode()))
        if ch != 1 or width != 2:
            raise RuntimeError(f"unexpected engine audio: {ch} channels, {width * 8} bit")
        if rate is None:
            rate, gap = sr, tc.silence(sr, ARGS.gap)
        elif frames:
            frames.append(gap)
        frames.append(pcm)
    return b"".join(frames), rate or 44100


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *a):  # quiet; llama-swap records requests
        pass

    def _send(self, code: int, body: bytes, ctype: str = "application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, code: int, msg: str):
        self._send(code, json.dumps({"error": {"code": code, "message": msg, "type": "invalid_request_error"}}).encode())

    def do_GET(self):
        if self.path == "/health":
            self._send(200, b'{"status":"ok"}')
        elif self.path == "/v1/models":
            self._send(200, json.dumps({"object": "list", "data": [{"id": ARGS.model_id, "object": "model"}]}).encode())
        elif self.path == "/voices":
            self._send(200, json.dumps({"openai": sorted(tc.OPENAI_VOICES), "zonos": [] if SPEAKER else sorted(engine_voices())}).encode())
        else:
            self._error(404, "not found")

    def do_POST(self):
        if self.path.rstrip("/") not in ("/v1/audio/speech", "/audio/speech"):
            return self._error(404, "not found")
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        except json.JSONDecodeError:
            return self._error(400, "body must be JSON")
        text = str(req.get("input") or "").strip()
        if not text:
            return self._error(400, "input must not be empty")
        fmt = req.get("response_format") or "mp3"
        if fmt not in tc.FORMATS:
            return self._error(400, f"response_format must be one of {sorted(tc.FORMATS)}")
        lang = (req.get("lang") or req.get("language") or "").lower()[:2] or tc.detect_language(text, "de" if SPEAKER else "en")
        if SPEAKER:
            lang = lang if lang in QWEN3_LANGS else "de"
            text = tc.spell_units(text, lang)
        extra = {k: req[k] for k in ("seed", "temperature", "speaker_ref_b64", "speaker_ref_text") if k in req}
        try:
            extra = {**SPEAKER, **extra} if "speaker_ref_b64" not in extra else extra
            voice = "" if "speaker_ref_b64" in extra else resolve_voice(str(req.get("voice") or ""), lang)
            frames, rate = synthesize(text, voice, lang, extra)
            audio = tc.encode(frames, rate, fmt, float(req.get("speed") or 1.0))
        except ValueError as e:
            return self._error(400, str(e))
        except urllib.error.HTTPError as e:
            return self._send(e.code, e.read() or b"{}")
        except Exception as e:  # engine unreachable, ffmpeg failure, ...
            return self._error(500, f"{type(e).__name__}: {e}")
        self._send(200, audio, tc.FORMATS[fmt])


def main():
    global ARGS
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--engine", default="http://127.0.0.1:8080/upstream/zonos3-mini-engine")
    p.add_argument("--model-id", default="zonos3-mini")
    p.add_argument("--max-chars", type=int, default=260, help="max characters per engine call (~33 s audio cap)")
    p.add_argument("--gap", type=float, default=0.18, help="seconds of silence between chunks")
    p.add_argument("--speaker", help="WAV file of the voice to clone, below 10 s (Qwen3-TTS)")
    p.add_argument("--speaker-text", default=tc.THORSTEN_TEXT, help="what is said in it")
    ARGS = p.parse_args()
    if ARGS.speaker:
        SPEAKER.update(speaker_ref_b64=base64.b64encode(Path(ARGS.speaker).read_bytes()).decode(), speaker_ref_text=ARGS.speaker_text)
    ThreadingHTTPServer((ARGS.host, ARGS.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
