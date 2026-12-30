/* TCP localhost JSON-line IPC server, event wakeup pipe, request profiler & window dispatcher. */
#include "bridge_internal.h"

/* Game-thread time per request action (2026-12-15): request latencies seen by the harness include
 * queueing behind other requests and frames; this is the handler's own time. A summary line goes to
 * the bridge log every REQUEST_PROFILE_EVERY requests. */
#define REQUEST_PROFILE_EVERY 1000

static struct { char action[40];unsigned int count,named;double total_ms,max_ms; } request_profile[96];
static unsigned int request_profile_used,request_profile_seen;
/* Reads that never invoke the UI: the name memo is safe for them. */
static int read_only_request(const char *line) {
    static const char *reads[]={"\"encounter\"","\"ui_state\"","\"characters\"","\"armies\"","\"cities\"","\"nearby_targets\"",
        "\"assassination_targets\"","\"sabotage_targets\"","\"vision\"","\"structures\"","\"diplomacy\"","\"leader_traits\"",
        "\"peek_threats\"","\"save_status\"","\"status\"","\"disband_options\"","\"retraining_options\"","\"garrison_move_options\"",
        "\"all_city_extras\"","\"all_disband_options\"",
        "\"transport_inventory\"","\"siege_equipment\"","\"native_city_options\"","\"demolition_options\"",
        "\"construction_options\"","\"recruitment_options\"","\"infrastructure_options\"","\"city_selection_status\"","\"controller_policy\""};
    const char *key=strstr(line,"\"action\"");if(!key)return 0;
    key+=8;while(*key==' '||*key==':')key++;
    for(unsigned int i=0;i<sizeof reads/sizeof reads[0];i++)if(!strncmp(key,reads[i],strlen(reads[i])))return 1;
    return 0;
}
static void profile_request(const char *line,double ms,unsigned int named) {
    const char *key=strstr(line,"\"action\"");char action[40]="?";
    if(key) { key+=8;while(*key==' '||*key==':')key++;if(*key=='"')key++;unsigned int i=0;while(key[i]&&key[i]!='"'&&i<sizeof action-1) { action[i]=key[i];i++; }action[i]=0; }
    unsigned int slot=0;while(slot<request_profile_used&&strcmp(request_profile[slot].action,action))slot++;
    if(slot==request_profile_used) { if(request_profile_used>=96)return;strcpy(request_profile[slot].action,action);request_profile_used++; }
    request_profile[slot].count++;request_profile[slot].named+=named;request_profile[slot].total_ms+=ms;if(ms>request_profile[slot].max_ms)request_profile[slot].max_ms=ms;
    if(++request_profile_seen%REQUEST_PROFILE_EVERY)return;
    static char text[16384];size_t n=0;
    for(unsigned int i=0;i<request_profile_used&&n<sizeof text-128;i++)
        n+=snprintf(text+n,sizeof text-n,"%s %s:%u/%.1f/%.1f/%u",i?",":"",request_profile[i].action,request_profile[i].count,request_profile[i].total_ms,request_profile[i].max_ms,request_profile[i].named);
    note("request profile (action:count/total ms/max ms/name lookups) %s",text);
    note("named_campaign_ui %u calls %.0f ms; outside requests %u",named_ui_calls,section_ms[5],outside_calls);
    for(unsigned int i=0;i<16&&outside_callers[i].caller;i++)note("  outside caller %p name %s count %u (bridge base %p)",(void *)outside_callers[i].caller,outside_callers[i].name,outside_callers[i].count,(void *)GetModuleHandleA("eb_battle_ai.dll"));
}
LRESULT __attribute__((stdcall,force_align_arg_pointer)) campaign_window_proc(HWND window,UINT message,WPARAM wparam,LPARAM lparam) {
    if(message!=campaign_message || !campaign_message)return CallWindowProcA(original_campaign_window_proc,window,message,wparam,lparam);
    unsigned char scratch[512+15];void *state=(void *)(((uintptr_t)scratch+15u)&~(uintptr_t)15u);
    __asm__ __volatile__("fxsave (%0)"::"r"(state):"memory");
    char *line;int count=0;
    model_animation_speed_up();
    LARGE_INTEGER frequency,before,after;QueryPerformanceFrequency(&frequency);
    region_cache_count=0;region_cache_next=0;
    while(count++<16 && (line=pop(&campaign_incoming))!=NULL) {
        int ro=read_only_request(line);
        if(!ro) { region_cache_count=0;region_cache_next=0; }
        region_cache_active=1;
        named_memo_count=0;named_memo_active=ro;unsigned int named_before=named_ui_calls;
        in_campaign_request++;QueryPerformanceCounter(&before);campaign_request(line);QueryPerformanceCounter(&after);in_campaign_request--;
        region_cache_active=0;named_memo_active=0;
        if(!ro) { region_cache_count=0;region_cache_next=0; }
        profile_request(line,(double)(after.QuadPart-before.QuadPart)*1000.0/(double)frequency.QuadPart,named_ui_calls-named_before);free(line);
    }
    EnterCriticalSection(&campaign_incoming.lock);int remaining=campaign_incoming.count!=0;LeaveCriticalSection(&campaign_incoming.lock);
    if(remaining)PostMessageA(window,campaign_message,0,0);
    __asm__ __volatile__("fxrstor (%0)"::"r"(state):"memory");
    return 0;
}
static BOOL CALLBACK find_campaign_window(HWND window,LPARAM unused) {
    (void)unused;DWORD pid=0;DWORD thread=GetWindowThreadProcessId(window,&pid);char title[128];
    if(pid!=GetCurrentProcessId())return TRUE;
    GetWindowTextA(window,title,sizeof title);
    WNDPROC previous=(WNDPROC)GetWindowLongPtrA(window,GWLP_WNDPROC);
    LONG_PTR instance=GetWindowLongPtrA(window,GWLP_HINSTANCE);
    note("owned campaign window candidate=%p title=%.120s window_thread=%u faction_thread=%u instance=%p previous=%p",window,title,(unsigned int)thread,(unsigned int)campaign_thread,(void *)instance,previous);
    if(strcmp(title,"Rome: Total War - Alexander")||(campaign_thread&&thread!=campaign_thread)||(HINSTANCE)instance!=GetModuleHandleA(NULL)||!previous)return TRUE;
    /* GWLP_WNDPROC may be an opaque CallWindowProc handle, not an image RVA.
     * Ownership is the exact game window/process/thread/instance above.
     * https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-callwindowproca */
    original_campaign_window_proc=previous;
    WNDPROC replaced=(WNDPROC)SetWindowLongPtrA(window,GWLP_WNDPROC,(LONG_PTR)campaign_window_proc);
    if(replaced!=previous) {
        if((WNDPROC)GetWindowLongPtrA(window,GWLP_WNDPROC)==campaign_window_proc)SetWindowLongPtrA(window,GWLP_WNDPROC,(LONG_PTR)replaced);
        original_campaign_window_proc=NULL;return TRUE;
    }
    campaign_window=window;
    campaign_thread=thread;
    note("campaign event dispatcher installed window=%p thread=%u original=%p",window,(unsigned int)thread,previous);
    return FALSE;
}
static int campaign_dispatch_ready(void) {
    if((hotseat_target<0&&!campaign_all_npc&&!campaign_autoresolve_all&&!player_reject_family&&!custom_battle_autostart)||(!campaign_thread&&!campaign_autoresolve_all&&!player_reject_family&&!custom_battle_autostart))return 0;
    if(campaign_window && IsWindow(campaign_window))return (WNDPROC)GetWindowLongPtrA(campaign_window,GWLP_WNDPROC)==campaign_window_proc;
    campaign_window=NULL;
    if(!campaign_message)campaign_message=RegisterWindowMessageA("EB_AI_PRIVATE_CAMPAIGN_COMMAND_V1");
    if(!campaign_message)return 0;
    EnumWindows(find_campaign_window,0);
    return campaign_window!=NULL;
}
static int write_all(SOCKET socket,const char *line) {
    size_t size=strlen(line),done=0;
    while(done<size) { int n=send(socket,line+done,(int)(size-done),0);if(n<=0)return 0;done+=(size_t)n; }
    return 1;
}
static void queue_orders(const char *line) {
    mj_obj o;if(!mj_parse_flat(line,&o))return;
    const char *type=mj_str(&o,"type");
    if(type&&!strcmp(type,"campaign_request")) {
        if(campaign_dispatch_ready()&&push(&campaign_incoming,line))PostMessageA(campaign_window,campaign_message,0,0);
        else send_line("{\"type\":\"campaign_api_unavailable\",\"reason\":\"no exact owned campaign window dispatcher\"}\n");
        return;
    }
    if(type&&(!strcmp(type,"control")||!strcmp(type,"observe")||!strcmp(type,"inspect"))) {
        if(!push(&incoming,line)) { note("incoming queue full (count=%u, type=%s); release requested",incoming.count,type);InterlockedExchange(&release_pending,1); }
        return;
    }
    const char *array=strstr(line,"\"orders\"");if(!array)return;
    array=strchr(array,'[');if(!array)return;array++;
    for(int n=0;n<512;n++) {
        array=mj_ws(array);if(*array==']')break;if(*array==',') { array++;continue; }if(*array!='{')break;
        const char *end=mj_skip(array);size_t size=(size_t)(end-array);
        if(size==0||size>4096)break;
        char copy[4097];memcpy(copy,array,size);copy[size]=0;
        if(!push(&incoming,copy)) { note("incoming queue full (count=%u, order=%d); release requested",incoming.count,n);InterlockedExchange(&release_pending,1);break; }array=end;
    }
}
static int initialize_network_wakeup(void) {
    SOCKET reader=socket(AF_INET,SOCK_DGRAM,IPPROTO_UDP),writer=INVALID_SOCKET;
    if(reader==INVALID_SOCKET)return 0;
    struct sockaddr_in address;memset(&address,0,sizeof address);address.sin_family=AF_INET;address.sin_addr.s_addr=htonl(INADDR_LOOPBACK);
    int length=sizeof address;u_long nonblocking=1;
    if(bind(reader,(struct sockaddr *)&address,sizeof address)||getsockname(reader,(struct sockaddr *)&address,&length)||ioctlsocket(reader,FIONBIO,&nonblocking))goto failed;
    writer=socket(AF_INET,SOCK_DGRAM,IPPROTO_UDP);
    if(writer==INVALID_SOCKET||ioctlsocket(writer,FIONBIO,&nonblocking)||connect(writer,(struct sockaddr *)&address,sizeof address))goto failed;
    network_wake_reader=reader;network_wake_writer=writer;return 1;
failed:
    if(writer!=INVALID_SOCKET)closesocket(writer);
    closesocket(reader);return 0;
}
DWORD WINAPI network_thread(void *unused) {
    (void)unused;WSADATA data;if(WSAStartup(MAKEWORD(2,2),&data))return 0;
    char *buffer=(char *)malloc(MAX_LINE);if(!buffer)return 0;
    note("native IPC event wakeup=%d",initialize_network_wakeup());
    for(;;) {
        SOCKET socket=WSASocketA(AF_INET,SOCK_STREAM,IPPROTO_TCP,NULL,0,0);
        if(socket==INVALID_SOCKET) { Sleep(1000);continue; }
        struct sockaddr_in address;memset(&address,0,sizeof address);address.sin_family=AF_INET;address.sin_port=htons((u_short)port);address.sin_addr.s_addr=htonl(INADDR_LOOPBACK);
        DWORD timeout=1000;setsockopt(socket,SOL_SOCKET,SO_SNDTIMEO,(char *)&timeout,sizeof timeout);
        /* Replies are written one line at a time; with Nagle a reply written right behind another waited for
         * the peer's delayed ACK (~40 ms on loopback; 2026-12-15: a disband quote sent with an armies read came
         * back after 46 ms instead of 5). The Python side already sets TCP_NODELAY (asyncio). */
        BOOL no_delay=TRUE;setsockopt(socket,IPPROTO_TCP,TCP_NODELAY,(char *)&no_delay,sizeof no_delay);
        if(connect(socket,(struct sockaddr *)&address,sizeof address)) { closesocket(socket);Sleep(1000);continue; }
        char hello[2048];snprintf(hello,sizeof hello,"{\"type\":\"hello\",\"version\":1,\"game\":\"eb-alexander\",\"withdrawal_supported\":true,\"building_attack_supported\":true,\"campaign_turn_ready_supported\":true,\"campaign_status_supported\":true,\"private_bootstrap_supported\":true,\"campaign_vision_supported\":true,\"campaign_infrastructure_supported\":true,\"campaign_tax_supported\":true,\"campaign_garrison_supported\":true,\"campaign_diplomacy_supported\":true,\"campaign_disband_supported\":true,\"campaign_join_supported\":true,\"campaign_spy_supported\":%s,\"campaign_assassination_supported\":%s,\"campaign_sabotage_supported\":%s,\"campaign_naval_movement_supported\":true,\"campaign_army_transport_supported\":true,\"campaign_bribery_supported\":true,\"campaign_leader_traits_supported\":true,\"campaign_heir_supported\":true,\"ipc_wakeup_supported\":%s,\"campaign_model_diplomacy_supported\":%s,\"campaign_mandatory_reports_supported\":true,\"campaign_model_controller_hold_supported\":%s,\"campaign_model_city_policy_supported\":true,\"campaign_demolition_supported\":true,\"city_garrison_inventory_supported\":true,\"campaign_city_economy_supported\":true,\"campaign_native_city_options_supported\":true,\"campaign_native_tax_supported\":true,\"campaign_native_disband_supported\":true,\"campaign_native_siege_maintain_supported\":true,\"campaign_peek_supported\":true,\"campaign_peek_threats_supported\":true,\"campaign_model_animation_speed_up\":true,\"campaign_animation_speed_up_toggle\":true,\"campaign_close_exchange_panel\":true,\"campaign_native_garrison_move\":true,\"campaign_native_loot_occupy\":true,\"campaign_siege_equipment\":true,\"campaign_batch_options_supported\":true,\"campaign_encounter_roots_supported\":true,\"campaign_all_city_extras_v2\":true,\"spectator\":%s}\n",spy_result_hook_ready?"true":"false",campaign_all_npc?"true":"false",campaign_all_npc?"true":"false",network_wake_reader!=INVALID_SOCKET?"true":"false",campaign_all_npc&&test_human_end_limit?"true":"false",model_controller_hold_ready?"true":"false",spectator?"true":"false");
        if(!write_all(socket,hello)) { closesocket(socket);continue; }
        clear_queue(&incoming);clear_queue(&outgoing);InterlockedExchange(&connected,1);InterlockedExchange(&resync_pending,1);size_t used=0;
        uint64_t status_at=0;
        for(;;) {
            char *line;
            int ok=1;while((line=pop(&outgoing))!=NULL) { ok=write_all(socket,line);free(line);if(!ok)break; }
            if(!ok)break;
            /* Scalar read-only status remains available while a result modal
             * pauses battle ticks. No unit lists or engine calls off-thread. */
            model_animation_speed_up();
            if(GetTickCount64()-status_at>=1000) {
                status_at=GetTickCount64();uintptr_t b=u32(AI_BATTLE_PTR);
                if(b==AI_BATTLE_OBJECT && readable(b,AI_SIDE_COUNT+4)) {
                    char status[384];snprintf(status,sizeof status,"{\"type\":\"battle_status\",\"stage\":%u,\"t\":%.3f,\"win_type_raw\":%u,\"result_raw\":%u,\"side_result_raw\":[%u,%u]}\n",u32(b+4),isfinite(f32(b+0x5c))?f32(b+0x5c):0.,u32(b+0x10),u32(b+0x14),u32(b+AI_SIDE_BASE+0x24),u32(b+AI_SIDE_BASE+AI_SIDE_STRIDE+0x24));
                    if(!write_all(socket,status))break;
                }
                if(campaign_autoresolve_all||campaign_all_npc||hotseat_target>=0||player_reject_family) {
                    uintptr_t c=u32(u32(0x27381f0u)),f=u32(c+0x22c);unsigned int id=u32(f+0xa0),turn=u32(c+0x24c),serial=campaign_event_serial;
                    if(readable(c,0x300)&&readable(f,0x50c)&&id<21&&u32(c+0x210)>0&&u32(c+0x210)<=21&&u32(c+0x1bc+id*4)==f&&u32(f+0xb8)<=1) {
                        char status[512];int n=snprintf(status,sizeof status,"{\"type\":\"campaign_state\",\"faction\":%u,\"turn\":%u,\"serial\":%u,\"managed\":%s,\"human_faction\":%d,\"player_controlled\":%s,\"autoresolve_all\":%s,\"test_human_ends\":%d,\"test_human_end_limit\":%d,\"reject_player_family\":%s}\n",id,turn,serial,
                            hotseat_taken&&!hotseat_complete&&(int)id==hotseat_target?"true":"false",hotseat_human,u32(f+0xb8)?"true":"false",campaign_autoresolve_all?"true":"false",test_human_ends,test_human_end_limit,player_reject_family?"true":"false");
                        if(n<=0||n>=(int)sizeof status)break;
                        if(serial==campaign_event_serial&&f==u32(c+0x22c)&&turn==u32(c+0x24c)&&!write_all(socket,status))break;
                    }
                }
            }
            fd_set readers;FD_ZERO(&readers);FD_SET(socket,&readers);
            if(network_wake_reader!=INVALID_SOCKET)FD_SET(network_wake_reader,&readers);
            DWORD wait_ms=20;
            if(network_wake_reader!=INVALID_SOCKET) {
                uint64_t now=GetTickCount64(),next_status=status_at+1000;
                wait_ms=next_status>now?(DWORD)(next_status-now):0;
                if(InterlockedCompareExchange(&in_battle,0,0)&&!InterlockedCompareExchange(&paused,0,0)) {
                    uint64_t pause_at=(uint64_t)InterlockedCompareExchange64(&last_tick,0,0)+2001;
                    DWORD until_pause=pause_at>now?(DWORD)(pause_at-now):0;
                    if(until_pause<wait_ms)wait_ms=until_pause;
                }
            }
            struct timeval wait={(long)(wait_ms/1000),(long)(wait_ms%1000)*1000};
            int ready=select(0,&readers,NULL,NULL,&wait);if(ready<0)break;
            if(ready>0&&network_wake_reader!=INVALID_SOCKET&&FD_ISSET(network_wake_reader,&readers)) {
                char signals[64];for(unsigned int i=0;i<64;i++)if(recv(network_wake_reader,signals,sizeof signals,0)<=0)break;
            }
            if(ready>0&&FD_ISSET(socket,&readers)) {
                int count=recv(socket,buffer+used,(int)(MAX_LINE-used-1),0);if(count<=0)break;used+=(size_t)count;buffer[used]=0;
                char *start=buffer,*end;
                while((end=strchr(start,'\n'))!=NULL) { *end=0;queue_orders(start);start=end+1; }
                used-=start-buffer;memmove(buffer,start,used);if(used>=MAX_LINE-1)break;
            }
            if(InterlockedCompareExchange(&in_battle,0,0) && GetTickCount64()-(uint64_t)InterlockedCompareExchange64(&last_tick,0,0)>2000 && !InterlockedCompareExchange(&paused,1,0))send_line("{\"type\":\"pause\"}\n");
        }
        InterlockedExchange(&connected,0);InterlockedExchange(&release_pending,1);closesocket(socket);clear_queue(&incoming);clear_queue(&campaign_incoming);clear_queue(&outgoing);Sleep(250);
    }
    return 0;
}
