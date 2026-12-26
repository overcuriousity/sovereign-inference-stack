#!/usr/bin/env python3
"""Acceptance sweep: every model id, alias and parameter id in the llama-swap config, through llama-swap,
with the requests real clients send (official OpenAI Python SDK defaults, browser Origin headers, long inputs,
every documented format), checking the CONTENT of each answer, not only the HTTP status.

usage:  python acceptance.py [--base http://127.0.0.1:8080] [--config ~/llama-swap/config.yaml]
                             [--only REGEX] [--json results.json]
needs:  pip install openai pyyaml pillow; ffmpeg on PATH
exit:   0 if no FAIL. Results: PASS, FAIL, LIMIT (documented limitation, see docs), INFO (measurement only).

The sweep loads and unloads models (expect cold starts for other clients while it runs, ~30-40 min).
At the end it reloads the preloaded set and checks that the GPU goes back to idle.
"""
from __future__ import annotations

import argparse
import base64
import concurrent.futures as cf
import io
import json
import math
import re
import struct
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
import wave
from pathlib import Path

import yaml
from openai import OpenAI
from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
FIX = HERE / "fixtures"
REF_EMBED = HERE / "fixtures" / "embeddinggemma-300m.reference.json"
BROWSER_ORIGIN = "http://gpu.example.com:8080"

ap = argparse.ArgumentParser()
ap.add_argument("--base", default="http://127.0.0.1:8080")
ap.add_argument("--config", default=str(Path.home() / "llama-swap/config.yaml"))
ap.add_argument("--only", default="", help="regex on test names")
ap.add_argument("--json", default="")
ap.add_argument("--tmp", default="/tmp")
A = ap.parse_args()
BASE = A.base.rstrip("/")
TMP = Path(A.tmp)
CLIENT = OpenAI(base_url=BASE + "/v1", api_key="sk-acceptance", timeout=1200, max_retries=0)

RESULTS: list[dict] = []
TESTED_IDS: set[str] = set()


class Limit(Exception):
    """a documented limitation, reported separately from failures"""


class Info(Exception):
    """a measurement / note, not a pass/fail verdict"""


def test(name: str, ids: str | list[str]):
    """decorator-free runner: test(name, ids)(fn) runs fn now and records the result"""
    ids = [ids] if isinstance(ids, str) else ids

    def run(fn):
        if A.only and not re.search(A.only, name):
            return
        TESTED_IDS.update(ids)
        t0 = time.time()
        status, detail = "PASS", ""
        try:
            detail = fn() or ""
        except AssertionError as e:
            status, detail = "FAIL", str(e) or "assertion failed"
        except Limit as e:
            status, detail = "LIMIT", str(e)
        except Info as e:
            status, detail = "INFO", str(e)
        except Exception as e:  # noqa: BLE001
            status = "FAIL"
            detail = f"{type(e).__name__}: {str(e)[:400]}"
            if not str(e):
                detail += " " + traceback.format_exc(limit=2)[-300:]
        dt = time.time() - t0
        RESULTS.append({"test": name, "ids": ids, "status": status, "seconds": round(dt, 2), "detail": str(detail)[:600]})
        print(f"{status:5s} {dt:7.1f}s  {name}  {str(detail)[:220]}", flush=True)

    return run


# ── helpers ───────────────────────────────────────────────────────────────────────────────────────

def http(method: str, path: str, body=None, headers=None, timeout=1200, raw=False):
    data = json.dumps(body).encode() if isinstance(body, (dict, list)) else body
    h = {"Content-Type": "application/json"} if isinstance(body, (dict, list)) else {}
    h.update(headers or {})
    req = urllib.request.Request(BASE + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            payload = r.read()
            return r.status, dict(r.headers), (payload if raw else _json(payload))
    except urllib.error.HTTPError as e:
        payload = e.read()
        return e.code, dict(e.headers), (payload if raw else _json(payload))


def _json(b: bytes):
    try:
        return json.loads(b)
    except Exception:  # noqa: BLE001
        return b.decode(errors="replace")[:500]


def reasoning_of(msg) -> str:
    extra = getattr(msg, "model_extra", None) or {}
    return getattr(msg, "reasoning_content", None) or extra.get("reasoning_content") or ""


def no_think_tags(text: str):
    assert "<think>" not in (text or "") and "</think>" not in (text or ""), f"<think> leaked into content: {text[:120]!r}"


def decode_audio(data: bytes, rate=16000) -> bytes:
    """any container -> 16-bit mono PCM at rate (ffmpeg), so the length of the audio is measured truthfully"""
    p = subprocess.run(["ffmpeg", "-v", "error", "-i", "pipe:0", "-f", "s16le", "-ac", "1", "-ar", str(rate), "pipe:1"],
                       input=data, capture_output=True)
    assert p.returncode == 0, f"audio does not decode: {p.stderr.decode()[:200]}"
    return p.stdout


def transcribe(pcm16k: bytes, language: str | None = None) -> str:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(pcm16k)
    buf.seek(0)
    kw = {"language": language} if language else {}
    return CLIENT.audio.transcriptions.create(model="whisper-1", file=("speech.wav", buf.read()), **kw).text


def convert_fixture(src: Path, ext: str, extra=()) -> bytes:
    out = TMP / f"acc_{src.stem}.{ext}"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), *extra, str(out)], check=True)
    return out.read_bytes()


def words(s: str) -> list[str]:
    return re.findall(r"[a-zäöüß0-9]+", s.lower())


def cos(a, b):
    return sum(x * y for x, y in zip(a, b)) / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


def png_data_uri(img: Image.Image) -> str:
    buf = io.BytesIO(); img.save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def text_image(text: str, bg="white", fg="black") -> Image.Image:
    img = Image.new("RGB", (512, 256), bg)
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.load_default(size=96)
    except TypeError:
        font = ImageFont.load_default()
    d.text((40, 70), text, fill=fg, font=font)
    return img


def solid(color: str) -> Image.Image:
    return Image.new("RGB", (256, 256), color)


CFG = yaml.safe_load(open(A.config))
MODELS = CFG["models"]


def all_ids() -> dict[str, str]:
    """every addressable id -> its model"""
    out = {}
    for mid, m in MODELS.items():
        out[mid] = mid
        for a in m.get("aliases", []) or []:
            out[a] = mid
        for pid in ((m.get("filters") or {}).get("setParamsByID") or {}):
            out[pid] = mid
    return out


def running() -> list[str]:
    _, _, d = http("GET", "/running")
    return [m["model"] for m in d.get("running", [])] if isinstance(d, dict) else []


# ── chat models ──────────────────────────────────────────────────────────────────────────────────

WEATHER_TOOL = [{"type": "function", "function": {
    "name": "get_weather", "description": "Get the current weather for a city",
    "parameters": {"type": "object", "properties": {
        "city": {"type": "string"}, "unit": {"type": "string", "enum": ["celsius", "fahrenheit"]}},
        "required": ["city"]}}}]
PERSON_SCHEMA = {"type": "json_schema", "json_schema": {"name": "person", "strict": True, "schema": {
    "type": "object", "additionalProperties": False, "required": ["name", "age", "city", "job"],
    "properties": {"name": {"type": "string"}, "age": {"type": "integer"}, "city": {"type": "string"},
                   "job": {"type": "string"}}}}}


def chat_basic(model, expect_reasoning=None):
    def fn():
        r = CLIENT.chat.completions.create(model=model, messages=[
            {"role": "system", "content": "You are a concise assistant."},
            {"role": "user", "content": "What is 17 * 23? Answer with just the number."}])
        m = r.choices[0].message
        no_think_tags(m.content)
        assert "391" in (m.content or ""), f"wrong/empty answer: {m.content!r}"
        rs = reasoning_of(m)
        if expect_reasoning is True:
            assert rs.strip(), "expected reasoning_content (thinking on), got none"
        if expect_reasoning is False:
            assert not rs.strip(), f"expected no reasoning (thinking off), got {len(rs)} chars"
        return f"content={m.content.strip()[:30]!r} reasoning={len(rs)}ch tokens={r.usage.completion_tokens if r.usage else '?'}"
    return fn


def chat_stream(model):
    def fn():
        content, reasoning, usage, t0, first = "", "", None, time.time(), None
        for ch in CLIENT.chat.completions.create(model=model, stream=True, stream_options={"include_usage": True},
                                                 messages=[{"role": "user", "content": "Name the capital of France. One word."}]):
            if ch.usage:
                usage = ch.usage
            if ch.choices:
                d = ch.choices[0].delta
                if d.content:
                    first = first or time.time()
                    content += d.content
                reasoning += (getattr(d, "model_extra", None) or {}).get("reasoning_content") or ""
        no_think_tags(content)
        assert "paris" in content.lower(), f"stream content wrong: {content!r}"
        assert usage is not None, "no usage chunk although stream_options.include_usage was set"
        return f"{content.strip()[:20]!r} ttft={(first - t0):.2f}s reasoning={len(reasoning)}ch"
    return fn


def chat_tools(model):
    def fn():
        msgs = [{"role": "user", "content": "What's the weather in Hamburg right now? Use celsius."}]
        r = CLIENT.chat.completions.create(model=model, messages=msgs, tools=WEATHER_TOOL)
        m = r.choices[0].message
        assert m.tool_calls, f"no tool call; content={m.content!r}"
        tc = m.tool_calls[0]
        assert tc.function.name == "get_weather", tc.function.name
        args = json.loads(tc.function.arguments)
        assert "hamburg" in str(args.get("city", "")).lower(), args
        assert r.choices[0].finish_reason == "tool_calls", f"finish_reason={r.choices[0].finish_reason}"
        msgs += [{"role": "assistant", "content": m.content or "", "tool_calls": [tc.model_dump()]},
                 {"role": "tool", "tool_call_id": tc.id, "content": json.dumps({"temp_c": 7, "condition": "drizzle"})}]
        r2 = CLIENT.chat.completions.create(model=model, messages=msgs, tools=WEATHER_TOOL)
        txt = r2.choices[0].message.content or ""
        no_think_tags(txt)
        assert "7" in txt, f"final answer ignores tool result: {txt[:150]!r}"
        return f"args={args} → {txt.strip()[:60]!r}"
    return fn


def chat_json_schema(model):
    def fn():
        r = CLIENT.chat.completions.create(model=model, response_format=PERSON_SCHEMA, messages=[
            {"role": "user", "content": "Extract: Anna Schmidt is 34, lives in Leipzig and works as a nurse."}])
        txt = r.choices[0].message.content
        d = json.loads(txt)
        assert set(d) == {"name", "age", "city", "job"}, d
        assert d["age"] == 34 and "leipzig" in d["city"].lower() and "anna" in d["name"].lower(), d
        return json.dumps(d, ensure_ascii=False)
    return fn


def chat_json_object(model):
    def fn():
        r = CLIENT.chat.completions.create(model=model, response_format={"type": "json_object"}, messages=[
            {"role": "system", "content": "Generate a concise, 3-5 word title with an emoji summarizing the chat. "
                                          'Respond only with JSON: {"title": "..."}'},
            {"role": "user", "content": "### Chat\nUSER: Wie backe ich ein Sauerteigbrot?\n"
                                        "ASSISTANT: Du brauchst Anstellgut, Mehl, Wasser und Salz ..."}])
        txt = r.choices[0].message.content
        no_think_tags(txt)
        d = json.loads(txt)
        assert isinstance(d.get("title"), str) and 2 <= len(d["title"]) <= 80, d
        return d["title"]
    return fn


def chat_vision(model):
    def fn():
        r = CLIENT.chat.completions.create(model=model, messages=[{"role": "user", "content": [
            {"type": "text", "text": "What number is written in this image? Answer with just the number."},
            {"type": "image_url", "image_url": {"url": png_data_uri(text_image("4711"))}}]}])
        txt = r.choices[0].message.content or ""
        no_think_tags(txt)
        assert "4711" in txt, f"vision answer wrong: {txt[:100]!r}"
        return txt.strip()[:40]
    return fn


def legacy_completion(model):
    def fn():
        r = CLIENT.completions.create(model=model, prompt="The capital of France is", max_tokens=8, temperature=0)
        assert "paris" in r.choices[0].text.lower(), repr(r.choices[0].text)
        return repr(r.choices[0].text.strip())
    return fn


def responses_api(model):
    def fn():
        r = CLIENT.responses.create(model=model, input="Reply with the single word: pong")
        assert "pong" in (r.output_text or "").lower(), repr(r.output_text)
        return repr(r.output_text.strip()[:30])
    return fn


def anthropic_messages(model):
    def fn():
        st, _, d = http("POST", "/v1/messages", {"model": model, "max_tokens": 1024, "messages": [
            {"role": "user", "content": "Reply with the single word: pong"}]}, {"anthropic-version": "2023-06-01"})
        assert st == 200, f"HTTP {st}: {str(d)[:200]}"
        txt = " ".join(b.get("text", "") for b in d.get("content", []) if b.get("type") == "text")
        assert "pong" in txt.lower(), str(d)[:200]
        return repr(txt.strip()[:30])
    return fn


def needle(model, n_chars):
    def fn():
        import random
        rnd = random.Random(7)
        subj = ["The committee", "A farmer", "The old bridge", "Our neighbour", "The river", "A small company",
                "The library", "Every winter", "The train", "A teacher"]
        verb = ["reviewed", "described", "ignored", "measured", "painted", "repaired", "discussed", "observed"]
        obj = ["the annual budget", "a quiet harbour", "the northern fields", "several old maps", "the market square",
               "a broken clock", "the evening light", "an unusual bird"]
        parts, size = [], 0
        while size < n_chars:
            s = f"{rnd.choice(subj)} {rnd.choice(verb)} {rnd.choice(obj)} on day {rnd.randint(1, 9999)}. "
            parts.append(s); size += len(s)
        parts.insert(int(len(parts) * 0.37), "The secret passphrase for the vault is violet-otter-7193. ")
        hay = "".join(parts)
        r = CLIENT.chat.completions.create(model=model, messages=[{"role": "user", "content":
            hay + "\n\nWhat is the secret passphrase for the vault? Answer with only the passphrase."}])
        txt = r.choices[0].message.content or ""
        assert "violet-otter-7193" in txt, f"needle not found: {txt[:120]!r}"
        return f"prompt_tokens={r.usage.prompt_tokens} answer={txt.strip()[:30]!r}"
    return fn


# ── embeddings / rerank / decision / fim ─────────────────────────────────────────────────────────

EMB_Q = "task: search result | query: Wie hoch ist der Eiffelturm?"
EMB_DOCS = ["title: none | text: Der Eiffelturm in Paris ist 330 Meter hoch und wurde 1889 eröffnet.",
            "title: none | text: Bananas are rich in potassium and grow in tropical climates.",
            "title: none | text: To reset the admin password, hold the reset button for 10 seconds."]


def embed_sdk(model, dim=None, max_warm_ms=None):
    def fn():
        r = CLIENT.embeddings.create(model=model, input=[EMB_Q] + EMB_DOCS)  # SDK default: encoding_format=base64
        v = [d.embedding for d in r.data]
        assert len(v) == 4 and all(len(x) == len(v[0]) for x in v), "wrong count/dims"
        if dim:
            assert len(v[0]) == dim, f"dim {len(v[0])} != {dim}"
        n = math.sqrt(sum(x * x for x in v[0]))
        assert abs(n - 1) < 0.01, f"not L2-normalised: {n:.3f}"
        s = [cos(v[0], x) for x in v[1:]]
        assert s[0] > max(s[1:]) + 0.05, f"relevant doc not closest: {s}"
        lat = ""
        if max_warm_ms:
            ts = []
            for _ in range(5):
                t0 = time.time(); CLIENT.embeddings.create(model=model, input=EMB_Q); ts.append((time.time() - t0) * 1000)
            assert min(ts) <= max_warm_ms, f"warm single-query latency {min(ts):.0f} ms > {max_warm_ms} ms"
            lat = f" warm={min(ts):.0f}ms"
        return f"dim={len(v[0])} sims={[round(x, 3) for x in s]}{lat}"
    return fn


def embed_float_and_batch(model):
    def fn():
        st, _, d = http("POST", "/v1/embeddings", {"model": model, "input": "hello", "encoding_format": "float"})
        assert st == 200 and isinstance(d["data"][0]["embedding"][0], float), f"float format: {st} {str(d)[:150]}"
        chunk = ("Die Deutsche Bahn setzt ab Januar zusätzliche Sprinter-Züge zwischen Berlin und München ein. " * 12)
        texts = [f"title: doc {i} | text: {chunk}" for i in range(64)]
        t0 = time.time()
        r = CLIENT.embeddings.create(model=model, input=texts)
        assert len(r.data) == 64 and [d.index for d in r.data] == list(range(64)), "batch order/count wrong"
        long = "title: none | text: " + ("Ein langer Absatz über Bahnverkehr, Fahrpläne und Preise. " * 110)
        r2 = CLIENT.embeddings.create(model=model, input=long)
        return f"64×~300-token batch in {time.time() - t0:.2f}s; ~1500-token input ok (prompt_tokens={r2.usage.prompt_tokens})"
    return fn


def embed_reference(model):
    def fn():
        texts = [EMB_Q] + EMB_DOCS
        v = [d.embedding for d in CLIENT.embeddings.create(model=model, input=texts).data]
        if not REF_EMBED.exists():
            REF_EMBED.write_text(json.dumps({"model": model, "texts": texts, "vectors": v}))
            raise Info(f"no reference yet: saved {REF_EMBED.name}; later runs compare against it")
        ref = json.loads(REF_EMBED.read_text())
        assert ref["texts"] == texts, "reference texts differ"
        c = [cos(a, b) for a, b in zip(v, ref["vectors"])]
        assert min(c) > 0.999, f"vectors drifted from the saved reference: cos={c}"
        return f"min cosine vs reference {min(c):.5f}"
    return fn


def embed_multimodal(model):
    def fn():
        def emb(content):
            st, _, d = http("POST", "/v1/embeddings", {"model": model, "input": content})
            assert st == 200, f"HTTP {st}: {str(d)[:200]}"
            return d["data"][0]["embedding"]
        red = emb([{"content": [{"type": "image_url", "image_url": {"url": png_data_uri(solid("red"))}}]}])
        t_red, t_blue = emb("a plain red image"), emb("a plain blue image")
        a, b = cos(red, t_red), cos(red, t_blue)
        assert a > b, f"red image closer to 'blue' text: red={a:.3f} blue={b:.3f}"
        sdk = CLIENT.embeddings.create(model=model, input="text only via SDK").data[0].embedding
        return f"img·'red'={a:.3f} img·'blue'={b:.3f} dim={len(sdk)}"
    return fn


RR_DOCS = ["Bananas are rich in potassium.", "The Eiffel Tower is 330 metres tall and opened in 1889.",
           "Reset the router by holding the button for 10 seconds.", "Paris is the capital of France."]


def rerank(model, path="/v1/rerank"):
    def fn():
        st, _, d = http("POST", path, {"model": model, "query": "How tall is the Eiffel Tower?",
                                       "documents": RR_DOCS, "top_n": 3})
        assert st == 200, f"HTTP {st}: {str(d)[:200]}"
        res = d.get("results") or []
        assert res and res[0]["index"] == 1, f"wrong top doc: {res[:3]}"
        assert len(res) == 3, f"top_n ignored: {len(res)} results"
        assert "relevance_score" in res[0], res[0]
        return f"top={res[0]['index']} score={res[0]['relevance_score']:.3f}"
    return fn


def systemone(model):
    def fn():
        body = {"model": model, "state": "Kundennachricht: Mir wurde meine Bestellung letzte Woche doppelt abgebucht und "
                                         "niemand antwortet!",
                "questions": {"route": {"type": "choice", "instructions": "Which team should handle this?",
                                        "criteria": {"billing": None, "shipping": None, "technical": None}},
                              "lang": {"type": "choice", "instructions": "Language of the message?",
                                       "criteria": {"en": "English", "de": "German", "fr": "French"}},
                              "angry": {"type": "noul", "instructions": "Is the customer angry?"}}}
        t0 = time.time()
        st, _, d = http("POST", "/v1/systemone", body)
        assert st == 200, f"HTTP {st}: {str(d)[:200]}"
        a = d["answers"]
        assert a["route"]["choice"] == "billing" and a["lang"]["choice"] == "de", json.dumps(a)[:200]
        return f"{(time.time() - t0) * 1000:.0f} ms route=billing lang=de angry={a['angry']}"
    return fn


def decision_rejects_chat(model):
    def fn():
        st, _, d = http("POST", "/v1/chat/completions", {"model": model, "messages": [{"role": "user", "content": "hi"}]})
        msg = d.get("error", {}).get("message", "") if isinstance(d, dict) else str(d)
        assert st == 501 and "systemone" in msg, f"decision model chat: HTTP {st} {msg[:150]}"
        return "chat → 501 pointing to /v1/systemone (decision-only model, as before)"
    return fn


def fim_stream(model):
    def fn():
        txt, n, fin = "", 0, None
        for ch in CLIENT.completions.create(model=model, prompt=FIM_PRE, suffix=FIM_SUF, max_tokens=32, temperature=0,
                                            stream=True):
            txt += ch.choices[0].text; n += 1; fin = ch.choices[0].finish_reason or fin
        assert txt.strip() and "(" not in txt and "Goodbye" not in txt, f"stream not FIM: {txt!r}"
        assert fin in ("stop", "length"), f"finish_reason={fin}"
        return f"{n} chunks {txt!r} finish={fin}"
    return fn


FIM_PRE = 'def greet(name):\n    return f"Hello, {name}"\n\n\ndef '
FIM_SUF = '(name):\n    return f"Goodbye, {name}"\n'


def fim_infill(model):
    def fn():
        st, _, d = http("POST", "/infill", {"model": model, "input_prefix": FIM_PRE, "input_suffix": FIM_SUF,
                                            "n_predict": 32, "temperature": 0})
        assert st == 200, f"HTTP {st}: {str(d)[:200]}"
        txt = d.get("content", "")
        assert txt.strip() and "(" not in txt and "Goodbye" not in txt, f"not a fill-in-the-middle answer: {txt!r}"
        return repr(txt)
    return fn


def fim_completions_suffix(model):
    def fn():
        r = CLIENT.completions.create(model=model, prompt=FIM_PRE, suffix=FIM_SUF, max_tokens=32, temperature=0)
        txt = r.choices[0].text
        assert txt.strip() and "(" not in txt and "Goodbye" not in txt, f"suffix ignored (not FIM): {txt!r}"
        return repr(txt)
    return fn


# ── speech ───────────────────────────────────────────────────────────────────────────────────────

EN_KEY = ["quarterly", "report", "revenue"]
# German-only words: an English translation of the clip ("January", "announced", "additional") must not pass
DE_KEY = ["januar", "angekündigt", "zusätzliche", "fahrzeit"]


CLIPS = {"en.flac": "Good morning. The quarterly report shows that revenue grew by twelve percent.",
         "de.flac": "Die Bahn hat im Januar angekündigt, zusätzliche Züge nach Berlin einzusetzen. Die Fahrzeit sinkt um zwanzig Minuten."}


def clip(name) -> Path:
    """a speech clip, spoken once by the stack's own voice and then kept"""
    path = FIX / name
    if not path.exists():
        r = CLIENT.audio.speech.create(model="zonos3-mini", voice="alloy", input=CLIPS[name], response_format="flac")
        path.write_bytes(r.content)
    return path


def stt(model, fixture, lang_keys, fmt="flac", language=None, response_format=None, ffmpeg_args=()):
    def fn():
        data = clip(fixture).read_bytes() if fmt == "flac" else convert_fixture(clip(fixture), fmt, ffmpeg_args)
        kw = {}
        if language:
            kw["language"] = language
        if response_format:
            kw["response_format"] = response_format
        r = CLIENT.audio.transcriptions.create(model=model, file=(f"speech.{fmt}", data), **kw)
        text = r if isinstance(r, str) else r.text
        low = text.lower()
        hit = [k for k in lang_keys if k in low]
        assert len(hit) >= 2, f"transcript wrong/translated: {text[:160]!r}"
        if response_format == "srt":
            assert "-->" in text, "not SRT"
        if response_format == "verbose_json":
            assert getattr(r, "segments", None) or (r.model_extra or {}).get("segments"), "no segments"
        return repr(text.strip()[:90])
    return fn


def stt_long(model, reps=6):
    def fn():
        src = clip("de.flac")
        lst = TMP / "acc_concat.txt"
        lst.write_text("".join(f"file '{src}'\n" for _ in range(reps)))
        out = TMP / "acc_long.flac"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), str(out)], check=True)
        secs = len(decode_audio(out.read_bytes())) / 32000
        text = CLIENT.audio.transcriptions.create(model=model, file=("long.flac", out.read_bytes()), language="de").text
        n = text.lower().count("berlin")
        if n < reps - 1:
            msg = f"{secs:.0f}s audio: only {n}/{reps} repetitions transcribed"
            raise AssertionError(msg)
        return f"{secs:.0f}s audio, {n}/{reps} repetitions"
    return fn


EN_SENT = "The quarterly report shows that revenue grew while operating costs remained flat."

PARA = ("Der Herbst kam früh in diesem Jahr. Schon Anfang September färbten sich die Blätter der alten Kastanien im "
        "Stadtpark gelb und rot. Die Kinder sammelten Kastanien in Papiertüten und bastelten daraus kleine Tiere. "
        "Am Marktplatz eröffnete ein neues Café, das selbstgebackenen Zwetschgenkuchen mit Sahne anbot. "
        "Der Bürgermeister kündigte an, die Straßenbahnlinie bis zum Krankenhaus zu verlängern. "
        "Gleichzeitig begannen die Bauarbeiten an der Brücke über den Fluss, sodass die Autofahrer drei Monate lang "
        "einen Umweg fahren mussten. In der Bibliothek fand eine Lesung statt, bei der eine junge Autorin ihren ersten "
        "Roman über eine Leuchtturmwärterin vorstellte. Als im November der erste Schnee fiel, war die Brücke fertig, "
        "und bis spät in die Nacht leuchteten Laternen über dem Wasser.")


def tts(model, voice, text, lang, fmt=None, min_cov=0.85, stream=False):
    def fn():
        kw = {"response_format": fmt} if fmt else {}
        t0 = time.time()
        if stream:
            with CLIENT.audio.speech.with_streaming_response.create(model=model, voice=voice, input=text, **kw) as r:
                data = b"".join(r.iter_bytes())
        else:
            data = CLIENT.audio.speech.create(model=model, voice=voice, input=text, **kw).content
        gen = time.time() - t0
        if fmt == "pcm":
            raw = data
            assert len(raw) > 24000, "pcm too short"
            return f"{len(raw)} bytes pcm in {gen:.1f}s"
        pcm = decode_audio(data)
        secs = len(pcm) / 32000
        heard = transcribe(pcm, lang)
        src, got = words(text), set(words(heard))
        cov = sum(w in got for w in src) / max(1, len(src))
        assert cov >= min_cov, f"{secs:.1f}s audio, only {cov:.0%} of words heard: …{heard[-80:]!r}"
        return f"{fmt or 'mp3(default)'} {secs:.1f}s audio in {gen:.1f}s, words heard {cov:.0%}"
    return fn


# ── images ───────────────────────────────────────────────────────────────────────────────────────

def image(model, size="1024x1024", response_format=None, origin=None):
    def fn():
        w, h = map(int, size.split("x"))
        prompt = "a red apple on a wooden table, studio photo"
        if origin:
            st, hd, d = http("POST", "/v1/images/generations", {"model": model, "prompt": prompt, "size": size, "n": 1},
                             {"Origin": origin})
            assert st == 200, f"browser-origin request: HTTP {st}: {str(d)[:200]}"
            b64 = d["data"][0].get("b64_json")
        else:
            kw = {"response_format": response_format} if response_format else {}
            r = CLIENT.images.generate(model=model, prompt=prompt, size=size, n=1, **kw)
            b64 = r.data[0].b64_json
            if not b64 and r.data[0].url:
                u = r.data[0].url
                b = urllib.request.urlopen(u if u.startswith("http") else BASE + u, timeout=60).read()
                b64 = base64.b64encode(b).decode()
        assert b64, "no image data (neither b64_json nor url)"
        img = Image.open(io.BytesIO(base64.b64decode(b64)))
        assert img.size == (w, h), f"size {img.size} != {(w, h)}"
        px = img.convert("RGB").resize((32, 32)).getdata()
        reds = sum(1 for r_, g, b_ in px if r_ > 120 and r_ > g * 1.4 and r_ > b_ * 1.4)
        lum = [sum(p) / 3 for p in px]
        var = sum((x - sum(lum) / len(lum)) ** 2 for x in lum) / len(lum)
        assert var > 50, "image is (nearly) blank"
        assert reds >= 8, f"no red apple visible ({reds}/1024 red pixels)"
        return f"{img.size[0]}x{img.size[1]} red-px={reds}"
    return fn


def red_circle_png() -> bytes:
    img = Image.new("RGB", (1024, 1024), "white")
    ImageDraw.Draw(img).ellipse((262, 262, 762, 762), fill=(220, 20, 20))
    buf = io.BytesIO(); img.save(buf, "PNG"); return buf.getvalue()


def image_edit(model, field="image"):
    """/v1/images/edits: recolour a red circle blue. field='image' (SDK, single file) or 'image[]' (multipart list)."""
    def fn():
        prompt = "Change the red circle to a blue circle. Keep the white background."
        png = red_circle_png()
        if field == "image":
            r = CLIENT.images.edit(model=model, image=("in.png", png, "image/png"), prompt=prompt)
            b64 = r.data[0].b64_json
        else:
            boundary = "acceptance-edit-boundary"
            body = b""
            for k, v in (("model", model), ("prompt", prompt)):
                body += f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
            body += (f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; filename="in.png"\r\n'
                     f"Content-Type: image/png\r\n\r\n").encode() + png + f"\r\n--{boundary}--\r\n".encode()
            req = urllib.request.Request(BASE + "/v1/images/edits", body,
                                         {"Content-Type": f"multipart/form-data; boundary={boundary}"})
            d = json.load(urllib.request.urlopen(req, timeout=1200))
            b64 = d["data"][0].get("b64_json")
        assert b64, "no image data"
        px = Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGB").resize((64, 64)).getdata()
        blue = sum(1 for r_, g, b_ in px if b_ > 120 and b_ > r_ * 1.4 and b_ > g * 1.2)
        red = sum(1 for r_, g, b_ in px if r_ > 120 and r_ > g * 1.4 and r_ > b_ * 1.4)
        assert blue >= 300 and red <= 100, f"circle not recoloured: blue={blue} red={red} of 4096 px"
        return f"blue-px={blue} red-px={red}"
    return fn


# ═════════════════════════════════════════════════════════════════════════════════════════════════
# the sweep (ordered to keep swaps low: preloaded set first, then the swapping models)
# ═════════════════════════════════════════════════════════════════════════════════════════════════
t_start = time.time()
print(f"acceptance sweep against {BASE} at {time.strftime('%F %T')}", flush=True)


@test("models: /v1/models lists every listed model", [])
def _():
    d = CLIENT.models.list()
    ids = {m.id for m in d.data}
    want = {k for k, m in MODELS.items() if not m.get("unlisted")}
    missing = want - ids
    assert not missing, f"missing from /v1/models: {missing}"
    return f"{len(ids)} listed"


@test("cors: browser preflight for /v1/chat/completions", [])
def _():
    st, hd, _ = http("OPTIONS", "/v1/chat/completions", None, {
        "Origin": BROWSER_ORIGIN, "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type,authorization"})
    allow = {k.lower(): v for k, v in hd.items()}.get("access-control-allow-origin")
    assert st in (200, 204) and allow in ("*", BROWSER_ORIGIN), f"HTTP {st}, allow-origin={allow}"
    return f"HTTP {st} allow-origin={allow}"


# embeddings (preloaded)
test("embed: embeddinggemma:300m SDK (base64), sanity, warm latency", "embeddinggemma:300m")(
    embed_sdk("embeddinggemma:300m", 768, max_warm_ms=40))
test("embed: embeddinggemma:300m float + 64-doc batch + 1500-token doc", "embeddinggemma:300m")(
    embed_float_and_batch("embeddinggemma:300m"))
test("embed: embeddinggemma:300m matches saved reference vectors", "embeddinggemma:300m")(
    embed_reference("embeddinggemma:300m"))
for al in ("embeddinggemma", "embedding"):
    test(f"embed: alias {al}", al)(embed_sdk(al, 768))

# reranker (preloaded)
test("rerank: qwen3-reranker-0.6b /v1/rerank", "qwen3-reranker-0.6b")(rerank("qwen3-reranker-0.6b"))
test("rerank: alias reranker via /rerank (Cohere/Jina path)", "reranker")(rerank("reranker", "/rerank"))
test("rerank: alias rerank via /v1/reranking", "rerank")(rerank("rerank", "/v1/reranking"))

# decision (on demand)
test("decision: alias decision", "decision")(systemone("decision"))
test("decision: legacy alias clef-flash:9b-q8_0-8192 chat gives 501 (decision-only, as the old model)",
     "clef-flash:9b-q8_0-8192")(decision_rejects_chat("clef-flash:9b-q8_0-8192"))
test("decision: legacy alias clef-flash:9b-q8_0-8192 systemone", "clef-flash:9b-q8_0-8192")(
    systemone("clef-flash:9b-q8_0-8192"))

# main LLM (preloaded)
M = "qwen4-35b-a3b"
test("main: chat (thinking on by default)", M)(chat_basic(M, expect_reasoning=True))
test("main: stream + usage", M)(chat_stream(M))
test("main: tool call round trip", M)(chat_tools(M))
test("main: json_schema strict", M)(chat_json_schema(M))
test("main: json_object", M)(chat_json_object(M))
test("main: vision (image_url data URI)", M)(chat_vision(M))
test("main: /v1/completions", M)(legacy_completion(M))
test("main: /v1/responses (SDK responses.create)", M)(responses_api(M))
test("main: /v1/messages (Anthropic API)", M)(anthropic_messages(M))


@test("main: reasoning_effort passed by the client (SDK)", M)
def _():
    r = CLIENT.chat.completions.create(model=M, reasoning_effort="low",
                                       messages=[{"role": "user", "content": "What is 2+2? Just the number."}])
    assert "4" in (r.choices[0].message.content or ""), r.choices[0].message.content
    return f"reasoning={len(reasoning_of(r.choices[0].message))}ch"


test("main: :nothink", f"{M}:nothink")(chat_basic(f"{M}:nothink", expect_reasoning=False))
test("main: :low", f"{M}:low")(chat_basic(f"{M}:low", expect_reasoning=True))
test("main: :xhigh", f"{M}:xhigh")(chat_basic(f"{M}:xhigh", expect_reasoning=True))
for al in ("main", "qwen4", "coder", "rag-llm"):
    test(f"main: alias {al}", al)(chat_basic(al))
test("main: alias vision (image)", "vision")(chat_vision("vision"))
for pid in ("qwen3-5:9b-q8_0-32768-nothink", "qwen3-8:9b-q8_0-131072-nothink", "qwen2.5-coder:14b-q5_k_m-32768"):
    test(f"main: legacy id {pid}", pid)(chat_basic(pid, expect_reasoning=False))
test("main: legacy id ministral-3:14b-instruct-q5_k_m-20480-vision (image, no thinking)",
     "ministral-3:14b-instruct-q5_k_m-20480-vision")(chat_vision("ministral-3:14b-instruct-q5_k_m-20480-vision"))
for pid in ("qwen3-5:9b-q5_k_m-131072", "qwen3-5:9b-q8_0-131072", "qwen3-5:9b-q5_k_m-40960-light",
            "ornith:9b-q8_0-131072"):
    test(f"main: legacy id {pid} (thinking)", pid)(chat_basic(pid, expect_reasoning=True))
test("main: tool call via legacy id qwen3-8:9b-q8_0-131072-nothink", "qwen3-8:9b-q8_0-131072-nothink")(
    chat_tools("qwen3-8:9b-q8_0-131072-nothink"))


@test("rag: LLM + embeddinggemma-2 + reranker concurrently, trio stays loaded", ["rag-llm", "embeddinggemma-2", "reranker"])
def _():
    before = set(running())
    with cf.ThreadPoolExecutor(6) as ex:
        futs = [ex.submit(chat_basic("rag-llm")), ex.submit(embed_sdk("embeddinggemma-2", 768)), ex.submit(rerank("reranker")),
                ex.submit(embed_sdk("embeddinggemma-2", 768)), ex.submit(rerank("reranker")), ex.submit(chat_stream("rag-llm"))]
        out = [f.result() for f in futs]
    after = set(running())
    assert {"qwen4-35b-a3b", "embeddinggemma-2", "qwen3-reranker-0.6b"} <= after, f"running after: {after}"
    return f"6 concurrent ok; evicted: {sorted(before - after) or 'none'}"


# Residency policy: on-demand GPU models push out the main LLM (evict_cost 100), never the
# embedder (1000) or reranker (200), so a decision burst costs RAG at most one main-LLM reload.
@test("residency: decision burst leaves embeddinggemma-2 + reranker loaded", ["decision", "embeddinggemma-2", "reranker"])
def _():
    embed_sdk("embeddinggemma-2", 768)(); rerank("reranker")()
    for _ in range(5):
        systemone("decision")()
    run = set(running())
    missing = {"embeddinggemma-2", "qwen3-reranker-0.6b"} - run
    assert not missing, f"evicted by the decision model: {sorted(missing)} (running: {sorted(run)})"
    return f"running: {sorted(run)}"


test("main: needle in ~180K tokens (192K context)", M)(needle(M, 700_000))


# TTS (CPU)
test("tts: zonos3-mini long German paragraph (default mp3)", ["zonos3-mini", "zonos3-mini-engine"])(
    tts("zonos3-mini", "coral", PARA, "de", min_cov=0.9))
test("tts: alias tts-hd shimmer English stream", "tts-hd")(
    tts("tts-hd", "shimmer", EN_SENT, "en", stream=True))
test("tts: alias tts ZONOS voice, wav", "tts")(
    tts("tts", "Wolfgang_de_M_1", "Die Bahn setzt ab Januar zusätzliche Züge zwischen Berlin und München ein.", "de", "wav"))
test("tts: zonos3-mini opus French", "zonos3-mini")(
    tts("zonos3-mini", "nova", "Le train pour Paris a vingt minutes de retard aujourd'hui.", "fr", "opus"))

test("tts: qwen3-tts long German paragraph (default mp3)", ["qwen3-tts", "qwen3-tts-engine"])(
    tts("qwen3-tts", "alloy", PARA, "de", min_cov=0.9))
test("tts: qwen3-tts English, opus", "qwen3-tts")(tts("qwen3-tts", "coral", EN_SENT, "en", "opus"))


def realtime(model):
    """WebSocket handshake through llama-swap, and the session.created event Open WebUI waits for (stdlib only)."""
    def fn():
        import base64, os, socket
        from urllib.parse import urlsplit
        u = urlsplit(BASE)
        with socket.create_connection((u.hostname, u.port or 80), timeout=15) as sock:
            key = base64.b64encode(os.urandom(16)).decode()
            sock.sendall((f"GET /v1/realtime?model={model} HTTP/1.1\r\nHost: {u.netloc}\r\nConnection: Upgrade\r\n"
                          f"Upgrade: websocket\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: {key}\r\n\r\n").encode())
            got = b""
            while b"session.created" not in got:
                part = sock.recv(65536)
                assert part, f"closed early: {got[:200]!r}"
                got += part
            assert got.startswith(b"HTTP/1.1 101"), got[:100]
        return "session.created received"
    return fn


test("live voice: realtime session voice-live", "voice-live")(realtime("voice-live"))
test("live voice: realtime session, alias realtime", "realtime")(realtime("realtime"))


@test("tts: unknown voice gives a clear 400", ["zonos3-mini"])
def _():
    out = []
    for m in ("zonos3-mini",):
        st, _, d = http("POST", "/v1/audio/speech", {"model": m, "input": "x", "voice": "robot"})
        assert st == 400, f"{m}: HTTP {st}"
        out.append(f"{m}:400")
    return " ".join(out)


# STT
for name, args in (("whisper default json, English", ("whisper", "en.flac", EN_KEY)),
                   ("whisper German WITHOUT language field (auto-detect)", ("whisper", "de.flac", DE_KEY)),
                   ("whisper German mp3", ("whisper", "de.flac", DE_KEY, "mp3", "de")),
                   ("whisper German browser webm/opus", ("whisper", "de.flac", DE_KEY, "webm", "de", None, ("-c:a", "libopus"))),
                   ("whisper German m4a", ("whisper", "de.flac", DE_KEY, "m4a", "de")),
                   ("whisper German ogg", ("whisper", "de.flac", DE_KEY, "ogg", "de", None, ("-c:a", "libopus"))),
                   ("whisper response_format=text", ("whisper", "en.flac", EN_KEY, "flac", None, "text")),
                   ("whisper response_format=srt", ("whisper", "en.flac", EN_KEY, "flac", None, "srt")),
                   ("whisper response_format=verbose_json", ("whisper", "en.flac", EN_KEY, "flac", None, "verbose_json"))):
    test(f"stt: {name}", "whisper")(stt(*args))
test("stt: alias whisper-1", "whisper-1")(stt("whisper-1", "en.flac", EN_KEY))
test("stt: alias openai/whisper", "openai/whisper")(stt("openai/whisper", "en.flac", EN_KEY))
test("stt: whisper 62 s German", "whisper")(stt_long("whisper"))
test("stt: cohere-transcribe-2.0-nano English", ["cohere-transcribe-2.0-nano", "cohere-transcribe-2.0-nano-engine"])(
    stt("cohere-transcribe-2.0-nano", "en.flac", EN_KEY))
test("stt: cohere-transcribe-2.0-nano 62 s German", "cohere-transcribe-2.0-nano")(stt_long("cohere-transcribe-2.0-nano"))
test("stt: cohere-transcribe-2.0-nano m4a, response_format=text", "cohere-transcribe-2.0-nano")(
    stt("cohere-transcribe-2.0-nano", "de.flac", DE_KEY, "m4a", None, "text"))
test("stt: alias stt-cpu German no language", "stt-cpu")(stt("stt-cpu", "de.flac", DE_KEY))
test("stt: cohere-transcribe-2.0 English", ["cohere-transcribe-2.0", "cohere-transcribe-2.0-engine"])(
    stt("cohere-transcribe-2.0", "en.flac", EN_KEY))
test("stt: cohere-transcribe-2.0 response_format=srt", "cohere-transcribe-2.0")(
    stt("cohere-transcribe-2.0", "en.flac", EN_KEY, "flac", None, "srt"))
test("stt: cohere-transcribe-2.0 response_format=verbose_json", "cohere-transcribe-2.0")(
    stt("cohere-transcribe-2.0", "en.flac", EN_KEY, "flac", None, "verbose_json"))
test("stt: cohere-transcribe-2.0 ogg/opus", "cohere-transcribe-2.0")(
    stt("cohere-transcribe-2.0", "de.flac", DE_KEY, "ogg", None, None, ("-c:a", "libopus")))
test("stt: alias stt German mp3", "stt")(stt("stt", "de.flac", DE_KEY, "mp3"))
test("stt: alias stt German webm/opus", "stt")(stt("stt", "de.flac", DE_KEY, "webm", None, None, ("-c:a", "libopus")))
test("stt: cohere-transcribe-2.0 62 s German", "cohere-transcribe-2.0")(stt_long("cohere-transcribe-2.0"))

# code / FIM
test("fim: /infill", "qwen2.5-coder-1.5b-fim")(fim_infill("qwen2.5-coder-1.5b-fim"))
test("fim: /v1/completions with suffix (OpenAI/Continue style)", "qwen2.5-coder-1.5b-fim")(
    fim_completions_suffix("qwen2.5-coder-1.5b-fim"))
test("fim: alias fim /infill", "fim")(fim_infill("fim"))
test("fim: /v1/completions with suffix, streamed", ["fim", "qwen2.5-coder-1.5b-fim-engine"])(fim_stream("fim"))
test("fim: /v1/completions without suffix still plain completion", "qwen2.5-coder-1.5b-fim")(
    legacy_completion("qwen2.5-coder-1.5b-fim"))
test("fim: legacy alias qwen2.5-coder:1.5b-q4_k_m-autocomplete (suffix)", "qwen2.5-coder:1.5b-q4_k_m-autocomplete")(
    fim_completions_suffix("qwen2.5-coder:1.5b-q4_k_m-autocomplete"))

# other embedders / reranker
test("embed: embeddinggemma-2 text", "embeddinggemma-2")(embed_sdk("embeddinggemma-2"))
test("embed: embeddinggemma-2 image ↔ text", "embeddinggemma-2")(embed_multimodal("embeddinggemma-2"))
test("embed: alias embedding-multimodal", "embedding-multimodal")(embed_multimodal("embedding-multimodal"))
test("rerank: legacy alias bge-reranker-v2-m3", "bge-reranker-v2-m3")(rerank("bge-reranker-v2-m3"))

# decision 8b
test("decision: nemotron-3.5-decision-8b systemone", "nemotron-3.5-decision-8b")(systemone("nemotron-3.5-decision-8b"))
test("decision: nemotron-3.5-decision-8b chat gives 501", "nemotron-3.5-decision-8b")(
    decision_rejects_chat("nemotron-3.5-decision-8b"))

# images
test("image: z-image-turbo SDK default (no response_format)", "z-image-turbo")(image("z-image-turbo"))
test("image: z-image-turbo browser Origin (web UI)", "z-image-turbo")(image("z-image-turbo", "1024x1024", origin=BROWSER_ORIGIN))
test("image: alias dall-e-3 b64_json", "dall-e-3")(image("dall-e-3", "1024x1024", "b64_json"))
test("image: alias gpt-image-1 portrait 1024x1536", "gpt-image-1")(image("gpt-image-1", "1024x1536"))
test("image: alias image 512x512", "image")(image("image", "512x512"))
test("image: qwen-image-2.1-turbo SDK default", "qwen-image-2.1-turbo")(image("qwen-image-2.1-turbo"))
test("image: qwen-image-2.1-turbo browser Origin", "qwen-image-2.1-turbo")(
    image("qwen-image-2.1-turbo", "1024x1024", origin=BROWSER_ORIGIN))
test("image: qwen-image-2.1-turbo edit (SDK images.edit)", "qwen-image-2.1-turbo")(image_edit("qwen-image-2.1-turbo"))
test("image: alias gpt-image-1 edit, multipart image[]", "gpt-image-1")(image_edit("gpt-image-1", "image[]"))

# fast main variant
F = "qwen4-35b-a3b-fast"
test("fast-chat: chat", F)(chat_basic(F))
test("fast-chat: stream", F)(chat_stream(F))
test("fast-chat: tools", F)(chat_tools(F))
test("fast-chat: json_schema", F)(chat_json_schema(F))
test("fast-chat: vision", F)(chat_vision(F))
test("fast-chat: :nothink", f"{F}:nothink")(chat_basic(f"{F}:nothink", expect_reasoning=False))
test("fast-chat: alias fast-chat", "fast-chat")(chat_basic("fast-chat"))

# long context
L = "qwen4-35b-a3b-512k"
test("long: chat", L)(chat_basic(L))
test("long: needle in ~120K tokens", L)(needle(L, 480_000))
test("long: alias long tools", "long")(chat_tools("long"))

# agent / hard coding: Muse Glimmer 1.5 (whole GPU, vision + DFlash draft)
GL = "muse-glimmer-1.5-30b"
test("glimmer: chat (default xhigh reasoning)", GL)(chat_basic(GL, expect_reasoning=True))
test("glimmer: stream + usage", GL)(chat_stream(GL))
test("glimmer: tool call round trip", GL)(chat_tools(GL))
test("glimmer: vision (image_url data URI)", GL)(chat_vision(GL))
test("glimmer: :high", f"{GL}:high")(chat_basic(f"{GL}:high"))
test("glimmer: :low", f"{GL}:low")(chat_basic(f"{GL}:low"))
test("glimmer: alias glimmer json_schema", "glimmer")(chat_json_schema("glimmer"))


# restore + idle
@test("restore: preloaded set serves again after the sweep", ["main", "embeddinggemma-2", "reranker"])
def _():
    chat_basic("main")(); embed_sdk("embeddinggemma-2", 768, max_warm_ms=40)(); rerank("reranker")()
    return f"running: {sorted(running())}"


@test("idle: GPU back to idle 60 s after the last request", [])
def _():
    time.sleep(60)
    busy = []
    for _ in range(10):
        busy.append(int(Path("/sys/class/drm/card1/device/gpu_busy_percent").read_text()))
        time.sleep(1)
    pw = ""
    for hw in Path("/sys/class/drm/card1/device/hwmon").glob("hwmon*"):
        for f in ("power1_average", "power1_input"):
            if (hw / f).exists():
                pw = f" power={int((hw / f).read_text()) / 1e6:.0f}W"
    assert max(busy) <= 10, f"GPU still busy: {busy}"
    return f"busy%={busy}{pw}"


# ── coverage + summary ───────────────────────────────────────────────────────────────────────────
if not A.only:
    untested = sorted(set(all_ids()) - TESTED_IDS)
    RESULTS.append({"test": "coverage: every id/alias/param id in the config was tested", "ids": [],
                    "status": "FAIL" if untested else "PASS", "seconds": 0,
                    "detail": f"untested: {untested}" if untested else f"{len(all_ids())} ids"})
    print(f"{RESULTS[-1]['status']:5s}          coverage  {RESULTS[-1]['detail']}")

counts = {s: sum(r["status"] == s for r in RESULTS) for s in ("PASS", "FAIL", "LIMIT", "INFO")}
print(f"\n{len(RESULTS)} tests in {(time.time() - t_start) / 60:.1f} min: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
for r in RESULTS:
    if r["status"] in ("FAIL", "LIMIT"):
        print(f"  {r['status']}: {r['test']} — {r['detail'][:300]}")
if A.json:
    Path(A.json).write_text(json.dumps({"base": BASE, "when": time.strftime("%F %T"), "results": RESULTS}, indent=1,
                                       ensure_ascii=False))
sys.exit(1 if counts["FAIL"] else 0)
