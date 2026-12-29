/* EB background script lifecycle integration (included by bridge_hooks.c). */
/* EB's existing compiled background script, scheduled without advisor input.
 * The catalogue and scheduler belong to the exact pinned Alexander image.
 * No script text, campaign data, counters or synthetic mouse input is changed. */
eb_script_tick_fn original_script_tick,original_strat_destroy;
eb_script_load_fn original_script_load;
int eb_script_enabled,eb_script_phase;
unsigned int eb_script_generation,eb_script_enqueues;
uintptr_t eb_script_pointer;
int eb_script_waiting_initialization;

static int script_text_is(uintptr_t address,const char *wanted) {
    char text[128]={0};size_t count=strlen(wanted)+1;
    return count<=sizeof text&&rd(address,text,count)&&!_stricmp(text,wanted);
}
static uintptr_t find_eb_script(void) {
    unsigned int count=u32(0x124d5f0u);uintptr_t slots=u32(0x124d5f4u),found=0;
    if(!count||count>4096||!readable(slots,count*0x44u))return 0;
    for(unsigned int i=0;i<count;i++) {
        uintptr_t slot=slots+i*0x44u;
        if(!script_text_is(u32(slot),"EBBS_Thread"))continue;
        uintptr_t thread=slot+8,items=u32(thread+0x28);
        /* EB's one exact advice item; do not execute arbitrary advice scripts. */
        if(u32(thread+0x30)!=1||!readable(items,0x68)||
           !script_text_is(u32(items+0x38),"EBBS_Text_01"))return 0;
        uintptr_t script=u32(items+0x48);
        if(u32(script)!=0x29fd2fcu||!readable(script,0x64)||
           !script_text_is(u32(script+8),"EB/data/scripts/show_me/EBBS_script.txt")||
           !u32(script+0x20)||u32(script+0x20)>65536)return 0;
        if(found)return 0;
        found=script;
    }
    return found;
}
/* -1 is unknown/corrupt, never an invitation to add another script. */
static int eb_script_queue_count(uintptr_t world,uintptr_t script) {
    uintptr_t node=u32(world+0x2c0),previous=0;int matches=0;
    for(unsigned int i=0;node&&i<1024;i++) {
        if(!readable(node,16)||u32(node+8)!=previous)return -1;
        if(u32(node)==script)matches++;
        previous=node;node=u32(node+12);
    }
    return node||previous!=u32(world+0x2c4)?-1:matches;
}
static int eb_script_monitor_count(uintptr_t script) {
    uintptr_t node=u32(script+0x10),previous=0;int count=0;
    for(;node&&count<32768;count++) {
        if(!readable(node,12)||u32(node+4)!=previous)return -1;
        previous=node;node=u32(node+8);
    }
    return node||previous!=u32(script+0x14)?-1:count;
}
static void reset_eb_script(const char *source) {
    eb_script_generation++;eb_script_phase=0;eb_script_pointer=0;eb_script_waiting_initialization=0;
    if(eb_script_enabled)note("EBscript lifecycle reset generation=%u source=%s",eb_script_generation,source);
}
static void automatic_eb_script(uintptr_t world) {
    if(!eb_script_enabled||eb_script_phase>=2||world!=u32(0x2738324u)||
       !readable(world,0x300)||!u32(world+0x210)||u32(world+0x210)>21||
       !named_campaign_ui("strat_ui"))return;
    /* A new campaign owns its one-shot initializer at+0x2bc. The native frame
     * executes only the scheduler tail; pushing EB's permanent background
     * script before that initializer ends starves it and prevents saving.
     * Let native initialization (including its own army placement) finish. */
    if(u32(world+0x2bc)) {
        if(!eb_script_waiting_initialization)note("EBscript waiting for native campaign initialization");
        eb_script_waiting_initialization=1;return;
    }
    uintptr_t script=find_eb_script();
    if(!script)return; /* Catalogue/UI may still be loading. */
    int queued=eb_script_queue_count(world,script),monitors=eb_script_monitor_count(script);
    if(queued<0||queued>1||monitors<0) {
        eb_script_phase=3;note("EBscript activation refused: unknown/duplicate native scheduler ownership");return;
    }
    if(queued==1) {
        eb_script_pointer=script;
        if(monitors>0) {
            eb_script_phase=2;
            note("EBscript active generation=%u script=%p scheduler_entries=1 monitors=%d enqueues=%u",eb_script_generation,(void *)script,monitors,eb_script_enqueues);
        }
        return;
    }
    if(u32(world+0x2c0))return; /* Do not cover another active native script. */
    if(eb_script_phase==1||(monitors&&!eb_script_generation)) {
        eb_script_phase=3;note("EBscript activation failed: script left scheduler or has unowned live monitors; no replay");return;
    }
    if(monitors||u32(script+0x24)!=u32(script+0x18)) {
        /* Saved-game loading detaches the old scheduler but retains this
         * catalogue-owned AST. Use its native cancellation/reset operation,
         * including child monitor cleanup, before restarting the loaded game.
         * Never reset an AST still owned by any scheduler entry above. */
        if(u32(u32(script)+0x10)!=0xb0919cu) { eb_script_phase=3;return; }
        ((void(__attribute__((thiscall)) *)(void *))0xb0919cu)((void *)script);
        if(eb_script_monitor_count(script)!=0||u32(script+0x24)!=u32(script+0x18)||eb_script_queue_count(world,script)!=0) {
            eb_script_phase=3;note("EBscript native reload reset failed; no enqueue");return;
        }
        note("EBscript native reload reset generation=%u previous_yielding_commands=%d",eb_script_generation,monitors);
    }
    /* Same native enqueue as the Show Me How callback0x869d8c. Native frame
     * execution handles yielding, monitor registration and cleanup normally. */
    ((void(__attribute__((thiscall)) *)(void *,void *,void *))0x453eb4u)((void *)world,(void *)script,NULL);
    eb_script_pointer=script;eb_script_phase=1;eb_script_enqueues++;
    note("EBscript scheduled generation=%u script=%p enqueues=%u without advisor input",eb_script_generation,(void *)script,eb_script_enqueues);
}
void __attribute__((fastcall,force_align_arg_pointer)) hooked_script_tick(void *self,void *unused) {
    (void)unused;original_script_tick(self);
    unsigned char scratch[527];void *state=(void *)(((uintptr_t)scratch+15u)&~(uintptr_t)15u);
    __asm__ __volatile__("fxsave (%0)"::"r"(state):"memory");
    observe_test_save_result();
    automatic_eb_script((uintptr_t)self);
    __asm__ __volatile__("fxrstor (%0)"::"r"(state):"memory");
}
int __attribute__((fastcall,force_align_arg_pointer)) hooked_script_load(void *self,void *unused,void *stream) {
    (void)unused;unsigned char scratch[527];void *state=(void *)(((uintptr_t)scratch+15u)&~(uintptr_t)15u);
    __asm__ __volatile__("fxsave (%0)"::"r"(state):"memory");
    reset_eb_script("campaign-load");
    __asm__ __volatile__("fxrstor (%0)"::"r"(state):"memory");
    return original_script_load(self,stream);
}
void __attribute__((fastcall,force_align_arg_pointer)) hooked_strat_destroy(void *self,void *unused) {
    (void)unused;unsigned char scratch[527];void *state=(void *)(((uintptr_t)scratch+15u)&~(uintptr_t)15u);
    __asm__ __volatile__("fxsave (%0)"::"r"(state):"memory");
    reset_eb_script("campaign-ui-destroy");
    __asm__ __volatile__("fxrstor (%0)"::"r"(state):"memory");
    original_strat_destroy(self);
}
void *install_script_hook(uintptr_t entry,const unsigned char *expected,unsigned int size,void *replacement,void **original) {
    if(size<5||size>16||memcmp((void *)entry,expected,size))return NULL;
    unsigned char *code=VirtualAlloc(NULL,size+5,MEM_COMMIT|MEM_RESERVE,PAGE_READWRITE);
    if(!code)return NULL;
    memcpy(code,expected,size);code[size]=0xe9;
    uint32_t relative=(uint32_t)(entry+size)-(uint32_t)(uintptr_t)(code+size+5);memcpy(code+size+1,&relative,4);
    DWORD protection;
    if(!VirtualProtect(code,size+5,PAGE_EXECUTE_READ,&protection)) { VirtualFree(code,0,MEM_RELEASE);return NULL; }
    FlushInstructionCache(GetCurrentProcess(),code,size+5);
    unsigned char patch[16];memset(patch,0x90,size);patch[0]=0xe9;
    relative=(uint32_t)(uintptr_t)replacement-(entry+5);memcpy(patch+1,&relative,4);
    if(!VirtualProtect((void *)entry,size,PAGE_EXECUTE_READWRITE,&protection)) { VirtualFree(code,0,MEM_RELEASE);return NULL; }
    *original=code;memcpy((void *)entry,patch,size);FlushInstructionCache(GetCurrentProcess(),(void *)entry,size);
    VirtualProtect((void *)entry,size,protection,&protection);return code;
}
int install_eb_script(void) {
    const unsigned char tick[]={0x57,0x56,0x55,0x53,0x83,0xec,0x1c};
    const unsigned char load[]={0x57,0x56,0x55,0x53,0x81,0xec,0x9c,0,0,0};
    const unsigned char destroy[]={0x55,0x83,0xec,0x10,0x8b,0xe9};
    return install_script_hook(0x4553ccu,tick,sizeof tick,hooked_script_tick,(void **)&original_script_tick)&&
           install_script_hook(0x455e18u,load,sizeof load,hooked_script_load,(void **)&original_script_load)&&
           install_script_hook(0xc35038u,destroy,sizeof destroy,hooked_strat_destroy,(void **)&original_strat_destroy);
}
