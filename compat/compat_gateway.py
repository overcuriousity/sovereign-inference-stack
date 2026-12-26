#!/usr/bin/env python3
"""OpenAI-compatibility gateway in front of a llama-server (stdlib only + ffmpeg).

Every request is passed through to the engine unchanged (streaming included), except:

--stt  POST /v1/audio/transcriptions
       llama-server's speech models (Cohere Transcribe) take one media chunk of <=30 s, only wav/mp3/flac,
       and only response_format=json. The gateway decodes any upload with ffmpeg (browser webm/opus, ogg,
       m4a, ...), splits long audio at the quietest point before --max-seconds, transcribes the chunks in
       order and returns json / text / verbose_json / srt / vtt like OpenAI.

--fim  POST /v1/completions with a "suffix"
       llama-server ignores "suffix" there (plain continuation instead of fill-in-the-middle). The gateway
       sends such requests to /infill (input_prefix = prompt, input_suffix = suffix) and answers in the
       OpenAI completions format, streamed or not.

The engine is reached through llama-swap's /upstream/<engine-id> route, so llama-swap still loads/evicts it.
"""
from __future__ import annotations

import argparse
import email.parser
import email.policy
import http.client
import json
import select
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

try:
    import audioop  # deprecated, but present in 3.12 and fast
except ImportError:  # pragma: no cover
    audioop = None

ARGS: argparse.Namespace
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
       "transfer-encoding", "upgrade", "host", "content-length"}
RATE = 16000


# ── engine access ─────────────────────────────────────────────────────────────────────────────────

def engine_conn(timeout=1800) -> tuple[http.client.HTTPConnection, str]:
    u = urlsplit(ARGS.engine)
    return http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout), u.path.rstrip("/")


def wait_for_engine(engine: socket.socket, client: socket.socket):
    """Return when the engine answers. If the client hangs up first, raise: closing the engine connection then cancels
    the job, which would otherwise hold the only slot while nobody waits for it."""
    watch = [engine, client]
    while True:
        ready = select.select(watch, [], [])[0]
        if engine in ready:
            return
        if not client.recv(1, socket.MSG_PEEK):
            raise ConnectionAbortedError("client hung up")
        watch = [engine]            # the client already sent its next request, so it is still there


def engine_json(path: str, body: bytes, ctype: str, client: socket.socket) -> tuple[int, dict | str]:
    c, prefix = engine_conn()
    try:
        c.request("POST", prefix + path, body, {"Content-Type": ctype, "Content-Length": str(len(body))})
        wait_for_engine(c.sock, client)
        r = c.getresponse()
        data = r.read()
        try:
            return r.status, json.loads(data)
        except json.JSONDecodeError:
            return r.status, data.decode(errors="replace")
    finally:
        c.close()


# ── audio ─────────────────────────────────────────────────────────────────────────────────────────

def decode_to_pcm(data: bytes) -> bytes:
    # via a temp file, not a pipe: mp4/m4a/mov keep their index (moov atom) at the end and need a seekable input
    with tempfile.NamedTemporaryFile(prefix="compat-gw-", suffix=".audio") as f:
        f.write(data)
        f.flush()
        p = subprocess.run(["ffmpeg", "-v", "error", "-i", f.name, "-f", "s16le", "-ac", "1", "-ar", str(RATE), "pipe:1"],
                           capture_output=True, timeout=600)
    if p.returncode != 0 or not p.stdout:
        raise ValueError("could not decode the audio file: " + p.stderr.decode(errors="replace")[-300:])
    return p.stdout


def rms_windows(pcm: bytes, win: int) -> list[int]:
    step = win * 2
    if audioop:
        return [audioop.rms(pcm[i:i + step], 2) for i in range(0, len(pcm) - step + 1, step)]
    import array
    a = array.array("h", pcm)
    return [int((sum(x * x for x in a[i:i + win]) / win) ** 0.5) for i in range(0, len(a) - win + 1, win)]


def split_pcm(pcm: bytes, max_s: float, search_s: float = 8.0) -> list[tuple[float, bytes]]:
    """cut at the quietest 50 ms window in the last search_s seconds before max_s; returns (start_s, pcm)"""
    win = RATE // 20
    total = len(pcm) // 2
    if total <= max_s * RATE:
        return [(0.0, pcm)]
    energy = rms_windows(pcm, win)
    out, start = [], 0
    while total - start > max_s * RATE:
        lo = int((start + (max_s - search_s) * RATE) // win)
        hi = int((start + max_s * RATE) // win)
        cut_w = min(range(lo, min(hi, len(energy))), key=lambda w: energy[w], default=hi)
        cut = cut_w * win + win // 2
        out.append((start / RATE, pcm[start * 2:cut * 2]))
        start = cut
    out.append((start / RATE, pcm[start * 2:]))
    return out


def wav_bytes(pcm: bytes) -> bytes:
    import io
    import wave
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE); w.writeframes(pcm)
    return b.getvalue()


def multipart(fields: dict[str, str], file_bytes: bytes, filename="audio.wav", ctype="audio/wav") -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                 f"Content-Type: {ctype}\r\n\r\n".encode() + file_bytes + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def parse_multipart(body: bytes, ctype: str) -> tuple[dict[str, str], bytes | None, str]:
    msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
        b"Content-Type: " + ctype.encode() + b"\r\nMIME-Version: 1.0\r\n\r\n" + body)
    fields, file_data, fname = {}, None, ""
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if part.get_filename() is not None or name == "file":
            file_data, fname = part.get_payload(decode=True), part.get_filename() or ""
        elif name:
            fields[name] = part.get_payload(decode=True).decode("utf-8", errors="replace")
    return fields, file_data, fname


def ts(sec: float, sep: str) -> str:
    ms = int(round(sec * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}{sep}{ms % 1000:03d}"


# ── handler ───────────────────────────────────────────────────────────────────────────────────────

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *a):
        pass

    # plumbing
    def _body(self) -> bytes:
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            out = b""
            while True:
                n = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                if n == 0:
                    self.rfile.readline()
                    return out
                out += self.rfile.read(n)
                self.rfile.readline()
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def _send(self, code: int, body: bytes, ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, code: int, msg: str):
        self._send(code, json.dumps({"error": {"code": code, "message": msg, "type": "invalid_request_error"}}).encode())

    def _chunk(self, data: bytes):
        if data:
            self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
            self.wfile.flush()

    def _end_chunks(self):
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()

    def _proxy(self, body: bytes | None):
        c, prefix = engine_conn()
        try:
            hdrs = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
            if body is not None:
                hdrs["Content-Length"] = str(len(body))
            c.request(self.command, prefix + self.path, body, hdrs)
            r = c.getresponse()
            self.send_response(r.status)
            for k, v in r.getheaders():
                if k.lower() not in HOP:
                    self.send_header(k, v)
            length = r.getheader("Content-Length")
            if length is not None:
                self.send_header("Content-Length", length)
                self.end_headers()
                self.wfile.write(r.read())
            else:
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                while True:
                    data = r.read1(65536) if hasattr(r, "read1") else r.read(65536)
                    if not data:
                        break
                    self._chunk(data)
                self._end_chunks()
        finally:
            c.close()

    def do_GET(self):
        self._proxy(None)

    def do_DELETE(self):
        self._proxy(None)

    def do_OPTIONS(self):
        self._proxy(None)

    def do_POST(self):
        path = self.path.split("?")[0].rstrip("/")
        body = self._body()
        try:
            if ARGS.stt and path in ("/v1/audio/transcriptions", "/audio/transcriptions"):
                return self._transcribe(body)
            if ARGS.fim and path in ("/v1/completions", "/completions"):
                req = json.loads(body or b"{}")
                if req.get("suffix"):
                    return self._fim(req)
        except ConnectionError:         # the client is gone, nobody to answer
            self.close_connection = True
            return
        except ValueError as e:
            return self._error(400, str(e))
        except Exception as e:  # noqa: BLE001
            return self._error(500, f"{type(e).__name__}: {e}")
        self._proxy(body)

    # STT
    def _transcribe(self, body: bytes):
        fields, data, _ = parse_multipart(body, self.headers.get("Content-Type", ""))
        if not data:
            raise ValueError("no 'file' in the multipart form")
        fmt = fields.get("response_format") or "json"
        if fmt not in ("json", "text", "verbose_json", "srt", "vtt"):
            raise ValueError("response_format must be json, text, verbose_json, srt or vtt")
        pcm = decode_to_pcm(data)
        chunks = split_pcm(pcm, ARGS.max_seconds)
        fwd = {k: v for k, v in fields.items() if k in ("model", "language", "prompt", "temperature")}
        fwd["response_format"] = "json"
        segs = []
        for start, part in chunks:
            if len(part) < RATE // 5:  # <0.1 s: nothing to say
                continue
            mp, ctype = multipart(fwd, wav_bytes(part))
            st, d = engine_json("/v1/audio/transcriptions", mp, ctype, self.connection)
            if st != 200:
                msg = d.get("error", {}).get("message") if isinstance(d, dict) else str(d)
                return self._error(st, f"engine: {msg}")
            text = (d.get("text") or "").strip()
            if text:
                segs.append({"id": len(segs), "start": round(start, 2), "end": round(start + len(part) / 2 / RATE, 2),
                             "text": text})
        full = " ".join(s["text"] for s in segs)
        dur = round(len(pcm) / 2 / RATE, 2)
        if fmt == "json":
            return self._send(200, json.dumps({"text": full}, ensure_ascii=False).encode())
        if fmt == "text":
            return self._send(200, (full + "\n").encode(), "text/plain; charset=utf-8")
        if fmt == "verbose_json":
            return self._send(200, json.dumps({"task": "transcribe", "language": fields.get("language", ""),
                                               "duration": dur, "text": full, "segments": segs},
                                              ensure_ascii=False).encode())
        sep = "," if fmt == "srt" else "."
        lines = [] if fmt == "srt" else ["WEBVTT", ""]
        for i, s in enumerate(segs, 1):
            if fmt == "srt":
                lines.append(str(i))
            lines += [f"{ts(s['start'], sep)} --> {ts(s['end'], sep)}", s["text"], ""]
        return self._send(200, "\n".join(lines).encode(), "text/plain; charset=utf-8")

    # FIM
    def _fim(self, req: dict):
        prompt = req.get("prompt", "")
        if isinstance(prompt, list):
            if len(prompt) != 1 or not isinstance(prompt[0], str):
                raise ValueError("fill-in-the-middle takes one prompt string")
            prompt = prompt[0]
        stream = bool(req.get("stream"))
        infill = {"input_prefix": prompt, "input_suffix": req["suffix"], "stream": stream,
                  "n_predict": int(req.get("max_tokens") or 16), "cache_prompt": True}
        for k in ("temperature", "top_p", "seed", "stop", "presence_penalty", "frequency_penalty", "n_indent",
                  "input_extra", "t_max_predict_ms", "top_k", "min_p"):
            if k in req and req[k] is not None:
                infill[k] = req[k]
        model = req.get("model") or ARGS.model_id
        cid, created = "cmpl-" + uuid.uuid4().hex[:24], int(time.time())

        def finish(d):
            return "length" if d.get("stop_type") == "limit" or d.get("truncated") else "stop"

        if not stream:
            st, d = engine_json("/infill", json.dumps(infill).encode(), "application/json", self.connection)
            if st != 200 or not isinstance(d, dict):
                return self._send(st, json.dumps(d).encode() if isinstance(d, dict) else str(d).encode())
            out = {"id": cid, "object": "text_completion", "created": created, "model": model,
                   "choices": [{"index": 0, "text": d.get("content", ""), "logprobs": None, "finish_reason": finish(d)}],
                   "usage": {"prompt_tokens": d.get("tokens_evaluated", 0), "completion_tokens": d.get("tokens_predicted", 0),
                             "total_tokens": d.get("tokens_evaluated", 0) + d.get("tokens_predicted", 0)}}
            return self._send(200, json.dumps(out, ensure_ascii=False).encode())

        c, prefix = engine_conn()
        try:
            b = json.dumps(infill).encode()
            c.request("POST", prefix + "/infill", b, {"Content-Type": "application/json", "Content-Length": str(len(b))})
            r = c.getresponse()
            if r.status != 200:
                return self._send(r.status, r.read())
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for line in r:
                line = line.strip()
                if not line.startswith(b"data:"):
                    continue
                payload = line[5:].strip()
                if payload == b"[DONE]":
                    break
                d = json.loads(payload)
                done = bool(d.get("stop"))
                ev = {"id": cid, "object": "text_completion", "created": created, "model": model,
                      "choices": [{"index": 0, "text": d.get("content", ""), "logprobs": None,
                                   "finish_reason": finish(d) if done else None}]}
                self._chunk(b"data: " + json.dumps(ev, ensure_ascii=False).encode() + b"\n\n")
                if done:
                    break
            self._chunk(b"data: [DONE]\n\n")
            self._end_chunks()
        finally:
            c.close()


def main():
    global ARGS
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--engine", required=True, help="e.g. http://127.0.0.1:8080/upstream/<engine-id>")
    p.add_argument("--model-id", default="")
    p.add_argument("--stt", action="store_true", help="chunk/convert /v1/audio/transcriptions")
    p.add_argument("--max-seconds", type=float, default=28.0)
    p.add_argument("--fim", action="store_true", help="route /v1/completions with suffix to /infill")
    ARGS = p.parse_args()
    ThreadingHTTPServer((ARGS.host, ARGS.port), Handler).serve_forever()


if __name__ == "__main__":
    sys.exit(main())
