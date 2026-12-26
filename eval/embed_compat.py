#!/usr/bin/env python3
"""Check whether two embedding model IDs produce the same vector space.

usage: embed_compat.py [BASE_URL] [MODEL_A] [MODEL_B]
default: http://127.0.0.1:8080 embeddinggemma:300m embeddinggemma-300m-st

Prints the per-text cosine between A and B (same space => ~1.0) and compares
retrieval: for each query, does B rank the documents in the same order as A?
Use it before switching an existing vector store to another embedding model.
Pass a reference vector file with --save/--check to verify that the production
model still reproduces the vectors stored earlier (e.g. after a llama.cpp update).
"""
import json, math, os, sys, urllib.request

args = [a for a in sys.argv[1:] if not a.startswith("--")]
BASE = args[0] if len(args) > 0 else "http://127.0.0.1:8080"
A = args[1] if len(args) > 1 else "embeddinggemma:300m"
B = args[2] if len(args) > 2 else "embeddinggemma-300m-st"
REF = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures/embeddinggemma-300m.reference.json")

QUERIES = ["task: search result | query: Wie hoch ist der Eiffelturm?",
           "task: search result | query: how do I reset my router password",
           "task: search result | query: Nebenwirkungen von Ibuprofen"]
DOCS = ["title: none | text: Der Eiffelturm in Paris ist 330 Meter hoch und wurde 1889 eröffnet.",
        "title: none | text: To reset the admin password, hold the reset button for 10 seconds.",
        "title: none | text: Ibuprofen kann Magenbeschwerden, Übelkeit und Kopfschmerzen verursachen.",
        "title: none | text: Bananas are rich in potassium and grow in tropical climates.",
        "title: none | text: Die Deutsche Bahn setzt ab Januar zusätzliche Sprinter-Züge ein."]


def embed(model, texts):
    body = json.dumps({"model": model, "input": texts}).encode()
    r = json.load(urllib.request.urlopen(urllib.request.Request(
        BASE + "/v1/embeddings", body, {"Content-Type": "application/json"}), timeout=300))
    return [d["embedding"] for d in sorted(r["data"], key=lambda d: d["index"])]


def cos(u, v):
    return sum(a * b for a, b in zip(u, v)) / (math.sqrt(sum(a * a for a in u)) * math.sqrt(sum(b * b for b in v)))


def ranking(q, docs):
    return sorted(range(len(docs)), key=lambda i: -cos(q, docs[i]))


texts = QUERIES + DOCS
va = embed(A, texts)

if "--save" in sys.argv:
    json.dump({"model": A, "texts": texts, "vectors": va}, open(REF, "w"))
    print(f"saved {len(va)} reference vectors of {A} to {REF}")
    sys.exit(0)
if "--check" in sys.argv:
    ref = json.load(open(REF))
    sims = [cos(x, y) for x, y in zip(va, ref["vectors"])]
    ok = min(sims) > 0.999
    print(f"{A} vs stored reference: min cosine {min(sims):.6f} -> {'SAME vectors' if ok else 'CHANGED - re-embed or roll back'}")
    sys.exit(0 if ok else 1)

vb = embed(B, texts)
print(f"A={A} dim={len(va[0])}   B={B} dim={len(vb[0])}")
if len(va[0]) == len(vb[0]):
    sims = [cos(x, y) for x, y in zip(va, vb)]
    print(f"cosine(A,B) per text: min {min(sims):.4f} mean {sum(sims)/len(sims):.4f}  "
          f"({'same space' if min(sims) > 0.99 else 'DIFFERENT space: do not mix in one store'})")
nq = len(QUERIES)
same = sum(ranking(va[i], va[nq:]) == ranking(vb[i], vb[nq:]) for i in range(nq))
top1 = sum(ranking(va[i], va[nq:])[0] == ranking(vb[i], vb[nq:])[0] for i in range(nq))
print(f"retrieval: identical full ranking {same}/{nq}, identical top-1 {top1}/{nq}")
