import json,sys,urllib.request,time
base,model=sys.argv[1],sys.argv[2]; extra=json.loads(sys.argv[3]) if len(sys.argv)>3 else {}
def ask(msgs,**kw):
    b={"model":model,"messages":msgs,"max_tokens":400,"temperature":0.1}; b.update(extra); b.update(kw)
    t=time.time(); d=json.load(urllib.request.urlopen(urllib.request.Request(base+"/v1/chat/completions",json.dumps(b).encode(),{"Content-Type":"application/json"}),timeout=300))
    return d,time.time()-t
art="Die Deutsche Bahn hat angekündigt, ab Januar 2027 auf der Strecke Berlin–München zusätzliche Sprinter-Züge einzusetzen. Die Fahrzeit soll auf unter vier Stunden sinken. Fahrgastverbände begrüßen den Schritt, kritisieren aber die steigenden Ticketpreise."
for name,msgs,kw in [
 ("title",[{"role":"system","content":"Reply with the title only, no quotes, no markdown."},{"role":"user","content":"Erzeuge einen kurzen deutschen Titel (max 8 Wörter) für diesen Text:\n"+art}],{}),
 ("summary-en",[{"role":"user","content":"Summarize the following German text in one English sentence:\n"+art}],{}),
 ("rewrite",[{"role":"user","content":"Rewrite more formally, keep German: 'Hey Leute, das Meeting morgen fällt aus, sorry!'"}],{}),
 ("json",[{"role":"user","content":"Tag this text:\n"+art}],{"response_format":{"type":"json_schema","json_schema":{"name":"t","schema":{"type":"object","properties":{"tags":{"type":"array","items":{"type":"string"},"maxItems":5},"topic":{"type":"string","enum":["transport","politics","sports","tech"]}},"required":["tags","topic"]}}}}),
]:
    d,t=ask(msgs,**kw); c=d["choices"][0]["message"]["content"]
    print(f"{name:10s} {t:5.2f}s {d['timings']['predicted_per_second']:5.1f}tok/s | {c.strip()[:200]!r}")
