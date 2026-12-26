"""rig.py MODE SECONDS TAG [ENV=V ...]: own voice + own Qwen4 (as the normal user), jobs started together until the voice hangs.
It unloads llama-swap's Qwen4 and voice (they reload on demand) and kills its own copies as soon as somebody connects to
llama-swap from outside. It changes no firmware, drivers or settings."""
import json,os,random,signal,subprocess,sys,threading,time,urllib.request as u
D=os.path.dirname(os.path.abspath(__file__)); H=os.path.expanduser("~"); M=H+"/models/"
mode,secs,tag=sys.argv[1],float(sys.argv[2]),sys.argv[3]; extra=dict(a.split("=",1) for a in sys.argv[4:])
Q=M+"ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF/"; V=M+"ggml-org/Qwen3-TTS-12Hz-1.7B-Base-GGUF/"
def busy():
    o=subprocess.run(["ss","-tnH","state","established","( sport = :8080 )"],capture_output=True,text=True).stdout
    return [l for l in o.splitlines() if l.split()[3].rsplit(":",1)[0] not in("127.0.0.1","[::1]","[::ffff:127.0.0.1]")]
P=[]
def stop(why):
    for p in P:
        try: os.killpg(p.pid,signal.SIGKILL)
        except ProcessLookupError: pass
    print("STOP",why,flush=True); os._exit(0)
def guard():
    while True:
        if busy(): stop("somebody is using llama-swap "+time.strftime("%T",time.gmtime()))
        time.sleep(.2)
def post(url,b,t):
    s=time.time()
    try: u.urlopen(u.Request(url,json.dumps(b).encode(),{"Content-Type":"application/json"}),timeout=t).read(); return time.time()-s
    except Exception as e: return -(time.time()-s)
def start(name,cmd,spy=True):
    e=dict(os.environ,GPU_MAX_HW_QUEUES="1",**extra)
    if spy: e.update(HSA_TOOLS_LIB=D+"/spy.so",SPY=f"{D}/{tag}.{name}.spy")
    p=subprocess.Popen(cmd,stdout=open(f"{D}/{tag}.{name}.log","w"),stderr=subprocess.STDOUT,env=e,start_new_session=True); P.append(p); return p
def ready(port):
    for _ in range(240):
        try: u.urlopen(f"http://127.0.0.1:{port}/health",timeout=2); return
        except Exception: time.sleep(.5)
        if any(p.poll() is not None for p in P): stop("a program of mine ended early")
    stop("not ready %d"%port)
if busy(): sys.exit("someone is connected, not started")
threading.Thread(target=guard,daemon=True).start()
post("http://127.0.0.1:8080/v1/chat/completions",{"model":"qwen4-35b-a3b:nothink","messages":[{"role":"user","content":"Hi"}],"max_tokens":2},90)   # as usual, Qwen4 pushes Nemotron out
for m in("qwen3-tts-engine","qwen4-35b-a3b"): post("http://127.0.0.1:8080/api/models/unload/"+m,{},30)
S=H+"/.local/bin/llama-server"
v=start("voice",[S,"--host","127.0.0.1","--port","7001","-m",V+"Qwen3-TTS-12Hz-1.7B-Base-Q4_K_M.gguf","--mmproj",V+"mmproj-Qwen3-TTS-12Hz-1.7B-Base-Q8_0.gguf",*"-ngl 99 -dev ROCm0 -t 4 -np 1 -c 1024 -b 512 -ub 512".split()])
if mode=="pair": q=start("qwen",[S,"--host","127.0.0.1","--port","7002","-m",Q+"Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf","--ple",Q+"ngram/Qwen4-35B-A3B-ngram-Q8_0.gguf","--mmproj",Q+"mmproj-Qwen4-35B-A3B-BF16.gguf",*"-ngl 99 -dev ROCm0 -cmoe --moe-cache-mib 950 -c 196608 -np 1 -fa on -ctk q8_0 -ctv q8_0 -b 2048 -ub 2048 -t 8 --jinja --metrics".split()])
start("gw",["python3",H+"/sovereign-inference-stack/tts/zonos_gateway.py","--port","7003","--engine","http://127.0.0.1:7001","--model-id","qwen3-tts","--speaker",H+"/speech-to-speech/thorsten.wav"],spy=False)
ready(7001); mode=="pair" and ready(7002); time.sleep(2)
say=lambda t="Einen Moment.":post("http://127.0.0.1:7003/v1/audio/speech",{"model":"qwen3-tts","voice":"alloy","input":t},1000)
say(); long="Wissen: "+" ".join(f"Punkt {i} beschreibt eine Sache." for i in range(150))
T=["Einen Moment.","Hallo! Mir geht es gut, danke. Womit kann ich dir helfen?","Morgen stehen zwei Termine an, um zehn Uhr der Zahnarzt und um achtzehn Uhr ein Abendessen mit Freunden."]
big="Wissen: "+" ".join(f"Punkt {i} beschreibt eine Sache." for i in range(330)); talk=[]
def chat(m,n): return post("http://127.0.0.1:7002/v1/chat/completions",{"messages":m,"max_tokens":n,"reasoning_effort":"off"},1000)
def warm(i): return chat([{"role":"system","content":big},{"role":"user","content":f"Hallo Nummer {i}"}],10)      # short request in a long chat
def other(i): return chat([{"role":"user","content":f"{i}{random.random()} Titel dafuer: "+" ".join(f"Wort{(i*7+k)%900}" for k in range(45))}],24)   # new short prompt: the long chat's state is copied off the card first
print("other job alone",other(0),flush=True)
t0=time.time(); n=0; slow=[]
while time.time()-t0<secs:
    n+=1; res={}
    a=threading.Thread(target=lambda:res.update(v=say(random.choice(T)))); b=threading.Thread(target=lambda:res.update(o=other(n)))
    gap=0; warm(n); j=random.uniform(-.3,.5)
    (a if j<0 else b).start(); time.sleep(abs(j)); (b if j<0 else a).start()
    a.join(5)
    if a.is_alive():
        h0=time.time(); nh=globals().get("nh",0)+1; both=b.is_alive(); a.join(4)     # control: 4 s more without doing anything
        line=f"HANG {nh} round {n} at {time.time()-t0:.0f}s other {'also stuck' if both else 'finished'}, after 4 s more {'still stuck' if a.is_alive() else 'released by itself'}"
        for k in range(1,4):
            if not a.is_alive() and not b.is_alive(): break
            k0=time.time(); subprocess.run([D+"/kick","1"],env=dict(os.environ,GPU_MAX_HW_QUEUES="1"),capture_output=True,timeout=20); kt=time.time()-k0
            a.join(5); va=time.time()-k0; b.join(5); vb=time.time()-k0
            line+=f" | kick {k} ({kt:.1f}s): voice {'still stuck' if a.is_alive() else f'done after {va:.1f}s'}, other {'still stuck' if b.is_alive() else f'done after {vb:.1f}s'}"
        print(line,flush=True)
        if a.is_alive() or b.is_alive(): stop("not released by kicks")
        continue
    b.join(60); slow.append(res.get("v",0))
print(f"end: no hang in {n-globals().get(chr(110)+chr(104),0)} of {n} rounds, voice median {sorted(slow)[len(slow)//2]:.2f}s min {min(slow):.2f} max {max(slow):.2f}s"); stop("done")
