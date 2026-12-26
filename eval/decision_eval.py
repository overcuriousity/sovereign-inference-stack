#!/usr/bin/env python3
"""Latency + sanity check for /v1/systemone decision models. usage: decision_eval.py URL [n] [model]"""
import json, sys, time, urllib.request
url = sys.argv[1].rstrip("/") + "/v1/systemone"; n = int(sys.argv[2]) if len(sys.argv) > 2 else 3
MODEL = sys.argv[3] if len(sys.argv) > 3 else None
cases = [
 ({"state": "Customer message: I was charged twice for my order last week and nobody has replied.",
   "questions": {"route": {"type": "choice", "instructions": "Which team should handle this?", "criteria": {"billing": None, "shipping": None, "technical": None}},
                 "angry": {"type": "noul", "instructions": "Is the customer angry?"},
                 "urgency": {"type": "score", "instructions": "How urgent is this?", "criteria": ["can wait", "this week", "today", "right now"]}}},
  lambda a: a["route"]["choice"] == "billing"),
 ({"state": "Kundennachricht: Das Paket kam beschädigt an, der Karton war völlig zerdrückt und die Vase ist zerbrochen.",
   "questions": {"route": {"type": "choice", "instructions": "Which team should handle this?", "criteria": {"billing": None, "shipping": None, "technical": None}},
                 "lang": {"type": "choice", "instructions": "Which language is the message written in?", "criteria": {"en": "English", "de": "German", "fr": "French"}}}},
  lambda a: a["route"]["choice"] == "shipping" and a["lang"]["choice"] == "de"),
 ({"state": " ".join(["The quarterly report shows revenue grew 12% while costs stayed flat; management expects similar growth next quarter."] * 25),
   "questions": {"sent": {"type": "choice", "instructions": "Overall sentiment of the report?", "criteria": {"positive": None, "neutral": None, "negative": None}}}},
  lambda a: a["sent"]["choice"] == "positive"),
]
for body, check in cases:
    ts = []
    for i in range(n):
        t0 = time.time()
        r = json.load(urllib.request.urlopen(urllib.request.Request(url, json.dumps({**body, **({"model": MODEL} if MODEL else {})}).encode(), {"Content-Type": "application/json"}), timeout=300))
        ts.append(time.time() - t0)
    a = r["answers"]
    print(f"{'PASS' if check(a) else 'FAIL'} tokens={r.get('usage',{}).get('input_tokens')} latency first={ts[0]*1000:.0f}ms best={min(ts)*1000:.0f}ms  {json.dumps({k: v.get('choice', v.get('noul', v.get('score'))) for k, v in a.items()})}")
