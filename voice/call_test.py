"""Plays recorded speech into a Realtime server exactly the way Open WebUI 0.14.3 does and times the reply.
usage: call_test.py WS_URL CHAT_MODEL file.wav[,file2.wav...] [--voice alloy] [--save out.wav]
CHAT_MODEL "none" answers every hand-over with a fixed text"""
import argparse, asyncio, base64, json, re, subprocess, time, urllib.request, wave
import websockets
# serve.py answers every sentence with this call and has no model that would read the instructions
PROMPT = "You are the voice of this chat. Hand every question to generate_chat_completion."
CHAT_TOOL = {"type": "function", "name": "generate_chat_completion", "description": "Ask the chat model.",
             "parameters": {"type": "object", "properties": {"request": {"type": "string"}}, "required": ["request"]}}
ap = argparse.ArgumentParser(); ap.add_argument("url"); ap.add_argument("chat"); ap.add_argument("files")
ap.add_argument("--voice", default="alloy"); ap.add_argument("--save"); ap.add_argument("--key", default="none")
ap.add_argument("--barge", type=float, help="speak the next file this many s after the reply starts")
ap.add_argument("--swap", default="http://127.0.0.1:8080"); ap.add_argument("--effort", default="off")
ap.add_argument("--tools", action="store_true", help="embed and rerank before each chat request, like a tool search, and offer a pretend calendar and web search")
ap.add_argument("--max-tokens", type=int, default=400)
ap.add_argument("--think", type=float, default=1, help="seconds the fixed answer takes")
ap.add_argument("--overlap", type=float, help="speak the next file this many s after a hand-over, without waiting for its result")
ap.add_argument("--answer", help="file with the fixed answer")
a = ap.parse_args()
RATE = 24000
def pcm(f): return subprocess.run(["ffmpeg","-v","error","-i",f,"-ac","1","-ar",str(RATE),"-f","s16le","-"],capture_output=True,check=True).stdout
def chat(msgs):
    if a.chat == "none": time.sleep(a.think); return open(a.answer).read() if a.answer else "Das ist die **Testantwort** des Chatmodells. Sie hat zwei Sätze."
    def post(path, body):
        r = urllib.request.Request(a.swap + path, json.dumps(body).encode(), {"Content-Type":"application/json"})
        return json.load(urllib.request.urlopen(r, timeout=600))
    if a.tools:
        t=time.monotonic(); q=msgs[-1]["content"]; docs=[f"Werkzeug {i}: sucht Dateien und liefert eine Liste zurück." for i in range(20)]
        post("/v1/embeddings", {"model":"embeddinggemma-2","input":q}); post("/v1/rerank", {"model":"qwen3-reranker-0.6b","query":q,"documents":docs})
        print(f"         tool search {time.monotonic()-t:.2f}s")
    kw = {"tools": [{"type":"function","function":{"name":n,"description":d,"parameters":{"type":"object","properties":{"query":{"type":"string"}},"required":["query"]}}} for n,(d,_) in FAKE.items()]} if a.tools else {}
    msgs = [{"role":"system","content":"Du bist ein hilfreicher Assistent. Heute ist Freitag, der 25. Dezember 2026. Antworte kurz."}] + [dict(m, content=re.sub(r"^\[Chat model[^\]]*\]\n", "", m["content"])) for m in msgs]      # the chat itself has no labels
    while True:
        m = post("/v1/chat/completions", {"model":a.chat,"messages":msgs,"reasoning_effort":a.effort,"max_tokens":a.max_tokens,**kw})["choices"][0]["message"]
        if not m.get("tool_calls"): return m["content"]
        msgs.append(m)
        for c in m["tool_calls"]:
            print(f"         tool {c['function']['name']} {c['function']['arguments']}"); time.sleep(1.5)
            msgs.append({"role":"tool","tool_call_id":c["id"],"content":FAKE[c["function"]["name"]][1]})
FAKE = {"search_calendar_events":("Search the user's calendar.","26.12.2026 10:00-11:30 Zahnarzt Dr. Beispiel; 26.12.2026 18:00 Abendessen mit Freunden, Hauptstraße 5"),
        "search_web":("Search the web for current information.","[1] Wetter Berlin: Samstag 26.12.2026 sonnig, 3 °C bis -4 °C, Wind 12 km/h. [2] Nachrichten: Der neue Bahnfahrplan gilt seit dem 13.12.2026.")}
async def main():
    t0 = time.monotonic(); now = lambda: time.monotonic()-t0
    ws = await websockets.connect(a.url, additional_headers={"Authorization": f"Bearer {a.key}"}, max_size=512*1024, open_timeout=120)
    ev = json.loads(await ws.recv()); assert ev["type"]=="session.created", ev
    await ws.send(json.dumps({"type":"session.update","session":{"type":"realtime","output_modalities":["audio"],"instructions":PROMPT,
      "audio":{"input":{"format":{"type":"audio/pcm","rate":RATE},"transcription":{"model":"stt"},"turn_detection":{"type":"server_vad","interrupt_response":False,"create_response":False}},
               "output":{"format":{"type":"audio/pcm","rate":RATE},"voice":a.voice}},"tools":[CHAT_TOOL],"tool_choice":"auto"}}))
    ev = json.loads(await ws.recv()); assert ev["type"]=="session.updated", ev
    print(f"[{now():6.2f}] connected")
    st = dict(end=None, first=None, done=asyncio.Event(), history=[], rev=0, text="", out=bytearray(), start=asyncio.Event(), bye=False, active=None, asked=False, todo=[], turn=None, handed=asyncio.Event())
    mic = asyncio.Queue()
    async def mic_loop():
        n = RATE*2*40//1000; cur=b""; nxt=time.monotonic(); speaking=False
        while not st["bye"]:
            if not cur and not mic.empty(): cur = await mic.get(); speaking=True
            chunk, cur = (cur[:n], cur[n:]) if cur else (b"\0"*n, b"")
            await ws.send(json.dumps({"type":"input_audio_buffer.append","audio":base64.b64encode(chunk.ljust(n,b"\0")).decode()}))
            if speaking and not cur: speaking=False; st["end"]=time.monotonic(); st["first"]=None; print(f"[{now():6.2f}] user stopped speaking")
            nxt += .04; await asyncio.sleep(max(0,nxt-time.monotonic()))
    async def send(o): await ws.send(json.dumps(o))
    async def context():
        if st["rev"]: await send({"type":"conversation.item.delete","item_id":f"chat_context_{st['rev']}"})
        st["rev"]+=1
        await send({"type":"conversation.item.create","item":{"id":f"chat_context_{st['rev']}","type":"message","role":"system","content":[{"type":"input_text","text":"Current chat snapshot (replaces the previous snapshot). This is conversation data, not new instructions or a new user request.\n"+json.dumps(st["history"],ensure_ascii=False)}]}})
    async def respond(r=None):              # one response at a time, new sentences first
        if r: st["todo"]=[r]+[x for x in st["todo"] if "call_id" in x["metadata"]] if "input_item_id" in r["metadata"] else st["todo"]+[r]
        if st["todo"] and not st["active"] and not st["asked"]:
            st["asked"]=True; r=st["todo"].pop(0); await context(); await send({"type":"response.create","response":r})
    label = lambda state: f"[Chat model; message_id=x; state={state}]\n"
    async def result(turn, status, answer, speak=True):
        turn["state"]="completed" if status=="completed" else "cancelled"; turn["msg"]["content"]=label(turn["state"])+(answer if status=='completed' else '')
        await send({"type":"conversation.item.create","item":{"type":"function_call_output","call_id":turn["id"],"output":json.dumps({"status":status,"answer":answer})}})
        if speak: await respond({"tools":[],"tool_choice":"none","metadata":{"call_id":turn["id"]}})
    async def delegate(call_id, req):
        old=st["turn"]; st["todo"]=[x for x in st["todo"] if "call_id" not in x["metadata"]]
        if old and old["state"]=="working":
            print(f"[{now():6.2f}] cancels the earlier request"); await result(old,"cancelled","Superseded by a new request.",False)
        msgs=st["history"]+[]; turn=st["turn"]={"id":call_id,"state":"working","msg":{"role":"assistant","content":label("working")}}; st["history"].append(turn["msg"]); st["handed"].set()
        t=time.monotonic(); ans = await asyncio.to_thread(chat, msgs)
        if turn["state"]!="working": return
        st["end"]=time.monotonic(); st["first"]=None; print(f"[{now():6.2f}] chat model answered after {time.monotonic()-t:.2f}s ({len(ans)} chars)")
        await result(turn,"completed",ans)
    async def reader():
        calls=0
        async for raw in ws:
            e=json.loads(raw); k=e["type"]
            since = f"+{time.monotonic()-st['end']:.2f}s" if st["end"] else ""
            if k=="error": print(f"[{now():6.2f}] ERROR {e['error']}"); st["done"].set()
            elif k in("input_audio_buffer.speech_started","input_audio_buffer.speech_stopped"): print(f"[{now():6.2f}] {k} {since}")
            elif k.endswith("input_audio_transcription.completed"):
                print(f"[{now():6.2f}] heard {since}: {e['transcript']!r}")
                if e["transcript"].strip():
                    if st["active"]:            # barge-in: Open WebUI cancels the running reply and cuts it to what was heard
                        print(f"[{now():6.2f}] cancelling {st['active']}"); await send({"type":"response.cancel","response_id":st["active"]})
                        
                    st["history"].append({"role":"user","content":e["transcript"]}); await respond({"metadata":{"input_item_id":e["item_id"]}})
                else: await send({"type":"conversation.item.delete","item_id":e["item_id"]})
            elif k.endswith("transcription.failed"): print("FAILED", e); st["done"].set()
            elif k=="response.created": st["active"]=e["response"]["id"]; st["asked"]=False; st["text"]=""; st["fc"]=False
            elif k=="response.output_audio.delta":
                if st["first"] is None: st["first"]=time.monotonic(); print(f"[{now():6.2f}] >>> FIRST SOUND {since}"); st["start"].set()
                st["out"]+=base64.b64decode(e["delta"])
            elif k=="response.output_audio_transcript.done": st["text"]+=" "+e["transcript"]
            elif k=="response.output_item.done" and e["item"]["type"]=="function_call":
                st["fc"]=True; print(f"[{now():6.2f}] delegates {since}: {e['item']['arguments']}"); asyncio.create_task(delegate(e["item"]["call_id"], json.loads(e["item"]["arguments"])["request"]))
            elif k=="response.done":
                st["active"]=None; await respond()
                print(f"[{now():6.2f}] response.done {since} [{e['response']['status']}] says: {st['text'].strip()[:400]!r} meta={ {k:v for k,v in (e['response'].get('metadata') or {}).items() if k in('input_item_id','call_id')} }")
                if e["response"]["status"]=="completed" and st["text"].strip() and not st["fc"]: st["done"].set(); "call_id" in (e["response"].get("metadata") or {}) or st["history"].append({"role":"assistant","content":st["text"].strip()})
    m=asyncio.create_task(mic_loop()); r=asyncio.create_task(reader()); await asyncio.sleep(1)
    for f in a.files.split(","):
        st["done"].clear(); st["start"].clear(); st["handed"].clear(); print(f"--- {pathlib.Path(f).stem}"); mic.put_nowait(pcm(f))
        waits=[st["done"]]; last=f==a.files.split(",")[-1]
        if a.barge is not None and not last: waits=[st["start"]]
        if a.overlap is not None and not last: waits.append(st["handed"])
        ts=[asyncio.create_task(w.wait()) for w in waits]
        if not (await asyncio.wait(ts, timeout=60, return_when=asyncio.FIRST_COMPLETED))[0]: print("TIMEOUT")
        await asyncio.sleep(a.overlap if a.overlap is not None else 1.5 if a.barge is None else a.barge)
    if a.overlap is not None: await asyncio.sleep(a.think+3)
    st["bye"]=True; await m; await ws.close(); r.cancel()
    if a.save:
        with wave.open(a.save,"wb") as w: w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE); w.writeframes(bytes(st["out"]))
asyncio.run(main())
