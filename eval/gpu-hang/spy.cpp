// LD_PRELOAD: remembers every HSA queue and appends read/write index and the packet at the read index to $SPY each second.
#define _GNU_SOURCE
#include <dlfcn.h>
#include <pthread.h>
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>
#include <hsa/hsa.h>
#include <hsa/hsa_api_trace.h>
static hsa_queue_t*Q[64];static int n;static pthread_once_t o=PTHREAD_ONCE_INIT;
static void*run(void*a){FILE*f=fopen(getenv("SPY"),"a");auto r=hsa_queue_load_read_index_relaxed;auto w=hsa_queue_load_write_index_relaxed;auto s=hsa_signal_load_relaxed;
 for(;;){sleep(1);for(int i=0;i<n;i++){uint64_t x=r(Q[i]),y=w(Q[i]);uint16_t*p=(uint16_t*)((char*)Q[i]->base_address+64*(x%Q[i]->size));
  fprintf(f,"%ld q%d r=%lu w=%lu hdr=%04x kernel=%lx barrier_dep=",time(0),i,x,y,p[0],((uint64_t*)p)[4]);
  if((p[0]&0xff)==3||(p[0]&0xff)==5)for(int k=0;k<5;k++){hsa_signal_t g=((hsa_signal_t*)p)[1+k];fprintf(f,"%ld ",g.handle?(long)s(g):-99);}
  fputc('\n',f);}fflush(f);}return 0;}
#include <sys/prctl.h>
static void st(void){prctl(PR_SET_PTRACER,PR_SET_PTRACER_ANY,0,0,0);pthread_t t;pthread_create(&t,0,run,0);}
static hsa_status_t(*real)(hsa_agent_t,uint32_t,hsa_queue_type32_t,void(*)(hsa_status_t,hsa_queue_t*,void*),void*,uint32_t,uint32_t,hsa_queue_t**);
static hsa_status_t mine(hsa_agent_t a,uint32_t s,hsa_queue_type32_t t,void(*cb)(hsa_status_t,hsa_queue_t*,void*),void*d,uint32_t p,uint32_t g,hsa_queue_t**q){
 hsa_status_t e=real(a,s,t,cb,d,p,g,q);if(!e&&n<64){Q[n++]=*q;pthread_once(&o,st);}return e;}
static decltype(hsa_amd_queue_create)*real2;
static hsa_status_t mine2(hsa_agent_t a,hsa_amd_queue_create_desc_t*d,uint32_t k){hsa_status_t e=real2(a,d,k);
 if(!e)for(uint32_t i=0;i<k&&n<64;i++)if(d[i].queue&&d[i].engine_type==0){Q[n++]=d[i].queue;pthread_once(&o,st);}return e;}
extern "C" __attribute__((visibility("default"))) bool OnLoad(void*t,uint64_t v,uint64_t c,const char*const*names){HsaApiTable*T=(HsaApiTable*)t;real=T->core_->hsa_queue_create_fn;T->core_->hsa_queue_create_fn=mine;real2=T->amd_ext_->hsa_amd_queue_create_fn;T->amd_ext_->hsa_amd_queue_create_fn=mine2;return true;}
extern "C" __attribute__((visibility("default"))) void OnUnload(){}
