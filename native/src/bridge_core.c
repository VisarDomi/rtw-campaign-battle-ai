/* Core memory safety, VEH crash diagnostics, thread-safe queues, SHA-256, JSON helpers & DllMain. */
#include "bridge_internal.h"
#ifndef EB_AI_ABI_TEST
#include "profile.h"
#endif

volatile LONG model_speed_up_suspended;
queue incoming,outgoing,campaign_incoming;
SOCKET network_wake_reader=INVALID_SOCKET,network_wake_writer=INVALID_SOCKET;
volatile LONG connected,release_pending,resync_pending;
int control_enabled,probe_only,spectator,ai_side=-1,human_side=-1;
unsigned int wanted_sides;
unsigned int last_logged_stage=99;
unit_ref units[MAX_UNITS]; int nunits,next_id=1;
unsigned int scan_generation,event_battle;
uint64_t last_state;
volatile LONG64 last_tick __attribute__((aligned(8)));
volatile LONG in_battle,paused;
volatile LONG ending_battle;
float previous_game_time; unsigned int previous_stage;
FILE *log_file;
unsigned int port=7777;
const unsigned char original_call[5]={0xe8,0xb2,0xaf,0x1a,0x00};
tick_fn original_tick=(tick_fn)AI_ORIGINAL_TICK;
battle_end_fn original_battle_end;
faction_start_fn original_faction_start;
unsigned int campaign_event_serial;
int model_controller_hold_ready;
unsigned int model_controller_retentions;
int hotseat_target=-1,hotseat_human=-1,hotseat_taken,hotseat_complete,hotseat_busy;
int campaign_all_npc,campaign_native_npc,campaign_model_human;
int spy_result_hook_ready;
unsigned int spy_result_sequence;
int assassination_result_hook_ready;
unsigned int assassination_result_sequence;
int sabotage_result_hook_ready;
unsigned int sabotage_result_sequence;
int campaign_autoresolve_all;
int campaign_fight_battles;
int test_human_end_limit,test_human_ends;
int test_human_pending,player_reject_family;
int end_gate_hook_ready,end_gate_blocked;
unsigned int end_gate_sequence;
int diplomacy_policy_observer_ready,model_receiver_ready;
unsigned int diplomacy_policy_sequence,diplomacy_policy_source,diplomacy_policy_target;
int diplomacy_policy_result;
int diplomacy_policy_last_replaced;
model_diplomacy_binding model_diplomacy;
unsigned int test_save_sequence,test_save_serial;
int test_save_requested,test_save_result=-1;
uintptr_t test_save_result_request;
int bootstrap_load_invoked;
int custom_battle_autostart,custom_battle_invoked,end_deployment_invoked,delay_continue_invoked,end_battle_prompt_invoked;
int terminal_fixture_invoked;
int human_loss_routed,human_loss_route_attempted;
immediate_bribe_binding immediate_bribe;
int bribe_hooks_ready;
unsigned int bribe_result_sequence;
uintptr_t assassin_fixture_trained_record;
int assassin_fixture_trained_turn=-1;
uintptr_t diplomat_fixture_trained_record;
int diplomat_fixture_trained_turn=-1;
uintptr_t sabotage_diagnostic_record;
char hotseat_human_name[96];
DWORD campaign_thread;
HWND campaign_window;
WNDPROC original_campaign_window_proc;
UINT campaign_message;
int campaign_end_pending;
campaign_receipt *campaign_receipts;

void note(const char *format,...) {
    if (!log_file) return;
    va_list args;va_start(args,format);vfprintf(log_file,format,args);va_end(args);
    fputc('\n',log_file);fflush(log_file);
}
/* Readable regions seen during one campaign request on the game thread (2026-12-15 profile:
 * peek_threats spent 205 ms per call, mostly one VirtualQuery per 4-byte read). While the game
 * thread runs our handler its own memory layout cannot change under it; the cache is reset at
 * every request and used by no other thread. Reads still go through the fault guard in rd(). */
__thread int region_cache_active;
__thread unsigned int region_cache_count,region_cache_next;
__thread uintptr_t region_cache_base[REGION_CACHE],region_cache_end[REGION_CACHE];
__thread int named_memo_active;
int readable(uintptr_t address,size_t count) {
    if (address<0x10000u || count==0 || (uint64_t)address+count>UINT64_C(0x100000000)) return 0;
    uintptr_t end=address+count,position=address;
    if (region_cache_active)
        for (unsigned int i=0;i<region_cache_count;i++)
            if (address>=region_cache_base[i]&&end<=region_cache_end[i]) return 1;
    while (position<end) {
        MEMORY_BASIC_INFORMATION info;
        if (!VirtualQuery((void *)position,&info,sizeof info) || info.State!=MEM_COMMIT ||
            info.Protect&(PAGE_NOACCESS|PAGE_GUARD)) return 0;
        uintptr_t next=(uintptr_t)info.BaseAddress+info.RegionSize;
        if (next<=position) return 0;
        if (region_cache_active) {
            unsigned int slot=region_cache_count<REGION_CACHE?region_cache_count++:(region_cache_next++%REGION_CACHE);
            region_cache_base[slot]=(uintptr_t)info.BaseAddress;region_cache_end[slot]=next;
        }
        position=next;
    }
    return 1;
}
/* Reads of the game's own memory, checked by readable() first. A guarded memcpy (setjmp + vectored
 * handler, peek-v16..v27) was removed: with the session's WINEDEBUG +seh, Wine logged every setjmp,
 * 15.8 million lines and 2 GB of game.log per 20-round run (2026-12-15), and the per-read cost it was
 * meant to save was not the bottleneck (native UI lookups were). */
int rd(uintptr_t address,void *output,size_t count) {
    if(!readable(address,count))return 0;
    /* Inside read-only game-thread handlers (campaign_request read-only or audit_region_owners),
     * no engine code runs and readable() already verified committed non-guard pages: memcpy avoids
     * tens of thousands of ReadProcessMemory wineserver syscalls per round. */
    if(region_cache_active&&named_memo_active) { memcpy(output,(const void *)address,count);return 1; }
    SIZE_T got=0;
    return ReadProcessMemory(GetCurrentProcess(),(void *)address,output,count,&got) && got==count;
}
/* Section timers for profiling request handlers (bridge log). */
double section_ms[8];unsigned int section_calls;
double qpc_ms(void) { LARGE_INTEGER f,c;QueryPerformanceFrequency(&f);QueryPerformanceCounter(&c);return (double)c.QuadPart*1000.0/(double)f.QuadPart; }
/* Crash guard, private all-model campaigns only (2026-12-15, docs/campaign-harness-issues.md): the stock
 * campaign-AI scoring FUN_005376a8 (player-controlled factions only) looks an owned entity up in the
 * faction's AI record table (0x51EB1C) and writes weights into it through the setter 0x51B144 without a
 * null check. Twice, after 12-13 unbroken rounds, Arche's end turn crashed there (write to 0x48). This
 * skips exactly that write when the record is missing, as a null check would, and logs the entities
 * being scored and the raw stack for the root cause. Any other fault is left to the game. */
int campaign_crash_guard_armed;unsigned int null_record_writes,capture_null_skips;
unsigned int crash_evidence_written;
static void crash_evidence(EXCEPTION_POINTERS *exception) {
    /* Any access violation in the game's code: the registers and the top of the stack (return addresses), before
     * the process dies, so a rare crash leaves its call chain (2026-12-16: 0x00ECAE67 had no backtrace). */
    CONTEXT *c=exception->ContextRecord;
    /* Also the first C++ exceptions (0xE06D7363): RTW's "unspecified error" exit is its top-level catch of one
     * (2026-12-15, a startup failure with no other trace); their throw site shows in the stack. */
    int cpp=exception->ExceptionRecord->ExceptionCode==0xE06D7363u;
    if(crash_evidence_written>=6||(!cpp&&exception->ExceptionRecord->ExceptionCode!=EXCEPTION_ACCESS_VIOLATION)||(!cpp&&(c->Eip<0x401000u||c->Eip>=0x2a9f000u)))return;
    crash_evidence_written++;
    char text[1400];size_t n=0;
    n+=snprintf(text+n,sizeof text-n,"%s evidence eip=%08lx access=%lu address=%08lx eax=%08lx ebx=%08lx ecx=%08lx edx=%08lx esi=%08lx edi=%08lx ebp=%08lx esp=%08lx stack:",
        cpp?"c++ exception":"crash",c->Eip,(unsigned long)exception->ExceptionRecord->ExceptionInformation[0],(unsigned long)exception->ExceptionRecord->ExceptionInformation[1],
        c->Eax,c->Ebx,c->Ecx,c->Edx,c->Esi,c->Edi,c->Ebp,c->Esp);
    for(unsigned int i=0;i<64&&n<sizeof text-12;i++) {
        uint32_t v=0;if(!rd(c->Esp+4*i,&v,4))break;
        if(v>=0x401000u&&v<0x2a9f000u)n+=snprintf(text+n,sizeof text-n," [%u]%08x",i,v);
    }
    note("%s",text);
}
LONG CALLBACK null_ai_record_guard(EXCEPTION_POINTERS *exception) {
    CONTEXT *c=exception->ContextRecord;
    if(campaign_crash_guard_armed&&!(c->Eip==0x51b14cu&&c->Ecx==0))crash_evidence(exception);
    if(!campaign_crash_guard_armed||exception->ExceptionRecord->ExceptionCode!=EXCEPTION_ACCESS_VIOLATION||
       c->Eip!=0x51b14cu||c->Ecx!=0||exception->ExceptionRecord->NumberParameters<2||exception->ExceptionRecord->ExceptionInformation[0]!=1)
        return EXCEPTION_CONTINUE_SEARCH;
    null_record_writes++;
    if(null_record_writes<=8) {
        uintptr_t esp=c->Esp,scratch=u32(0x29ab840u);unsigned int count=u32(0x29ab848u);
        note("crash guard: null AI record write skipped at 0x51B14C (#%u) index=%u value=%u return=%p",null_record_writes,c->Edx,c->Eax,(void *)u32(esp));
        char text[1024];size_t n=0;
        for(unsigned int i=0;i<count&&i<24&&n<sizeof text-64;i++) {
            uintptr_t entry=u32(scratch+4*i);
            uintptr_t owner=u32(entry+0x1a8);
            n+=snprintf(text+n,sizeof text-n,"%s[%p vt=%p id=%u map_owner=%d]",i?" ":"",(void *)entry,(void *)u32(entry),u32(entry+0x1c),owner?(int)u32(owner+0xa0):-1);
        }
        uintptr_t campaign=u32(u32(0x27381f0u)),current=u32(campaign+0x22c);
        /* At the fault the setter's frame is [ret,index,value]; FUN_005376a8's 0x44-byte frame follows, then its
         * return address and its argument, the faction AI object whose +4 is the scored faction. */
        uintptr_t ai=u32(esp+0x54),scored=u32(ai+4);
        note("crash guard: current faction=%d turn=%u scored faction=%d player_marker=%u caller=%p; scored entities (%u): %s",current?(int)u32(current+0xa0):-1,u32(campaign+0x24c),
            scored?(int)u32(scored+0xa0):-1,scored?u32(scored+0xb8):0,(void *)u32(esp+0x50),count,text);
        n=0;for(unsigned int i=0;i<40&&n<sizeof text-16;i++)n+=snprintf(text+n,sizeof text-n,"%08x ",u32(esp+4*i));
        note("crash guard: stack %s",text);
    }
    c->Eip=0x51b150u; /* the setter's own `ret 8`: return as if a null-checked setter had done nothing */
    return EXCEPTION_CONTINUE_EXECUTION;
}
uint32_t u32(uintptr_t address) { uint32_t value=0;rd(address,&value,4);return value; }
uint8_t u8(uintptr_t address) { uint8_t value=0xff;rd(address,&value,1);return value; }
float f32(uintptr_t address) { float value=NAN;rd(address,&value,4);return value; }
void initialize_queue(queue *q) { InitializeCriticalSection(&q->lock); }
void clear_queue(queue *q) {
    EnterCriticalSection(&q->lock);
    while(q->first) { msg *m=q->first;q->first=m->next;free(m->line);free(m); }
    q->last=NULL;q->count=0;LeaveCriticalSection(&q->lock);
}
int push(queue *q,const char *line) {
    msg *m=(msg *)calloc(1,sizeof *m);if(!m) return 0;
    m->line=_strdup(line);if(!m->line) { free(m);return 0; }
    EnterCriticalSection(&q->lock);
    if(q->count>=MAX_QUEUE) { LeaveCriticalSection(&q->lock);free(m->line);free(m);return 0; }
    if(q->last) q->last->next=m;else q->first=m;
    q->last=m;q->count++;LeaveCriticalSection(&q->lock);return 1;
}
char *pop(queue *q) {
    EnterCriticalSection(&q->lock);msg *m=q->first;
    if(m) { q->first=m->next;if(!q->first)q->last=NULL;q->count--; }
    LeaveCriticalSection(&q->lock);
    if(!m)return NULL;
    char *line=m->line;free(m);return line;
}
void send_line(const char *line) {
    if(!InterlockedCompareExchange(&connected,0,0))return;
    if(!push(&outgoing,line)) {
        InterlockedExchange(&release_pending,1);note("outgoing queue full; release requested");
    } else if(network_wake_writer!=INVALID_SOCKET) {
        /* Nonblocking loopback signal only. The owned network thread still
         * performs every TCP write and preserves its original send bound. */
        int saved_error=WSAGetLastError();send(network_wake_writer,"w",1,0);WSASetLastError(saved_error);
    }
}

int append(char *buffer,size_t *position,const char *format,...) {
    if(*position>=MAX_LINE)return 0;
    va_list args;va_start(args,format);int count=vsnprintf(buffer+*position,MAX_LINE-*position,format,args);va_end(args);
    if(count<0 || (size_t)count>=MAX_LINE-*position)return 0;
    *position+=(size_t)count;return 1;
}
int append_ui_label(char *buffer,size_t *position,uintptr_t slot) {
    uintptr_t data=u32(u32(slot));WCHAR text[256];unsigned int length=0;char utf8[1024];
    for(;length<256;length++)if(!rd(data+6+2*length,&text[length],2))return append(buffer,position,"null");else if(!text[length])break;
    if(length==256)return append(buffer,position,"null");
    int bytes=WideCharToMultiByte(CP_UTF8,WC_ERR_INVALID_CHARS,text,(int)length,utf8,sizeof utf8,NULL,NULL);
    if(!bytes&&length)return append(buffer,position,"null");
    if(!append(buffer,position,"\""))return 0;
    for(int i=0;i<bytes;i++) {
        unsigned char c=(unsigned char)utf8[i];
        if(c=='"'||c=='\\') { if(!append(buffer,position,"\\%c",c))return 0; }
        else if(c<32) { if(!append(buffer,position,"\\u%04x",c))return 0; }
        else if(!append(buffer,position,"%c",c))return 0;
    }
    return append(buffer,position,"\"");
}
int append_hex(char *buffer,size_t *n,const unsigned char *bytes,size_t len) {
    static const char hex[]="0123456789abcdef";
    if(*n+len*2+1>=MAX_LINE)return 0;
    char *out=buffer+*n;
    for(size_t i=0;i<len;i++) {
        out[i*2]=hex[bytes[i]>>4];
        out[i*2+1]=hex[bytes[i]&0xf];
    }
    *n+=len*2;buffer[*n]=0;return 1;
}

/* SHA-256 (FIPS 180-4) in-process. The CryptoAPI version acquired a provider per call, which
 * under Wine cost tens of milliseconds: every roster and demolition quote paid it (2026-12-14:
 * demolition 80 ms, disband 56 ms, garrison 47 ms per read). Digests are unchanged. */
static const uint32_t sha256_k[64]={
    0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,
    0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
    0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,
    0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
    0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,
    0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2};
#define SHA_ROR(x,n) (((x)>>(n))|((x)<<(32-(n))))
static void sha256_block(uint32_t h[8],const unsigned char *p) {
    uint32_t w[64],a,b,c,d,e,f,g,k,t1,t2;
    for(int i=0;i<16;i++)w[i]=(uint32_t)p[4*i]<<24|(uint32_t)p[4*i+1]<<16|(uint32_t)p[4*i+2]<<8|p[4*i+3];
    for(int i=16;i<64;i++) { uint32_t s0=SHA_ROR(w[i-15],7)^SHA_ROR(w[i-15],18)^(w[i-15]>>3),s1=SHA_ROR(w[i-2],17)^SHA_ROR(w[i-2],19)^(w[i-2]>>10);w[i]=w[i-16]+s0+w[i-7]+s1; }
    a=h[0];b=h[1];c=h[2];d=h[3];e=h[4];f=h[5];g=h[6];k=h[7];
    for(int i=0;i<64;i++) {
        t1=k+(SHA_ROR(e,6)^SHA_ROR(e,11)^SHA_ROR(e,25))+((e&f)^(~e&g))+sha256_k[i]+w[i];
        t2=(SHA_ROR(a,2)^SHA_ROR(a,13)^SHA_ROR(a,22))+((a&b)^(a&c)^(b&c));
        k=g;g=f;f=e;e=d+t1;d=c;c=b;b=a;a=t1+t2;
    }
    h[0]+=a;h[1]+=b;h[2]+=c;h[3]+=d;h[4]+=e;h[5]+=f;h[6]+=g;h[7]+=k;
}
#undef SHA_ROR
int hash_memory_bytes(const void *data,DWORD size,char hex[65]) {
    uint32_t h[8]={0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19};
    const unsigned char *p=(const unsigned char *)data;unsigned char tail[128]={0};DWORD left=size;
    while(left>=64) { sha256_block(h,p);p+=64;left-=64; }
    memcpy(tail,p,left);tail[left]=0x80;
    DWORD blocks=left+9<=64?1:2;uint64_t bits=(uint64_t)size*8;
    for(int i=0;i<8;i++)tail[blocks*64-1-i]=(unsigned char)(bits>>(8*i));
    for(DWORD i=0;i<blocks;i++)sha256_block(h,tail+64*i);
    static const char digits[]="0123456789abcdef";
    for(int i=0;i<32;i++) { unsigned char byte=(unsigned char)(h[i/4]>>(24-8*(i%4)));hex[2*i]=digits[byte>>4];hex[2*i+1]=digits[byte&15]; }
    hex[64]=0;return 1;
}

int file_hash_matches(const char *path,const unsigned char *expected) {
    HANDLE file=CreateFileA(path,GENERIC_READ,FILE_SHARE_READ|FILE_SHARE_WRITE|FILE_SHARE_DELETE,NULL,OPEN_EXISTING,0,NULL);
    if(file==INVALID_HANDLE_VALUE)return 0;
    HCRYPTPROV provider=0;HCRYPTHASH hash=0;int ok=CryptAcquireContextA(&provider,NULL,NULL,PROV_RSA_AES,CRYPT_VERIFYCONTEXT)&&CryptCreateHash(provider,CALG_SHA_256,0,0,&hash);
    unsigned char buffer[65536],digest[32];DWORD got=0;
    while(ok) { if(!ReadFile(file,buffer,sizeof buffer,&got,NULL)) { ok=0;break; }if(!got)break;ok=CryptHashData(hash,buffer,got,0); }
    DWORD size=32;if(ok)ok=CryptGetHashParam(hash,HP_HASHVAL,digest,&size,0);
    if(ok)ok=size==32&&!memcmp(digest,expected,32);
    if(hash)CryptDestroyHash(hash);
    if(provider)CryptReleaseContext(provider,0);
    CloseHandle(file);return ok;
}

#ifndef EB_AI_ABI_TEST
static int image_hash_matches(void) {
    char path[MAX_PATH];if(!GetModuleFileNameA(NULL,path,sizeof path))return 0;
    return file_hash_matches(path,AI_IMAGE_SHA256);
}
__declspec(dllexport) int EB_AI_BridgeVersion(void) { return 1; }
BOOL WINAPI DllMain(HINSTANCE instance,DWORD reason,LPVOID reserved) {
    (void)reserved;if(reason!=DLL_PROCESS_ATTACH)return TRUE;
    DisableThreadLibraryCalls(instance);
    char enabled[8]={0};GetEnvironmentVariableA("EB_AI_ENABLE",enabled,sizeof enabled);if(strcmp(enabled,"1"))return TRUE;
    char path[MAX_PATH]={0};if(GetEnvironmentVariableA("EB_AI_LOG",path,sizeof path))log_file=fopen(path,"a");
    if((uintptr_t)GetModuleHandleA(NULL)!=0x400000u || !image_hash_matches()) { note("unsupported executable; hook disabled");return TRUE; }
    for(unsigned int i=0;i<AI_ANCHOR_COUNT;i++) {
        unsigned char bytes[32];if(!rd(AI_ANCHORS[i].address,bytes,AI_ANCHORS[i].size)||memcmp(bytes,AI_ANCHORS[i].bytes,AI_ANCHORS[i].size)) { note("native anchor mismatch; hook disabled");return TRUE; }
    }
    char script_setting[8]={0};
    if(GetEnvironmentVariableA("EB_AI_AUTOSTART_EB_SCRIPT",script_setting,sizeof script_setting)&&!strcmp(script_setting,"1")) {
        eb_script_enabled=install_eb_script();
        note("EBscript automatic activation %s",eb_script_enabled?"enabled":"unavailable; use manual Show Me How");
    }
    char value[32]={0};if(GetEnvironmentVariableA("ROME_AI_PORT",value,sizeof value)) { unsigned long selected=strtoul(value,NULL,10);if(selected<1||selected>65535)return TRUE;port=(unsigned int)selected; }
    GetEnvironmentVariableA("EB_AI_CONTROL",value,sizeof value);control_enabled=!strcmp(value,"1");probe_only=!control_enabled;
    if(GetEnvironmentVariableA("EB_AI_RAW_PROBE",value,sizeof value)&&!strcmp(value,"1"))probe_only=1;
    spectator=GetEnvironmentVariableA("EB_AI_SPECTATOR",value,sizeof value)&&!strcmp(value,"1");
    custom_battle_autostart=spectator&&GetEnvironmentVariableA("EB_AI_CUSTOM_BATTLE",value,sizeof value)&&!strcmp(value,"1");
    if(custom_battle_autostart)note("private spectator custom battle: native start and end of deployment armed");
    initialize_queue(&incoming);initialize_queue(&outgoing);initialize_queue(&campaign_incoming);
    unsigned char patch[5];patch[0]=0xe8;uint32_t relative=(uint32_t)(uintptr_t)&hooked_tick-(AI_CALL_SITE+5);memcpy(patch+1,&relative,4);
    DWORD previous=0;if(!VirtualProtect((void *)AI_CALL_SITE,5,PAGE_EXECUTE_READWRITE,&previous))return TRUE;
    if(memcmp((void *)AI_CALL_SITE,original_call,5)) { VirtualProtect((void *)AI_CALL_SITE,5,previous,&previous);return TRUE; }
    memcpy((void *)AI_CALL_SITE,patch,5);FlushInstructionCache(GetCurrentProcess(),(void *)AI_CALL_SITE,5);VirtualProtect((void *)AI_CALL_SITE,5,previous,&previous);
    if(!install_battle_end_hook(AI_BATTLE_END)) {
        if(VirtualProtect((void *)AI_CALL_SITE,5,PAGE_EXECUTE_READWRITE,&previous)) {
            memcpy((void *)AI_CALL_SITE,original_call,5);FlushInstructionCache(GetCurrentProcess(),(void *)AI_CALL_SITE,5);VirtualProtect((void *)AI_CALL_SITE,5,previous,&previous);
        }
        note("battle-end binding failed; bridge disabled");return TRUE;
    }
    note("loading quote null-body guard=%d",install_loading_quote_guard());
    if(GetEnvironmentVariableA("EB_AI_CAMPAIGN_OBSERVE",value,sizeof value)&&!strcmp(value,"1")) {
        if(!install_faction_start_hook(AI_FACTION_START))note("campaign observation binding failed; campaign remains unchanged");
        else {
            note("read-only campaign faction-start observation enabled");
            if(GetEnvironmentVariableA("EB_AI_HOTSEAT_PROBE",value,sizeof value)) {
                char *end;long id=strtol(value,&end,10);
                if(!*end&&id>=0&&id<20) { hotseat_target=(int)id;note("one-shot private hotseat probe armed for faction=%d",hotseat_target); }
            }
            if(GetEnvironmentVariableA("EB_AI_CAMPAIGN_FACTIONS",value,sizeof value)&&!strcmp(value,"all-npc")) {
                campaign_all_npc=1;hotseat_target=-1;note("private model campaign armed; original human and Eleutheroi excluded");
                note("AI per-settlement income for model factions %s",install_fair_ai_income()?"withheld (human rules)":"hook unavailable");
            }
            else if(GetEnvironmentVariableA("EB_AI_CAMPAIGN_FACTIONS",value,sizeof value)&&!strcmp(value,"all")) {
                campaign_all_npc=1;campaign_model_human=1;hotseat_target=-1;note("private all-faction model campaign armed; Eleutheroi excluded");
                note("AI per-settlement income for model factions %s",install_fair_ai_income()?"withheld (human rules)":"hook unavailable");
                campaign_crash_guard_armed=AddVectoredExceptionHandler(1,null_ai_record_guard)!=NULL;note("null AI record crash guard %s",campaign_crash_guard_armed?"armed":"unavailable");
                note("capture panel guards loot=%d capture=%d",hook_call(0xb2de66u,0x5cbcf8u,(void *)guarded_loot_value),hook_call(0xb1b2c9u,0x5c8a80u,(void *)guarded_capture));
            }
            else if(GetEnvironmentVariableA("EB_AI_CAMPAIGN_FACTIONS",value,sizeof value)&&!strcmp(value,"native")) {
                campaign_all_npc=1;campaign_native_npc=1;hotseat_target=-1;note("private native-AI control campaign armed; no faction takeover");
            }
            if(GetEnvironmentVariableA("EB_AI_CAMPAIGN_BATTLES",value,sizeof value)&&!strcmp(value,"1")) {
                campaign_fight_battles=1;note("campaign battles may be fought by model commanders (prebattle Fight)");
            }
            if(GetEnvironmentVariableA("EB_AI_CAMPAIGN_AUTORESOLVE_ALL",value,sizeof value)&&!strcmp(value,"1")) {
                campaign_autoresolve_all=1;note("ordinary autoresolve policy enabled for every battle, including human battles");
            }
            if(campaign_all_npc&&GetEnvironmentVariableA("EB_AI_TEST_HUMAN_ENDS",value,sizeof value)) {
                char *end;long limit=strtol(value,&end,10);
                if(!*end&&limit>=1&&limit<=100) { test_human_end_limit=(int)limit;note("explicit private validation permits exactly up to%d human End Seasons",test_human_end_limit); }
            }
            if(GetEnvironmentVariableA("EB_AI_PLAYER_REJECT_FAMILY",value,sizeof value)&&!strcmp(value,"1"))player_reject_family=1;
            if(test_human_end_limit) { end_gate_hook_ready=install_end_gate_hook();note("private native End Season event-gate binding=%d",end_gate_hook_ready); }
        }
    }
    if(campaign_all_npc) {
        model_controller_hold_ready=install_model_controller_hold();note("private model/manual controller retention binding=%d",model_controller_hold_ready);
        spy_result_hook_ready=install_spy_result_hook();note("private native spy result binding=%d",spy_result_hook_ready);
        short_frame_sleep=!campaign_fight_battles;
        note("game-thread sleep hook=%d short_frame_sleep=%d",install_sleep_probe(),short_frame_sleep);sleep_hook_installed=1;
        { char knob[4]={0};if(GetEnvironmentVariableA("EB_AI_SKIP_SWITCH_RADAR",knob,sizeof knob)&&!strcmp(knob,"0"))skip_switch_radar=0;
          note("switch-player radar skip=%d hook=%d",skip_switch_radar,skip_switch_radar?install_radar_skip_hook():0); }
        { char knob[4]={0};if(GetEnvironmentVariableA("EB_AI_FAST_NOTIFICATION_CLOSE",knob,sizeof knob)&&!strcmp(knob,"0"))fast_notification_close=0;
          note("fast notification close=%d",fast_notification_close); }
        { char knob[4]={0};if(GetEnvironmentVariableA("EB_AI_INSTANT_MOVES",knob,sizeof knob)&&!strcmp(knob,"0"))fast_instant_moves=0;
          note("instant campaign moves=%d hook=%d",fast_instant_moves,(fast_instant_moves&&test_human_end_limit)?install_instant_move_hook():0); }
        { char knob[4]={0};if(GetEnvironmentVariableA("EB_AI_FAST_MAP_CLEAR",knob,sizeof knob)&&!strcmp(knob,"0"))fast_map_clear=0;
          note("path-map clear binding=%d fast=%d",install_map_clear(),fast_map_clear); }
        { char knob[4]={0};if(GetEnvironmentVariableA("EB_AI_WELD_CHECK",knob,sizeof knob)&&!strcmp(knob,"1"))weld_check=1;
          note("vertex weld binding=%d check=%d",install_weld(),weld_check); }
#ifdef EB_AI_SAMPLE_PROFILER
        { HANDLE sampler=CreateThread(NULL,0,profile_thread,NULL,0,NULL);note("sample profiler thread=%d",sampler!=NULL);if(sampler)CloseHandle(sampler); }
#endif
    }
    { char knob[4]={0};
      if(GetEnvironmentVariableA("EB_AI_SHORT_FRAME_SLEEP",knob,sizeof knob)&&(!strcmp(knob,"1")||!strcmp(knob,"0"))) {
          if(!sleep_hook_installed) { sleep_hook_installed=install_sleep_probe(); }
          short_frame_sleep=!strcmp(knob,"1");note("frame sleep test knob: hook=%d short=%d",sleep_hook_installed,short_frame_sleep);
      } }
    HMODULE pinned;GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS|GET_MODULE_HANDLE_EX_FLAG_PIN,(LPCSTR)&hooked_tick,&pinned);
    HANDLE thread=CreateThread(NULL,0,network_thread,NULL,0,NULL);if(thread)CloseHandle(thread);
    note("Alexander bridge loaded; TCP127.0.0.1:%u, control=%d",port,control_enabled);return TRUE;
}
#endif
