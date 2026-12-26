import json,sys,time,subprocess,wave
port=sys.argv[1]
for f,lang in [("de.wav","de"),("en.wav","en"),("de_long.wav","de")]:
    w=wave.open(f); dur=w.getnframes()/w.getframerate()
    t=time.time(); r=subprocess.run(["curl","-s",f"localhost:{port}/v1/audio/transcriptions","-F",f"file=@{f}","-F","model=x","-F",f"language={lang}"],capture_output=True,text=True).stdout; dt=time.time()-t
    try: txt=json.loads(r).get("text",r)
    except Exception: txt=r
    print(f"{port} {f:12s} {dur:5.1f}s audio -> {dt:5.2f}s ({dur/dt:5.1f}x RT) | {str(txt)[:110]!r}")
