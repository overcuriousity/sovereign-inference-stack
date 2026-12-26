#!/usr/bin/env python3
"""Functional + speed checks for an OpenAI-compatible chat endpoint (llama-server / llama-swap).

usage: llm_eval.py --base http://127.0.0.1:8080 --model NAME [--tests speed,tools,json,think,vision,needle] [--needle-tokens 60000]
Only the standard library is used.
"""
import argparse, base64, json, os, random, re, struct, sys, time, urllib.request, zlib

def post(base, path, body, timeout=900):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.load(r)
    return data, time.time() - t0

def chat(a, messages, **kw):
    body = {"model": a.model, "messages": messages, "temperature": kw.pop("temperature", 0.6), "max_tokens": kw.pop("max_tokens", 1024)}
    body.update(kw)
    return post(a.base, "/v1/chat/completions", body)

def timings(d):
    t = d.get("timings") or {}
    return t

def ok(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name} {detail}")
    return bool(cond)

# ---------------------------------------------------------------- speed
def t_speed(a):
    prompt = "Write a detailed, well structured explanation (about 600 words) of how a refrigerator works, covering the thermodynamic cycle."
    res = []
    for effort in ("off",):
        d, dt = chat(a, [{"role": "user", "content": prompt}], max_tokens=700, temperature=0.0, reasoning_effort=effort)
        t = timings(d)
        u = d.get("usage", {})
        dr = t.get("draft_n_accepted"), t.get("draft_n")
        print(f"  decode: {t.get('predicted_per_second', 0):.1f} tok/s over {t.get('predicted_n')} tok | prompt {t.get('prompt_per_second', 0):.0f} tok/s ({t.get('prompt_n')} tok) | wall {dt:.1f}s | draft acc/gen {dr}")
        res.append(t.get("predicted_per_second", 0))
    # prompt processing on a long-ish prompt
    filler = " ".join(f"Item {i}: the quick brown fox jumps over the lazy dog number {i}." for i in range(900))
    d, dt = chat(a, [{"role": "user", "content": filler + "\n\nHow many items are listed? Answer with just the number."}], max_tokens=20, temperature=0.0, reasoning_effort="off")
    t = timings(d)
    print(f"  prefill: {t.get('prompt_per_second', 0):.0f} tok/s over {t.get('prompt_n')} tok, answer={d['choices'][0]['message'].get('content','')[:40]!r}")
    return True

# ---------------------------------------------------------------- tools
TOOLS = [
    {"type": "function", "function": {"name": "get_weather", "description": "Get the current weather for a city",
        "parameters": {"type": "object", "properties": {"city": {"type": "string"}, "unit": {"type": "string", "enum": ["celsius", "fahrenheit"]}}, "required": ["city", "unit"]}}},
    {"type": "function", "function": {"name": "search_flights", "description": "Search flights between two airports on a date",
        "parameters": {"type": "object", "properties": {"origin": {"type": "string", "description": "IATA code"}, "destination": {"type": "string", "description": "IATA code"}, "date": {"type": "string", "description": "YYYY-MM-DD"}}, "required": ["origin", "destination", "date"]}}},
]

def t_tools(a):
    allok = True
    for effort in ("off", "low"):
        msgs = [{"role": "system", "content": "You are a helpful assistant. Use tools when needed."},
                {"role": "user", "content": "What's the weather in Berlin in celsius, and find me a flight from FRA to LIS on 2027-03-14."}]
        d, dt = chat(a, msgs, tools=TOOLS, tool_choice="auto", reasoning_effort=effort, temperature=0.2, max_tokens=2048)
        m = d["choices"][0]["message"]
        calls = m.get("tool_calls") or []
        names = sorted(c["function"]["name"] for c in calls)
        args_ok = True
        for c in calls:
            try:
                json.loads(c["function"]["arguments"])
            except Exception:
                args_ok = False
        allok &= ok(f"tools/parallel effort={effort}", names == ["get_weather", "search_flights"] and args_ok, f"calls={[(c['function']['name'], c['function']['arguments']) for c in calls]} {dt:.1f}s")
        if not calls:
            continue
        # second turn with tool results
        msgs.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": calls})
        for c in calls:
            out = {"get_weather": {"temp": 7, "condition": "light rain"}, "search_flights": {"flights": [{"flight": "TP579", "dep": "10:05", "price_eur": 189}]}}[c["function"]["name"]]
            msgs.append({"role": "tool", "tool_call_id": c.get("id", ""), "content": json.dumps(out)})
        d2, dt2 = chat(a, msgs, tools=TOOLS, reasoning_effort=effort, temperature=0.2, max_tokens=1024)
        txt = d2["choices"][0]["message"].get("content") or ""
        allok &= ok(f"tools/followup effort={effort}", "TP579" in txt and ("7" in txt), f"{txt[:160]!r} {dt2:.1f}s")
    # required tool choice
    d, dt = chat(a, [{"role": "user", "content": "Weather in Tokyo please, fahrenheit."}], tools=TOOLS, tool_choice="required", reasoning_effort="off", temperature=0.2)
    calls = d["choices"][0]["message"].get("tool_calls") or []
    allok &= ok("tools/required", len(calls) == 1 and json.loads(calls[0]["function"]["arguments"]).get("unit") == "fahrenheit", f"{calls}")
    return allok

# ---------------------------------------------------------------- json
SCHEMA = {"type": "object", "properties": {
    "title": {"type": "string"}, "language": {"type": "string", "enum": ["de", "en", "fr"]},
    "tags": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 5},
    "sentiment": {"type": "number", "minimum": -1, "maximum": 1},
    "entities": {"type": "array", "items": {"type": "object", "properties": {"name": {"type": "string"}, "type": {"type": "string", "enum": ["person", "org", "place"]}}, "required": ["name", "type"]}}},
    "required": ["title", "language", "tags", "sentiment", "entities"], "additionalProperties": False}
TEXT = "Gestern hat die Siemens AG in München angekündigt, dass Roland Busch eine neue KI-Fabrik in Erlangen eröffnen wird. Die Mitarbeiter reagierten begeistert."

def validate(obj, schema):
    t = schema.get("type")
    if t == "object":
        if not isinstance(obj, dict): return False
        for r in schema.get("required", []):
            if r not in obj: return False
        if schema.get("additionalProperties") is False and set(obj) - set(schema["properties"]): return False
        return all(validate(obj[k], schema["properties"][k]) for k in obj if k in schema["properties"])
    if t == "array":
        if not isinstance(obj, list): return False
        if len(obj) < schema.get("minItems", 0) or len(obj) > schema.get("maxItems", 1 << 30): return False
        return all(validate(x, schema["items"]) for x in obj)
    if t == "string":
        return isinstance(obj, str) and ("enum" not in schema or obj in schema["enum"])
    if t == "number":
        return isinstance(obj, (int, float)) and schema.get("minimum", -1e9) <= obj <= schema.get("maximum", 1e9)
    return True

def t_json(a):
    allok = True
    for effort in ("off", "low"):
        d, dt = chat(a, [{"role": "user", "content": "Analyse this text and fill the schema:\n" + TEXT}], reasoning_effort=effort, temperature=0.3, max_tokens=2048,
                     response_format={"type": "json_schema", "json_schema": {"name": "analysis", "strict": True, "schema": SCHEMA}})
        c = d["choices"][0]["message"].get("content") or ""
        try:
            obj = json.loads(c); v = validate(obj, SCHEMA)
        except Exception as e:
            obj, v = c[:200], False
        allok &= ok(f"json_schema effort={effort}", v and obj.get("language") == "de", f"{json.dumps(obj, ensure_ascii=False)[:220]} {dt:.1f}s")
    d, dt = chat(a, [{"role": "user", "content": "Give me a JSON object with keys 'city' and 'country' for the capital of Portugal."}], reasoning_effort="off", temperature=0.2, response_format={"type": "json_object"})
    c = d["choices"][0]["message"].get("content") or ""
    try: obj = json.loads(c); v = isinstance(obj, dict) and "lisbon" in json.dumps(obj).lower()
    except Exception: v = False
    allok &= ok("json_object", v, c[:120])
    return allok

# ---------------------------------------------------------------- think toggle
def t_think(a):
    q = "A bat and a ball cost $1.10 in total. The bat costs $1.00 more than the ball. How much does the ball cost in cents? End with 'ANSWER: <n>'."
    allok = True
    for effort in ("off", "low", "high"):
        d, dt = chat(a, [{"role": "user", "content": q}], reasoning_effort=effort, temperature=0.6, max_tokens=4096)
        m = d["choices"][0]["message"]
        rc = m.get("reasoning_content") or ""
        c = m.get("content") or ""
        good = "5" in (re.findall(r"ANSWER:\s*\$?(\d+)", c) or [""])[-1] and (re.findall(r"ANSWER:\s*\$?(\d+)", c) or ["0"])[-1] == "5"
        cond = good and (len(rc) == 0 if effort == "off" else True)
        allok &= ok(f"think effort={effort}", cond, f"reasoning_chars={len(rc)} completion_tokens={d.get('usage',{}).get('completion_tokens')} {dt:.1f}s ans={c[-40:]!r}")
    return allok

# ---------------------------------------------------------------- vision
def png_bytes(w, h, pixel):
    raw = b"".join(b"\x00" + b"".join(bytes(pixel(x, y)) for x in range(w)) for y in range(h))
    def chunk(t, d): return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")

def t_vision(a):
    # left half red, right half blue, a green square in the middle
    def px(x, y):
        if 96 <= x < 160 and 96 <= y < 160: return (0, 200, 0)
        return (220, 0, 0) if x < 128 else (0, 0, 220)
    img = base64.b64encode(png_bytes(256, 256, px)).decode()
    d, dt = chat(a, [{"role": "user", "content": [{"type": "text", "text": "Describe this image: which colors are on the left half, right half, and what shape is in the center and its color? Be brief."},
                                                   {"type": "image_url", "image_url": {"url": "data:image/png;base64," + img}}]}], reasoning_effort="off", temperature=0.2, max_tokens=300)
    c = (d["choices"][0]["message"].get("content") or "").lower()
    return ok("vision", "red" in c and "blue" in c and "green" in c and "square" in c, f"{c[:200]!r} {dt:.1f}s")

# ---------------------------------------------------------------- needle
def t_needle(a):
    random.seed(1)
    words = "alpha beta gamma delta river mountain cloud stone paper glass orange violet engine signal market garden".split()
    target = a.needle_tokens
    # ~1.3 tokens/word for this vocab -> approximate
    n_words = int(target / 1.35)
    hay = [random.choice(words) for _ in range(n_words)]
    pos = int(n_words * 0.37)
    hay.insert(pos, " The secret passphrase is 'cobalt-falcon-4417'. ")
    text = " ".join(hay)
    d, dt = chat(a, [{"role": "user", "content": text + "\n\nWhat is the secret passphrase mentioned in the text? Reply with the passphrase only."}], reasoning_effort="off", temperature=0.0, max_tokens=50)
    c = d["choices"][0]["message"].get("content") or ""
    t = timings(d)
    return ok(f"needle@{t.get('prompt_n')}tok", "cobalt-falcon-4417" in c, f"{c!r} prefill {t.get('prompt_per_second',0):.0f} tok/s, total {dt:.1f}s")

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--base", default="http://127.0.0.1:8080")
    p.add_argument("--model", default="x")
    p.add_argument("--tests", default="speed,tools,json,think,vision")
    p.add_argument("--needle-tokens", type=int, default=60000)
    a = p.parse_args()
    fns = {"speed": t_speed, "tools": t_tools, "json": t_json, "think": t_think, "vision": t_vision, "needle": t_needle}
    res = {}
    for t in a.tests.split(","):
        print(f"== {t}")
        try:
            res[t] = fns[t](a)
        except Exception as e:
            print(f"[ERROR] {t}: {e}")
            res[t] = False
    print("SUMMARY", json.dumps(res))

if __name__ == "__main__":
    main()
