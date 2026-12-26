// kick <MiB> <hold_ms>: opens the GPU, makes a queue, optionally takes VRAM and touches it, then leaves. Every call forces a new run list.
#include <hip/hip_runtime.h>
#include <cstdio>
#include <cstdlib>
#include <unistd.h>
int main(int c,char**v){size_t m=c>1?atol(v[1]):1;int h=c>2?atoi(v[2]):0;void*p=0;
 if(hipSetDevice(0)||hipMalloc(&p,(m?m:1)<<20)){puts("alloc failed");return 1;}
 int e=hipMemset(p,1,(m?m:1)<<20);e|=hipDeviceSynchronize();usleep(h*1000);hipFree(p);return e;}
