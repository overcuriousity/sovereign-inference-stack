#!/usr/bin/env python3
"""Live voice calls for Open WebUI: Hugging Face speech-to-speech plus a bridge that hands every sentence to the chat model.

microphone -> speech-to-speech (turn detection) -> STT -> Bridge -> Open WebUI's generate_chat_completion (Qwen4 and its
tools) -> Bridge -> qwen3-tts. STT and voice are called through llama-swap. There is no language model of its own: the
Bridge answers speech-to-speech's LLM requests with the function call, and later with the chat model's answer.
"""
import argparse
import asyncio
import collections
import functools
import json
import logging
import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tts"))      # ~/tts, next to ~/speech-to-speech
import tts_common as tc  # noqa: E402

TEXTS = {"approval": ("Im Chat wartet eine Frage oder Freigabe auf dich.", "There is a question or approval waiting for you in the chat."),
         "deferred": ("Dafür fehlt noch eine Angabe im Chat.", "Something is still missing in the chat for that."),
         "cancelled": ("Das habe ich abgebrochen.", "I cancelled that."),
         "failed": ("Das hat leider nicht geklappt.", "That didn't work."),
         "empty": ("Die Antwort steht im Chat.", "The answer is in the chat.")}


def speakable(answer: str, lang: str) -> str:
    """The whole answer without what cannot be spoken. speech-to-speech removes headings, bullets and bold text itself."""
    t = re.sub(r"^\[(?:Chat model|Historical voice)[^\]\n]*\]", "", answer, flags=re.M)      # Open WebUI's labels, if the model repeats them
    t = re.sub(r"<(think|details)\b.*?</\1>|```.*?(```|\Z)|https?://[^\s)]+", " ", t, flags=re.S)
    t = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", t)                          # links
    t = re.sub(r"\[\d+(?:,\s*\d+)*\]", "", t)                                # sources
    t = re.sub(r"^[ \t]*\|[ \t:|-]+\|[ \t]*$", "", t, flags=re.M)                      # line below a table head
    t = re.sub(r"^[ \t]*\|(.*)\|[ \t]*$", lambda m: ", ".join(c.strip() for c in m[1].split("|") if c.strip()), t, flags=re.M)
    t = re.sub(r"(?<=[\w)%*\"])[ \t]*(?=\n|\Z)", ".", tc.spell_units(t, lang))      # a line is a sentence; "°" would get lost later
    return t.strip() if re.search(r"\w", t) else ""


# Two things the caller should hear besides answers: what the chat model says about its first tool call ("Ich schau mal in
# deinen Kalender."), and later the answer to a subagent's report. A bridge to another messenger can send both as SAY. Open WebUI has no way to
# pass them on during a call, but it shows us a snapshot of the chat after every change. The filter "Announce tool calls"
# puts the first into the voice transcript of the running answer, the second is an answer to a message of Open WebUI itself.
SAY = re.compile(r"<say>(.*?)</say>", re.S)
RUNNING = re.compile(r"\[Chat model; message_id=([^;\]]+); state=working\]\s*\[Historical voice transcript[^\]\n]*\]\n(.+)", re.S)
COMPLETED = re.compile(r"\[Chat model; message_id=([^;\]]+); state=completed\]\n(.+?)(?:\n\[Historical voice transcript[^\]\n]*\]\n.*)?", re.S)


def unasked(event: dict) -> tuple[str, str] | None:
    """What to say because of a snapshot, with a key to say it only once."""
    item = event.get("item") or {}
    if event.get("type") != "conversation.item.create" or not str(item.get("id")).startswith("chat_context_"):
        return None
    messages = json.loads(item["content"][0]["text"].rpartition("\n")[2] or "[]")
    if not messages or messages[-1]["role"] != "assistant":
        return None
    if m := RUNNING.fullmatch(messages[-1]["content"]):
        return m[1], m[2].strip()
    if len(messages) > 1 and messages[-2]["content"].startswith("[ASYNC SUBAGENT COMPLETE") and (m := COMPLETED.fullmatch(messages[-1]["content"])):
        return "report " + m[1], m[2].strip()
    return None


class Bridge(BaseHTTPRequestHandler):
    lang = "de"

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        msgs, call = req["messages"], None
        said = [m["content"] for m in msgs if m["role"] == "user" and isinstance(m.get("content"), str)]
        if said:                             # an announcement comes without the conversation
            Bridge.lang = tc.detect_language(said[-1], "de")
        text = lambda key: TEXTS[key][Bridge.lang == "en"]
        if msgs[-1]["role"] == "tool":
            result = json.loads(msgs[-1]["content"])
            print(f"bridge: result {result['status']}, {len(result['answer'])} characters", flush=True)
            say = speakable(result["answer"], Bridge.lang) or text("empty") if result["status"] == "completed" else text(result["status"])
        elif said and req.get("tools"):
            # speech-to-speech joins questions that got no answer yet, each on its own line: only the last one counts
            say, call = None, {"name": "generate_chat_completion", "arguments": json.dumps({"request": said[-1].splitlines()[-1]})}
        else:                                # Open WebUI's announcement, or speech-to-speech's warm-up
            exact = SAY.search(json.dumps(msgs, ensure_ascii=False))
            say = speakable(json.loads(f'"{exact[1]}"'), Bridge.lang) if exact else text("approval") if "review the approval" in json.dumps(msgs) else "."
        delta = {"tool_calls": [{"index": 0, "id": f"call_{os.urandom(12).hex()}", "type": "function", "function": call}]} if call else {"content": say}
        deltas = [(delta, None), ({}, "tool_calls" if call else "stop")]
        body = "".join("data: " + json.dumps({"id": "bridge", "object": "chat.completion.chunk", "created": 0, "model": "bridge",
                                              "choices": [{"index": 0, "delta": d, "finish_reason": end}]}) + "\n\n" for d, end in deltas)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write((body + "data: [DONE]\n\n").encode())

    def log_message(self, *a):
        pass


def patch():
    """What speech-to-speech 1.1.0 has no option for."""
    from nltk import sent_tokenize
    from speech_to_speech.api.openai_realtime import websocket_router
    from speech_to_speech.api.openai_realtime.transports import WebSocketTransport
    from speech_to_speech.LLM import base_openai_compatible_language_model as llm
    from speech_to_speech.LLM.chat import Chat
    if version("speech-to-speech") != "1.1.0":
        sys.exit("serve.py was written for speech-to-speech 1.1.0")

    # The English rules end a sentence after "am 26." in "am 26. Dezember".
    llm.sent_tokenize = functools.partial(sent_tokenize, language="german")
    # Lets the user speak while the chat model works; the original refuses to answer until the result is there.
    Chat.has_pending_tool_calls = lambda self: False

    # Open WebUI ends the call on any error event. Those that answer a response.create stay, or it waits forever.
    send = WebSocketTransport.send_events
    keep = {"conversation_already_has_active_response", "invalid_input_item", "tool_choice_not_supported", "session_limit_reached"}

    async def send_events(self, events):
        for e in events:
            if e.type == "error" and e.error.type not in keep:
                logging.error("not sent to the client: %s: %s", e.error.type, e.error.message)
        await send(self, [e for e in events if e.type != "error" or e.error.type in keep])
    WebSocketTransport.send_events = send_events

    dispatch = websocket_router._dispatch_client_event
    said = collections.deque(maxlen=100)
    tasks = set()

    async def say(unit, session, key, text, transport, kw):
        state = unit.service._state(session)
        # speech-to-speech prepares a response on its own after a tool call. Any other request replaces that one.
        while state.in_response or state.response_pending and state.tool_followup_prefetch_request is None:
            if not key.startswith("report "):
                return                       # the answer is already there
            await asyncio.sleep(.2)
            if session not in unit.service._conns:
                return
        print(f"bridge: unasked, {len(text)} characters", flush=True)
        # Open WebUI saves what is said in a response with a status to the last answer.
        await dispatch(unit, session, {"type": "response.create", "response": {
            "conversation": "none", "input": [], "tools": [], "tool_choice": "none", "metadata": {"status": "working"},
            "instructions": f"Say exactly this: <say>{text}</say>"}}, transport, **kw)

    async def dispatch_event(unit, session, event, transport, **kw):
        state = unit.service._state(session)
        # The caller may ask something in the moment before the client knows of a response it didn't ask for. A refusal would end the call.
        now = state.current_response_params if state.in_response else None
        if event.get("type") == "response.create" and now and SAY.search(now.instructions or ""):
            await dispatch(unit, session, {"type": "response.cancel"}, transport, **kw)
        await dispatch(unit, session, event, transport, **kw)
        found = unasked(event)
        if found and found[0] not in said:
            said.append(found[0])
            if not event["item"]["id"].endswith("_1"):       # the first snapshot is what the chat was before the call
                task = asyncio.create_task(say(unit, session, *found, transport, kw))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
    websocket_router._dispatch_client_event = dispatch_event


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--port", required=True)
    p.add_argument("--swap", default="http://127.0.0.1:8080/v1")
    a, extra = p.parse_known_args()
    os.environ.update(HF_HOME=str(HERE / "hf"), TORCH_HOME=str(HERE / "torch"), ROCR_VISIBLE_DEVICES="-1", HF_HUB_DISABLE_TELEMETRY="1")
    if (HERE / "hf/hub").is_dir():
        os.environ["HF_HUB_OFFLINE"] = "1"                # models are already here: start without internet
    bridge = ThreadingHTTPServer(("127.0.0.1", 0), Bridge)
    threading.Thread(target=bridge.serve_forever, daemon=True).start()
    patch()
    sys.argv = f"""speech-to-speech serve --host 127.0.0.1 --port {a.port} --num_pipelines 2
        --stt openai --openai_stt_base_url {a.swap} --openai_stt_model cohere-transcribe-2.0-nano --no_enable_live_transcription
        --llm_backend chat-completions --responses_api_base_url http://127.0.0.1:{bridge.server_port}/v1 --responses_api_api_key none
        --model_name bridge --responses_api_stream true --stream_batch_sentences 1
        --speculative_reopen_ms 400 --smart_turn_max_wait_ms 1200 --smart_turn_incomplete_delay_ms 300
        --tts openai --openai_tts_base_url {a.swap} --openai_tts_api_key none --openai_tts_model qwen3-tts
        --openai_tts_voice alloy --openai_tts_response_format pcm""".split() + extra
    from speech_to_speech.cli import main
    sys.exit(main())
