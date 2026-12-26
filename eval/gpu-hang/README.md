Provokes the GPU hang of docs/FINDINGS.md section 12 with private copies of the voice and Qwen4. It unloads llama-swap's own
two and gives up as soon as somebody connects to llama-swap, so run it only when nobody uses the stack.

    /opt/rocm/core/bin/hipcc --offload-arch=gfx1030 kick.cpp -o kick -Wl,-rpath,/opt/rocm/core/lib
    mkdir -p incl; ln -sfn /opt/rocm/core/include/hsa incl/inc
    g++ -std=c++17 -shared -fPIC -O1 -w -fpermissive -Iincl -I/opt/rocm/core/include -I/opt/rocm/core/include/hsa spy.cpp -o spy.so -L/opt/rocm/core/lib -lhsa-runtime64
    python3 rig.py pair 480 test1

Measured with MEC firmware 0x74: 2 hangs in 140 rounds, both freed by `kick`.
