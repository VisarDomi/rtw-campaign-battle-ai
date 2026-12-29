/* Engine performance patches (Sleep, grid mesh weld, map clear), fairness & campaign hooks. */
#include "bridge_internal.h"

/* Private all-model campaigns: the game's main loop (0x409F28) calls its device check 0xED6E00 every
 * iteration, and that check starts with an unconditional Sleep(10) (return address 0xED6E0F) before
 * TestCooperativeLevel. In Wine that is ~10-11 ms a frame: the campaign map pumped at ~90 Hz with the main
 * thread half idle, and every bridge request waited for it (2026-12-15 Sleep histogram: Sleep(10) from
 * 0xED6E0F once a frame, Sleep(0) spins elsewhere). Without fought battles (battle time runs per frame) that
 * one call sleeps 1 ms; DXVK's private frame cap (240) still paces the frames. The user's normal game is
 * untouched. A few histograms of game-thread Sleep callers are logged for the record. */
/* Path-map clear (0x4CDBA4, __fastcall, ecx -> {base, dwords}): zeroes dwords/2 qwords with an MMX
 * store loop whose stride is reloaded from the stack each iteration; called for two map-sized buffers
 * (map width x height dwords) per path query, ~15% of the Eleutheroi turn (peek-v40-profile). The
 * replacement clears the same bytes with rep stosb (ERMSB). EB_AI_FAST_MAP_CLEAR=0 runs a copy of the
 * original loop through the same counters, for measurement. */
int fast_map_clear=1;volatile LONG64 map_clear_calls,map_clear_bytes,map_clear_ticks;
static void __attribute__((fastcall)) timed_map_clear(uint32_t *buffer) {
    LARGE_INTEGER a,b;QueryPerformanceCounter(&a);
    uint32_t units=buffer[1]>>1;unsigned char *dst=(unsigned char *)(uintptr_t)buffer[0];
    if(units) {
        if(fast_map_clear) { size_t bytes=(size_t)units*8;__asm__ __volatile__("cld\n\trep stosb":"+D"(dst),"+c"(bytes):"a"(0):"memory"); }
        else { uint32_t n=units;__asm__ __volatile__("pxor %%mm0,%%mm0\n1:\n\tmovq %%mm0,(%0)\n\taddl $8,%0\n\tdecl %1\n\tjnz 1b\n\temms":"+r"(dst),"+r"(n)::"memory"); }
    }
    QueryPerformanceCounter(&b);
    InterlockedIncrement64(&map_clear_calls);InterlockedAdd64(&map_clear_bytes,(LONG64)units*8);InterlockedAdd64(&map_clear_ticks,b.QuadPart-a.QuadPart);
}
int install_map_clear(void) {
    uintptr_t at=0x4cdba4u;static const unsigned char expected[6]={0x53,0x83,0xec,0x20,0x8b,0x01};unsigned char old[6];
    if(!rd(at,old,6)||memcmp(old,expected,6))return 0;
    unsigned char patch[5]={0xe9,0,0,0,0};uint32_t delta=(uint32_t)(uintptr_t)&timed_map_clear-(uint32_t)(at+5);memcpy(patch+1,&delta,4);
    DWORD protection;if(!VirtualProtect((void *)at,5,PAGE_EXECUTE_READWRITE,&protection))return 0;
    memcpy((void *)at,patch,5);FlushInstructionCache(GetCurrentProcess(),(void *)at,5);VirtualProtect((void *)at,5,protection,&protection);return 1;
}
/* Mesh vertex weld (0xDB7D68, __thiscall(mesh, float eps), ret 4): merges each later vertex whose position
 * is within eps of an earlier one on every axis (x87 fsub/fabs/fcomp, strict <), remaps the ushort
 * triangle corners and removes the vertex (36-byte records). The stock loop is O(n^2): ~4% of the game
 * thread on the campaign map (aerial river/tree meshes; perf, cheap-noaudio-3r-v1). The replacement finds
 * the same pairs with a grid and reproduces the stock order exactly, including its quirk: after a vertex is
 * removed the stock inner index still advances, so the vertex that moved into its slot is not compared with
 * the same earlier vertex. weld_reference() is the stock loop, used for small meshes and odd inputs. */
typedef struct { unsigned char *verts; uint16_t *tris; uint32_t nverts,ntris; unsigned char welded; } weld_mesh;
static int weld_close(const float *a,const float *b,float eps) {
    long double e=eps;
    return fabsl((long double)a[0]-b[0])<e&&fabsl((long double)a[1]-b[1])<e&&fabsl((long double)a[2]-b[2])<e;
}
static void weld_reference(weld_mesh *m,float eps) {
    uint32_t i=0;
    while(i<m->nverts) {
        for(uint32_t j=i+1;j<m->nverts;j++) {
            if(i==j||!weld_close((const float *)(m->verts+i*36),(const float *)(m->verts+j*36),eps))continue;
            for(uint32_t t=0;t<m->ntris*3;t++) {
                uint32_t c=m->tris[t];
                if(c==j) { m->tris[t]=(uint16_t)i;c=i; }
                if(j<c)m->tris[t]=(uint16_t)(c-1);
            }
            m->nverts--;
            if(j<m->nverts)memmove(m->verts+j*36,m->verts+(j+1)*36,(size_t)(m->nverts-j)*36);
        }
        i++;
    }
    m->welded=1;
}
static __attribute__((target("sse2,fpmath=sse"),noipa)) int weld_cells(const weld_mesh *m,const float *eps,int32_t *cell) {
    double size=2.0*(double)*eps;
    for(uint32_t k=0;k<m->nverts;k++) {
        const float *v=(const float *)(m->verts+k*36);
        for(int a=0;a<3;a++) {
            double q=(double)v[a]/size;
            if(!(q>-1e9&&q<1e9))return 0;
            cell[k*3+a]=(int32_t)floor(q);
        }
    }
    return 1;
}
volatile LONG64 weld_calls,weld_fast,weld_vertices,weld_ticks,weld_checked,weld_mismatched;int weld_check;
static void weld_grid(weld_mesh *m,float eps) {
    uint32_t n=m->nverts;
    if(n<64||n>65535||!(eps>0.0f)||!(eps<1e30f)) { weld_reference(m,eps);return; }
    int32_t *cell=(int32_t *)malloc((size_t)n*12);uint32_t buckets=1;while(buckets<2*n)buckets<<=1;
    int32_t *head=(int32_t *)malloc((size_t)buckets*4),*chain=(int32_t *)malloc((size_t)n*4),*next=(int32_t *)malloc((size_t)n*4),
            *prev=(int32_t *)malloc((size_t)n*4),*rep=(int32_t *)malloc((size_t)n*4),*found=(int32_t *)malloc((size_t)n*4);
    if(!cell||!head||!chain||!next||!prev||!rep||!found||!weld_cells(m,&eps,cell)) {
        free(cell);free(head);free(chain);free(next);free(prev);free(rep);free(found);weld_reference(m,eps);return;
    }
    #define WELD_HASH(x,y,z) ((((uint32_t)(x)*73856093u)^((uint32_t)(y)*19349663u)^((uint32_t)(z)*83492791u))&(buckets-1))
    for(uint32_t b=0;b<buckets;b++)head[b]=-1;
    for(int32_t k=(int32_t)n-1;k>=0;k--) { uint32_t h=WELD_HASH(cell[k*3],cell[k*3+1],cell[k*3+2]);chain[k]=head[h];head[h]=k; }
    for(uint32_t k=0;k<n;k++) { next[k]=k+1<n?(int32_t)k+1:-1;prev[k]=(int32_t)k-1;rep[k]=(int32_t)k; }
    uint32_t removed=0;
    for(uint32_t i=0;i<n;i++) {
        if(rep[i]!=(int32_t)i)continue;
        const float *vi=(const float *)(m->verts+i*36);uint32_t count=0;
        for(int dx=-1;dx<=1;dx++)for(int dy=-1;dy<=1;dy++)for(int dz=-1;dz<=1;dz++) {
            int32_t cx=cell[i*3]+dx,cy=cell[i*3+1]+dy,cz=cell[i*3+2]+dz;
            for(int32_t k=head[WELD_HASH(cx,cy,cz)];k>=0;k=chain[k]) {
                if((uint32_t)k<=i||rep[k]!=k||cell[k*3]!=cx||cell[k*3+1]!=cy||cell[k*3+2]!=cz)continue;
                if(weld_close(vi,(const float *)(m->verts+(uint32_t)k*36),eps))found[count++]=k;
            }
        }
        if(!count)continue;
        for(uint32_t a=1;a<count;a++) { int32_t v=found[a];uint32_t b=a;while(b&&found[b-1]>v) { found[b]=found[b-1];b--; }found[b]=v; }
        int32_t skip=-1;
        for(uint32_t a=0;a<count;a++) {
            int32_t c=found[a];
            if(skip>=0&&c>skip)skip=-1;
            if(c==skip) { skip=-1;continue; }
            rep[c]=(int32_t)i;removed++;
            if(prev[c]>=0)next[prev[c]]=next[c];
            if(next[c]>=0)prev[next[c]]=prev[c];
            skip=next[c];
        }
    }
    if(removed) {
        int32_t *rank=cell;uint32_t out=0;   /* cell is no longer needed */
        for(uint32_t k=0;k<n;k++)if(rep[k]==(int32_t)k) { if(out!=k)memmove(m->verts+out*36,m->verts+k*36,36);rank[k]=(int32_t)out++; }
        for(uint32_t t=0;t<m->ntris*3;t++) {
            uint32_t c=m->tris[t];
            m->tris[t]=(uint16_t)(c<n?(uint32_t)rank[rep[c]]:c-removed);
        }
        m->nverts=out;
    }
    #undef WELD_HASH
    free(cell);free(head);free(chain);free(next);free(prev);free(rep);free(found);
    m->welded=1;
}
static void __attribute__((thiscall)) timed_weld(weld_mesh *m,float eps) {
    LARGE_INTEGER a,b;QueryPerformanceCounter(&a);uint32_t n=m->nverts;
    if(weld_check&&n>=64&&n<=65535) {
        /* Validation runs: the stock loop on a copy must give the same vertices and corners. */
        weld_mesh copy=*m;copy.verts=(unsigned char *)malloc((size_t)n*36);copy.tris=(uint16_t *)malloc((size_t)m->ntris*6+2);
        if(copy.verts&&copy.tris) {
            memcpy(copy.verts,m->verts,(size_t)n*36);memcpy(copy.tris,m->tris,(size_t)m->ntris*6);weld_reference(&copy,eps);weld_grid(m,eps);
            int same=copy.nverts==m->nverts&&!memcmp(copy.verts,m->verts,(size_t)m->nverts*36)&&!memcmp(copy.tris,m->tris,(size_t)m->ntris*6);
            InterlockedIncrement64(&weld_checked);if(!same&&InterlockedIncrement64(&weld_mismatched)<=8)note("vertex weld mismatch n=%u tris=%u eps=%g",n,m->ntris,(double)eps);
        } else weld_grid(m,eps);
        free(copy.verts);free(copy.tris);
    } else weld_grid(m,eps);
    QueryPerformanceCounter(&b);
    InterlockedIncrement64(&weld_calls);if(n>=64)InterlockedIncrement64(&weld_fast);InterlockedAdd64(&weld_vertices,n);InterlockedAdd64(&weld_ticks,b.QuadPart-a.QuadPart);
}
int install_weld(void) {
    uintptr_t at=0xdb7d68u;static const unsigned char expected[7]={0x57,0x56,0x55,0x53,0x83,0xec,0x24};unsigned char old[7];
    if(!rd(at,old,7)||memcmp(old,expected,7))return 0;
    unsigned char patch[5]={0xe9,0,0,0,0};uint32_t delta=(uint32_t)(uintptr_t)&timed_weld-(uint32_t)(at+5);memcpy(patch+1,&delta,4);
    DWORD protection;if(!VirtualProtect((void *)at,5,PAGE_EXECUTE_READWRITE,&protection))return 0;
    memcpy((void *)at,patch,5);FlushInstructionCache(GetCurrentProcess(),(void *)at,5);VirtualProtect((void *)at,5,protection,&protection);return 1;
}
typedef VOID (WINAPI *sleep_fn)(DWORD);
static sleep_fn original_sleep;static volatile LONG sleep_probe_calls,sleep_probe_reports;
int short_frame_sleep,sleep_hook_installed;
volatile ULONGLONG last_ipc_activity;
int skip_switch_radar=1,fast_notification_close=1,fast_instant_moves=1;
volatile LONG radar_rebuild_skips,notif_fast_closes,instant_move_hits;
typedef int(__attribute__((thiscall)) *instant_move_fn)(void *,void *,int,int);
/* Call-site hooks at 0x58ecba (sub_58e474 character tile-step loop) and 0x5aa44a (sub_5aa41c active
 * character action sequence: siege setup, garrison step-out, spy infiltration), leaving camera 0x4c67a2
 * and per-frame idle animation 0x5a9d58 untouched. Returning 1 uses the engine's stock AI fast-move
 * path to complete active moves/actions in one tick while preserving full stock gameplay logic
 * (MP, fog, ZoC, ambush, encounters, sieges). Opt-out: EB_AI_INSTANT_MOVES=0. */
static int __attribute__((thiscall,force_align_arg_pointer)) hooked_instant_move(void *self,void *character,int x,int y) {
    if(campaign_all_npc&&test_human_end_limit&&fast_instant_moves&&campaign_event_serial>0&&
       !InterlockedCompareExchange(&in_battle,0,0)&&
       !InterlockedCompareExchange(&model_speed_up_suspended,0,0)) {
        uintptr_t speed=u32(0x2738324u);
        if(speed&&readable(speed+0x23a,1)&&*(unsigned char *)(speed+0x23a)==0) {
            *(unsigned char *)(speed+0x239)=1;
            InterlockedIncrement(&instant_move_hits);
            return 1;
        }
    }
    return ((instant_move_fn)0x4c6d18u)(self,character,x,y);
}
int install_instant_move_hook(void) {
    int a=hook_call(0x58ecbau,0x4c6d18u,(void *)hooked_instant_move);
    int b=hook_call(0x5aa44au,0x4c6d18u,(void *)hooked_instant_move);
    return a&&b;
}
typedef void(__attribute__((thiscall)) *radar_rebuild_fn)(void *);
static radar_rebuild_fn original_radar_rebuild;
/* ui_radar::0xcd4020 renders the 256x256 D3D minimap texture (~56 ms per call) on faction switches,
 * ownership changes, fog refreshes and round boundaries. Private unattended AI campaigns never read
 * the minimap pixels; after initial load (campaign_event_serial > 0) skip it via its own 0xcd4020 entry. */
static void __attribute__((fastcall,force_align_arg_pointer)) hooked_radar_rebuild(void *self,void *unused) {
    (void)unused;
    if(campaign_all_npc&&skip_switch_radar&&campaign_event_serial>0) {
        InterlockedIncrement(&radar_rebuild_skips);
        return;
    }
    if(original_radar_rebuild)original_radar_rebuild(self);
}
int install_radar_skip_hook(void) {
    uintptr_t entry=0xcd4020u;
    const unsigned char displaced[9]={0x55,0x8b,0xec,0x81,0xec,0xfc,0x01,0x00,0x00};
    unsigned char old[9];
    if(!rd(entry,old,sizeof old)||memcmp(old,displaced,sizeof displaced))return 0;
    unsigned char *trampoline=(unsigned char *)VirtualAlloc(NULL,14,MEM_COMMIT|MEM_RESERVE,PAGE_READWRITE);
    if(!trampoline)return 0;
    memcpy(trampoline,displaced,9);trampoline[9]=0xe9;
    uint32_t back=(uint32_t)(entry+9)-(uint32_t)(uintptr_t)(trampoline+14);memcpy(trampoline+10,&back,4);
    DWORD protection;
    if(!VirtualProtect(trampoline,14,PAGE_EXECUTE_READ,&protection)) { VirtualFree(trampoline,0,MEM_RELEASE);return 0; }
    FlushInstructionCache(GetCurrentProcess(),trampoline,14);
    unsigned char patch[5]={0xe9,0,0,0,0};uint32_t jump=(uint32_t)(uintptr_t)&hooked_radar_rebuild-(uint32_t)(entry+5);memcpy(patch+1,&jump,4);
    if(!VirtualProtect((void *)entry,5,PAGE_EXECUTE_READWRITE,&protection)) { VirtualFree(trampoline,0,MEM_RELEASE);return 0; }
    original_radar_rebuild=(radar_rebuild_fn)trampoline;memcpy((void *)entry,patch,5);FlushInstructionCache(GetCurrentProcess(),(void *)entry,5);
    VirtualProtect((void *)entry,5,protection,&protection);return 1;
}
static struct { uintptr_t caller;DWORD ms;unsigned int count; } sleep_buckets[48];
static VOID WINAPI probed_sleep(DWORD ms) {
    uintptr_t caller=(uintptr_t)__builtin_return_address(0);
    if(caller==0xed6e0fu) {
        /* Once per main-loop iteration: frames per second, logged every 10 s. */
        static ULONGLONG window_start;static unsigned int frames;ULONGLONG now=GetTickCount64();frames++;
        if(!window_start)window_start=now;
        if(now-window_start>=10000) {
            static LONG64 last_calls,last_bytes,last_ticks;LARGE_INTEGER f;QueryPerformanceFrequency(&f);
            LONG64 calls=map_clear_calls,bytes=map_clear_bytes,ticks=map_clear_ticks;
            static LONG64 last_welds,last_weld_ticks;LONG64 welds=weld_calls,weld_t=weld_ticks;
            static LONG last_radars,last_notifs,last_instant;LONG radars=radar_rebuild_skips,notifs=notif_fast_closes,inst=instant_move_hits;
            note("frames %.1f per s over %.1f s (short frame sleep %d); map clears %lld, %.1f MB, %.1f ms (fast %d); welds %lld, %.1f ms, checked %lld mismatched %lld; radar_skips %ld notif_fast %ld instant_moves %ld",frames*1000.0/(double)(now-window_start),(now-window_start)/1000.0,short_frame_sleep,
                 (long long)(calls-last_calls),(bytes-last_bytes)/1048576.0,(ticks-last_ticks)*1000.0/(double)f.QuadPart,fast_map_clear,
                 (long long)(welds-last_welds),(weld_t-last_weld_ticks)*1000.0/(double)f.QuadPart,(long long)weld_checked,(long long)weld_mismatched,
                 (long)(radars-last_radars),(long)(notifs-last_notifs),(long)(inst-last_instant));
            last_welds=welds;last_weld_ticks=weld_t;last_radars=radars;last_notifs=notifs;last_instant=inst;
            last_calls=calls;last_bytes=bytes;last_ticks=ticks;frames=0;window_start=now;
        }
    }
    if(short_frame_sleep&&caller==0xed6e0fu&&ms==10) {
        ULONGLONG now_ms=GetTickCount64(),act=last_ipc_activity;
        ms=(act&&now_ms-act<1000)?0:4;
    }
    if(sleep_probe_reports<6&&GetCurrentThreadId()==campaign_thread) {
        unsigned int i=0;while(i<48&&sleep_buckets[i].count&&(sleep_buckets[i].caller!=caller||sleep_buckets[i].ms!=ms))i++;
        if(i<48) { if(!sleep_buckets[i].count) { sleep_buckets[i].caller=caller;sleep_buckets[i].ms=ms; }sleep_buckets[i].count++; }
        if(InterlockedIncrement(&sleep_probe_calls)%3000==0) {
            char text[1024];size_t n=0;
            for(unsigned int j=0;j<48&&sleep_buckets[j].count&&n<sizeof text-48;j++)n+=snprintf(text+n,sizeof text-n,"%s%p/%lu:%u",j?" ":"",(void *)sleep_buckets[j].caller,(unsigned long)sleep_buckets[j].ms,sleep_buckets[j].count);
            note("sleep probe (game thread caller/ms:count, last 3000 calls) %s",text);memset(sleep_buckets,0,sizeof sleep_buckets);
            InterlockedIncrement(&sleep_probe_reports);
        }
    }
    original_sleep(ms);
}
int install_sleep_probe(void) {
    uintptr_t slot=0xfaf084u;sleep_fn current=(sleep_fn)u32(slot);
    if((uintptr_t)current!=(uintptr_t)GetProcAddress(GetModuleHandleA("kernel32.dll"),"Sleep"))return 0;
    original_sleep=current;DWORD protection;
    if(!VirtualProtect((void *)slot,4,PAGE_READWRITE,&protection))return 0;
    *(uintptr_t *)slot=(uintptr_t)probed_sleep;VirtualProtect((void *)slot,4,protection,&protection);return 1;
}
/* Diagnostic sampling profiler (bridge built with -DEB_AI_SAMPLE_PROFILER, private all-model campaigns):
 * ~1 kHz, the game thread is suspended, its EIP read and resumed; nothing allocates, logs or locks while
 * it is suspended. Samples are counted in 16-byte buckets, separately for the native Eleutheroi turn and
 * for everything else; an EIP outside the game image is attributed to the first game-image return address
 * on its stack. Top buckets are logged at each faction-0 start (the round boundary). */
#ifdef EB_AI_SAMPLE_PROFILER
enum { PROFILE_SLOTS=4096 };
static struct { uint32_t key,count; } profile_tables[3][PROFILE_SLOTS];static volatile LONG profile_samples[3],profile_external[3],profile_in_faction_start;
static void profile_count(int table,uint32_t eip) {
    uint32_t key=eip>>4,slot=(key*2654435761u)%PROFILE_SLOTS;
    for(unsigned int i=0;i<PROFILE_SLOTS;i++,slot=(slot+1)%PROFILE_SLOTS) {
        if(profile_tables[table][slot].key==key) { profile_tables[table][slot].count++;return; }
        if(!profile_tables[table][slot].key) { profile_tables[table][slot].key=key;profile_tables[table][slot].count=1;return; }
    }
}
DWORD WINAPI profile_thread(LPVOID unused) {
    (void)unused;HANDLE target=NULL;DWORD bound=0;
    for(;;) {
        Sleep(1);
        if(!campaign_all_npc||!campaign_thread)continue;
        if(bound!=campaign_thread) {
            if(target)CloseHandle(target);
            target=OpenThread(THREAD_SUSPEND_RESUME|THREAD_GET_CONTEXT|THREAD_QUERY_INFORMATION,FALSE,campaign_thread);bound=campaign_thread;
        }
        if(!target)continue;
        uintptr_t campaign=u32(u32(0x27381f0u)),current=u32(campaign+0x22c);int table=profile_in_faction_start?2:current&&u32(current+0xa0)==20?1:0;
        CONTEXT context;memset(&context,0,sizeof context);context.ContextFlags=CONTEXT_CONTROL;
        if(SuspendThread(target)==(DWORD)-1)continue;
        BOOL got=GetThreadContext(target,&context);
        ResumeThread(target);
        if(!got)continue;
        uint32_t eip=context.Eip;
        if(eip<0x401000u||eip>=0x1000000u) {
            /* Outside the game image (Wine, DXVK, the bridge): the first game-image return address. */
            uint32_t words[96];if(!rd(context.Esp,words,sizeof words))continue;
            uint32_t found=0;for(unsigned int i=0;i<96&&!found;i++)if(words[i]>=0x401000u&&words[i]<0x1000000u)found=words[i];
            if(!found)continue;
            eip=found|1u; /* odd key: attributed through a call into external code */
            InterlockedIncrement(&profile_external[table]);
        }
        profile_count(table,eip);InterlockedIncrement(&profile_samples[table]);
    }
    return 0;
}
static void profile_report(void) {
    for(int table=0;table<3;table++) {
        if(!profile_samples[table])continue;
        uint32_t keys[40]={0},counts[40]={0};
        for(unsigned int i=0;i<PROFILE_SLOTS;i++) {
            uint32_t count=profile_tables[table][i].count;if(!count)continue;
            for(unsigned int j=0;j<40;j++)if(count>counts[j]) {
                memmove(keys+j+1,keys+j,(39-j)*4);memmove(counts+j+1,counts+j,(39-j)*4);keys[j]=profile_tables[table][i].key;counts[j]=count;break;
            }
        }
        char text[2048];size_t n=0;
        for(unsigned int j=0;j<40&&counts[j]&&n<sizeof text-40;j++)n+=snprintf(text+n,sizeof text-n,"%s%08x:%u",j?" ":"",keys[j]<<4,counts[j]);
        note("sample profile %s samples=%ld external=%ld top(bucket:count) %s",table==2?"faction-start":table?"eleutheroi-turn":"other",profile_samples[table],profile_external[table],text);
        memset(profile_tables[table],0,sizeof profile_tables[table]);profile_samples[table]=0;profile_external[table]=0;
    }
}
#endif
void audit_region_owners(uintptr_t campaign) {
    /* Read-only. The campaign AI's player branch (0x5376A8) collects regions
     * by the map's region owner (map region +0x1A8) and looks each one up in
     * the faction's AI settlement records, which only cover settlements the
     * faction holds (0x51DA38). Log every region whose map owner disagrees
     * with the faction actually holding its settlement. */
    uintptr_t map=u32(0x2738314u);char text[768]="";size_t n=0;unsigned int checked=0,mismatched=0,layout=0;
    if(!readable(map,0x70+200*0x1d8))return;
    for(unsigned int f=0;f<21;f++) {
        uintptr_t faction=u32(campaign+0x1bc+f*4);if(!faction)continue;
        unsigned int count=u32(faction+0x118);uintptr_t array=u32(faction+0x110);if(count>256)continue;
        for(unsigned int i=0;i<count;i++) {
            uintptr_t city=u32(array+4*i);unsigned int rid=u32(city+0x1c4);if(rid>=200)continue;
            uintptr_t region=map+0x70+rid*0x1d8,owner=u32(region+0x1a8);checked++;
            if(u32(region+0x1c)!=rid) { layout++;continue; }
            if(owner==faction)continue;
            mismatched++;
            if(n<sizeof text-80)n+=snprintf(text+n,sizeof text-n,"%s[region=%u held_by=%u map_owner=%d]",n?" ":"",rid,f,owner?(int)u32(owner+0xa0):-1);
        }
    }
    if(mismatched||layout||!(campaign_event_serial%21))note("region owner audit: checked=%u mismatched=%u region_index_differs=%u %s",checked,mismatched,layout,text);
    /* The AI analysis groups (global 0x10445A8, count 0x10445B0; built by 0x503CF8 from the faction AI's
     * own methods): objects with the faction id at +0x10 and a 16-byte record list (array +0, count +8,
     * region struct at record +4). The player-branch scoring (0x5376A8) writes into the faction's AI record
     * for each listed region without a null check. Log the listed regions a faction no longer owns. */
    uintptr_t groups=u32(0x10445a8u);unsigned int group_count=u32(0x10445b0u);
    if(group_count<4096) {
        char stale[512]="";size_t m=0;unsigned int listed=0,stale_count=0;uint32_t digest=2166136261u,stale_digest=2166136261u;static uint32_t logged_digest,logged_stale;
        for(unsigned int g=0;g<group_count;g++) {
            uintptr_t object=u32(groups+4*g);unsigned int fid=u32(object+0x10),records=u32(object+8);uintptr_t array=u32(object);
            if(fid>=21||records>512)continue;
            uintptr_t faction=u32(campaign+0x1bc+fid*4);
            for(unsigned int r=0;r<records;r++) {
                uintptr_t region=u32(array+16*r+4);if(!region)continue;
                unsigned int rid=u32(region+0x1c);uintptr_t owner=u32(region+0x1a8);listed++;
                digest=(digest^(fid*256u+rid))*16777619u;
                if(owner!=faction) {
                    stale_count++;stale_digest=(stale_digest^(fid*256u+rid))*16777619u;
                    if(m<sizeof stale-48)m+=snprintf(stale+m,sizeof stale-m,"%s[faction=%u region=%u owner=%d]",m?" ":"",fid,rid,owner?(int)u32(owner+0xa0):-1);
                }
            }
        }
        /* Only when the groups or their stale entries change (one line per change, not per faction start). */
        if(digest!=logged_digest||stale_digest!=logged_stale) {
            logged_digest=digest;logged_stale=stale_digest;
            note("ai analysis groups: groups=%u listed=%u digest=%08x not_owned=%u %s",group_count,listed,digest,stale_count,stale);
        }
    }
}
static void observe_faction_start(uintptr_t faction) {
    /* RTWEOP's hotseat boundary, observed before the original once. This first
     * binding is read-only: no faction switching, queues or campaign orders. */
    uintptr_t campaign=u32(u32(0x27381f0u));
    unsigned int id=u32(faction+0xa0),player=u32(faction+0xb8);
    if(!readable(campaign,0x300)||!readable(faction,0x50c)||id>=21||player>1)return;
    if(model_diplomacy.armed) { model_diplomacy.armed=0;model_diplomacy.binding_accepted=0;note("pending model diplomacy binding expired at a faction boundary"); }
    char name[96];if(!faction_name(faction,name))return;
    if(test_human_pending&&hotseat_human>=0&&id!=(unsigned int)hotseat_human) {
        test_human_ends++;test_human_pending=0;
        note("explicit test human End Season actually advanced; completed=%d limit=%d",test_human_ends,test_human_end_limit);
    }
    campaign_end_pending=0;
    while(campaign_receipts) { campaign_receipt *old=campaign_receipts;campaign_receipts=old->next;free(old); }
    char line[512];
    snprintf(line,sizeof line,"{\"type\":\"campaign_faction_start\",\"serial\":%u,\"faction\":%u,\"name\":\"%s\",\"player_controlled\":%s,\"turn\":%u,\"year\":%d,\"season\":%u,\"armies\":%u,\"settlements\":%u,\"orders_enabled\":false,\"guards\":{\"null_ai_record_writes\":%u,\"capture_null_skips\":%u}}\n",
        ++campaign_event_serial,id,name,player?"true":"false",u32(campaign+0x24c),(int32_t)u32(campaign+0x2f8),
        u32(campaign+0x2fc),u32(faction+0x100),u32(faction+0x118),null_record_writes,capture_null_skips);
    note("campaign observation %s",line);send_line(line);
    if(campaign_all_npc) {
        region_cache_count=0;region_cache_next=0;region_cache_active=1;named_memo_active=1;
        audit_region_owners(campaign);
        region_cache_active=0;named_memo_active=0;
    }
    /* Monitor (2026-12-15, cheap-natural-10r-v1 round 9): the capturer's loot/raze panel (0xc251c0) read its captured
     * settlement from [0x273834c]+0xa8 and crashed on null. Log that slot whenever it changes, with its owner. */
    {
        static uint32_t last_capture=UINT32_MAX;uintptr_t holder=u32(0x273834cu),inner=holder&&readable(holder,4)?u32(holder):0; /* 0xb2de4c: *(*this+0xa8) */
        uint32_t capture=inner&&readable(inner,0xa4)?u32(inner+0xa0):0; /* 0xb2de4c: this=[*this+0xa0] */
        if(capture!=last_capture) {
            uintptr_t owner=capture&&readable(capture,0x198)?u32(capture+0x194):0;
            note("capture panel settlement slot=%u owner=%d at faction start id=%u turn=%u",capture,owner&&readable(owner,0xa4)?(int)u32(owner+0xa0):-1,id,u32(campaign+0x24c));
            last_capture=capture;
        }
    }
#ifdef EB_AI_SAMPLE_PROFILER
    if(campaign_all_npc&&id==0)profile_report();
#endif
}
static void __attribute__((thiscall,force_align_arg_pointer)) hold_model_controller(void *object,int active) {
    uintptr_t faction=(uintptr_t)object,campaign=u32(u32(0x27381f0u)),controller=u32(faction+0xbc),method=u32(u32(controller)+0x20);
    unsigned char scratch[527],code[6];void *fp=(void *)(((uintptr_t)scratch+15u)&~(uintptr_t)15u);
    __asm__ __volatile__("fxsave (%0)"::"r"(fp):"memory");
    unsigned int id=u32(faction+0xa0),type=UINT32_MAX;
    if(rd(method,code,6)&&code[0]==0xb8&&code[5]==0xc3)memcpy(&type,code+1,4);
    if(hotseat_busy&&campaign_all_npc&&test_human_end_limit&&active==0&&id<20&&
       u32(campaign+0x1bc+4*id)==faction&&type==3) {
        /* Stock control() replaces the outgoing player controller with AI
         * and re-enables city automation. Keep the model/manual controller;
         * only deactivate its player marker, preserving the existing gates. */
        *(unsigned int *)(faction+0xb8)=0;model_controller_retentions++;
        note("model controller retained faction=%u controller=%u inactive_player_marker=0",id,(unsigned int)controller);
        __asm__ __volatile__("fxrstor (%0)"::"r"(fp):"memory");return;
    }
    __asm__ __volatile__("fxrstor (%0)"::"r"(fp):"memory");
    ((void(__attribute__((thiscall)) *)(void *,int))0x4db760u)(object,active);
}
int install_model_controller_hold(void) {
    uintptr_t call=0xd90432u;unsigned char old[5];uint32_t delta=0;
    if(!rd(call,old,5)||old[0]!=0xe8)return 0;
    memcpy(&delta,old+1,4);if((uint32_t)(call+5)+delta!=0x4db760u)return 0;
    unsigned char patch[5]={0xe8,0,0,0,0};delta=(uint32_t)(uintptr_t)&hold_model_controller-(uint32_t)(call+5);memcpy(patch+1,&delta,4);
    DWORD protection;if(!VirtualProtect((void *)call,5,PAGE_EXECUTE_READWRITE,&protection))return 0;
    memcpy((void *)call,patch,5);FlushInstructionCache(GetCurrentProcess(),(void *)call,5);VirtualProtect((void *)call,5,protection,&protection);return 1;
}
unsigned int city_automation_failure;
int city_automation_fail(unsigned int where) { city_automation_failure=where;return 0; }
int clear_model_city_automation(uintptr_t faction) {
    city_automation_failure=0;
    /* Manual controllers retain a native city manager. Its defaults also
     * apply to cities acquired during another faction's turn, for example
     * when a besieged defender loses a sally. The stock global setters update
     * these defaults and existing governor records without changing B8. */
    if(campaign_all_npc&&test_human_end_limit&&(int)u32(faction+0xa0)!=hotseat_human) {
        uintptr_t controller=u32(faction+0xbc),manager=u32(controller+0x34);unsigned char code[6];unsigned int type=UINT32_MAX;
        if(rd(u32(u32(controller)+0x20),code,6)&&code[0]==0xb8&&code[5]==0xc3)memcpy(&type,code+1,4);
        unsigned int governors=u32(manager+0xc);uintptr_t array=u32(manager+4);
        if(type!=3||!readable(manager,0x160)||u32(u32(manager)+4)!=faction||governors>256||
           (governors&&!readable(array,governors*4)))return city_automation_fail(1);
        for(unsigned int i=0;i<governors;i++) {
            uintptr_t governor=u32(array+4*i),city=u32(governor+0xc);
            if(!readable(governor,0x64)||!readable(city,0xa78)||
               (u32(city+0x194)!=faction&&u32(city+0xa74)==governor))return city_automation_fail(2);
        }
        ((void(__attribute__((thiscall)) *)(void *,int))0x51ec78u)((void *)manager,0);
        ((void(__attribute__((thiscall)) *)(void *,int))0x51eca8u)((void *)manager,0);
        if(*(unsigned char *)(manager+0x158)||*(unsigned char *)(manager+0x159))return city_automation_fail(3);
    }
    unsigned int count=u32(faction+0x118);uintptr_t array=u32(faction+0x110);
    if(count>256||!readable(array,count*4))return city_automation_fail(4);
    for(unsigned int i=0;i<count;i++) {
        uintptr_t city=u32(array+4*i);if(!city||u32(city+0x194)!=faction)return city_automation_fail(5);
        uintptr_t policy=u32(city+0xa74);
        if(policy&&!readable(policy,0x64))return city_automation_fail(6);
        /* A stock policy other than5 makes the native city manager re-enable
         * auto-tax (+0x63) and re-pick the tax level in the controller's
         * end-of-turn update, overriding every model tax order. Policy5 is the
         * original human's manual state: the stock city setter clears +0x60
         * and +0x63 and updates the manager's policy bookkeeping. */
        if(policy&&!(u32(policy+0x60)&0x00ffff00u)&&u32(policy+0x10)==5&&!(u32(policy+0x60)&0xff0000ffu))continue;
        if(!policy||u32(policy+0x60)&0x00ffff00u) {
            ((void(__attribute__((thiscall)) *)(void *,int))AI_CITY_AUTO_BUILD)((void *)city,0);
            ((void(__attribute__((thiscall)) *)(void *,int))AI_CITY_AUTO_RECRUIT)((void *)city,0);
        }
        policy=u32(city+0xa74);
        if(policy&&readable(policy,0x64)&&u32(policy+0x10)!=5)
            ((void(__attribute__((thiscall)) *)(void *,int,char))AI_CITY_SET_POLICY)((void *)city,5,0);
        policy=u32(city+0xa74);
        if(!policy||!readable(policy,0x64)||(u32(policy+0x60)&0x00ffff00u)||u32(policy+0x10)!=5||(u32(policy+0x60)&0xff0000ffu))return city_automation_fail(7);
    }
    return 1;
}
int switch_campaign_player(uintptr_t faction,const char *action) {
    char name[96],error[256]={0};if(!faction_name(faction,name))return 0;
    last_ipc_activity=GetTickCount64();
    int32_t before=(int32_t)u32(faction+0x508);
    uintptr_t radar_slot=0,saved_radar=0;
    if(campaign_all_npc&&skip_switch_radar) {
        uintptr_t ui=u32(0x2740cccu),hud=ui?u32(ui+0x6c):0;
        if(hud&&readable(hud+0x60,4)) {
            saved_radar=u32(hud+0x60);
            if(saved_radar) { radar_slot=hud+0x60;*(uint32_t *)radar_slot=0; }
        }
    }
    LARGE_INTEGER t0,t1,freq;QueryPerformanceCounter(&t0);QueryPerformanceFrequency(&freq);
    hotseat_busy=1;
    int ok=((int(__attribute__((stdcall)) *)(const char *,char *))AI_CAMPAIGN_CONTROL)(name,error);
    hotseat_busy=0;
    QueryPerformanceCounter(&t1);
    if(radar_slot)*(uint32_t *)radar_slot=(uint32_t)saved_radar;
    double ctrl_ms=freq.QuadPart?(t1.QuadPart-t0.QuadPart)*1000.0/(double)freq.QuadPart:0.0;
    char line[512];snprintf(line,sizeof line,"{\"type\":\"campaign_control\",\"action\":\"%s\",\"faction\":%u,\"name\":\"%s\",\"ok\":%s,\"player_controlled\":%s,\"money_before\":%d,\"money_after\":%d,\"one_shot_probe\":%s,\"control_ms\":%.2f,\"radar_skipped\":%s}\n",
        action,u32(faction+0xa0),name,ok?"true":"false",u32(faction+0xb8)?"true":"false",before,(int32_t)u32(faction+0x508),campaign_all_npc?"false":"true",ctrl_ms,radar_slot?"true":"false");
    note("campaign control %s",line);send_line(line);
    if(!ok)note("native control refused: %.200s",error);
    return ok && u32(faction+0xb8)==1;
}
int route_original_human_loss(uintptr_t campaign) {
    if(!campaign_all_npc||!test_human_end_limit||hotseat_human<0||hotseat_human>=20)return 0;
    uintptr_t human=u32(campaign+0x1bc+4*hotseat_human),player=u32(0x2738340u);
    if(!readable(human,0x50c)||u32(human+0xa0)!=(unsigned int)hotseat_human||!u32(human+0x17c))return 0;
    if(!player)return -1;
    if(u32(player)==(unsigned int)hotseat_human)return 1; /* Stock local loss already notifies. */
    if(human_loss_route_attempted)return human_loss_routed?1:-1;
    human_loss_route_attempted=1;
    int already_terminal=campaign_terminal_active();
    /* bd2638 only notifies the currently viewed faction. A temporary NPC
     * view must not swallow the original human's real elimination. Restore
     * that view through stock control, retaining actual dead/empty state,
     * then deliver the same stock defeat notification exactly once. */
    if(!switch_campaign_player(human,"restore-human-defeat")||!u32(human+0x17c)||
       u32(u32(0x2738340u))!=(unsigned int)hotseat_human) {
        note("original human elimination view restoration failed; no further campaign orders");return -1;
    }
    hotseat_complete=1;hotseat_taken=0;hotseat_target=-1;
    model_diplomacy.armed=0;model_diplomacy.binding_accepted=0;
    human_loss_routed=1;
    if(!already_terminal)((void(__attribute__((stdcall)) *)(void *))0xbd2638u)((void *)human);
    note("original human native defeat notification routed faction=%d dead_state=%u",hotseat_human,u32(human+0x17c));
    return 1;
}
static void one_shot_hotseat_boundary(uintptr_t faction) {
    if((hotseat_target<0&&!campaign_all_npc)||hotseat_complete||hotseat_busy)return;
    uintptr_t campaign=u32(u32(0x27381f0u));
    if(!readable(campaign,0x300)||!readable(faction,0x50c))return;
    unsigned int id=u32(faction+0xa0);
    if(hotseat_human<0) {
        int found=-1,count=0;
        for(int i=0;i<21;i++) {
            uintptr_t f=u32(campaign+0x1bc+i*4);
            if(f&&u32(f+0xa0)==(unsigned int)i&&u32(f+0xb8)==1) { found=i;count++; }
        }
        if(count!=1||(!campaign_all_npc&&found==hotseat_target)) { note("hotseat refused: ambiguous/original human target");hotseat_complete=1;return; }
        uintptr_t human=u32(campaign+0x1bc+found*4);
        if(!faction_name(human,hotseat_human_name))return;
        hotseat_human=found;
    }
    if(!InterlockedCompareExchange(&connected,0,0)) {
        uintptr_t human=u32(campaign+0x1bc+hotseat_human*4);
        if(u32(human+0xb8)!=1)switch_campaign_player(human,"restore-human-disconnected");
        hotseat_taken=0;
        return;
    }
    if(campaign_all_npc) {
        if(!model_controller_hold_ready) { note("model controller retention unavailable; takeover refused");hotseat_complete=1;return; }
        uintptr_t human=u32(campaign+0x1bc+hotseat_human*4);
        if(id==(unsigned int)hotseat_human||id==20) {
            if(u32(human+0xb8)!=1&&!switch_campaign_player(human,"restore-human")) { hotseat_complete=1;return; }
            hotseat_taken=0;hotseat_target=-1;
            /* All-faction model run: the original human is already the local
             * faction in its own turn; the model manages it without a switch. */
            if(campaign_model_human&&id==(unsigned int)hotseat_human&&u32(campaign+0x22c)==faction&&clear_model_city_automation(faction)) {
                hotseat_target=(int)id;hotseat_taken=1;
            }
            return;
        }
        /* Native control run: the human stays the only local faction and
         * every NPC keeps stock campaign AI. No control switch, no model. */
        if(campaign_native_npc) { hotseat_taken=0;hotseat_target=-1;return; }
        if(id>=20||u32(campaign+0x22c)!=faction) { hotseat_complete=1;return; }
        if(switch_campaign_player(faction,"take-npc")&&clear_model_city_automation(faction)) { hotseat_target=(int)id;hotseat_taken=1; }
        else { switch_campaign_player(human,"restore-human");hotseat_complete=1; }
        return;
    }
    if(hotseat_taken && id!=(unsigned int)hotseat_target) {
        uintptr_t human=u32(campaign+0x1bc+hotseat_human*4);
        if(switch_campaign_player(human,"restore-human"))hotseat_complete=1;
    } else if(!hotseat_taken && id==(unsigned int)hotseat_target) {
        if(u32(campaign+0x22c)!=faction) { note("hotseat probe refused: current faction does not match callback");hotseat_complete=1;return; }
        if(switch_campaign_player(faction,"take-npc"))hotseat_taken=1;
        else hotseat_complete=1;
    }
}
void __attribute__((fastcall,force_align_arg_pointer)) hooked_faction_start(void *self,void *unused) {
    (void)unused;
    campaign_thread=GetCurrentThreadId();
    unsigned char scratch[512+15];void *floating_state=(void *)(((uintptr_t)scratch+15u)&~(uintptr_t)15u);
    __asm__ __volatile__("fxsave (%0)"::"r"(floating_state):"memory");
    observe_faction_start((uintptr_t)self);
    unsigned int serial=campaign_event_serial;
    one_shot_hotseat_boundary((uintptr_t)self);
    __asm__ __volatile__("fxrstor (%0)"::"r"(floating_state):"memory");
#ifdef EB_AI_SAMPLE_PROFILER
    InterlockedExchange(&profile_in_faction_start,1);
#endif
    LARGE_INTEGER fs_t0,fs_t1,fs_freq;QueryPerformanceCounter(&fs_t0);
    original_faction_start(self);
    QueryPerformanceCounter(&fs_t1);
#ifdef EB_AI_SAMPLE_PROFILER
    InterlockedExchange(&profile_in_faction_start,0);
#endif
    __asm__ __volatile__("fxsave (%0)"::"r"(floating_state):"memory");
    QueryPerformanceFrequency(&fs_freq);
    double start_ms=fs_freq.QuadPart?(fs_t1.QuadPart-fs_t0.QuadPart)*1000.0/(double)fs_freq.QuadPart:0.0;
    if((hotseat_target>=0||campaign_all_npc)&&campaign_event_serial==serial&&u32(u32(u32(0x27381f0u))+0x22c)==(uintptr_t)self) {
        uintptr_t f=(uintptr_t)self,campaign=u32(u32(0x27381f0u));
        char ready[416];snprintf(ready,sizeof ready,"{\"type\":\"campaign_turn_ready\",\"serial\":%u,\"faction\":%u,\"turn\":%u,\"player_controlled\":%s,\"human_turn\":%s,\"managed\":%s,\"excluded_eleutheroi\":%s,\"start_ms\":%.2f}\n",
            campaign_event_serial,u32(f+0xa0),u32(campaign+0x24c),u32(f+0xb8)?"true":"false",
            u32(f+0xa0)==(unsigned int)hotseat_human?"true":"false",
            hotseat_taken&&!hotseat_complete&&(int)u32(f+0xa0)==hotseat_target?"true":"false",u32(f+0xa0)==20?"true":"false",start_ms);
        send_line(ready);
    }
    if(hotseat_target>=0)note("campaign faction-start returned id=%u player=%u money=%d",u32((uintptr_t)self+0xa0),u32((uintptr_t)self+0xb8),(int32_t)u32((uintptr_t)self+0x508));
    __asm__ __volatile__("fxrstor (%0)"::"r"(floating_state):"memory");
}
int install_faction_start_hook(uintptr_t entry) {
    const unsigned char displaced[5]={0x56,0x53,0x83,0xec,0x08};
    if(memcmp((void *)entry,displaced,sizeof displaced))return 0;
    unsigned char *trampoline=(unsigned char *)VirtualAlloc(NULL,10,MEM_COMMIT|MEM_RESERVE,PAGE_READWRITE);
    if(!trampoline)return 0;
    memcpy(trampoline,displaced,5);trampoline[5]=0xe9;
    uint32_t back=(uint32_t)(entry+5)-(uint32_t)(uintptr_t)(trampoline+10);memcpy(trampoline+6,&back,4);
    DWORD protection;
    if(!VirtualProtect(trampoline,10,PAGE_EXECUTE_READ,&protection)) { VirtualFree(trampoline,0,MEM_RELEASE);return 0; }
    FlushInstructionCache(GetCurrentProcess(),trampoline,10);
    unsigned char patch[5]={0xe9,0,0,0,0};uint32_t jump=(uint32_t)(uintptr_t)&hooked_faction_start-(entry+5);memcpy(patch+1,&jump,4);
    if(!VirtualProtect((void *)entry,5,PAGE_EXECUTE_READWRITE,&protection)) { VirtualFree(trampoline,0,MEM_RELEASE);return 0; }
    original_faction_start=(faction_start_fn)trampoline;memcpy((void *)entry,patch,5);FlushInstructionCache(GetCurrentProcess(),(void *)entry,5);
    VirtualProtect((void *)entry,5,protection,&protection);return 1;
}
typedef uintptr_t(__attribute__((thiscall)) *spy_event_ctor_fn)(void *,uintptr_t,uintptr_t,unsigned int);
static unsigned int __attribute__((thiscall,force_align_arg_pointer)) observed_end_gate(void *manager,int automatic) {
    unsigned char scratch[527];void *floating_state=(void *)(((uintptr_t)scratch+15u)&~(uintptr_t)15u);
    __asm__ __volatile__("fxsave (%0)"::"r"(floating_state):"memory");
    __asm__ __volatile__("fxrstor (%0)"::"r"(floating_state):"memory");
    unsigned int result=((unsigned int(__attribute__((thiscall)) *)(void *,int))0xccfbb0u)(manager,automatic);
    __asm__ __volatile__("fxsave (%0)"::"r"(floating_state):"memory");
    end_gate_blocked=(result&255u)!=0;end_gate_sequence++;
    __asm__ __volatile__("fxrstor (%0)"::"r"(floating_state):"memory");
    return result;
}
int install_end_gate_hook(void) {
    uintptr_t call=0xc32d08u;unsigned char expected[5]={0xe8,0,0,0,0};
    uint32_t delta=0xccfbb0u-(uint32_t)(call+5);memcpy(expected+1,&delta,4);
    if(memcmp((void *)call,expected,5))return 0;
    unsigned char patch[5]={0xe8,0,0,0,0};delta=(uint32_t)(uintptr_t)&observed_end_gate-(uint32_t)(call+5);memcpy(patch+1,&delta,4);
    DWORD protection;if(!VirtualProtect((void *)call,5,PAGE_EXECUTE_READWRITE,&protection))return 0;
    memcpy((void *)call,patch,5);FlushInstructionCache(GetCurrentProcess(),(void *)call,5);
    VirtualProtect((void *)call,5,protection,&protection);return 1;
}
/* The human's diplomacy, one turn delayed (the user, 2026-12-15): a model cannot answer inside the engine's
 * synchronous proposal call, so the human's first proposal of some terms is a request for permission (answered
 * "we will answer next season", nothing applied). The receiving faction's model decides in its own turn and the
 * harness registers the answer here; when the human proposes the same terms again the registered answer is the
 * native answer (forced through the stock policy as for model talks). A model that approaches the human registers
 * its own offer the same way: the human accepts it by proposing those terms. Terms are keyed by the selected
 * native rows (type, side, value, value2), so any native term, amounts included, can be asked for. */
human_diplomacy_answer human_answers[64];unsigned int human_answer_count;
human_diplomacy_request human_requests[64];unsigned int human_request_count,human_request_sequence,human_answer_applied;
human_diplomacy_last_state human_diplomacy_last;
static int human_terms_signature(uintptr_t root,char out[256]) {
    uintptr_t rows[256];unsigned int count=negotiation_rows(root,rows),terms=0;char items[16][40];
    if(count>256)return 0;
    for(unsigned int i=0;i<count;i++) {
        unsigned char selected=0,side=0;if(!rd(rows[i]+0x8e,&selected,1)||!rd(rows[i]+0x8d,&side,1))return 0;
        if(!selected||(u32(rows[i]+0x80)>=5&&u32(rows[i]+0x80)<=7))continue; /* amount terms come from the proposal below */
        if(terms>=16)return 0;
        snprintf(items[terms++],40,"%u.%u.%d.%d",u32(rows[i]+0x80),side?1u:0u,(int32_t)u32(rows[i]+0x84),(int32_t)u32(rows[i]+0x88));
    }
    uintptr_t proposal=root+0x318;
    for(unsigned int side=0;side<2;side++) {
        unsigned int payment=u32(proposal+(side?0x34:0x30)),tribute=u32(proposal+(side?0x3c:0x38)),turns=u32(proposal+(side?0x44:0x40));
        if(payment&&terms<16)snprintf(items[terms++],40,"6.%u.%u.-1",side,payment);
        if(tribute&&terms<16)snprintf(items[terms++],40,"7.%u.%u.%u",side,tribute,turns);
        for(unsigned int r=0;r<200;r++)if(((u32(proposal+(side?0x74:0x54)+4*(r>>5))>>(r&31))&1)&&terms<16)snprintf(items[terms++],40,"5.%u.%u.-1",side,r);
    }
    if(!terms)return 0;
    for(unsigned int i=1;i<terms;i++)for(unsigned int j=i;j>0&&strcmp(items[j-1],items[j])>0;j--) { char t[40];memcpy(t,items[j],40);memcpy(items[j],items[j-1],40);memcpy(items[j-1],t,40); }
    size_t n=0;out[0]=0;
    for(unsigned int i=0;i<terms;i++) { int w=snprintf(out+n,256-n,"%s%s",i?",":"",items[i]);if(w<0||(size_t)w>=256-n)return 0;n+=(size_t)w; }
    return 1;
}
static int __attribute__((fastcall,force_align_arg_pointer)) observed_diplomacy_policy(void *policy,void *manager,void *proposal,uintptr_t auxiliary) {
    unsigned char scratch[527],before[0x398],after[0x398];int captured;
    void *floating_state=(void *)(((uintptr_t)scratch+15u)&~(uintptr_t)15u);
    __asm__ __volatile__("fxsave (%0)"::"r"(floating_state):"memory");
    captured=rd((uintptr_t)proposal,before,sizeof before);
    uintptr_t campaign=u32(u32(0x27381f0u));int replaced=0,result=0;
    unsigned int policy_owner=u32(u32(u32((uintptr_t)manager+4)+4)+0xa0);
    if(captured&&model_diplomacy.armed&&(before[0x2d]&14)==0&&
       *(uint32_t *)before==model_diplomacy.source&&*(uint32_t *)(before+4)==model_diplomacy.target) {
        _Static_assert(sizeof(uintptr_t)==4&&offsetof(NT_TIB,StackLimit)==8&&offsetof(NT_TIB,StackBase)==4,"Pinned Win32 TIB layout required");
        uintptr_t stack_limit,stack_base,address=(uintptr_t)proposal;
        __asm__ __volatile__("movl %%fs:%c1,%0":"=r"(stack_limit):"i"(offsetof(NT_TIB,StackLimit)));
        __asm__ __volatile__("movl %%fs:%c1,%0":"=r"(stack_base):"i"(offsetof(NT_TIB,StackBase)));
        int bound=address>=stack_limit&&address+sizeof before<=stack_base&&
            GetCurrentThreadId()==campaign_thread&&u32((uintptr_t)manager+8)==(uint32_t)(uintptr_t)policy&&
            policy_owner==model_diplomacy.target&&campaign_event_serial==model_diplomacy.serial&&u32(campaign+0x24c)==model_diplomacy.turn&&
            u32(u32(campaign+0x22c)+0xa0)==model_diplomacy.source&&canonical_proposal_hash((uintptr_t)proposal,model_diplomacy.observed)&&
            !strcmp(model_diplomacy.expected,model_diplomacy.observed);
        model_diplomacy.armed=0;model_diplomacy.sequence++;model_diplomacy.binding_accepted=bound;
        result=bound?model_diplomacy.decision:3;replaced=1;
        if(bound) {
            /* The retail policy owns this mutable stack proposal and its
             * inline300-WCHAR public speech buffer. Private model reasoning
             * is never copied into the native conversation. */
            static const WCHAR accepted[]=L"We accept these terms.",rejected[]=L"We reject these terms.";
            memset((unsigned char *)proposal+0x140,0,600);
            memcpy((unsigned char *)proposal+0x140,result==4?accepted:rejected,result==4?sizeof accepted:sizeof rejected);
        }
        note("model diplomacy policy binding=%d owner=%u source=%u target=%u result=%d expected=%s observed=%s",bound,policy_owner,model_diplomacy.source,model_diplomacy.target,result,model_diplomacy.expected,model_diplomacy.observed);
        if(!bound)for(unsigned int i=0,shown=0;i<sizeof model_diplomacy.prefix&&shown<32;i++)if(i<0x2d||i>0x2f)if(before[i]!=model_diplomacy.prefix[i]) { note("model diplomacy prefix difference offset=%x expected=%u actual=%u",i,model_diplomacy.prefix[i],before[i]);shown++; }
    }
    if(!replaced&&captured&&!model_diplomacy.armed&&(before[0x2d]&14)==0&&campaign_all_npc&&test_human_end_limit&&hotseat_human>=0&&
       *(uint32_t *)before==(uint32_t)hotseat_human&&u32(u32(campaign+0x22c)+0xa0)==(uint32_t)hotseat_human&&
       policy_owner==*(uint32_t *)(before+4)&&policy_owner<20&&GetCurrentThreadId()==campaign_thread) {
        uintptr_t root=named_campaign_ui("diplomacy_scroll");char signature[256];unsigned int turn=u32(campaign+0x24c);
        if(root&&u32(root)==0x2a3ada0u&&u32(root+0x318)==(uint32_t)hotseat_human&&u32(root+0x31c)==policy_owner&&human_terms_signature(root,signature)) {
            int found=-1;
            for(unsigned int i=0;i<human_answer_count;i++)
                if(!human_answers[i].used&&human_answers[i].source==(uint32_t)hotseat_human&&human_answers[i].target==policy_owner&&
                   turn<=human_answers[i].turn+2&&!strcmp(human_answers[i].signature,signature)) { found=(int)i;break; }
            memset((unsigned char *)proposal+0x140,0,600);
            if(found>=0) {
                human_answers[found].used=1;human_answer_applied++;result=(int)human_answers[found].decision;
                memcpy((unsigned char *)proposal+0x140,human_answers[found].message,sizeof human_answers[found].message);
            }
            else {
                static const WCHAR later[]=L"We will weigh these terms and give our answer next season. Ask again then.";
                int seen=0;
                for(unsigned int i=0;i<human_request_count;i++)if(human_requests[i].target==policy_owner&&human_requests[i].turn==turn&&!strcmp(human_requests[i].signature,signature))seen=1;
                if(!seen) {
                    if(human_request_count==64) { memmove(human_requests,human_requests+1,63*sizeof *human_requests);human_request_count=63; }
                    human_diplomacy_request *r=&human_requests[human_request_count++];
                    r->sequence=++human_request_sequence;r->source=(uint32_t)hotseat_human;r->target=policy_owner;r->turn=turn;memcpy(r->signature,signature,256);
                }
                result=3;memcpy((unsigned char *)proposal+0x140,later,sizeof later);
            }
            replaced=1;
            human_diplomacy_last.source=(uint32_t)hotseat_human;human_diplomacy_last.target=policy_owner;human_diplomacy_last.turn=turn;
            human_diplomacy_last.serial=campaign_event_serial;human_diplomacy_last.valid=1;
            note("human diplomacy %s source=%d target=%u turn=%u signature=%s result=%d",found>=0?"answer applied":"request recorded",hotseat_human,policy_owner,turn,signature,result);
        }
    }
    __asm__ __volatile__("fxrstor (%0)"::"r"(floating_state):"memory");
    if(!replaced)result=((int(__attribute__((thiscall)) *)(void *,void *,uintptr_t))0x5bbba0u)(policy,proposal,auxiliary);
    __asm__ __volatile__("fxsave (%0)"::"r"(floating_state):"memory");
    if(captured&&rd((uintptr_t)proposal,after,sizeof after)) {
        char first[0x731],last[0x731];static const char hex[]="0123456789abcdef";
        for(unsigned int i=0;i<sizeof before;i++) { first[2*i]=hex[before[i]>>4];first[2*i+1]=hex[before[i]&15];last[2*i]=hex[after[i]>>4];last[2*i+1]=hex[after[i]&15]; }
        first[2*sizeof before]=0;last[2*sizeof after]=0;
        diplomacy_policy_source=*(uint32_t *)before;diplomacy_policy_target=*(uint32_t *)(before+4);
        diplomacy_policy_result=result;diplomacy_policy_last_replaced=replaced;diplomacy_policy_sequence++;
        note("private diplomacy policy observer source=%u target=%u native_result=%d before_hex=%s after_hex=%s",*(uint32_t *)before,*(uint32_t *)(before+4),result,first,last);
    }
    __asm__ __volatile__("fxrstor (%0)"::"r"(floating_state):"memory");return result;
}
int install_diplomacy_policy_observer(void) {
    uintptr_t call=0x5ba2a3u;unsigned char expected[5]={0xe8,0,0,0,0};uint32_t delta=0x5bbba0u-(uint32_t)(call+5);memcpy(expected+1,&delta,4);
    if(memcmp((void *)call,expected,5))return 0;
    unsigned char patch[5]={0xe8,0,0,0,0};delta=(uint32_t)(uintptr_t)&observed_diplomacy_policy-(uint32_t)(call+5);memcpy(patch+1,&delta,4);
    DWORD protection;if(!VirtualProtect((void *)call,5,PAGE_EXECUTE_READWRITE,&protection))return 0;
    memcpy((void *)call,patch,5);FlushInstructionCache(GetCurrentProcess(),(void *)call,5);
    VirtualProtect((void *)call,5,protection,&protection);return 1;
}
unsigned int model_receiver_swaps,model_receiver_skips;
unsigned int controller_type(uintptr_t controller) {
    unsigned char code[6];unsigned int type=UINT32_MAX;
    if(controller&&rd(u32(u32(controller)+0x20),code,6)&&code[0]==0xb8&&code[5]==0xc3)memcpy(&type,code+1,4);
    return type;
}
static void __attribute__((thiscall,force_align_arg_pointer)) receive_model_proposal(void *manager,void *proposal) {
    /* Stock proposal processing hands the receiver's answer to its AI
     * diplomacy manager ([[faction+0xbc]+0x24]). A model faction that has
     * already played keeps its retained manual controller, which has no such
     * manager, so the stock call read NULL+4. For that one synchronous call
     * the receiver gets the stock AI controller (control(faction,0)); its
     * manual controller and manual city policies are restored right after
     * (control(faction,1), the manual setters, the inactive player marker). */
    unsigned char scratch[527];void *fp=(void *)(((uintptr_t)scratch+15u)&~(uintptr_t)15u);
    if(manager) { ((void(__attribute__((thiscall)) *)(void *,void *))0x5b9ee8u)(manager,proposal);return; }
    __asm__ __volatile__("fxsave (%0)"::"r"(fp):"memory");
    uintptr_t campaign=u32(u32(0x27381f0u));unsigned int target=u32((uintptr_t)proposal+4),source=u32((uintptr_t)proposal);
    uintptr_t faction=target<20?u32(campaign+0x1bc+4*target):0,controller=faction?u32(faction+0xbc):0;
    if(!campaign_all_npc||!test_human_end_limit||!faction||u32(faction+0xa0)!=target||u32(faction+0xb8)!=0||
       controller_type(controller)!=3||u32(controller+0x24)) {
        model_receiver_skips++;
        note("model diplomacy receiver unavailable source=%u target=%u controller=%u type=%u; proposal left unanswered",source,target,(unsigned int)controller,controller_type(controller));
        __asm__ __volatile__("fxrstor (%0)"::"r"(fp):"memory");return;
    }
    __asm__ __volatile__("fxrstor (%0)"::"r"(fp):"memory");
    ((void(__attribute__((thiscall)) *)(void *,int))0x4db760u)((void *)faction,0);
    uintptr_t ai=u32(faction+0xbc),ai_manager=ai?u32(ai+0x24):0;
    if(ai_manager)((void(__attribute__((thiscall)) *)(void *,void *))0x5b9ee8u)((void *)ai_manager,proposal);
    ((void(__attribute__((thiscall)) *)(void *,int))0x4db760u)((void *)faction,1);
    __asm__ __volatile__("fxsave (%0)"::"r"(fp):"memory");
    /* The stock city setters act only while the owner reads as player (+0xb8, 0x5cee14), which control(faction,1)
     * has just set: re-apply the manual policies first, then restore the inactive player marker. */
    int manual=clear_model_city_automation(faction);model_receiver_swaps++;
    *(unsigned int *)(faction+0xb8)=0;
    note("model diplomacy receiver swap source=%u target=%u ai_controller=%u ai_manager=%u restored_type=%u manual_city_policies=%d failure_step=%u",
         source,target,(unsigned int)ai,(unsigned int)ai_manager,controller_type(u32(faction+0xbc)),manual,city_automation_failure);
    __asm__ __volatile__("fxrstor (%0)"::"r"(fp):"memory");
}
/* Capture-panel guards (all-faction model runs only). Twice in 154 turns a "settlement taken" panel came up at a
 * faction's turn start with no settlement behind it (no own attack or siege that turn): round 9 crashed while the
 * panel read its loot value (0xb2de4c -> 0x5cbcf8 with the captured settlement *(*[0x273834c]+0xa0) null), turn 154
 * when occupy was pressed (0xb1b2a0 -> 0x5c8a80 with the capture record's settlement +4 null). Both calls are
 * hooked at their single call site: with a settlement they run unchanged; without one the loot value is 0 and the
 * capture call does nothing (there is nothing to capture), instead of a null read that ends the game. */
int __attribute__((thiscall,force_align_arg_pointer)) guarded_loot_value(void *city,uint32_t value,uint32_t *out) {
    if(city)return ((int(__attribute__((thiscall)) *)(void *,uint32_t,uint32_t *))0x5cbcf8u)(city,value,out);
    if(out&&readable((uintptr_t)out,4))*out=0;
    capture_null_skips++;note("capture guard: loot value of a null settlement read as 0 (#%u)",capture_null_skips);
    return 0;
}
void __attribute__((thiscall,force_align_arg_pointer)) guarded_capture(void *city,uint32_t a,uint32_t b,uint32_t c,uint32_t d,uint32_t e) {
    if(city) { ((void(__attribute__((thiscall)) *)(void *,uint32_t,uint32_t,uint32_t,uint32_t,uint32_t))0x5c8a80u)(city,a,b,c,d,e);return; }
    capture_null_skips++;note("capture guard: capture of a null settlement skipped (#%u) choice=%u",capture_null_skips,a);
}
int hook_call(uintptr_t call,uintptr_t original,void *target) {
    unsigned char expected[5]={0xe8,0,0,0,0},patch[5]={0xe8,0,0,0,0};
    uint32_t delta=(uint32_t)original-(uint32_t)(call+5);memcpy(expected+1,&delta,4);
    delta=(uint32_t)(uintptr_t)target-(uint32_t)(call+5);memcpy(patch+1,&delta,4);
    if(!memcmp((void *)call,patch,5))return 1;
    if(memcmp((void *)call,expected,5))return 0;
    DWORD protection;if(!VirtualProtect((void *)call,5,PAGE_EXECUTE_READWRITE,&protection))return 0;
    memcpy((void *)call,patch,5);FlushInstructionCache(GetCurrentProcess(),(void *)call,5);
    VirtualProtect((void *)call,5,protection,&protection);return 1;
}
int install_model_receiver(void) {
    uintptr_t call=0x5b6112u;unsigned char expected[5]={0xe8,0,0,0,0},patch[5]={0xe8,0,0,0,0};
    uint32_t delta=0x5b9ee8u-(uint32_t)(call+5);memcpy(expected+1,&delta,4);
    delta=(uint32_t)(uintptr_t)&receive_model_proposal-(uint32_t)(call+5);memcpy(patch+1,&delta,4);
    if(!memcmp((void *)call,patch,5))return 1;
    if(memcmp((void *)call,expected,5))return 0;
    DWORD protection;if(!VirtualProtect((void *)call,5,PAGE_EXECUTE_READWRITE,&protection))return 0;
    memcpy((void *)call,patch,5);FlushInstructionCache(GetCurrentProcess(),(void *)call,5);
    VirtualProtect((void *)call,5,protection,&protection);return 1;
}
void actor_event_name(uintptr_t record,char name[128]) {
    memset(name,0,128);rd(u32(record+0x24),name,127);
    for(unsigned int i=0;name[i];i++)if(name[i]=='"'||name[i]=='\\'||(unsigned char)name[i]<32||(unsigned char)name[i]>126)name[i]='?';
}
static uintptr_t __attribute__((thiscall,force_align_arg_pointer)) observed_spy_result(void *event,uintptr_t actor_record,uintptr_t target_faction,unsigned int outcome) {
    uintptr_t result=((spy_event_ctor_fn)0x83d348u)(event,actor_record,target_faction,outcome);
    unsigned char scratch[512+15];void *floating_state=(void *)(((uintptr_t)scratch+15u)&~(uintptr_t)15u);
    __asm__ __volatile__("fxsave (%0)"::"r"(floating_state):"memory");
    uintptr_t owner=u32(actor_record+0x18c),campaign=u32(u32(0x27381f0u));unsigned int id=u32(owner+0xa0);
    note("spy result observed actor_record=%u owner=%u id=%u native_result=%u",(unsigned int)actor_record,(unsigned int)owner,id,outcome);
    if(campaign_all_npc&&hotseat_human>=0&&owner&&id<20&&(id!=(unsigned int)hotseat_human||campaign_model_human)) {
        char actor_name[128];actor_event_name(actor_record,actor_name);
        char line[1024];snprintf(line,sizeof line,"{\"type\":\"campaign_agent_result\",\"mission\":\"spy\",\"sequence\":%u,\"owner\":%u,\"actor_record_identity\":%u,\"actor_name\":\"%s\",\"target_faction\":%u,\"native_result\":%u,\"turn\":%u,\"serial\":%u}\n",++spy_result_sequence,id,(unsigned int)actor_record,actor_name,u32(target_faction+0xa0),outcome,u32(campaign+0x24c),campaign_event_serial);
        note("native spy result %s",line);send_line(line);
    }
    __asm__ __volatile__("fxrstor (%0)"::"r"(floating_state):"memory");
    return result;
}
int install_spy_result_hook(void) {
    uintptr_t call=0x58d561u;unsigned char old[5];uint32_t delta=0;
    if(!rd(call,old,5)||old[0]!=0xe8)return 0;
    memcpy(&delta,old+1,4);if((uint32_t)(call+5)+delta!=0x83d348u)return 0;
    unsigned char patch[5]={0xe8,0,0,0,0};delta=(uint32_t)(uintptr_t)&observed_spy_result-(uint32_t)(call+5);memcpy(patch+1,&delta,4);
    DWORD protection;if(!VirtualProtect((void *)call,5,PAGE_EXECUTE_READWRITE,&protection))return 0;
    memcpy((void *)call,patch,5);FlushInstructionCache(GetCurrentProcess(),(void *)call,5);
    VirtualProtect((void *)call,5,protection,&protection);return 1;
}
static void __attribute__((cdecl,force_align_arg_pointer)) observed_assassination_result(uintptr_t actor,uintptr_t victim_record,unsigned int success,unsigned int fate) {
    ((void(__attribute__((cdecl)) *)(uintptr_t,uintptr_t,unsigned int,unsigned int))0x8531c0u)(actor,victim_record,success,fate);
    unsigned char scratch[512+15];void *floating_state=(void *)(((uintptr_t)scratch+15u)&~(uintptr_t)15u);
    __asm__ __volatile__("fxsave (%0)"::"r"(floating_state):"memory");
    uintptr_t record=u32(actor+0x78),owner=u32(record+0x18c),campaign=u32(u32(0x27381f0u));unsigned int id=u32(owner+0xa0);
    if(campaign_all_npc&&hotseat_human>=0&&owner&&id<20&&(id!=(unsigned int)hotseat_human||campaign_model_human)) {
        char actor_name[128];actor_event_name(record,actor_name);
        char line[1024];snprintf(line,sizeof line,"{\"type\":\"campaign_agent_result\",\"mission\":\"assassinate\",\"sequence\":%u,\"owner\":%u,\"actor_record_identity\":%u,\"actor_name\":\"%s\",\"target_record_identity\":%u,\"native_result\":%u,\"actor_fate\":%u,\"turn\":%u,\"serial\":%u}\n",++assassination_result_sequence,id,(unsigned int)record,actor_name,(unsigned int)victim_record,success,fate,u32(campaign+0x24c),campaign_event_serial);
        note("native assassination result %s",line);send_line(line);
    }
    __asm__ __volatile__("fxrstor (%0)"::"r"(floating_state):"memory");
}
static void __attribute__((cdecl,force_align_arg_pointer)) observed_sabotage_result(uintptr_t actor_record,uintptr_t building,unsigned int outcome,unsigned int fate) {
    unsigned char scratch[527];void *floating_state=(void *)(((uintptr_t)scratch+15u)&~(uintptr_t)15u);
    __asm__ __volatile__("fxsave (%0)"::"r"(floating_state):"memory");
    __asm__ __volatile__("fxrstor (%0)"::"r"(floating_state):"memory");
    ((void(__attribute__((cdecl)) *)(uintptr_t,uintptr_t,unsigned int,unsigned int))0x85314cu)(actor_record,building,outcome,fate);
    __asm__ __volatile__("fxsave (%0)"::"r"(floating_state):"memory");
    uintptr_t faction=u32(actor_record+0x18c),campaign=u32(u32(0x27381f0u)),city=u32(building+0x60),other=u32(city+0x194);unsigned int id=u32(faction+0xa0);
    int other_id=other?(int)u32(other+0xa0):-1;
    if(other_id<0||other_id>20||u32(campaign+0x1bc+4*other_id)!=other)other_id=-1;
    if(campaign_all_npc&&id<20&&((int)id!=hotseat_human||campaign_model_human)&&u32(campaign+0x1bc+4*id)==faction) {
        char actor_name[128];actor_event_name(actor_record,actor_name);
        char line[1024];snprintf(line,sizeof line,"{\"type\":\"campaign_agent_result\",\"mission\":\"sabotage\",\"sequence\":%u,\"owner\":%u,\"actor_record_identity\":%u,\"actor_name\":\"%s\",\"target_faction\":%d,\"native_result\":%u,\"actor_fate\":%u,\"turn\":%u,\"serial\":%u}\n",++sabotage_result_sequence,id,(unsigned int)actor_record,actor_name,other_id,outcome,fate,u32(campaign+0x24c),campaign_event_serial);send_line(line);
        note("native sabotage outcome owner=%u actor_record=%u building=%u city=%u grade=%u fate=%u health_after=%u",id,(unsigned int)actor_record,(unsigned int)building,(unsigned int)city,outcome,fate,u32(building+0x4c));
    }
    __asm__ __volatile__("fxrstor (%0)"::"r"(floating_state):"memory");
}
static int __attribute__((regparm(2),force_align_arg_pointer)) observed_sabotage_chance(uintptr_t actor,uintptr_t building) {
    int result=((int(__attribute__((regparm(2))) *)(uintptr_t,uintptr_t))0x57a3a8u)(actor,building);
    unsigned char scratch[527];void *fp=(void *)(((uintptr_t)scratch+15u)&~(uintptr_t)15u);
    __asm__ __volatile__("fxsave (%0)"::"r"(fp):"memory");
    sabotage_diagnostic_record=u32(actor+0x78);
    note("private sabotage diagnostic record=%u skill_at_resolution=%d native_chance=%d building=%u",(unsigned int)sabotage_diagnostic_record,(int32_t)u32(sabotage_diagnostic_record+0x38),result,(unsigned int)building);
    __asm__ __volatile__("fxrstor (%0)"::"r"(fp):"memory");return result;
}
static int __attribute__((thiscall,force_align_arg_pointer)) observed_sabotage_roll(void *rng) {
    int result=((int(__attribute__((thiscall)) *)(void *))0xed0d80u)(rng);
    unsigned char scratch[527];void *fp=(void *)(((uintptr_t)scratch+15u)&~(uintptr_t)15u);
    __asm__ __volatile__("fxsave (%0)"::"r"(fp):"memory");
    note("private sabotage diagnostic record=%u original_native_roll=%d",(unsigned int)sabotage_diagnostic_record,result);sabotage_diagnostic_record=0;
    __asm__ __volatile__("fxrstor (%0)"::"r"(fp):"memory");return result;
}
int install_sabotage_result_hook(void) {
    const uintptr_t sites[]={0x57a31cu,0x57a1e3u,0x57a1f8u},targets[]={0x85314cu,0x57a3a8u,0xed0d80u};
    void *hooks[]={(void *)&observed_sabotage_result,(void *)&observed_sabotage_chance,(void *)&observed_sabotage_roll};
    unsigned char original[3][5];unsigned int written=0;
    for(unsigned int i=0;i<3;i++) {
        uint32_t delta=0;if(!rd(sites[i],original[i],5)||original[i][0]!=0xe8)return 0;
        memcpy(&delta,original[i]+1,4);if((uint32_t)(sites[i]+5)+delta!=targets[i])return 0;
    }
    for(unsigned int i=0;i<3;i++) {
        DWORD protection;if(!VirtualProtect((void *)sites[i],5,PAGE_EXECUTE_READWRITE,&protection))break;
        unsigned char patch[5]={0xe8,0,0,0,0};uint32_t delta=(uint32_t)(uintptr_t)hooks[i]-(uint32_t)(sites[i]+5);memcpy(patch+1,&delta,4);
        memcpy((void *)sites[i],patch,5);FlushInstructionCache(GetCurrentProcess(),(void *)sites[i],5);VirtualProtect((void *)sites[i],5,protection,&protection);written++;
    }
    if(written==3)return 1;
    for(unsigned int i=0;i<written;i++) {
        DWORD protection;if(!VirtualProtect((void *)sites[i],5,PAGE_EXECUTE_READWRITE,&protection))return 0;
        memcpy((void *)sites[i],original[i],5);FlushInstructionCache(GetCurrentProcess(),(void *)sites[i],5);VirtualProtect((void *)sites[i],5,protection,&protection);
    }
    return 0;
}
/* Fairness: the end-of-turn treasury update (0x4F26C4) adds 0x515A54(faction id) -- the engine's
 * AI difficulty income, a per-settlement grant plus a random 0-100 -- for every faction the engine
 * treats as AI; a human player never receives it. Model factions play under the human's rules
 * (reports/campaign-fairness.json), so the grant is withheld from them; Eleutheroi and native-AI
 * factions keep it. Found 2026-12-15 from the settlement ledger's unexplained remainder. */
volatile LONG ai_income_withheld_count;
static int __cdecl fair_ai_income(int id) {
    int bonus=((int(__cdecl *)(int))0x515a54u)(id);
    int model=campaign_all_npc&&!campaign_native_npc&&id>=0&&id<20&&(id!=hotseat_human||campaign_model_human);
    if(!model||!bonus)return bonus;
    if(InterlockedIncrement(&ai_income_withheld_count)<=64)note("AI per-settlement income withheld from model faction=%d grant=%d",id,bonus);
    return 0;
}
int install_fair_ai_income(void) {
    uintptr_t call=0x4f26e4u;unsigned char old[5];uint32_t delta=0;
    if(!rd(call,old,5)||old[0]!=0xe8)return 0;
    memcpy(&delta,old+1,4);if((uint32_t)(call+5)+delta!=0x515a54u)return 0;
    unsigned char patch[5]={0xe8,0,0,0,0};delta=(uint32_t)(uintptr_t)&fair_ai_income-(uint32_t)(call+5);memcpy(patch+1,&delta,4);
    DWORD protection;if(!VirtualProtect((void *)call,5,PAGE_EXECUTE_READWRITE,&protection))return 0;
    memcpy((void *)call,patch,5);FlushInstructionCache(GetCurrentProcess(),(void *)call,5);
    VirtualProtect((void *)call,5,protection,&protection);return 1;
}
int install_assassination_result_hook(void) {
    uintptr_t call=0x579ca1u;unsigned char old[5];uint32_t delta=0;
    if(!rd(call,old,5)||old[0]!=0xe8)return 0;
    memcpy(&delta,old+1,4);if((uint32_t)(call+5)+delta!=0x8531c0u)return 0;
    unsigned char patch[5]={0xe8,0,0,0,0};delta=(uint32_t)(uintptr_t)&observed_assassination_result-(uint32_t)(call+5);memcpy(patch+1,&delta,4);
    DWORD protection;if(!VirtualProtect((void *)call,5,PAGE_EXECUTE_READWRITE,&protection))return 0;
    memcpy((void *)call,patch,5);FlushInstructionCache(GetCurrentProcess(),(void *)call,5);
    VirtualProtect((void *)call,5,protection,&protection);return 1;
}

static void emit_bribe_result(int outcome,int refused) {
    immediate_bribe_binding *b=&immediate_bribe;
    uintptr_t campaign=u32(u32(0x27381f0u));char line[1024],native[24],actor_name[128];actor_event_name(b->record,actor_name);
    if(refused)strcpy(native,"null");else snprintf(native,sizeof native,"%d",outcome);
    snprintf(line,sizeof line,"{\"type\":\"campaign_agent_result\",\"mission\":\"bribe\",\"sequence\":%u,\"owner\":%u,\"actor_record_identity\":%u,\"actor_name\":\"%s\",\"target_record_identity\":%u,\"target_faction\":%u,\"native_result\":%s,\"guard_refused\":%s,\"guard_checked\":%s,\"authorized_max_cost\":%d,\"guard_price\":%d,\"observed_debit\":%d,\"private_native_chance\":%d,\"private_native_roll\":%d,\"turn\":%u,\"serial\":%u}\n",
        ++bribe_result_sequence,u32(b->owner+0xa0),(unsigned int)b->record,actor_name,(unsigned int)b->target_record,u32(b->target_owner+0xa0),native,refused?"true":"false",b->guard_called?"true":"false",b->max_cost,b->price,b->money_before-(int32_t)u32(b->owner+0x508),b->native_chance,b->native_roll,u32(campaign+0x24c),campaign_event_serial);
    note("native immediate bribe result %s",line);send_line(line);b->active=0;
}
static uintptr_t __attribute__((thiscall,force_align_arg_pointer)) observed_bribe_result(void *event,uintptr_t record,uintptr_t target_owner,unsigned int outcome) {
    uintptr_t result=((spy_event_ctor_fn)0x83d4c0u)(event,record,target_owner,outcome);
    unsigned char scratch[527];void *fp=(void *)(((uintptr_t)scratch+15u)&~(uintptr_t)15u);
    __asm__ __volatile__("fxsave (%0)"::"r"(fp):"memory");
    if(immediate_bribe.active&&record==immediate_bribe.record)emit_bribe_result((int)outcome,0);
    __asm__ __volatile__("fxrstor (%0)"::"r"(fp):"memory");return result;
}
static void __attribute__((regparm(2),force_align_arg_pointer)) guarded_agent_bribe_success(uintptr_t actor,uintptr_t target) {
    unsigned char scratch[527];void *fp=(void *)(((uintptr_t)scratch+15u)&~(uintptr_t)15u);
    __asm__ __volatile__("fxsave (%0)"::"r"(fp):"memory");
    immediate_bribe_binding *b=&immediate_bribe;int allowed=1;
    if(b->active&&u32(actor+0x78)==b->record) {
        b->guard_called=1;b->price=native_agent_bribe_quote(b->owner,target);
        b->money_before=(int32_t)u32(b->owner+0x508);
        allowed=actor==b->actor&&target==b->target&&u32(target+0x78)==b->target_record&&
            u32(b->record+0x18c)==b->owner&&u32(b->target_record+0x18c)==b->target_owner&&
            b->price>0&&b->price<=b->max_cost&&b->money_before>=b->price;
        if(!allowed)emit_bribe_result(0,1);
    }
    __asm__ __volatile__("fxrstor (%0)"::"r"(fp):"memory");
    if(allowed)((void(__attribute__((regparm(2))) *)(uintptr_t,uintptr_t))0x58915cu)(actor,target);
}
static int __attribute__((cdecl,force_align_arg_pointer)) observed_bribe_chance(uintptr_t actor,uintptr_t target) {
    int result=((int(__attribute__((cdecl)) *)(uintptr_t,uintptr_t))0x588488u)(actor,target);
    if(immediate_bribe.active&&actor==immediate_bribe.actor&&target==immediate_bribe.target)immediate_bribe.native_chance=result;
    return result;
}
static int __attribute__((thiscall,force_align_arg_pointer)) observed_bribe_roll(void *rng) {
    int result=((int(__attribute__((thiscall)) *)(void *))0xed0d80u)(rng);
    if(immediate_bribe.active)immediate_bribe.native_roll=result;
    return result;
}
int install_bribe_hooks(void) {
    const uintptr_t sites[]={0x586b21u,0x586e2bu,0x5883b1u,0x589406u,0x5898c0u,0x58996eu,0x586a88u,0x5868d3u,0x5868bdu};
    const uintptr_t targets[]={0x83d4c0u,0x83d4c0u,0x83d4c0u,0x83d4c0u,0x83d4c0u,0x83d4c0u,0x58915cu,0x588488u,0xed0d80u};
    void *hooks[]={(void *)&observed_bribe_result,(void *)&observed_bribe_result,(void *)&observed_bribe_result,
        (void *)&observed_bribe_result,(void *)&observed_bribe_result,(void *)&observed_bribe_result,
        (void *)&guarded_agent_bribe_success,(void *)&observed_bribe_chance,(void *)&observed_bribe_roll};
    unsigned char original[9][5];
    for(unsigned int i=0;i<9;i++) {
        uint32_t delta=0;if(!rd(sites[i],original[i],5)||original[i][0]!=0xe8)return 0;
        memcpy(&delta,original[i]+1,4);
        if((uint32_t)(sites[i]+5)+delta!=targets[i])return 0;
    }
    unsigned int written=0;
    for(unsigned int i=0;i<9;i++) {
        DWORD protection;if(!VirtualProtect((void *)sites[i],5,PAGE_EXECUTE_READWRITE,&protection))break;
        unsigned char patch[5]={0xe8,0,0,0,0};
        uint32_t delta=(uint32_t)(uintptr_t)hooks[i]-(uint32_t)(sites[i]+5);
        memcpy(patch+1,&delta,4);memcpy((void *)sites[i],patch,5);FlushInstructionCache(GetCurrentProcess(),(void *)sites[i],5);
        VirtualProtect((void *)sites[i],5,protection,&protection);written++;
    }
    if(written==9)return 1;
    for(unsigned int i=0;i<written;i++) {
        DWORD protection;if(!VirtualProtect((void *)sites[i],5,PAGE_EXECUTE_READWRITE,&protection))return 0;
        memcpy((void *)sites[i],original[i],5);FlushInstructionCache(GetCurrentProcess(),(void *)sites[i],5);
        VirtualProtect((void *)sites[i],5,protection,&protection);
    }
    return 0;
}

/* Battle loading screen quote body copy (0x938fd8 -> STRING::copy_ctor 0xecac30):
 * The engine NULL-checks quote entry+0x08 and entry+0x04, but omits a NULL check on
 * entry+0x00 (the quote body string). When a mod's descr_quotes_lookup.txt references a
 * missing key in text/quotes.txt, entry+0x00 is NULL and 0xecac30 crashes at 0x00ecae67
 * dereferencing ecx=0. Construct an empty STRING via stock 0xec99b0 when src is NULL. */
void * __attribute__((thiscall,force_align_arg_pointer)) guarded_loading_quote_copy(void *dest,void *src) {
    if(!src) {
        unsigned char scratch[527];void *fp=(void *)(((uintptr_t)scratch+15u)&~(uintptr_t)15u);
        __asm__ __volatile__("fxsave (%0)"::"r"(fp):"memory");
        note("loading quote guard: NULL quote body pointer at 0x938fd8; substituting empty string");
        __asm__ __volatile__("fxrstor (%0)"::"r"(fp):"memory");
        ((void(__attribute__((thiscall)) *)(void *,const char *))0xec99b0u)(dest,"");
        return dest;
    }
    return ((void *(__attribute__((thiscall)) *)(void *,void *))0xecac30u)(dest,src);
}
int install_loading_quote_guard(void) {
    return hook_call(0x938fd8u,0xecac30u,(void *)&guarded_loading_quote_copy);
}
#include "eb_script.h"
