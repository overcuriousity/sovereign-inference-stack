import json,sys,time,urllib.request,base64
port=sys.argv[1]; tag=sys.argv[2]
for i,p in enumerate(["A cozy wooden cabin in a snowy pine forest at dusk, warm light glowing from the windows, photorealistic",
                      "A red fox wearing a tiny scarf reading a newspaper titled 'DAILY NEWS' on a park bench, illustration"]):
    t=time.time()
    d=json.load(urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/v1/images/generations",json.dumps({"prompt":p,"n":1,"size":"1024x1024","output_format":"png"}).encode(),{"Content-Type":"application/json"}),timeout=900))
    b=base64.b64decode(d["data"][0]["b64_json"]); open(f"{tag}_{i}.png","wb").write(b)
    print(f"{tag} img{i}: {time.time()-t:.1f}s, {len(b)//1024} KiB")
