/* Exercise the actual production hook with every legacy x86 stack alignment.
 * This harmless process contains no game; it hooks its own matching stubs. */
#include "bridge_internal.h"
static unsigned int calls;
volatile unsigned int failures,end_calls,faction_calls,window_calls;
volatile unsigned int script_calls,load_calls,destroy_calls;
volatile unsigned int faction_mxcsr;
uintptr_t abi_unit_controller,abi_faction_pointer;
static void __attribute__((thiscall)) fake_original(void *self,unsigned char flag) {
    if(self!=NULL || flag!=42)failures++;
    calls++;
}
static void call_at_alignment(unsigned int offset) {
    __asm__ __volatile__(
        "movl %%esp,%%esi\n\t"
        "andl $-16,%%esp\n\t"
        "subl %0,%%esp\n\t"
        "pushl $42\n\t"
        "xorl %%ecx,%%ecx\n\t"
        "xorl %%edx,%%edx\n\t"
        "call *%1\n\t"
        "movl %%esi,%%esp\n\t"
        ::"r"(offset),"r"(hooked_tick):"eax","ecx","edx","esi","memory","cc");
}
static void __attribute__((naked,used)) end_stub(void) {
    __asm__ __volatile__(
        "pushl %edi\n\tpushl %esi\n\tpushl %ebp\n\tpushl %ebx\n\tsubl $0x2c,%esp\n\t"
        "cmpl $42,0x40(%esp)\n\tjne 1f\n\tcmpl $0x16b3104,%ecx\n\tjne 1f\n\t"
        "movl _abi_unit_controller,%edx\n\tcmpl $1,(%edx)\n\tjne 1f\n\t"
        "incl _end_calls\n\tmovl $0x13579bdf,%eax\n\tjmp 2f\n\t"
        "1: incl _failures\n\tmovl $0xbad,%eax\n\t"
        "2: addl $0x2c,%esp\n\tpopl %ebx\n\tpopl %ebp\n\tpopl %esi\n\tpopl %edi\n\tret $4\n\t");
}
static unsigned int end_at_alignment(unsigned int offset) {
    unsigned int result;
    __asm__ __volatile__(
        "movl %%esp,%%esi\n\tandl $-16,%%esp\n\tsubl %1,%%esp\n\tpushl $42\n\t"
        "movl $0x16b3104,%%ecx\n\txorl %%edx,%%edx\n\tcall *%2\n\tmovl %%esi,%%esp\n\t"
        :"=a"(result):"r"(offset),"r"(end_stub):"ecx","edx","esi","memory","cc");
    return result;
}
static void __attribute__((naked,used)) faction_stub(void) {
    __asm__ __volatile__(
        "pushl %esi\n\tpushl %ebx\n\tsubl $8,%esp\n\t"
        "cmpl _abi_faction_pointer,%ecx\n\tjne 1f\n\tincl _faction_calls\n\tjmp 2f\n\t"
        "1: incl _failures\n\t"
        "2: ldmxcsr _faction_mxcsr\n\taddl $8,%esp\n\tpopl %ebx\n\tpopl %esi\n\tret\n\t");
}
static void faction_at_alignment(unsigned int offset) {
    __asm__ __volatile__(
        "movl %%esp,%%esi\n\tandl $-16,%%esp\n\tsubl %0,%%esp\n\t"
        "movl _abi_faction_pointer,%%ecx\n\txorl %%edx,%%edx\n\tcall *%1\n\tmovl %%esi,%%esp\n\t"
        ::"r"(offset),"r"(faction_stub):"eax","ecx","edx","esi","memory","cc");
}
static unsigned int window_at_alignment(unsigned int offset) {
    unsigned int result;
    __asm__ __volatile__(
        "movl %%esp,%%esi\n\tandl $-16,%%esp\n\tsubl %1,%%esp\n\t"
        "pushl $0\n\tpushl $0\n\tpushl $0xc001\n\tpushl $0\n\tcall *%2\n\tmovl %%esi,%%esp\n\t"
        :"=a"(result):"r"(offset),"r"(campaign_window_proc):"ecx","edx","esi","memory","cc");
    return result;
}
static void __attribute__((naked,used)) script_stub(void) {
    __asm__ __volatile__(
        "pushl %edi\n\tpushl %esi\n\tpushl %ebp\n\tpushl %ebx\n\tsubl $0x1c,%esp\n\t"
        "cmpl _abi_faction_pointer,%ecx\n\tje 1f\n\tincl _failures\n\t"
        "1: incl _script_calls\n\taddl $0x1c,%esp\n\tpopl %ebx\n\tpopl %ebp\n\tpopl %esi\n\tpopl %edi\n\tret\n\t");
}
static void __attribute__((naked,used)) load_stub(void) {
    __asm__ __volatile__(
        "pushl %edi\n\tpushl %esi\n\tpushl %ebp\n\tpushl %ebx\n\tsubl $0x9c,%esp\n\t"
        "cmpl _abi_faction_pointer,%ecx\n\tjne 1f\n\tcmpl $43,0xb0(%esp)\n\tje 2f\n\t"
        "1: incl _failures\n\t2: incl _load_calls\n\tmovl $0x12345678,%eax\n\t"
        "addl $0x9c,%esp\n\tpopl %ebx\n\tpopl %ebp\n\tpopl %esi\n\tpopl %edi\n\tret $4\n\t");
}
static void __attribute__((naked,used)) destroy_stub(void) {
    __asm__ __volatile__(
        "pushl %ebp\n\tsubl $0x10,%esp\n\t.byte 0x8b,0xe9\n\t"
        "cmpl _abi_faction_pointer,%ecx\n\tje 1f\n\tincl _failures\n\t"
        "1: incl _destroy_calls\n\taddl $0x10,%esp\n\tpopl %ebp\n\tret\n\t");
}
static unsigned int script_at_alignment(unsigned int offset,void *target,unsigned int argument) {
    unsigned int result;
    __asm__ __volatile__(
        "movl %%esp,%%esi\n\tandl $-16,%%esp\n\tsubl %1,%%esp\n\t"
        "testl %3,%3\n\tjz 1f\n\tpushl %3\n\t"
        "1: movl _abi_faction_pointer,%%ecx\n\txorl %%edx,%%edx\n\tcall *%2\n\tmovl %%esi,%%esp\n\t"
        :"=a"(result):"r"(offset),"r"(target),"r"(argument):"ecx","edx","esi","memory","cc");
    return result;
}
int main(void) {
    unsigned char before[512+15],after[512+15];
    void *a=(void *)(((uintptr_t)before+15u)&~(uintptr_t)15u);
    void *b=(void *)(((uintptr_t)after+15u)&~(uintptr_t)15u);
    original_tick=fake_original;
    initialize_queue(&incoming);initialize_queue(&outgoing);initialize_queue(&campaign_incoming);
    for(unsigned int offset=0;offset<16;offset+=4) {
        __asm__ __volatile__("fxsave (%0)"::"r"(a):"memory");
        call_at_alignment(offset);
        __asm__ __volatile__("fxsave (%0)"::"r"(b):"memory");
        if(memcmp(a,b,2) || memcmp((char *)a+24,(char *)b+24,4))failures++;
    }
    unsigned char *fake_unit=(unsigned char *)calloc(1,0x800);
    if(!fake_unit)return 2;
    abi_unit_controller=(uintptr_t)(fake_unit+AI_UNIT_CONTROLLER);
    if(!install_battle_end_hook((uintptr_t)end_stub))return 3;
    for(unsigned int offset=0;offset<16;offset+=4) {
        *(uint32_t *)(fake_unit+AI_UNIT_CONTROLLER)=2;
        *(uint32_t *)(fake_unit+AI_UNIT_ID)=123;
        *(uint32_t *)(fake_unit+AI_UNIT_ALLIANCE)=1;
        nunits=1;scan_generation=1;wanted_sides=2;
        units[0]=(unit_ref){.pointer=(uintptr_t)fake_unit,.identity=123,.side=1,.id=7,.original=1,.saved=1,.seen=1};
        __asm__ __volatile__("fxsave (%0)"::"r"(a):"memory");
        if(end_at_alignment(offset)!=0x13579bdf)failures++;
        __asm__ __volatile__("fxsave (%0)"::"r"(b):"memory");
        if(memcmp(a,b,2) || memcmp((char *)a+24,(char *)b+24,4))failures++;
    }
    abi_faction_pointer=(uintptr_t)calloc(1,0x600);
    if(!abi_faction_pointer)return 4;
    if(!install_faction_start_hook((uintptr_t)faction_stub))return 5;
    hotseat_target=1;log_file=tmpfile();
    for(unsigned int offset=0;offset<16;offset+=4) {
        __asm__ __volatile__("fxsave (%0)"::"r"(a):"memory");
        faction_mxcsr=(*(uint32_t *)((char *)a+24)&~0x6000u)|0x2000u;
        faction_at_alignment(offset);
        __asm__ __volatile__("fxsave (%0)"::"r"(b):"memory");
        if(memcmp(a,b,2) || *(uint32_t *)((char *)b+24)!=faction_mxcsr)failures++;
        __asm__ __volatile__("fxrstor (%0)"::"r"(a):"memory");
    }
    if(log_file)fclose(log_file);
    log_file=NULL;campaign_message=0xc001;
    for(unsigned int offset=0;offset<16;offset+=4) {
        __asm__ __volatile__("fxsave (%0)"::"r"(a):"memory");
        if(window_at_alignment(offset)!=0)failures++;
        __asm__ __volatile__("fxsave (%0)"::"r"(b):"memory");
        if(memcmp(a,b,2) || memcmp((char *)a+24,(char *)b+24,4))failures++;
        window_calls++;
    }
    const unsigned char script_prefix[]={0x57,0x56,0x55,0x53,0x83,0xec,0x1c};
    const unsigned char load_prefix[]={0x57,0x56,0x55,0x53,0x81,0xec,0x9c,0,0,0};
    const unsigned char destroy_prefix[]={0x55,0x83,0xec,0x10,0x8b,0xe9};
    if(!install_script_hook((uintptr_t)script_stub,script_prefix,sizeof script_prefix,hooked_script_tick,(void **)&original_script_tick)||
       !install_script_hook((uintptr_t)load_stub,load_prefix,sizeof load_prefix,hooked_script_load,(void **)&original_script_load)||
       !install_script_hook((uintptr_t)destroy_stub,destroy_prefix,sizeof destroy_prefix,hooked_strat_destroy,(void **)&original_strat_destroy))return 6;
    for(unsigned int offset=0;offset<16;offset+=4) {
        __asm__ __volatile__("fxsave (%0)"::"r"(a):"memory");
        script_at_alignment(offset,script_stub,0);
        if(script_at_alignment(offset,load_stub,43)!=0x12345678)failures++;
        script_at_alignment(offset,destroy_stub,0);
        __asm__ __volatile__("fxsave (%0)"::"r"(b):"memory");
        if(memcmp(a,b,2)||memcmp((char *)a+24,(char *)b+24,4))failures++;
    }
    printf("{\"legacy_stack_alignments\":4,\"tick_calls\":%u,\"battle_end_calls\":%u,\"faction_start_calls\":%u,\"window_calls\":%u,\"script_calls\":%u,\"load_calls\":%u,\"destroy_calls\":%u,\"failures\":%u}\n",calls,end_calls,faction_calls,window_calls,script_calls,load_calls,destroy_calls,failures);
    return calls!=4 || end_calls!=4 || faction_calls!=4 || window_calls!=4 || script_calls!=4 || load_calls!=4 || destroy_calls!=4 || failures!=0;
}
