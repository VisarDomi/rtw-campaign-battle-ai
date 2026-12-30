/* Campaign native action dispatcher: moves, recruitment, construction, diplomacy, agents & saves. */
#include "bridge_internal.h"

void campaign_request(const char *line) {
    last_ipc_activity=GetTickCount64();
    mj_obj object;
    if(!mj_parse_flat(line,&object)) {
        /* An unreadable request (e.g. a string over minijson's 127 characters) used to get no reply, and the
         * harness waited out its timeout (2026-12-15). Answer it as refused, nothing invoked. */
        const char *at=strstr(line,"\"request\": \"");if(!at)at=strstr(line,"\"request\":\"");
        if(at) {
            at=strchr(at+10,'"');char id[33]={0};
            if(at&&strlen(at+1)>=32) {
                memcpy(id,at+1,32);int hex=1;for(int i=0;i<32;i++)if(!((id[i]>='0'&&id[i]<='9')||(id[i]>='a'&&id[i]<='f')))hex=0;
                if(hex) { char reply[256];snprintf(reply,sizeof reply,"{\"type\":\"campaign_reply\",\"request\":\"%s\",\"ok\":false,\"invoked\":false,\"reason\":\"request unreadable by the bridge (a string over 511 characters or over 32 fields); nothing invoked\"}\n",id);send_line(reply); }
            }
        }
        return;
    }
    const char *request=mj_str(&object,"request"),*action=mj_str(&object,"action");
    if(!request||strlen(request)!=32)return;
    for(int i=0;i<32;i++)if(!((request[i]>='0'&&request[i]<='9')||(request[i]>='a'&&request[i]<='f')))return;
    for(campaign_receipt *old=campaign_receipts;old;old=old->next)if(!strcmp(old->request,request)) { send_line(old->reply);return; }
    if(action&&!strcmp(action,"start_custom_battle")) {
        /* Same path as the custom battle Load page's Start (0xcef470):
         * deserialize the .cbt into the setup at 0x275af80 (0x620bec),
         * validate (0x625544 == 5, as WinMain checks) and raise the start
         * request (0xd3a1e0) that the frontend update runs when settled. */
        const char *name=mj_str(&object,"name"),*hash=mj_str(&object,"sha256");int allowed=1,opened=0,status=-1;unsigned char expected[32];
        size_t length=name?strlen(name):0;uintptr_t menu=0x275ce80u;
        if(!custom_battle_autostart||custom_battle_invoked||length<8||length>96||strncmp(name,"AI_",3)||strcmp(name+length-4,".cbt")||!hash||strlen(hash)!=64||
           u32(menu+0x24)||u32(menu+0x28)||u8(menu+0x2c)||(u32(0x27381f0u)&&u32(u32(0x27381f0u))))allowed=0;
        for(size_t i=0;allowed&&i<length-4;i++)if(!((name[i]>='a'&&name[i]<='z')||(name[i]>='A'&&name[i]<='Z')||(name[i]>='0'&&name[i]<='9')||name[i]=='_'||name[i]=='-'))allowed=0;
        for(int i=0;allowed&&i<32;i++) {
            unsigned int value=0;
            for(int j=0;j<2;j++) { unsigned char c=(unsigned char)hash[2*i+j];int n=c>='0'&&c<='9'?c-'0':c>='a'&&c<='f'?c-'a'+10:c>='A'&&c<='F'?c-'A'+10:-1;if(n<0) { allowed=0;break; }value=(value<<4)|(unsigned int)n; }
            expected[i]=(unsigned char)value;
        }
        char path[MAX_PATH]={0};
        if(allowed) {
            if(!GetModuleFileNameA(NULL,path,sizeof path))allowed=0;
            char *end=strrchr(path,'\\');
            if(!end||strlen(path)+length+16>=sizeof path)allowed=0;
            if(allowed) { snprintf(end+1,sizeof path-(size_t)(end+1-path),"EB\\custom\\%s",name);allowed=file_hash_matches(path,expected); }
        }
        if(allowed) {
            custom_battle_invoked=1;uint32_t unicode=0;unsigned char stream[0x40] __attribute__((aligned(16)))={0};
            ((void(__attribute__((thiscall)) *)(void *,const char *))0xec99b0u)(&unicode,path);
            ((void *(__attribute__((thiscall)) *)(void *,void *,int))0xed42f0u)(stream,&unicode,0);
            uintptr_t table=u32((uintptr_t)stream);
            if(readable(table+0xc,4)&&u32(table+0xc)>=0x401000u&&u32(table+0xc)<0xfaf000u)
                opened=((char(__attribute__((thiscall)) *)(void *))u32(table+0xc))(stream)!=0;
            if(opened)((void(__attribute__((cdecl)) *)(void *,void *))0x620becu)(stream,(void *)0x275af80u);
            ((void(__attribute__((thiscall)) *)(void *))0xed4330u)(stream);
            ((void(__attribute__((thiscall)) *)(void *))0xecb430u)(&unicode);
            if(opened)status=((int(__attribute__((thiscall)) *)(void *))0x625544u)((void *)0x275af80u);
            if(status==5)((void(__attribute__((cdecl)) *)(void))0xd3a1e0u)();
        }
        char reply[320];snprintf(reply,sizeof reply,"{\"type\":\"campaign_reply\",\"request\":\"%s\",\"action\":\"start_custom_battle\",\"ok\":%s,\"invoked\":%s,\"opened\":%s,\"setup_status\":%d,\"reason\":\"%s\"}\n",
            request,allowed&&status==5?"true":"false",allowed&&status==5?"true":"false",opened?"true":"false",status,
            !allowed?"refused: exact private AI_*.cbt with SHA256, settled frontend and no campaign required":status==5?"native custom battle start requested; verify battle start":"setup did not validate; no start");
        note("custom battle %s path=%s",reply,path);send_line(reply);return;
    }
    if(action&&!strcmp(action,"battle_speed")) {
        /* The battle HUD's play / ffwd / ultra_ffwd buttons call 0xb219b0 on
         * the battle-time object (*0x2738334) with level 1, 2 or 3: 1x, 2x, 6x
         * game speed (0x5fe8fc). Campaign battles may run fast-forwarded. */
        int level=(int)mj_num(&object,"level",-1);unsigned int stage=u32(AI_BATTLE_OBJECT+4);
        uintptr_t clock=u32(0x2738334u);int invoked=0;
        if(campaign_fight_battles&&level>=1&&level<=3&&stage>=3&&stage<=5&&readable(clock,4)) {
            invoked=1;((void(__attribute__((thiscall)) *)(void *,unsigned int))0xb219b0u)((void *)clock,(unsigned int)level);
        }
        char reply[256];snprintf(reply,sizeof reply,"{\"type\":\"campaign_reply\",\"request\":\"%s\",\"action\":\"battle_speed\",\"ok\":%s,\"invoked\":%s,\"level\":%d,\"stage\":%u}\n",
            request,invoked?"true":"false",invoked?"true":"false",level,stage);
        note("battle speed %s",reply);send_line(reply);return;
    }
    if(action&&!strcmp(action,"post_battle_return")) {
        /* A fought campaign battle ends on the battle map's results scroll
         * (the same post_battle_scroll class as autoresolve): its stock Return
         * (0xc9ad4c, as post_battle_confirm) goes back to the campaign map. */
        uintptr_t root=campaign_fight_battles?ready_postbattle_result():0;int invoked=0;
        if(root) {
            invoked=1;delay_continue_invoked=0;end_deployment_invoked=0;end_battle_prompt_invoked=0;
            ((void(__attribute__((thiscall)) *)(void *,void *,int))0xc9ad4cu)((void *)root,(void *)u32(root+0x68),1);
        }
        char reply[256];snprintf(reply,sizeof reply,"{\"type\":\"campaign_reply\",\"request\":\"%s\",\"action\":\"post_battle_return\",\"ok\":%s,\"invoked\":%s,\"stage\":%u}\n",
            request,invoked?"true":"false",invoked?"true":"false",u32(AI_BATTLE_OBJECT+4));
        note("post battle return %s",reply);send_line(reply);return;
    }
    if(action&&!strcmp(action,"continue_delay")) {
        /* Battle Delay phase (stage 2, loading complete): the continue button
         * of battle_delay_scroll (+0x2e4, vtable 0x2a0e680); its +0xcc action
         * 0xba7e44 queues "phase 1 complete" and the game moves to stage 3. */
        unsigned int stage=u32(AI_BATTLE_OBJECT+4);
        int already=delay_continue_invoked;
        uintptr_t scroll=(custom_battle_autostart||campaign_fight_battles)&&!delay_continue_invoked&&stage==2?named_campaign_ui("battle_delay_scroll"):0;
        uintptr_t button=scroll&&readable(scroll+0x2e4,4)&&u32(scroll)==0x2a0e9c0u?u32(scroll+0x2e4):0;int invoked=0;
        if(button&&readable(button,4)&&u32(button)==0x2a0e680u&&u32(0x2a0e680u+0xcc)==0xba7e44u) {
            delay_continue_invoked=1;invoked=1;((void(__attribute__((thiscall)) *)(void *))0xba7e44u)((void *)button);
        }
        char reply[256];snprintf(reply,sizeof reply,"{\"type\":\"campaign_reply\",\"request\":\"%s\",\"action\":\"continue_delay\",\"ok\":%s,\"invoked\":%s,\"stage\":%u,\"scroll\":%s,\"button\":%s,\"already_invoked\":%s}\n",
            request,invoked?"true":"false",invoked?"true":"false",stage,scroll?"true":"false",button?"true":"false",already?"true":"false");
        note("continue delay %s",reply);send_line(reply);return;
    }
    if(action&&!strcmp(action,"end_deployment")) {
        /* The deployment HUD's end_deployment button (vtable 0x2a15200);
         * its +0xcc action 0xbace94 ends deployment and hides the button. */
        int already=end_deployment_invoked;
        uintptr_t widget=(custom_battle_autostart||campaign_fight_battles)&&!end_deployment_invoked?named_campaign_ui("end_deployment"):0;int invoked=0;
        if(widget&&readable(widget,4)&&u32(widget)==0x2a15200u&&u32(0x2a15200u+0xcc)==0xbace94u) {
            end_deployment_invoked=1;invoked=1;((void(__attribute__((thiscall)) *)(void *))0xbace94u)((void *)widget);
        }
        char reply[256];snprintf(reply,sizeof reply,"{\"type\":\"campaign_reply\",\"request\":\"%s\",\"action\":\"end_deployment\",\"ok\":%s,\"invoked\":%s,\"widget\":%s,\"already_invoked\":%s}\n",
            request,invoked?"true":"false",invoked?"true":"false",widget?"true":"false",already?"true":"false");
        note("end deployment %s",reply);send_line(reply);return;
    }
    if(action&&!strcmp(action,"end_battle_prompt")) {
        /* Victory/defeat conditions complete (stage 6, 0x608613 -> 0xbd27fc): when the human seat wins
         * with routing enemies still on the map, conditions_complete_scroll (vtable 0x2a0fb80, +0x118 =
         * 0xba8ce4) opens with Continue (+0x2e4) and End Battle (+0x2e8 -> 0xb22f14, same path as
         * BATTLE_INTERFACE::end_battle 0xb22f50). Clicking +0x2e8 unpauses, hides the scroll and runs
         * battle_end_entry into stage 8/9 and post_battle_scroll (caught live in v21 f0-t19-7). */
        unsigned int stage=u32(AI_BATTLE_OBJECT+4);
        uintptr_t scroll=(custom_battle_autostart||campaign_fight_battles)&&!end_battle_prompt_invoked&&stage==6?named_campaign_ui("conditions_complete_scroll"):0;
        uintptr_t button=scroll&&readable(scroll+0x2e8,4)&&u32(scroll)==0x2a0fb80u&&u32(0x2a0fb80u+0x118)==0xba8ce4u?u32(scroll+0x2e8):0;
        int invoked=0;
        if(button&&readable(button,4)) {
            end_battle_prompt_invoked=1;invoked=1;
            ((void(__attribute__((thiscall)) *)(void *,void *,int))0xba8ce4u)((void *)scroll,(void *)button,1);
        }
        char reply[256];snprintf(reply,sizeof reply,"{\"type\":\"campaign_reply\",\"request\":\"%s\",\"action\":\"end_battle_prompt\",\"ok\":%s,\"invoked\":%s,\"stage\":%u,\"scroll\":%s,\"button\":%s}\n",
            request,invoked?"true":"false",invoked?"true":"false",stage,scroll?"true":"false",button?"true":"false");
        note("end battle prompt %s",reply);send_line(reply);return;
    }
    if(action&&!strcmp(action,"bootstrap_load")) {
        const char *name=mj_str(&object,"save_name"),*hash=mj_str(&object,"sha256");int allowed=1;unsigned char expected[32];
        size_t length=name?strlen(name):0;
        if(!campaign_all_npc||!test_human_end_limit||GetCurrentThreadId()!=campaign_thread||bootstrap_load_invoked||campaign_event_serial||
           named_campaign_ui("strat_ui")||length<8||length>96||strncmp(name,"AI_",3)||strcmp(name+length-4,".sav")||!hash||strlen(hash)!=64)allowed=0;
        for(size_t i=0;allowed&&i<length-4;i++)if(!((name[i]>='a'&&name[i]<='z')||(name[i]>='A'&&name[i]<='Z')||(name[i]>='0'&&name[i]<='9')||name[i]=='_'||name[i]=='-'))allowed=0;
        for(int i=0;allowed&&i<32;i++) {
            unsigned int value=0;
            for(int j=0;j<2;j++) { unsigned char c=(unsigned char)hash[2*i+j];int n=c>='0'&&c<='9'?c-'0':c>='a'&&c<='f'?c-'a'+10:c>='A'&&c<='F'?c-'A'+10:-1;if(n<0) { allowed=0;break; }value=(value<<4)|(unsigned int)n; }
            expected[i]=(unsigned char)value;
        }
        char path[MAX_PATH]={0};
        if(allowed) {
            if(!GetModuleFileNameA(NULL,path,sizeof path))allowed=0;
            char *end=strrchr(path,'\\');
            if(!end||strlen(path)+length+16>=sizeof path)allowed=0;
            if(allowed) { snprintf(end+1,sizeof path-(size_t)(end+1-path),"EB\\saves\\%s",name);allowed=file_hash_matches(path,expected); }
        }
        if(!allowed) { note("private bootstrap refused thread=%u expected_thread=%u all_npc=%d budget=%d invoked=%d serial=%u path=%s",(unsigned int)GetCurrentThreadId(),(unsigned int)campaign_thread,campaign_all_npc,test_human_end_limit,bootstrap_load_invoked,campaign_event_serial,path);char reply[256];snprintf(reply,sizeof reply,"{\"type\":\"campaign_reply\",\"request\":\"%s\",\"ok\":false,\"invoked\":false,\"reason\":\"exact private pre-campaign AI save and SHA256 required; no bootstrap replay\"}\n",request);send_line(reply);return; }
        bootstrap_load_invoked=1;uint32_t unicode=0;
        ((void(__attribute__((thiscall)) *)(void *,const char *))0xec99b0u)(&unicode,path);
        ((void(__attribute__((cdecl)) *)(void *))0xd3a520u)(&unicode);
        ((void(__attribute__((thiscall)) *)(void *))0xecb430u)(&unicode);
        char reply[256];snprintf(reply,sizeof reply,"{\"type\":\"campaign_reply\",\"request\":\"%s\",\"ok\":true,\"invoked\":true,\"reason\":\"native private quick-load request queued; verify actual campaign state\"}\n",request);note("private native bootstrap %s",reply);send_line(reply);return;
    }
    uintptr_t campaign=u32(u32(0x27381f0u)),faction=u32(campaign+0x22c);
    int requested=(int)mj_num(&object,"faction",-1);
    unsigned int turn=u32(campaign+0x24c),id=u32(faction+0xa0);
    int valid=hotseat_taken&&!hotseat_complete&&requested==hotseat_target&&id==(unsigned int)requested&&
        u32(faction+0xb8)==1&&GetCurrentThreadId()==campaign_thread&&
        (int)mj_num(&object,"turn",-1)==(int)turn&&
        (int)mj_num(&object,"serial",-1)==(int)campaign_event_serial&&
        readable(campaign,0x300)&&readable(faction,0x50c);
    /* Eleutheroi keeps stock strategic AI. Only the explicitly requested
     * autoresolve policy may act on a battle choice during that NPC phase.
     * Maintain siege is the passive answer to the local faction's siege
     * scroll, which otherwise holds the native turn forever; occupy is the
     * harness's answer to every capture, also one that falls in that turn. */
    int native_battle_only=campaign_all_npc&&!hotseat_complete&&id==20&&requested==20&&action&&
        (!strcmp(action,"encounter")||!strcmp(action,"autoresolve")||
         (!strcmp(action,"encounter_choice")&&mj_str(&object,"choice")&&(!strcmp(mj_str(&object,"choice"),"prebattle_auto_resolve_button")||!strcmp(mj_str(&object,"choice"),"post_battle_confirm")||
          !strcmp(mj_str(&object,"choice"),"siege_maintain_button")||!strcmp(mj_str(&object,"choice"),"loot_settlement_occupy_button"))))&&
        GetCurrentThreadId()==campaign_thread&&(int)mj_num(&object,"turn",-1)==(int)turn&&
        (int)mj_num(&object,"serial",-1)==(int)campaign_event_serial&&hotseat_human>=0&&
        u32(u32(campaign+0x1bc+hotseat_human*4)+0xb8)==1;
    int any_battle_only=campaign_autoresolve_all&&id<21&&requested==(int)id&&action&&
        (!strcmp(action,"encounter")||!strcmp(action,"autoresolve")||
         (!strcmp(action,"encounter_choice")&&mj_str(&object,"choice")&&(!strcmp(mj_str(&object,"choice"),"prebattle_auto_resolve_button")||!strcmp(mj_str(&object,"choice"),"post_battle_confirm")||
          !strcmp(mj_str(&object,"choice"),"siege_maintain_button")||!strcmp(mj_str(&object,"choice"),"loot_settlement_occupy_button"))))&&
        GetCurrentThreadId()==campaign_thread&&(int)mj_num(&object,"turn",-1)==(int)turn&&
        (int)mj_num(&object,"serial",-1)==(int)campaign_event_serial&&
        u32(campaign+0x1bc+id*4)==faction&&readable(campaign,0x300)&&readable(faction,0x50c);
    int test_human_end=0;
    if(test_human_end_limit&&campaign_all_npc&&action&&!strcmp(action,"test_end_turn")&&
       id<21&&id!=20&&requested==(int)id&&u32(faction+0xb8)==1&&GetCurrentThreadId()==campaign_thread&&
       (int)mj_num(&object,"turn",-1)==(int)turn&&(int)mj_num(&object,"serial",-1)==(int)campaign_event_serial&&
       readable(campaign,0x300)&&readable(faction,0x50c)&&u32(campaign+0x1bc+id*4)==faction) {
        if(hotseat_human<0) {
            int count=0,found=-1;
            for(int i=0;i<21;i++) {
                uintptr_t f=u32(campaign+0x1bc+i*4);
                if(f&&u32(f+0xa0)==(unsigned int)i&&u32(f+0xb8)==1) { found=i;count++; }
            }
            if(count==1&&found==(int)id&&faction_name(faction,hotseat_human_name))hotseat_human=found;
        }
        test_human_end=(int)id==hotseat_human&&test_human_ends<test_human_end_limit;
    }
    int test_human_read=test_human_end_limit&&current_is_original_human(campaign,faction)&&requested==(int)id&&action&&
        (!strcmp(action,"ui_state")||!strcmp(action,"status")||!strcmp(action,"controller_policy")||!strcmp(action,"save_status")||!strcmp(action,"acknowledge_test_save")||!strcmp(action,"acknowledge_test_notification")||!strcmp(action,"open_test_report")||!strcmp(action,"probe_terminal_victory")||!strcmp(action,"probe_terminal_elimination"))&&GetCurrentThreadId()==campaign_thread&&
        (int)mj_num(&object,"turn",-1)==(int)turn&&(int)mj_num(&object,"serial",-1)==(int)campaign_event_serial;
    int test_human_save=test_human_end_limit&&test_human_ends<=test_human_end_limit&&
        current_is_original_human(campaign,faction)&&requested==(int)id&&action&&!strcmp(action,"save_test_checkpoint")&&
        GetCurrentThreadId()==campaign_thread&&(int)mj_num(&object,"turn",-1)==(int)turn&&
        (int)mj_num(&object,"serial",-1)==(int)campaign_event_serial&&u32(faction+0xb8)==1;
    int player_family_only=player_reject_family&&requested==(int)id&&action&&
        (!strcmp(action,"encounter")||(!strcmp(action,"encounter_choice")&&mj_str(&object,"choice")&&!strcmp(mj_str(&object,"choice"),"player_family_reject")))&&
        GetCurrentThreadId()==campaign_thread&&(int)mj_num(&object,"turn",-1)==(int)turn&&
        (int)mj_num(&object,"serial",-1)==(int)campaign_event_serial&&current_is_original_human(campaign,faction);
    /* Native control run only: an NPC proposal to the inactive human opens a
     * negotiation that waits for the player. Allow its ordinary response
     * buttons, bound to the current NPC phase. */
    int native_diplomacy_only=campaign_native_npc&&id<20&&requested==(int)id&&action&&!strcmp(action,"decline_incoming_diplomacy")&&
        GetCurrentThreadId()==campaign_thread&&(int)mj_num(&object,"turn",-1)==(int)turn&&
        (int)mj_num(&object,"serial",-1)==(int)campaign_event_serial&&hotseat_human>=0&&(int)id!=hotseat_human&&
        u32(campaign+0x1bc+id*4)==faction&&readable(campaign,0x300)&&readable(faction,0x50c);
    /* All-faction model run: after loading a checkpoint the human's current
     * turn had no faction-start boundary. Hand exactly that turn to the model. */
    int take_human=campaign_model_human&&test_human_end_limit&&action&&!strcmp(action,"take_human_turn")&&!hotseat_taken&&
        current_is_original_human(campaign,faction)&&requested==(int)id&&u32(campaign+0x22c)==faction&&GetCurrentThreadId()==campaign_thread&&
        (int)mj_num(&object,"turn",-1)==(int)turn&&(int)mj_num(&object,"serial",-1)==(int)campaign_event_serial;
    valid=valid||native_battle_only||any_battle_only||test_human_end||test_human_read||test_human_save||player_family_only||native_diplomacy_only||take_human;
    const char *reason="managed NPC turn required";int invoked=0,end_turn_blocked=0,move_destination_x=-1,move_destination_y=-1;char prepared_action[256]="";
    int loss_context=campaign_all_npc&&test_human_end_limit&&id<21&&requested==(int)id&&GetCurrentThreadId()==campaign_thread&&
        readable(campaign,0x300)&&readable(faction,0x50c)&&u32(campaign+0x1bc+4*id)==faction&&
        (int)mj_num(&object,"turn",-1)==(int)turn&&(int)mj_num(&object,"serial",-1)==(int)campaign_event_serial;
    int original_human_lost=loss_context?route_original_human_loss(campaign):0;
    int loss_read=loss_context&&original_human_lost>0&&action&&(!strcmp(action,"ui_state")||!strcmp(action,"encounter")||!strcmp(action,"status"));
    valid=valid||loss_read;
    int32_t balance=(int32_t)u32(faction+0x508);
    if(mj_find(&object,"observe_faction")>=0) {
        unsigned int peer=mj_u32(&object,"observe_faction",UINT32_MAX);uintptr_t root=named_campaign_ui("diplomacy_scroll");unsigned char flags=0;
        int read_only=action&&(!strcmp(action,"cities")||!strcmp(action,"armies")||!strcmp(action,"characters")||
            !strcmp(action,"vision")||!strcmp(action,"structures")||!strcmp(action,"diplomacy")||!strcmp(action,"leader_traits")||!strcmp(action,"nearby_targets"));
        if(!valid||!read_only||!test_human_end_limit||!campaign_all_npc||peer>=20||peer==(unsigned int)hotseat_human||peer==id||
           u32(root)!=0x2a3ada0u||u32(root+0x318)!=id||u32(root+0x31c)!=peer||u32(root+0x314)!=1||
           !rd(root+0x28,&flags,1)||(flags&0x18)!=0x18) {
            static char detail[200];
            snprintf(detail,sizeof detail,"only the exact pending NPC negotiation counterparty may supply a read-only own-faction report (root=%u vtable_ok=%d proposer=%u other=%u mode=%u flags=%u peer=%u)",
                (unsigned int)root,root&&u32(root)==0x2a3ada0u,root?u32(root+0x318):0,root?u32(root+0x31c):0,root?u32(root+0x314):0,(unsigned int)flags,peer);
            valid=0;reason=detail;
        }
        else {
            uintptr_t observer=u32(campaign+0x1bc+4*peer);
            if(!observer||u32(observer+0xa0)!=peer) { valid=0;reason="native counterparty roster changed"; }
            else { faction=observer;id=peer;balance=(int32_t)u32(observer+0x508); }
        }
    }
    /* Plan-ahead peek: during an owned model turn, another model faction's own read-only
     * reports (its cities, armies, characters, fog, detection, native option lists), so its
     * next plan can start before its turn. Every listed read takes the faction as a
     * parameter (its own fog, passive detection and treasury); no UI, selection or order. */
    if(mj_find(&object,"peek_faction")>=0) {
        unsigned int peer=mj_u32(&object,"peek_faction",UINT32_MAX);
        int read_only=action&&(!strcmp(action,"cities")||!strcmp(action,"armies")||!strcmp(action,"characters")||
            !strcmp(action,"vision")||!strcmp(action,"structures")||!strcmp(action,"diplomacy")||!strcmp(action,"leader_traits")||
            !strcmp(action,"nearby_targets")||!strcmp(action,"native_city_options")||!strcmp(action,"retraining_options")||
            !strcmp(action,"garrison_move_options")||!strcmp(action,"disband_options")||!strcmp(action,"demolition_options")||
            !strcmp(action,"all_city_extras")||!strcmp(action,"all_disband_options")||
            !strcmp(action,"transport_inventory")||!strcmp(action,"assassination_targets")||!strcmp(action,"sabotage_targets")||
            !strcmp(action,"infrastructure_options")||!strcmp(action,"siege_equipment"));
        if(!valid||!read_only||!test_human_end_limit||!campaign_all_npc||mj_find(&object,"observe_faction")>=0||peer>=20||peer==id||
           (peer==(unsigned int)hotseat_human&&!campaign_model_human)) { valid=0;reason="only another model faction's read-only own-faction report may be peeked"; }
        else {
            uintptr_t observer=u32(campaign+0x1bc+4*peer);
            if(!observer||u32(observer+0xa0)!=peer||!readable(observer,0x50c)) { valid=0;reason="native faction roster changed"; }
            else { faction=observer;id=peer;balance=(int32_t)u32(observer+0x508); }
        }
    }
    campaign_receipt *reservation=NULL;
    int mutation=action&&(!strcmp(action,"retain_model_city_policies")||!strcmp(action,"probe_demolish_building")||!strcmp(action,"end_turn")||!strcmp(action,"select_city")||!strcmp(action,"open_construction")||
        !strcmp(action,"open_city_details")||!strcmp(action,"open_garrison")||!strcmp(action,"select_garrison_all")||!strcmp(action,"move_garrison")||!strcmp(action,"move_garrison_native")||!strcmp(action,"disband_unit")||!strcmp(action,"disband_unit_native")||!strcmp(action,"join_army")||!strcmp(action,"embark_army")||!strcmp(action,"disembark_army")||!strcmp(action,"spy_city")||!strcmp(action,"spy_character")||!strcmp(action,"diplomacy_city")||!strcmp(action,"diplomacy_character")||!strcmp(action,"diplomacy_click_term")||!strcmp(action,"diplomacy_set_amount")||!strcmp(action,"close_diplomacy")||!strcmp(action,"decline_incoming_diplomacy")||!strcmp(action,"probe_offer_diplomacy")||!strcmp(action,"submit_diplomacy_model_reply")||!strcmp(action,"assassinate_character")||!strcmp(action,"sabotage_city")||!strcmp(action,"bribe_agent")||!strcmp(action,"probe_assassin_skill_fixture")||!strcmp(action,"probe_diplomat_skill_fixture")||!strcmp(action,"close_enemy_panel")||!strcmp(action,"close_exchange_panel")||!strcmp(action,"queue_siege_equipment")||!strcmp(action,"build_infrastructure")||!strcmp(action,"transfer_ancillary")||!strcmp(action,"set_city_tax")||!strcmp(action,"set_city_tax_native")||!strcmp(action,"set_heir")||
        !strcmp(action,"construction_automation")||!strcmp(action,"queue_construction")||!strcmp(action,"queue_construction_native")||!strcmp(action,"queue_recruitment_native")||
        !strcmp(action,"recruitment_automation")||!strcmp(action,"open_recruitment")||!strcmp(action,"queue_recruitment")||
        !strcmp(action,"select_character")||!strcmp(action,"move_character")||!strcmp(action,"garrison_city")||!strcmp(action,"test_end_turn")||
        !strcmp(action,"attack_city")||!strcmp(action,"attack_character")||!strcmp(action,"open_repair")||!strcmp(action,"open_retraining")||!strcmp(action,"autoresolve")||!strcmp(action,"encounter_choice")||!strcmp(action,"dismiss_advisor")||!strcmp(action,"queue_retraining")||!strcmp(action,"close_city_panel")||!strcmp(action,"save_test_checkpoint")||!strcmp(action,"acknowledge_test_save")||!strcmp(action,"acknowledge_test_notification")||!strcmp(action,"open_test_report")||!strcmp(action,"probe_terminal_victory")||!strcmp(action,"probe_terminal_elimination"));
    if(valid&&mutation&&campaign_terminal_active()) { valid=0;reason="native terminal campaign screen active; no further orders"; }
    if(original_human_lost&&mutation) { valid=0;reason="original human eliminated; no further campaign orders"; }
    if(original_human_lost<0) { valid=0;reason="original human elimination restoration failed; no further orders"; }
    if(valid&&mutation) {
        reservation=(campaign_receipt *)calloc(1,sizeof *reservation);
        if(!reservation) { valid=0;reason="receipt allocation failed; no mutation"; }
        else memcpy(reservation->request,request,33);
    }
    if(valid&&campaign_end_pending&&mutation&&strcmp(action,"end_turn")&&strcmp(action,"test_end_turn")&&strcmp(action,"autoresolve")&&strcmp(action,"encounter_choice")&&strcmp(action,"acknowledge_test_notification")&&
       strcmp(action,"close_enemy_panel")&&strcmp(action,"diplomacy_click_term")&&strcmp(action,"close_diplomacy")&&strcmp(action,"submit_diplomacy_model_reply")&&strcmp(action,"open_test_report")) { valid=0;reason="turn completion already pending"; }
    if(valid && action && (!strcmp(action,"probe_terminal_victory")||!strcmp(action,"probe_terminal_elimination"))) {
        int eliminate=!strcmp(action,"probe_terminal_elimination");
        const char *fixture=mj_str(&object,"fixture");int winner=(int)mj_num(&object,eliminate?"subject":"winner",-1);
        uintptr_t target=winner>=0&&winner<20?u32(campaign+0x1bc+4*winner):0;char code[96],error[256]={0};
        int fresh_human=test_human_read&&!test_human_ends&&!campaign_event_serial&&!hotseat_taken&&current_is_original_human(campaign,faction)&&fixture&&!strcmp(fixture,"native-terminal-component-v1");
        int first_npc=campaign_all_npc&&test_human_ends==1&&campaign_event_serial==1&&hotseat_taken&&!hotseat_complete&&(int)id!=hotseat_human&&
            fixture&&!strcmp(fixture,"native-terminal-managed-component-v1")&&(int)mj_num(&object,"original_human",-1)==hotseat_human;
        if(test_human_end_limit!=1||terminal_fixture_invoked||(!fresh_human&&!first_npc)||!target||!faction_name(target,code)||
           (eliminate&&winner!=(fresh_human?(int)id:hotseat_human)&&winner!=(int)id)) {
            valid=0;reason="one fresh private terminal mechanics fixture required; no game command invoked";
        } else {
            if(fresh_human)hotseat_human=(int)id;
            terminal_fixture_invoked=1;invoked=1;
            valid=((int(__attribute__((stdcall)) *)(const char *,char *))(eliminate?0xd8f4dcu:0xd8de08u))(code,error)!=0;
            reason=valid?(eliminate?"stock kill_faction console handler invoked for terminal observer fixture only":"stock victory console handler invoked for terminal observer fixture only"):"native terminal fixture command failed; no replay";
            note("private terminal fixture eliminate=%d faction=%d native_result=%d error=%.200s",eliminate,winner,valid,error);
        }
    }
    else if(valid && action && !strcmp(action,"status"))reason="status";
    else if(valid&&test_human_read&&action&&!strcmp(action,"save_status")) {
        observe_test_save_result();uintptr_t root=current_save_result_scroll(),map=named_campaign_ui("strat_ui");unsigned char queued=0;
        rd(map+0x129,&queued,1);
        int ready=root&&test_save_result==5&&u32(root+0x2dc)==test_save_result_request;
        if(ready) {
            static unsigned int logged_ready_sequence;
            if(logged_ready_sequence!=test_save_sequence) {
                logged_ready_sequence=test_save_sequence;uintptr_t button=u32(root+0x2ec);
                note("save status ready sequence=%u root=%p request=%p result=%d button=%p button_readable=%d",test_save_sequence,(void *)root,(void *)test_save_result_request,test_save_result,(void *)button,readable(button,0x60)?1:0);
            }
        }
        char reply[512];snprintf(reply,sizeof reply,"{\"type\":\"campaign_save_status\",\"request\":\"%s\",\"ok\":true,\"sequence\":%u,\"owned\":%s,\"result\":%d,\"pending\":%s,\"acknowledge_ready\":%s}\n",request,test_save_sequence,
            test_save_requested&&test_save_serial==campaign_event_serial?"true":"false",test_save_result,
            queued||root||test_save_result<0?"true":"false",
            ready?"true":"false");
        send_line(reply);return;
    }
    else if(valid&&test_human_read&&action&&!strcmp(action,"acknowledge_test_save")) {
        observe_test_save_result();uintptr_t root=current_save_result_scroll(),button=u32(root+0x2ec);
        unsigned int sequence=(unsigned int)mj_num(&object,"sequence",0);
        if(!test_save_requested||test_save_serial!=campaign_event_serial||sequence!=test_save_sequence||
           !root||test_save_result!=5||u32(root+0x2dc)!=test_save_result_request||!readable(button,0x60)) {
            uintptr_t named=named_campaign_ui("file_io_result_scroll");
            note("acknowledge_test_save refused requested=%d serial_match=%d sequence=%u/%u result=%d result_request=%p named=%p root=%p root_vtable=%08x root_event=%08x root_flags=%02x root_flags_readable=%d root_request=%p root_request_readable=%d button=%p button_readable=%d",
                test_save_requested,test_save_serial==campaign_event_serial?1:0,sequence,test_save_sequence,test_save_result,(void *)test_save_result_request,(void *)named,(void *)root,
                named&&readable(named,4)?u32(named):0,named&&readable(named,4)?u32(u32(named)+0x118):0,
                named&&readable(named+0x2c,1)?((unsigned char *)named)[0x28]:0,named&&readable(named+0x28,1)?1:0,
                named&&readable(named+0x2dc,4)?(void *)(uintptr_t)u32(named+0x2dc):0,
                named&&readable(named+0x2dc,4)?1:0,(void *)button,readable(button,0x60)?1:0);
            valid=0;reason="exact owned successful save result required; unknown/error results remain untouched";
        } else {
            ((void(__attribute__((thiscall)) *)(void *,void *,int))0xcbb5e4u)((void *)root,(void *)button,1);
            invoked=1;reason="ordinary successful-save OK event issued";
        }
    }
    else if(valid && action && !strcmp(action,"acknowledge_test_notification")) {
        uintptr_t root=ready_test_notification(campaign,faction);
        if(!root||mj_u32(&object,"identity",0)!=(uint32_t)root||
           mj_u32(&object,"event_type",0)!=u32(root+0x34c)) { valid=0;reason="exact private passive notification identity/type required"; }
        else {
            ((void(__attribute__((thiscall)) *)(void *,void *,int))0xccd7a8u)((void *)root,(void *)root,9);
            /* 0xccd7a8 -> 0xccd9e0 -> 0xccdba4 sets root+0x338=1 (closing) and root+0x350=g_103cfc8 (250 ms slide
             * checked by 0xccd584 against 0xfe7fb0=250.0f). Backdating root+0x350 lets the stock 0xccd584 completion
             * path finish teardown on the very next frame (~5 ms instead of ~270 ms) in private unattended runs. */
            if(campaign_all_npc&&fast_notification_close) {
                unsigned char closing=0;uint32_t started=0;
                if(rd(root+0x338,&closing,1)&&closing==1&&rd(root+0x350,&started,4)&&started!=0) {
                    uint32_t now=u32(0x103cfc8u),backdated=(now-1000u)?(now-1000u):1u;
                    *(uint32_t *)(root+0x350)=backdated;
                    InterlockedIncrement(&notif_fast_closes);
                }
            }
            invoked=1;reason="ordinary passive notification close event issued; no strategic choice";
        }
    }
    else if(valid && action && !strcmp(action,"ui_state")) {
        uintptr_t manager=u32(0x2738488u),array=u32(manager+0x18);unsigned int count=u32(manager+0x20);
        int priority=(int32_t)u32(manager+0x58);char *buffer=(char *)malloc(MAX_LINE);size_t n=0;int written=0,ok=buffer&&count<=256;
        if(ok)ok=append(buffer,&n,"{\"type\":\"campaign_ui_state\",\"request\":\"%s\",\"ok\":true,\"end_turn_ready\":%s,\"input_priority\":%d,\"input_owner\":%u,\"roots\":[",request,!original_human_lost&&ready_campaign_button("end_turn")?"true":"false",priority,u32(manager+0x5c));
        for(unsigned int i=0;ok&&i<count;i++) {
            uintptr_t widget=u32(array+4*i);unsigned char flags=0;int8_t level=0;
            if(!rd(widget+0x28,&flags,1)||!rd(widget+0x2a,&level,1)||(flags&0x18)!=0x18||level<priority)continue;
            char name[96]={0};rd(u32(widget+0x1c),name,95);
            for(unsigned int j=0;name[j];j++)if(name[j]=='"'||name[j]=='\\'||(unsigned char)name[j]<32)name[j]='?';
            ok=append(buffer,&n,"%s{\"name\":\"%s\",\"kind\":%u,\"priority\":%d,\"identity\":%u,\"vtable\":%u,\"event_type\":%d}",written++?",":"",name,u32(widget+4),level,(unsigned int)widget,u32(widget),u32(widget)==0x2a6fe40u?(int)u32(widget+0x34c):-1);
        }
        if(ok)ok=append(buffer,&n,"],\"pending_test_report\":")&&append_test_report(buffer,&n,campaign,faction);
        if(ok)ok=append(buffer,&n,",\"campaign_terminal\":")&&append_campaign_terminal(buffer,&n,campaign,faction);
        if(ok)ok=append_family_probe(buffer,&n);
        if(ok)ok=append_icon_probe(buffer,&n);
        if(ok&&append(buffer,&n,"}\n")) { send_line(buffer);free(buffer);return; }
        free(buffer);valid=0;reason="native UI state unavailable";
    }
    else if(valid && action && !strcmp(action,"city_selection_status")) {
        uintptr_t city=owned_campaign_city(faction,(int)mj_num(&object,"city",-1));
        uintptr_t map=u32(0x2738314u);uint32_t xy[2]={u32(city+12),u32(city+16)},handle[4]={0};
        if(!city||xy[0]>=u32(map+0x2c)||xy[1]>=u32(map+0x30)) { valid=0;reason="exact owned settlement and map coordinate required"; }
        else {
            /* Read-only stock selection classification. It resolves the
             * settlement at the coordinate and compares the native player;
             * it does not select, open a panel or issue a campaign order.
             * Retail entry ends RET8: two stack arguments, stdcall. */
            int classification=((int(__attribute__((stdcall)) *)(void *,void *))0xc3bba0u)(xy,handle);
            int player=(int)u32(u32(0x273833cu));
            uintptr_t resolved=handle[0],owner=u32(resolved+0x194);
            uintptr_t selection=u32(0x2738480u),ui=u32(0x2740cccu),hud=u32(ui+0x6c);
            char reply[768];snprintf(reply,sizeof reply,"{\"type\":\"campaign_city_selection_status\",\"request\":\"%s\",\"ok\":true,\"requested_city\":%u,\"resolved_city\":%u,\"resolved_owner\":%d,\"native_player\":%d,\"classification\":%d,\"selected_city\":%u,\"ui_controller\":%u,\"ui_vtable\":%u,\"hud\":%u,\"hud_vtable\":%u,\"handle\":[%u,%u,%u,%u]}\n",request,(unsigned int)city,(unsigned int)resolved,owner?(int)u32(owner+0xa0):-1,player,classification,u32(selection+0x16c),(unsigned int)ui,u32(ui),(unsigned int)hud,u32(hud),handle[0],handle[1],handle[2],handle[3]);
            send_line(reply);return;
        }
    }
    else if(valid && action && !strcmp(action,"controller_policy")) {
        uintptr_t controller=u32(faction+0xbc),getter=u32(u32(controller)+0x20);unsigned char code[6];unsigned int type=UINT32_MAX,count=u32(faction+0x118);
        if(rd(getter,code,6)&&code[0]==0xb8&&code[5]==0xc3)memcpy(&type,code+1,4);
        char *buffer=(char *)malloc(MAX_LINE);size_t n=0;int ok=buffer&&count<=256;
        if(ok)ok=append(buffer,&n,"{\"type\":\"campaign_controller_policy\",\"request\":\"%s\",\"ok\":true,\"faction\":%u,\"controller_identity\":%u,\"controller_type\":%u,\"native_player_flag\":%u,\"cities\":[",request,id,(unsigned int)controller,type,u32(faction+0xb8));
        for(unsigned int i=0;ok&&i<count;i++) {
            uintptr_t city=owned_campaign_city(faction,(int)i),manager=u32(city+0xa74);unsigned int flags=u32(manager+0x60);char name[96]={0};rd(u32(city+0x188),name,95);
            for(unsigned int j=0;name[j];j++)if(name[j]=='"'||name[j]=='\\'||(unsigned char)name[j]<32)name[j]='?';
            ok=append(buffer,&n,"%s{\"id\":%u,\"identity\":%u,\"name\":\"%s\",\"auto_recruit_raw\":%u,\"auto_build_raw\":%u,\"recruit_queue\":%u,\"build_queue\":%u}",i?",":"",i,(unsigned int)city,name,(flags>>8)&255,(flags>>16)&255,u32(city+0x1e0+0x128),u32(city+0x318+0x1dc));
        }
        if(ok&&append(buffer,&n,"]}\n")) { send_line(buffer);free(buffer);return; }
        free(buffer);valid=0;reason="owned controller/automation policy layout unavailable";
    }
    else if(valid && action && !strcmp(action,"armies")) {
        unsigned int listed=u32(faction+0x100),cities=u32(faction+0x118),fort_count=u32(faction+0x124),count=0;uintptr_t array=u32(faction+0xf8);
        uintptr_t armies[1280]={0},garrisons[1280]={0},fort_garrisons[1280]={0};
        char *buffer=(char *)malloc(MAX_LINE);size_t n=0;int ok=buffer&&listed<=512&&cities<=256&&fort_count<=512&&(!listed||readable(array,listed*4));
        for(unsigned int i=0;ok&&i<listed;i++) {
            uintptr_t army=u32(array+4*i);int found=-1;
            for(unsigned int j=0;j<count;j++)if(armies[j]==army)found=(int)j;
            if(found<0)armies[count++]=army;
        }
        for(unsigned int i=0;ok&&i<cities;i++) {
            uintptr_t city=owned_campaign_city(faction,(int)i),army=u32(city+0x40);if(!city) { ok=0;break; }if(!army)continue;
            int found=-1;for(unsigned int j=0;j<count;j++)if(armies[j]==army)found=(int)j;
            if(found<0) { if(count>=1280) { ok=0;break; }found=(int)count;armies[count++]=army; }
            if(garrisons[found]&&garrisons[found]!=city) { ok=0;break; }garrisons[found]=city;
        }
        for(unsigned int i=0;ok&&i<fort_count;i++) {
            uintptr_t fort=u32(u32(faction+0x11c)+4*i),army=u32(fort+0x40);
            if(!fort||u32(fort+0xe8)!=faction) { ok=0;break; }if(!army)continue;
            int found=-1;for(unsigned int j=0;j<count;j++)if(armies[j]==army)found=(int)j;
            if(found<0) { if(count>=1280) { ok=0;break; }found=(int)count;armies[count++]=army; }
            if(garrisons[found]||fort_garrisons[found]) { ok=0;break; }fort_garrisons[found]=fort;
        }
        unsigned int characters=u32(faction+0xf4);if(characters>512)ok=0;
        for(unsigned int i=0;ok&&i<characters;i++) {
            uintptr_t actor=owned_campaign_character(faction,(int)i),fleet=u32(actor+0xe4);
            if(!actor||u32(u32(actor+0x80))!=3||!fleet)continue;
            uintptr_t cargo=u32(fleet+0xb4);if(!cargo)continue;
            if(u32(fleet+0x54)!=faction||u32(cargo+0x54)!=faction||u32(cargo+0xbc)!=fleet) { ok=0;break; }
            int found=-1;for(unsigned int j=0;j<count;j++)if(armies[j]==cargo)found=(int)j;
            if(found<0) { if(count>=1280) { ok=0;break; }armies[count++]=cargo; }
        }
        if(ok)ok=append(buffer,&n,"{\"type\":\"campaign_armies\",\"request\":\"%s\",\"ok\":true,\"faction\":%u,\"source_listed_armies\":%u,\"city_garrisons_included\":true,\"transported_armies_included\":true,\"armies\":[",request,id,listed);
        for(unsigned int i=0;ok&&i<count;i++) {
            uintptr_t army=armies[i],units=u32(army+AI_ARMY_UNITS);unsigned int total=u32(army+AI_ARMY_UNIT_COUNT);
            if(total>20||u32(army+0x54)!=faction||!readable(units,total*4)) { ok=0;break; }
            uintptr_t carrier=u32(army+0xbc);
            if(carrier&&(u32(carrier+0x54)!=faction||u32(carrier+0xb4)!=army)) { ok=0;break; }
            ok=append(buffer,&n,"%s{\"id\":%u,\"identity\":%u,\"commander_identity\":%u,\"garrison_city_identity\":%u,\"transport_fleet_identity\":%u,\"fort_garrison\":%s,\"fort_x\":%u,\"fort_y\":%u,\"siege_target\":%u,\"units\":[",i?",":"",i,(unsigned int)army,u32(army+0xf0),(unsigned int)garrisons[i],(unsigned int)carrier,fort_garrisons[i]?"true":"false",u32(fort_garrisons[i]+12),u32(fort_garrisons[i]+16),
                u32(army+0xc8)&&readable(u32(army+0xc8)+0xc,8)&&u32(u32(army+0xc8)+0x10)==army?u32(u32(army+0xc8)+0xc):0u);
            for(unsigned int j=0;ok&&j<total;j++) {
                uintptr_t unit=u32(units+4*j);char name[192];const char *category,*unit_class;
                type_name(unit,name,sizeof name,&category,&unit_class);
                if(!name[0]||!readable(unit,AI_UNIT_ALIVE_MEN+4)) { ok=0;break; }
                float movement=f32(unit+0x27c);
                ok=append(buffer,&n,"%s{\"identity\":%u,\"type\":\"%s\",\"category\":\"%s\",\"class\":\"%s\",\"campaign_soldiers\":%u,\"battle_capacity_raw\":%u,\"general_record_identity\":%u,\"movement_points\":",j?",":"",(unsigned int)unit,name,category,unit_class,u32(unit+AI_UNIT_START_MEN),u32(unit+AI_UNIT_ALIVE_MEN),u32(unit+AI_UNIT_GENERAL));
                if(ok)ok=isfinite(movement)&&movement>=0&&movement<=10000?append(buffer,&n,"%.3f}",movement):append(buffer,&n,"null}");
            }
            if(ok)ok=append(buffer,&n,"]}");
        }
        if(ok&&append(buffer,&n,"]}\n")) { send_line(buffer);free(buffer);return; }
        free(buffer);valid=0;reason="complete owned army/garrison layout could not be read exactly";
    }
    else if(valid && action && !strcmp(action,"transport_inventory")) {
        char *buffer=(char *)malloc(MAX_LINE);size_t n=0;unsigned int count=u32(faction+0xf4),written=0;int ok=buffer&&count<=512;
        if(ok)ok=append(buffer,&n,"{\"type\":\"campaign_transport_inventory\",\"request\":\"%s\",\"ok\":true,\"fleets\":[",request);
        for(unsigned int i=0;ok&&i<count;i++) {
            uintptr_t actor=owned_campaign_character(faction,(int)i),fleet=u32(actor+0xe4);
            if(!actor||u32(u32(actor+0x80))!=3||!fleet)continue;
            uintptr_t cargo=u32(fleet+0xb4);unsigned int ships=u32(fleet+0x64),units=u32(cargo+0x64);
            if(u32(fleet+0x54)!=faction||!ships||ships>20||(cargo&&(!readable(cargo,0x120)||u32(cargo+0x54)!=faction||u32(cargo+0xbc)!=fleet||units>20))) { ok=0;break; }
            ok=append(buffer,&n,"%s{\"character\":%u,\"identity\":%u,\"fleet_identity\":%u,\"x\":%u,\"y\":%u,\"ships\":%u,\"cargo_identity\":%u,\"cargo_units\":[",written++?",":"",i,(unsigned int)actor,(unsigned int)fleet,u32(actor+12),u32(actor+16),ships,(unsigned int)cargo);
            for(unsigned int j=0;ok&&j<units;j++) {
                uintptr_t unit=u32(u32(cargo+0x5c)+4*j);
                ok=append(buffer,&n,"%s{\"identity\":%u,\"soldiers\":%u}",j?",":"",(unsigned int)unit,u32(unit+0x280));
            }
            if(ok)ok=append(buffer,&n,"],\"landing_options\":[");
            uintptr_t map=u32(0x2738314u),view=u32(faction+0x184);unsigned int width=u32(map+0x2c),height=u32(map+0x30),points=0;
            float movement=cargo_unit_movement_min(cargo);
            if(cargo&&isfinite(movement)&&movement>0)for(int y=(int)u32(actor+16)-1;ok&&y<=(int)u32(actor+16)+1;y++)for(int x=(int)u32(actor+12)-1;ok&&x<=(int)u32(actor+12)+1;x++) {
                if(x<0||y<0||x>=(int)width||y>=(int)height)continue;
                uintptr_t tile=u32(map+0x48)+((size_t)y*width+x)*0x34;unsigned char seen=0,pass=255;
                rd(u32(view)+(size_t)y*width+x,&seen,1);rd(tile+0x25,&pass,1);unsigned int ground=u32(tile+0x10);
                if(seen>=2&&!u32(tile)&&pass!=255&&(ground<10||ground>12))ok=append(buffer,&n,"%s{\"x\":%d,\"y\":%d}",points++?",":"",x,y);
            }
            if(ok)ok=append(buffer,&n,"]}");
        }
        if(ok&&append(buffer,&n,"]}\n")) { send_line(buffer);free(buffer);return; }
        free(buffer);valid=0;reason="owned fleet/cargo bidirectional layout differs; no transport claim";
    }
    else if(valid && action && !strcmp(action,"structures")) {
        unsigned int forts=u32(faction+0x124),towers=u32(faction+0x130);char *buffer=(char *)malloc(MAX_LINE);size_t n=0;
        int ok=buffer&&forts<=512&&towers<=1024;
        if(ok)ok=append(buffer,&n,"{\"type\":\"campaign_structures\",\"request\":\"%s\",\"ok\":true,\"faction\":%u,\"forts\":[",request,id);
        for(unsigned int i=0;ok&&i<forts;i++) {
            uintptr_t fort=u32(u32(faction+0x11c)+4*i);if(!fort||u32(fort+0xe8)!=faction) { ok=0;break; }
            ok=append(buffer,&n,"%s{\"x\":%u,\"y\":%u,\"garrison_units\":%u}",i?",":"",u32(fort+12),u32(fort+16),u32(u32(fort+0x40)+AI_ARMY_UNIT_COUNT));
        }
        if(ok)ok=append(buffer,&n,"],\"watchtowers\":[");
        for(unsigned int i=0;ok&&i<towers;i++) {
            uintptr_t tower=u32(u32(faction+0x128)+4*i);if(!tower||u32(tower+0x2c)!=faction) { ok=0;break; }
            ok=append(buffer,&n,"%s{\"x\":%u,\"y\":%u}",i?",":"",u32(tower+12),u32(tower+16));
        }
        if(ok&&append(buffer,&n,"]}\n")) { send_line(buffer);free(buffer);return; }
        free(buffer);valid=0;reason="complete owned fort/watchtower roster unavailable";
    }
    else if(valid && action && !strcmp(action,"vision")) {
        unsigned int width=0,height=0;unsigned char *fog=copy_faction_fog(faction,&width,&height);
        char *buffer=(char *)malloc(MAX_LINE);size_t n=0;int ok=fog&&buffer;unsigned int counts[3]={0};
        size_t total=(size_t)width*height;
        for(size_t i=0;ok&&i<total;i++)counts[fog[i]>=2?2:fog[i]]++;
        if(ok)ok=append(buffer,&n,"{\"type\":\"campaign_vision\",\"request\":\"%s\",\"ok\":true,\"faction\":%u,\"width\":%u,\"height\":%u,\"encoding\":\"row-major [state,length] runs, x changes first;0 unexplored,1 explored but not currently visible,2 currently visible (raw>=2)\",\"counts\":[%u,%u,%u],\"runs\":[",request,id,width,height,counts[0],counts[1],counts[2]);
        int written=0;
        for(size_t i=0;ok&&i<total;) {
            unsigned int state=fog[i]>=2?2:fog[i];size_t end=i+1;
            while(end<total&&(unsigned int)(fog[end]>=2?2:fog[end])==state)end++;
            ok=append(buffer,&n,"%s[%u,%u]",written++?",":"",state,(unsigned int)(end-i));i=end;
        }
        uintptr_t terrain_map=u32(0x2738314u),terrain_tiles=u32(terrain_map+0x48);
        if(ok)ok=readable(terrain_tiles,total*0x34)&&u32(terrain_map+0x2c)==width&&u32(terrain_map+0x30)==height;
        if(ok)ok=append(buffer,&n,"],\"terrain_encoding\":\"row-major [type,length]:0 unexplored,1 charted water,2 charted land,3 charted land an army cannot stop on (impassable or river); no hidden occupancy\",\"terrain_runs\":[");
        written=0;
        #define CHARTED_TERRAIN(k) (!fog[k]?0u:!*(unsigned char *)(terrain_tiles+(k)*0x34+0xa)?1u: \
            (*(signed char *)(terrain_tiles+(k)*0x34+0x25)==-1||(*(unsigned char *)(terrain_tiles+(k)*0x34+0x1c)&0xC0)==0x40)?3u:2u)
        for(size_t i=0;ok&&i<total;) {
            unsigned int state=CHARTED_TERRAIN(i);size_t end=i+1;
            while(end<total) {
                unsigned int next=CHARTED_TERRAIN(end);
                if(next!=state)break;
                end++;
            }
            ok=append(buffer,&n,"%s[%u,%u]",written++?",":"",state,(unsigned int)(end-i));i=end;
        }
        if(ok)ok=append(buffer,&n,"],\"known_settlements\":[");
        written=0;
        for(int fid=0;ok&&fid<21;fid++) {
            uintptr_t owner=u32(campaign+0x1bc+fid*4);unsigned int count=u32(owner+0x118);if(count>256) { ok=0;break; }
            for(unsigned int i=0;ok&&i<count;i++) {
                uintptr_t city=owned_campaign_city(owner,(int)i);unsigned int x=u32(city+12),y=u32(city+16);
                if(!city||x>=width||y>=height) { ok=0;break; }unsigned int state=fog[(size_t)y*width+x];if(!state)continue;
                char name[96]={0};if(!rd(u32(city+0x188),name,95)) { ok=0;break; }
                for(unsigned int j=0;name[j];j++)if(name[j]=='"'||name[j]=='\\'||(unsigned char)name[j]<32)name[j]='?';
                ok=append(buffer,&n,"%s{\"name\":\"%s\",\"x\":%u,\"y\":%u,\"currently_visible\":%s,\"current_owner\":",written++?",":"",name,x,y,state>=2?"true":"false");
                if(ok)ok=state>=2?append(buffer,&n,"%d}",fid):append(buffer,&n,"null}");
            }
        }
        if(ok)ok=append(buffer,&n,"]}\n");
        free(fog);
        if(ok) { send_line(buffer);free(buffer);return; }free(buffer);valid=0;reason="complete native faction fog is unavailable";
    }
    else if(valid && action && !strcmp(action,"animation_speed_up")) {
        /* Presentation only: whether model turns keep the AI's campaign animation speed-up. */
        int enabled=mj_num(&object,"enabled",1)!=0;
        if(!(campaign_all_npc&&test_human_end_limit)) { valid=0;reason="private all-model campaign required"; }
        else {
            InterlockedExchange(&model_speed_up_suspended,enabled?0:1);
            if(enabled)model_animation_speed_up();
            reason=enabled?"model animation speed-up held":"model animation speed-up suspended";
        }
    }
    else if(valid && action && !strcmp(action,"siege_equipment")) {
        /* Read-only: the siege equipment an owned besieging army can build, from the engine's own info
         * call 0x6f1ed8(siege, type, info) (the siege scroll's option list uses it for types 0-3;
         * info: +5 available, +8 cost, +0x10 0-100). siege = army+0xc8. Raw siege words for layout work. */
        uintptr_t army=owned_campaign_army(faction,mj_u32(&object,"army_identity",0)),siege=army?u32(army+0xc8):0;
        char *buffer=(char *)malloc(MAX_LINE);size_t n=0;int ok=buffer&&campaign_all_npc&&test_human_end_limit&&army&&siege&&readable(siege,0x240);
        if(ok)ok=append(buffer,&n,"{\"type\":\"campaign_siege_equipment\",\"request\":\"%s\",\"ok\":true,\"army_identity\":%u,\"siege\":%u,\"options\":[",request,(unsigned int)army,(unsigned int)siege);
        for(unsigned int t=0;ok&&t<4;t++) {
            uint32_t info[8]={0};
            ((void(__attribute__((thiscall)) *)(void *,unsigned int,void *))0x6f1ed8u)((void *)siege,t,info);
            ok=append(buffer,&n,"%s{\"type\":%u,\"available\":%u,\"cost\":%u,\"value\":%u}",t?",":"",t,(unsigned int)((unsigned char *)info)[5],info[2],info[4]);
        }
        unsigned int queued=readable(siege+0x208,4)?u32(siege+0x208):0;if(queued>25)queued=0;
        /* siege+0xc the besieged settlement, +0x10 the army; 0x6f1e0c(siege) the army's build points a turn
         * (a pure calculation from its soldiers and its commander); built equipment as bytes on the army
         * (0x6f218c: ram +0xd1/+0xd5, ladders +0xd0/+0xd4, tower +0xd2/+0xd6, sapping point +0xd3/+0xd7). */
        int points=ok&&u32(siege+0x10)==army?((int(__attribute__((thiscall)) *)(void *))0x6f1e0cu)((void *)siege):-1;
        unsigned char built[8]={0};if(ok)rd(army+0xd0,built,8);
        if(ok)ok=append(buffer,&n,"],\"target\":%u,\"army\":%u,\"build_points\":%d,\"built\":[%u,%u,%u,%u],\"built_total\":[%u,%u,%u,%u],\"turns_besieged\":%u,\"queue_count\":%u,\"queue\":[",
            u32(siege+0xc),u32(siege+0x10),points,built[1],built[0],built[2],built[3],built[5],built[4],built[6],built[7],u32(siege+0x22c),queued);
        for(unsigned int q=0;ok&&q<queued;q++) {
            uintptr_t item=siege+0x14+q*0x14;
            ok=append(buffer,&n,"%s[%u,%u,%u,%u,%u]",q?",":"",u32(item),u32(item+4),u32(item+8),u32(item+12),u32(item+16));
        }
        if(ok)ok=append(buffer,&n,"],\"siege_words\":[");
        for(unsigned int w=0;ok&&w<0x90;w++)ok=append(buffer,&n,"%s%u",w?",":"",u32(siege+4*w));
        if(ok&&append(buffer,&n,"]}\n")) { send_line(buffer);free(buffer);return; }
        free(buffer);valid=0;reason="owned besieging army required";
    }
    else if(valid && action && !strcmp(action,"queue_siege_equipment")) {
        /* The siege scroll's own order (0xc2f45c on an option card): command 7 through the game's
         * command queue, 0xb26084(handle of the army's commander, equipment type 0-3). At most 7 queued,
         * as the scroll allows. The engine validates and builds it over the following turns. */
        uintptr_t army=owned_campaign_army(faction,mj_u32(&object,"army_identity",0)),siege=army?u32(army+0xc8):0;
        uintptr_t character=army?u32(army+0xf0):0;int type=(int)mj_num(&object,"equipment",-1);
        unsigned int queued=siege&&readable(siege+0x208,4)?u32(siege+0x208):99;
        uint32_t handle[4]={(uint32_t)character,character?u32(character+0x84):0,character?u32(character+0x88):0,character?u32(character+0x8c):0};
        if(!campaign_all_npc||!test_human_end_limit||!army||!siege||!character||u32(character+0xe4)!=army||type<0||type>3||queued>=7||
           !((unsigned char(__attribute__((thiscall)) *)(void *))0xb2acf0u)(handle)) {
            valid=0;reason="owned besieging army with a commander, equipment type 0-3 and room in the 7-item queue required";
        } else {
            ((void(__attribute__((thiscall)) *)(void *,int))0xb26084u)(handle,type);
            invoked=1;reason="siege equipment order issued through the stock command queue; verify the siege queue";
        }
    }
    else if(valid && action && !strcmp(action,"siege_scroll_probe")) {
        /* Read-only layout probe of the open siege scroll (for the siege-equipment work): the root's
         * fields, and each card of the options and queue lists with its data block. No input, no order. */
        uintptr_t root=named_campaign_ui("seige_scroll");char *buffer=(char *)malloc(MAX_LINE);size_t n=0;
        int ok=buffer&&root&&campaign_all_npc&&test_human_end_limit;
        #define PROBE_WORDS(address,words) do { for(unsigned int _w=0;ok&&_w<(words);_w++)ok=append(buffer,&n,"%s%u",_w?",":"",readable((address)+4*_w,4)?u32((address)+4*_w):0u); } while(0)
        if(ok)ok=append(buffer,&n,"{\"type\":\"campaign_siege_scroll_probe\",\"request\":\"%s\",\"ok\":true,\"root\":%u,\"root_words\":[",request,(unsigned int)root);
        PROBE_WORDS(root,0x100);
        const char *lists[]={"available_siege_equipment_options","siege_equipment_queue"};
        for(int l=0;ok&&l<2;l++) {
            uintptr_t list=named_campaign_ui(lists[l]);unsigned int count=list?u32(list+0x54):0;uintptr_t array=list?u32(list+0x4c):0;
            if(count>32||(count&&!readable(array,count*4)))count=0;
            ok=append(buffer,&n,"%s,\"%s\":{\"list\":%u,\"cards\":[",l?"":"]",lists[l],(unsigned int)list);
            for(unsigned int i=0;ok&&i<count;i++) {
                uintptr_t card=u32(array+4*i),data=u32(card+0xd8);unsigned char flags=0;rd(card+0x28,&flags,1);
                ok=append(buffer,&n,"%s{\"card\":%u,\"vtable\":%u,\"flags\":%u,\"card_words\":[",i?",":"",(unsigned int)card,u32(card),flags);
                PROBE_WORDS(card+0xc0,0x20);
                if(ok)ok=append(buffer,&n,"],\"data\":%u,\"data_words\":[",(unsigned int)data);
                if(data>0x10000)PROBE_WORDS(data,0x10);
                if(ok)ok=append(buffer,&n,"]}");
            }
            if(ok)ok=append(buffer,&n,"]}");
        }
        #undef PROBE_WORDS
        if(ok&&append(buffer,&n,"}\n")) { send_line(buffer);free(buffer);return; }
        free(buffer);valid=0;reason="open siege scroll in a private model turn required";
    }
    else if(valid && action && !strcmp(action,"peek_threats")) {
        /* For each model faction in the mask, read-only and in its own view only: its settlements
         * (siege flag), its soldiers, and the enemy armies within 3 tiles of its settlements that its
         * own fog and passive detection show. One request replaces three peeks per waiting plan. */
        unsigned int mask=mj_u32(&object,"mask",0);char *buffer=(char *)malloc(MAX_LINE);size_t n=0;
        int ok=buffer&&campaign_all_npc&&test_human_end_limit&&!(mask&~0xfffffu),written=0;
        if(ok)ok=append(buffer,&n,"{\"type\":\"campaign_peek_threats\",\"request\":\"%s\",\"ok\":true,\"factions\":[",request);
        /* Every army-leading character of every faction, read once per request rather than once per
         * waiting faction (2026-12-15 profile: the repeated scan was 127 ms of the 144 ms per call). */
        static struct { uintptr_t character;int x,y,owner; } army_leaders[4096];unsigned int leaders=0;
        for(int other_id=0;ok&&other_id<21;other_id++) {
            uintptr_t other=u32(campaign+0x1bc+4*other_id);if(!other)continue;
            unsigned int count=u32(other+0xf4);if(count>512) { ok=0;break; }
            for(unsigned int i=0;i<count&&leaders<4096;i++) {
                uintptr_t c=owned_campaign_character(other,(int)i);if(!c||!u32(c+0xe4))continue;
                army_leaders[leaders].character=c;army_leaders[leaders].x=(int)u32(c+0xc);army_leaders[leaders].y=(int)u32(c+0x10);
                army_leaders[leaders++].owner=other_id;
            }
        }
        for(int fid=0;ok&&fid<20;fid++) {
            if(!(mask&(1u<<fid))||(fid==hotseat_human&&!campaign_model_human))continue;
            uintptr_t own=u32(campaign+0x1bc+4*fid);if(!own||u32(own+0xa0)!=(unsigned int)fid||!readable(own,0x50c)) { ok=0;break; }
            double t_fog=qpc_ms();
            unsigned int width=0,height=0;unsigned char *fog=copy_faction_fog(own,&width,&height);if(!fog) { ok=0;break; }
            section_ms[0]+=qpc_ms()-t_fog;double t_own=qpc_ms();
            unsigned int cities=u32(own+0x118),soldiers=0;if(cities>256) { free(fog);ok=0;break; }
            uintptr_t seen_armies[1280];unsigned int seen=0;
            #define PEEK_ADD_ARMY(a) do { uintptr_t _a=(a);int _f=0;if(_a&&seen<1280){for(unsigned int _j=0;_j<seen;_j++)if(seen_armies[_j]==_a)_f=1;if(!_f){seen_armies[seen++]=_a;unsigned int _c=u32(_a+AI_ARMY_UNIT_COUNT);uintptr_t _u=u32(_a+AI_ARMY_UNITS);if(_c<=20)for(unsigned int _k=0;_k<_c;_k++)soldiers+=u32(u32(_u+4*_k)+AI_UNIT_START_MEN);}} } while(0)
            unsigned int listed=u32(own+0x100);uintptr_t list=u32(own+0xf8);
            if(listed>512||(listed&&!readable(list,listed*4))) { free(fog);ok=0;break; }
            for(unsigned int i=0;i<listed;i++)PEEK_ADD_ARMY(u32(list+4*i));
            for(unsigned int i=0;i<cities;i++) { uintptr_t city=owned_campaign_city(own,(int)i);if(city)PEEK_ADD_ARMY(u32(city+0x40)); }
            /* The same armies as the armies read: fort garrisons and armies carried by own fleets too. */
            unsigned int forts=u32(own+0x124);if(forts>512) { free(fog);ok=0;break; }
            for(unsigned int i=0;i<forts;i++) { uintptr_t fort=u32(u32(own+0x11c)+4*i);if(fort&&u32(fort+0xe8)==own)PEEK_ADD_ARMY(u32(fort+0x40)); }
            unsigned int actors=u32(own+0xf4);if(actors>512) { free(fog);ok=0;break; }
            for(unsigned int i=0;i<actors;i++) {
                uintptr_t actor=owned_campaign_character(own,(int)i),fleet=actor?u32(actor+0xe4):0;
                if(!actor||u32(u32(actor+0x80))!=3||!fleet)continue;
                uintptr_t cargo=u32(fleet+0xb4);if(cargo&&u32(cargo+0x54)==own&&u32(cargo+0xbc)==fleet)PEEK_ADD_ARMY(cargo);
            }
            #undef PEEK_ADD_ARMY
            section_ms[1]+=qpc_ms()-t_own;double t_cities=qpc_ms();
            ok=append(buffer,&n,"%s{\"faction\":%d,\"soldiers\":%u,\"cities\":[",written++?",":"",fid,soldiers);
            for(unsigned int i=0;ok&&i<cities;i++) {
                uintptr_t city=owned_campaign_city(own,(int)i);char name[96]={0};unsigned char sieges=0;
                if(!city||!rd(u32(city+0x188),name,95)||!rd(city+0x84,&sieges,1)) { ok=0;break; }
                for(unsigned int j=0;name[j];j++)if(name[j]=='"'||name[j]=='\\'||(unsigned char)name[j]<32)name[j]='?';
                ok=append(buffer,&n,"%s{\"name\":\"%s\",\"x\":%u,\"y\":%u,\"under_siege\":%s}",i?",":"",name,u32(city+12),u32(city+16),sieges?"true":"false");
            }
            if(ok)ok=append(buffer,&n,"],\"armies_near\":[");
            section_ms[2]+=qpc_ms()-t_cities;double t_scan=qpc_ms(),t_vis=0;
            int near_written=0;int city_x[256],city_y[256];
            for(unsigned int k=0;k<cities;k++) { uintptr_t city=owned_campaign_city(own,(int)k);city_x[k]=city?(int)u32(city+12):-1000;city_y[k]=city?(int)u32(city+16):-1000; }
            for(unsigned int i=0;ok&&i<leaders;i++) {
                if(army_leaders[i].owner==fid)continue;
                uintptr_t c=army_leaders[i].character;int x=army_leaders[i].x,y=army_leaders[i].y,close_by=0;
                if(x<0||y<0||x>=(int)width||y>=(int)height)continue;
                /* Same set as before: within 3 tiles of an own settlement, visible in the own fog and to passive detection. */
                for(unsigned int k=0;k<cities&&!close_by;k++) {
                    int dx=x-city_x[k],dy=y-city_y[k];if(dx<0)dx=-dx;
                    if(dy<0)dy=-dy;
                    close_by=(dx>dy?dx:dy)<=3;
                }
                if(!close_by||fog[(size_t)y*width+x]<2)continue;
                { double t_v=qpc_ms();int visible=passive_character_visible(own,c);t_vis+=qpc_ms()-t_v;if(!visible)continue; }
                ok=append(buffer,&n,"%s{\"kind\":\"army\",\"faction\":%d,\"x\":%d,\"y\":%d}",near_written++?",":"",army_leaders[i].owner,x,y);
            }
            free(fog);section_ms[3]+=qpc_ms()-t_scan-t_vis;section_ms[4]+=t_vis;
            if(ok)ok=append(buffer,&n,"]}");
        }
        if(++section_calls%10==0)note("peek_threats sections over %u calls: fog %.0f own %.0f cities %.0f scan %.0f visible %.0f ms",section_calls,section_ms[0],section_ms[1],section_ms[2],section_ms[3],section_ms[4]);
        if(ok&&append(buffer,&n,"]}\n")) { send_line(buffer);free(buffer);return; }
        free(buffer);valid=0;reason="read-only model-faction threat summary unavailable";
    }
    else if(valid && action && !strcmp(action,"nearby_targets")) {
        unsigned int width=0,height=0;unsigned char *fog=copy_faction_fog(faction,&width,&height);
        char *buffer=(char *)malloc(MAX_LINE);size_t n=0;int ok=buffer!=NULL,written=0;
        ok=ok&&fog;
        if(ok)ok=append(buffer,&n,"{\"type\":\"campaign_targets\",\"request\":\"%s\",\"ok\":true,\"observation\":\"Native current fog and passive terrain/concealment/detection rules; no reveal/discovery calls. Enemy strength remains unknown.\",\"targets\":[",request);
        for(int fid=0;ok&&fid<21;fid++) {
            uintptr_t other=u32(campaign+0x1bc+4*fid);if(!other||other==faction)continue;
            unsigned int count=u32(other+0x118);if(count>256) { ok=0;break; }
            for(unsigned int i=0;ok&&i<count;i++) {
                uintptr_t city=owned_campaign_city(other,(int)i);int x=(int)u32(city+0xc),y=(int)u32(city+0x10);
                if(!city||x<0||y<0||x>=(int)width||y>=(int)height||fog[(size_t)y*width+x]<2)continue;
                char name[96]={0};if(!rd(u32(city+0x188),name,95)) { ok=0;break; }
                for(unsigned int j=0;name[j];j++)if(name[j]=='"'||name[j]=='\\'||(unsigned char)name[j]<32)name[j]='?';
                ok=append(buffer,&n,"%s{\"kind\":\"city\",\"faction\":%d,\"id\":%u,\"identity\":%u,\"name\":\"%s\",\"x\":%d,\"y\":%d,\"units\":null",written++?",":"",fid,i,(unsigned int)city,name,x,y);
                unsigned char sieges=0;if(!rd(city+0x84,&sieges,1)||sieges>8) { ok=0;break; }
                if(ok)ok=append(buffer,&n,",\"under_siege\":%s,\"siege_count\":%u",sieges?"true":"false",(unsigned int)sieges);
                if(ok)ok=append_city_walls(buffer,&n,city);
                /* Settlement size, as the map model and banner show it for a settlement in view. */
                if(ok&&u32(city+0x1b4)<=5)ok=append(buffer,&n,",\"settlement_level\":%u",u32(city+0x1b4));
                /* The map region the settlement governs (public map knowledge; names a region in diplomacy). */
                if(ok&&u32(city+0x1c4)<200)ok=append(buffer,&n,",\"region\":%u",u32(city+0x1c4));
                if(ok)ok=append_enemy_intelligence(buffer,&n,faction,u32(city+0x40),city);
                if(ok)ok=append(buffer,&n,"}");
            }
            count=u32(other+0xf4);if(count>512) { ok=0;break; }
            for(unsigned int i=0;ok&&i<count;i++) {
                uintptr_t c=owned_campaign_character(other,(int)i);int x=(int)u32(c+0xc),y=(int)u32(c+0x10);
                if(!c||x<0||y<0||x>=(int)width||y>=(int)height||fog[(size_t)y*width+x]<2||!passive_character_visible(faction,c))continue;
                unsigned int kind=u32(u32(c+0x80));
                ok=append(buffer,&n,"%s{\"kind\":\"%s\",\"agent_kind\":%u,\"faction\":%d,\"id\":%u,\"identity\":%u,\"x\":%d,\"y\":%d,\"units\":null",written++?",":"",u32(c+0xe4)?"army":"agent",kind,fid,i,(unsigned int)c,x,y);
                if(ok&&u32(c+0xe4))ok=append_enemy_intelligence(buffer,&n,faction,u32(c+0xe4),0);
                if(ok)ok=append(buffer,&n,"}");
            }
        }
        if(ok&&append(buffer,&n,"]}\n")) { free(fog);send_line(buffer);free(buffer);return; }
        free(fog);free(buffer);valid=0;reason="fog-filtered detected target inventory unavailable";
    }
    else if(valid && action && !strcmp(action,"encounter")) {
        char *buffer=(char *)malloc(MAX_LINE);size_t n=0;int ok=buffer!=NULL,written=0;
        unsigned int movement_count=u32(u32(0x2738348u)+0x6cu+8),battle_count=u32(u32(0x2738338u)+4);
        uintptr_t manager=u32(0x2738488u),array=u32(manager+0x18);unsigned int rcount=u32(manager+0x20);
        int priority=(int32_t)u32(manager+0x58);
        if(movement_count>512||rcount>256)ok=0;
        /* Single pass over UI roots checks for open battle/siege/loot scrolls without five tree walks
         * per poll (peek-v91 profile: 11,465 named_campaign_ui calls / 1,255 ms over 3 rounds). */
        int scroll_open=0,has_post_battle=0;
        for(unsigned int i=0;ok&&i<rcount;i++) {
            uintptr_t widget=u32(array+4*i);char rname[96]={0};
            if(!rd(u32(widget+0x1c),rname,95))continue;
            if(!strcmp(rname,"prebattle_scroll")||!strcmp(rname,"prebattle_siege")||!strcmp(rname,"loot_settlement_scroll"))scroll_open=1;
            else if(!strcmp(rname,"post_battle_scroll")) { scroll_open=1;has_post_battle=1; }
        }
        int pending=scroll_open||original_human_lost||movement_count||battle_count;
        int look_for_choices=scroll_open||u32(manager+0x5c);
        int map_ready=ready_campaign_button("end_turn")!=0;
        if(ok)ok=append(buffer,&n,"{\"type\":\"campaign_encounter\",\"request\":\"%s\",\"ok\":true,\"pending\":%s,\"map_ready\":%s,\"end_turn_ready\":%s,\"movement_queue_count\":%u,\"battle_count\":%u,\"choices\":[",request,pending?"true":"false",map_ready?"true":"false",(!original_human_lost&&map_ready)?"true":"false",movement_count,battle_count);
        for(unsigned int i=0;ok&&look_for_choices&&i<sizeof campaign_choices/sizeof campaign_choices[0];i++) {
            uintptr_t widget=named_campaign_ui(campaign_choices[i]);unsigned char flags=0;
            if(widget&&rd(widget+0x28,&flags,1)&&(flags&0x18)==0x18&&ready_campaign_button(campaign_choices[i]))
                ok=append(buffer,&n,"%s\"%s\"",written++?",":"",campaign_choices[i]);
        }
        if(ok&&(has_post_battle||u32(manager+0x5c))&&ready_postbattle_result())ok=append(buffer,&n,"%s\"post_battle_confirm\"",written++?",":"");
        if(ok&&ready_player_family_reject(campaign,faction))ok=append(buffer,&n,"%s\"player_family_reject\"",written++?",":"");
        uintptr_t notification=ready_test_notification(campaign,faction);
        if(ok)ok=append(buffer,&n,"],\"test_notification\":");
        if(ok)ok=notification?append(buffer,&n,"{\"identity\":%u,\"event_type\":%u}",(unsigned int)notification,u32(notification+0x34c)):append(buffer,&n,"null");
        if(ok)ok=append(buffer,&n,",\"pending_test_report\":")&&append_test_report(buffer,&n,campaign,faction);
        if(ok)ok=append(buffer,&n,",\"campaign_terminal\":")&&append_campaign_terminal(buffer,&n,campaign,faction);
        /* The settlement of a capture whose "settlement taken" choice is still to come (the panel reads it from
         * *(*[0x273834c]+0xa0), 0xb2de4c). A won assault sets it a moment after the result scroll; the capturer must
         * answer before its turn ends, or the queued panel opens in a later turn with this slot cleared (two crashes). */
        if(ok) {
            static uint32_t last_capture_slot;uintptr_t holder=u32(0x273834cu),inner=holder&&readable(holder,4)?u32(holder):0;
            uint32_t slot=inner&&readable(inner,0xb8)?u32(inner+0xa0):0;
            unsigned char cap_done=0;uint32_t cap_old=0,cap_char=0;int cap_owner=-1,local_fid=-1;
            if(slot&&inner&&readable(inner,0xb8)) {
                rd(inner+0xac,&cap_done,1);cap_old=u32(inner+0xa4);cap_char=u32(inner+0xa8);
                uintptr_t owner=readable(slot,0x198)?u32(slot+0x194):0;
                if(owner&&readable(owner,0xa4))cap_owner=(int)u32(owner+0xa0);
                uintptr_t lp=u32(0x2738340u);if(lp&&readable(lp,4))local_fid=(int)u32(lp);
            }
            if(slot!=last_capture_slot) {
                note("capture slot %u -> %u faction=%u turn=%u done=%u city_owner=%d local=%d old_owner=%u char=%u",
                     last_capture_slot,slot,id,turn,(unsigned int)cap_done,cap_owner,local_fid,cap_old,cap_char);
                last_capture_slot=slot;
            }
            ok=append(buffer,&n,",\"capture_pending\":%u",slot);
            if(ok&&slot)ok=append(buffer,&n,",\"capture_detail\":{\"done\":%u,\"city_owner\":%d,\"local_faction\":%d,\"old_owner\":%u,\"char\":%u}",
                (unsigned int)cap_done,cap_owner,local_fid,cap_old,cap_char);
        }
        if(ok) {
            unsigned int rwritten=0;
            if(append(buffer,&n,",\"roots\":[")) {
                for(unsigned int i=0;ok&&i<rcount;i++) {
                    uintptr_t widget=u32(array+4*i);unsigned char flags=0;int8_t level=0;
                    if(!rd(widget+0x28,&flags,1)||!rd(widget+0x2a,&level,1)||(flags&0x18)!=0x18||level<priority)continue;
                    char name[96]={0};rd(u32(widget+0x1c),name,95);
                    for(unsigned int j=0;name[j];j++)if(name[j]=='"'||name[j]=='\\'||(unsigned char)name[j]<32)name[j]='?';
                    ok=append(buffer,&n,"%s{\"name\":\"%s\",\"kind\":%u,\"priority\":%d,\"identity\":%u,\"vtable\":%u,\"event_type\":%d}",rwritten++?",":"",name,u32(widget+4),level,(unsigned int)widget,u32(widget),u32(widget)==0x2a6fe40u?(int)u32(widget+0x34c):-1);
                }
                if(ok)ok=append(buffer,&n,"]");
            } else ok=0;
        }
        if(ok&&append(buffer,&n,"}\n")) { send_line(buffer);free(buffer);return; }
        free(buffer);valid=0;reason="encounter options unavailable";
    }
    else if(valid && action && !strcmp(action,"open_test_report")) {
        uintptr_t icon=pending_test_report(campaign,faction),queued=queued_test_notification(campaign,faction);
        if(queued&&mj_u32(&object,"identity",0)==(unsigned int)queued)icon=queued;
        if(!icon||mj_u32(&object,"identity",0)!=(unsigned int)icon||mj_u32(&object,"event_type",UINT32_MAX)!=u32(icon+0xb0+0x34c)||!test_report_can_open(icon)) {
            valid=0;reason=!icon?"exact unopened known mandatory private report required: no mandatory report icon pending":
                mj_u32(&object,"identity",0)!=(unsigned int)icon?"exact unopened known mandatory private report required: a different report icon is pending":
                mj_u32(&object,"event_type",UINT32_MAX)!=u32(icon+0xb0+0x34c)?"exact unopened known mandatory private report required: event type changed":
                test_report_blocker(icon);
        } else {
            ((unsigned int(__attribute__((thiscall)) *)(void *))0xccdf7cu)((void *)icon);
            invoked=1;reason="ordinary native mandatory report icon left-click invoked; no choice or acknowledgment assumed";
        }
    }
    else if(valid && action && !strcmp(action,"encounter_choice")) {
        const char *choice=mj_str(&object,"choice");uintptr_t widget=0;
        if(choice&&!strcmp(choice,"player_family_reject")) {
            uintptr_t button=ready_player_family_reject(campaign,faction);
            if(!button) { valid=0;reason="exact player family-offer rejection required"; }
            else {
                unsigned int serial=campaign_event_serial;
                ((void(__attribute__((thiscall)) *)(void *))0xc3370cu)((void *)button);
                invoked=1;reason="actual native family-offer rejection callback invoked";
                if(serial==campaign_event_serial&&u32(campaign+0x22c)==faction)campaign_end_pending=0;
            }
        } else if(choice&&!strcmp(choice,"post_battle_confirm")) {
            uintptr_t root=ready_postbattle_result();
            if(!root) { valid=0;reason="exact enabled native result confirmation required"; }
            else {
                /* Normal acceptance commits/returns the battle result before
                 * the base dialog closes. Escape alone skips that branch. */
                ((void(__attribute__((thiscall)) *)(void *,void *,int))0xc9ad4cu)((void *)root,(void *)u32(root+0x68),1);
                invoked=1;reason="native battle result accepted and continued";
            }
        } else {
            if(choice)for(unsigned int i=0;i<sizeof campaign_choices/sizeof campaign_choices[0];i++)if(!strcmp(choice,campaign_choices[i])) { widget=named_campaign_ui(choice);break; }
            unsigned char flags=0;
            if(choice&&!strcmp(choice,"prebattle_fight_button")&&!campaign_fight_battles) { valid=0;reason="fighting campaign battles is not enabled in this session"; }
            else if(!widget||!rd(widget+0x28,&flags,1)||(flags&0x18)!=0x18) {
                uintptr_t scroll=named_campaign_ui("prebattle_scroll"),manager=u32(0x2738488u);
                unsigned char sflags=0;int8_t sprio=0;if(scroll){rd(scroll+0x28,&sflags,1);rd(scroll+0x2a,&sprio,1);}
                uintptr_t battle=u32(AI_BATTLE_PTR);int battle_readable=battle==AI_BATTLE_OBJECT&&readable(battle,AI_SIDE_COUNT+4);
                note("encounter choice refused choice=%s widget=%p vtable=%08x flags=%02x ready=%d scroll=%p scroll_flags=%02x scroll_priority=%d scroll_close=%u stage=%u battles=%u serial=%u ui_priority=%d ui_owner=%u",
                    choice?choice:"(null)",(void *)widget,widget&&readable(widget,4)?u32(widget):0,flags,ready_campaign_button(choice)?1:0,(void *)scroll,sflags,sprio,
                    scroll&&readable(scroll,0x2e0)?u32(scroll+0x2dc):999999,
                    battle_readable?u32(battle+4):99,
                    readable(u32(0x2738338u),8)?u32(u32(0x2738338u)+4):99,campaign_event_serial,
                    manager&&readable(manager,0x60)?(int8_t)u32(manager+0x58):99,
                    manager&&readable(manager,0x60)?u32(manager+0x5c):99);
                valid=0;reason="exact enabled encounter option required";
            }
            else if(invoke_campaign_button(choice)) { invoked=1;reason="ordinary encounter choice requested"; }
            else { valid=0;reason="encounter option blocked by native UI input priority"; }
        }
    }
    else if(valid && action && !strcmp(action,"retain_model_city_policies")) {
        if(!campaign_all_npc||!test_human_end_limit||!hotseat_taken||id>=20||((int)id==hotseat_human&&!campaign_model_human)||
           !model_controller_hold_ready||u32(faction+0xb8)!=1||!ready_campaign_button("end_turn")) {
            valid=0;reason="private active model-owned interactive faction required; original-human policies are preserved";
        } else {
            invoked=1;valid=clear_model_city_automation(faction);
            reason=valid?"all current model-owned cities retain manual construction and recruitment":"model-owned city policy could not be retained; no strategy order allowed";
        }
    }
    else if(valid && action && !strcmp(action,"cities")) {
        unsigned int count=u32(faction+0x118);char *buffer=(char *)malloc(MAX_LINE);size_t n=0;int ok=buffer&&count<=256;
        index_region_settlements(u32(u32(0x27381f0u)));
        if(ok)ok=append(buffer,&n,"{\"type\":\"campaign_cities\",\"request\":\"%s\",\"ok\":true,\"faction\":%u,\"money\":%d,\"turn\":%u,\"serial\":%u",request,id,balance,turn,campaign_event_serial);
        {   /* The faction treasury (faction+0x504; 0x4F27E0 adds an amount to the money at +4 and to
             * category c of the current slot: int[3 + slot*22 + c], slot at int[0xE0]). Raw, while the
             * categories are matched to the settlement rows. */
            uint32_t t[0xe1];
            if(ok&&rd(faction+0x504,t,sizeof t)&&t[0]==(uint32_t)faction&&t[0xe0]<10) {
                ok=append(buffer,&n,",\"treasury_word2\":%d,\"treasury_slot\":%u,\"treasury\":[",(int)t[2],t[0xe0]);
                for(int i=3;ok&&i<0xe0;i++)ok=append(buffer,&n,"%s%d",i>3?",":"",(int)t[i]);
                if(ok)ok=append(buffer,&n,"]");
            }
        }
        if(ok)ok=append(buffer,&n,",\"cities\":[");
        for(unsigned int i=0;ok&&i<count;i++) {
            uintptr_t city=owned_campaign_city(faction,(int)i);char name[96]={0};
            if(!city||!rd(u32(city+0x188),name,95)) { ok=0;break; }
            for(unsigned int j=0;name[j];j++)if(name[j]=='"'||name[j]=='\\'||(unsigned char)name[j]<32) { ok=0;break; }
            uintptr_t army=u32(city+0x40);
            if(ok)ok=append(buffer,&n,"%s{\"id\":%u,\"identity\":%u,\"name\":\"%s\",\"x\":%u,\"y\":%u,\"garrison_units\":%u,\"garrison_army\":%s",i?",":"",i,(unsigned int)city,name,u32(city+0xc),u32(city+0x10),army?u32(army+AI_ARMY_UNIT_COUNT):0u,army?"true":"false");
            if(ok)ok=append_city_economy(buffer,&n,city,faction);
            if(ok)ok=append_city_trade(buffer,&n,city);
            if(ok)ok=append_city_queues(buffer,&n,city);
            if(ok)ok=append_city_buildings(buffer,&n,city);
            if(ok)ok=append_city_governance(buffer,&n,city,faction);
            uintptr_t policy=u32(city+0xa74);unsigned int automation=u32(policy+0x60);
            int policy_known=policy&&readable(policy,0x64)&&((automation>>8)&255u)<=1&&((automation>>16)&255u)<=1;
            if(ok)ok=append(buffer,&n,",\"auto_construction\":%s,\"auto_recruitment\":%s",!policy_known?"null":automation&0x00010000u?"true":"false",!policy_known?"null":automation&0x00000100u?"true":"false");
            unsigned char sieges=0;
            if(ok&&rd(city+0x84,&sieges,1)&&sieges<=8)ok=append(buffer,&n,",\"under_siege\":%s,\"siege_count\":%u,\"siege_duration\":%u",sieges?"true":"false",(unsigned int)sieges,u32(city+0x8c));
            if(ok)ok=append(buffer,&n,"}");
        }
        region_names_ready=0;
        if(ok&&append(buffer,&n,"]}\n")) { send_line(buffer);free(buffer);return; }
        free(buffer);valid=0;reason="owned city inventory could not be read exactly";
    }
    else if(valid && action && !strcmp(action,"demolition_options")) {
        int index=(int)mj_num(&object,"city",-1);uintptr_t city=owned_campaign_city(faction,index);unsigned int count=u32(city+0x704);
        char *buffer=(char *)malloc(MAX_LINE);size_t n=0;int ok=buffer&&city&&count<=64;
        if(ok)ok=append(buffer,&n,"{\"type\":\"campaign_demolition_options\",\"request\":\"%s\",\"ok\":true,\"city\":%d,\"city_identity\":%u,\"execution_admitted\":%s,\"options\":[",request,index,(unsigned int)city,campaign_all_npc&&test_human_end_limit?"true":"false");
        for(unsigned int i=0;ok&&i<count;i++) {
            uintptr_t building=u32(city+0x604+4*i),definition=u32(building+0x2c);char name[96]={0};unsigned char level=0;
            if(u32(building+0x60)!=city||u32(u32(building)+0x14)!=0x6df37cu||!rd(u32(definition+0x68),name,95)||!rd(building+0x30,&level,1)||level>16) { ok=0;break; }
            for(unsigned int j=0;name[j];j++)if(!((name[j]>='a'&&name[j]<='z')||(name[j]>='A'&&name[j]<='Z')||(name[j]>='0'&&name[j]<='9')||name[j]=='_')) { ok=0;break; }
            if(!ok)break;
            int allowed=((unsigned char(__attribute__((thiscall)) *)(void *))0x5e4578u)((void *)building)!=0;
            unsigned int refund=allowed?((unsigned int(__attribute__((thiscall)) *)(void *))0x5e4538u)((void *)building):0;
            uint32_t reference[4]={(uint32_t)building,u32(building+0x20),u32(building+0x24),u32(building+0x28)};char digest[65];
            int bound=((unsigned char(__attribute__((thiscall)) *)(void *))0xb2acf0u)(reference)!=0;
            if(!bound||!hash_memory_bytes(reference,sizeof reference,digest)) { ok=0;break; }
            ok=append(buffer,&n,"%s{\"id\":%u,\"identity\":%u,\"type\":\"%s\",\"level\":%u,\"health_raw\":%d,\"native_can_demolish\":%s,\"native_refund\":%u,\"native_ref_sha256\":\"%s\"}",i?",":"",i,(unsigned int)building,name,(unsigned int)level,(int32_t)u32(building+0x4c),allowed?"true":"false",refund,digest);
        }
        if(ok&&append(buffer,&n,"]}\n")) { send_line(buffer);free(buffer);return; }
        free(buffer);valid=0;reason="complete owned native demolition quote layout unavailable; no execution admitted";
    }
    else if(valid && action && !strcmp(action,"probe_demolish_building")) {
        int index=(int)mj_num(&object,"city",-1);uintptr_t city=owned_campaign_city(faction,index),building=0;
        unsigned int count=u32(city+0x704),wanted=mj_u32(&object,"identity",0);const char *expected=mj_str(&object,"building"),*hash=mj_str(&object,"native_ref_sha256");
        if(count<=64)for(unsigned int i=0;i<count;i++)if(u32(city+0x604+4*i)==wanted)building=wanted;
        uint32_t city_reference[4],reference[4]={0};char name[96]={0},digest[65];unsigned int refund=0;
        int safe=campaign_all_npc&&test_human_end_limit&&city&&building&&u32(city+0x194)==faction&&u32(building+0x60)==city&&
            mj_u32(&object,"city_identity",0)==city&&u32(u32(building)+0x14)==0x6df37cu&&u32(u32(0x2738480u)+0x16c)==city&&
            rd(u32(u32(building+0x2c)+0x68),name,95)&&expected&&!strcmp(name,expected)&&
            *(unsigned char *)(building+0x30)==mj_u32(&object,"level",UINT32_MAX)&&
            ((unsigned char(__attribute__((thiscall)) *)(void *))0x5e4578u)((void *)building);
        if(safe) {
            reference[0]=(uint32_t)building;reference[1]=u32(building+0x20);reference[2]=u32(building+0x24);reference[3]=u32(building+0x28);
            refund=((unsigned int(__attribute__((thiscall)) *)(void *))0x5e4538u)((void *)building);
            ((void(__attribute__((thiscall)) *)(void *,void *))0xb2c364u)(city_reference,(void *)city);
            safe=hash&&refund==mj_u32(&object,"refund",UINT32_MAX)&&hash_memory_bytes(reference,sizeof reference,digest)&&!strcmp(hash,digest)&&
                ((unsigned char(__attribute__((thiscall)) *)(void *))0xb2acf0u)(reference)&&
                ((unsigned char(__attribute__((thiscall)) *)(void *))0xb2acf0u)(city_reference);
        }
        if(!safe) { valid=0;reason="exact private owned selected-city/building lifetime and native demolition quote required; no command invoked"; }
        else {
            ((void(__attribute__((thiscall)) *)(void *,uint32_t,uint32_t,uint32_t,uint32_t))0xb2cd00u)(city_reference,reference[0],reference[1],reference[2],reference[3]);
            invoked=1;reason="stock private demolition command submitted; actual level/removal and exact native refund must be observed";
        }
    }
    else if(valid && action && !strcmp(action,"tax_options")) {
        uintptr_t city=owned_campaign_city(faction,(int)mj_num(&object,"city",-1));int enabled=0;
        if(!owned_tax_control(city,&enabled)) { valid=0;reason="exact owned tax control with four matching native choices required"; }
        else {
            static const char *labels[]={"low","normal","high","very_high"};char reply[768];size_t n=0;
            int ok=append(reply,&n,"{\"type\":\"campaign_tax_options\",\"request\":\"%s\",\"ok\":true,\"city_identity\":%u,\"current_level\":%u,\"options\":[",request,(unsigned int)city,u32(city+0xac8));
            for(unsigned int i=0;ok&&i<4;i++)ok=append(reply,&n,"%s{\"level\":%u,\"name\":\"%s\",\"enabled\":%s}",i?",":"",i,labels[i],enabled?"true":"false");
            if(ok&&append(reply,&n,"]}\n")) { send_line(reply);return; }
            valid=0;reason="tax option serialization failed";
        }
    }
    else if(valid && action && !strcmp(action,"set_city_tax_native")) {
        /* The stock tax setter 0x5ce80c, as the native AI's tax manager (0x51a918) calls it, without the
         * settlement panel: tax was settable in 928/928 panel catalogs (2026-12-14). Same identity,
         * current-level and money checks as set_city_tax. */
        uintptr_t city=owned_campaign_city(faction,(int)mj_num(&object,"city",-1));
        unsigned int level=mj_u32(&object,"level",UINT32_MAX),before=mj_u32(&object,"from_level",UINT32_MAX);
        if(!city||level>3||before!=u32(city+0xac8)||level==before||mj_u32(&object,"identity",0)!=(uint32_t)city) { valid=0;reason="exact owned settlement, identity and unchanged current level required"; }
        else {
            ((void(__attribute__((thiscall)) *)(void *,int))0x5ce80cu)((void *)city,(int)level);invoked=1;
            valid=u32(city+0xac8)==level&&(int32_t)u32(faction+0x508)==balance;
            reason=valid?"stock tax setter committed and native settlement stats recalculated":"tax invocation needs effect reconciliation; no retry";
            note("native tax effect city=%u before=%u after=%u",(unsigned int)city,before,u32(city+0xac8));
        }
    }
    else if(valid && action && !strcmp(action,"set_city_tax")) {
        uintptr_t city=owned_campaign_city(faction,(int)mj_num(&object,"city",-1));int enabled=0;
        unsigned int level=mj_u32(&object,"level",UINT32_MAX),before=mj_u32(&object,"from_level",UINT32_MAX);
        if(!owned_tax_control(city,&enabled)||!enabled||level>3||before!=u32(city+0xac8)||level==before||
           mj_u32(&object,"identity",0)!=(uint32_t)city) { valid=0;reason="exact owned enabled tax control, identity and unchanged current level required"; }
        else {
            ((void(__attribute__((thiscall)) *)(void *,int))0x5ce80cu)((void *)city,(int)level);invoked=1;
            valid=u32(city+0xac8)==level&&(int32_t)u32(faction+0x508)==balance;
            reason=valid?"stock tax setter committed and native settlement stats recalculated":"tax invocation needs effect reconciliation; no retry";
            note("tax effect city=%u before=%u after=%u money_before=%d money_after=%d",(unsigned int)city,before,u32(city+0xac8),balance,(int32_t)u32(faction+0x508));
        }
    }
    else if(valid && action && !strcmp(action,"set_heir")) {
        /* The family tree's set_heir_button path (family_tree_scroll handler
         * 0xbf9d5e): stock command wrapper 0xb29af0 on the faction -> 0x4e0848. */
        uintptr_t character=owned_campaign_character(faction,(int)mj_num(&object,"character",-1)),named=character?u32(character+0x78):0,before=u32(faction+0xb0);
        if(!character||mj_u32(&object,"identity",0)!=(uint32_t)character||mj_u32(&object,"named_record_identity",0)!=(uint32_t)named||
           !heir_eligible(character,faction)||named==before||!ready_campaign_button("end_turn")) {
            valid=0;reason="exact owned eligible family member who is not already heir, on an interactive map, required";
        } else {
            uint32_t owner[1]={(uint32_t)faction};
            ((void(__attribute__((thiscall)) *)(void *,void *))0xb29af0u)(owner,(void *)named);invoked=1;
            valid=u32(faction+0xb0)==named;
            reason=valid?"stock set-heir command applied; faction heir changed":"set-heir invocation needs effect reconciliation; no retry";
            note("set heir faction=%u before=%u requested=%u after=%u",id,(unsigned int)before,(unsigned int)named,u32(faction+0xb0));
        }
    }
    else if(valid && action && !strcmp(action,"leader_traits")) {
        uintptr_t leader=u32(faction+0xac),roster=u32(faction+0xe0);unsigned int count=u32(faction+0xe8);int found=0;
        if(count<=4096&&readable(roster,count*4))for(unsigned int i=0;i<count;i++)if(u32(roster+4*i)==leader)found=1;
        if(!leader) {
            char reply[256];snprintf(reply,sizeof reply,"{\"type\":\"campaign_leader_traits\",\"request\":\"%s\",\"ok\":true,\"phase\":\"no-leader\",\"traits\":null}\n",request);send_line(reply);return;
        }
        if(!found||u32(leader+0x18c)!=faction) { valid=0;reason="current owned faction leader and named roster required"; }
        else if((u32(leader+0x1e0)&9)!=9) {
            char reply[256];snprintf(reply,sizeof reply,"{\"type\":\"campaign_leader_traits\",\"request\":\"%s\",\"ok\":true,\"phase\":\"inactive-leader\",\"traits\":null}\n",request);send_line(reply);return;
        }
        else {
            char *buffer=(char *)malloc(MAX_LINE);size_t n=0;int ok=buffer!=NULL,written=0;
            uintptr_t head=u32(leader+0x108),tail=u32(leader+0x10c),node=head,previous=0,seen[1024];unsigned int visited=0;
            if(ok)ok=append(buffer,&n,"{\"type\":\"campaign_leader_traits\",\"request\":\"%s\",\"ok\":true,\"phase\":\"observed\",\"record_identity\":%u,\"traits\":{",request,(unsigned int)leader);
            while(ok&&node) {
                int duplicate=0;for(unsigned int i=0;i<visited;i++)if(seen[i]==node)duplicate=1;
                if(duplicate||visited>=1024||!readable(node,12)||u32(node+4)!=previous) { ok=0;break; }seen[visited++]=node;
                uintptr_t trait=u32(node),entry=u32(trait),level=u32(trait+4);unsigned int rank=u32(level);char name[96]={0};
                if(!readable(trait,12)||!readable(entry,8)||!readable(level,4)||!rd(u32(entry+4),name,sizeof name)||!memchr(name,0,sizeof name)||!name[0]||rank>10) { ok=0;break; }
                for(unsigned int i=0;name[i];i++)if(!((name[i]>='A'&&name[i]<='Z')||(name[i]>='a'&&name[i]<='z')||name[i]=='_'||(i&&name[i]>='0'&&name[i]<='9'))) { ok=0;break; }
                if(!ok)break;
                ok=append(buffer,&n,"%s\"%s\":{\"level\":%u,\"points\":%d}",written++?",":"",name,rank,(int32_t)u32(trait+8));
                previous=node;node=u32(node+8);
            }
            if(previous!=tail||u32(faction+0xac)!=leader||u32(leader+0x108)!=head||u32(leader+0x10c)!=tail)ok=0;
            if(ok&&append(buffer,&n,"}}\n")) { send_line(buffer);free(buffer);return; }
            free(buffer);valid=0;reason="owned leader trait chain unavailable or changed";
        }
    }
    else if(valid && action && !strcmp(action,"diplomacy_click_term")) {
        uintptr_t root=named_campaign_ui("diplomacy_scroll"),row=mj_u32(&object,"row_identity",0);unsigned int side=mj_u32(&object,"list",UINT32_MAX),type=mj_u32(&object,"term_type",UINT32_MAX);
        unsigned char flags=0,selected=0,legal=0;int found=0;int8_t priority=0;uintptr_t manager=u32(0x2738488u);
        uintptr_t rows[256];unsigned int count=negotiation_rows(root,rows);
        if(count<=256&&side<2)for(unsigned int i=0;i<count;i++)if(rows[i]==row)found=1;
        rd(row+0x8e,&selected,1);rd(row+0x8f,&legal,1);
        if(!campaign_all_npc||u32(root)!=0x2a3ada0u||mj_u32(&object,"root_identity",0)!=(uint32_t)root||
           u32(root+0x318)!=id||u32(root+0x314)!=1||u32(root+0x314)!=mj_u32(&object,"mode",UINT32_MAX)||
           !rd(root+0x28,&flags,1)||(flags&0x18)!=0x18||!rd(root+0x2a,&priority,1)||priority<(int32_t)u32(manager+0x58)||
           !found||side!=(selected?1u:0u)||u32(row+4)!=0x26||u32(row)!=0x2a39840u||u32(row+0x80)!=type||type>11||type==10||(type>=4&&type<=7)||
           u32(row+0x84)!=UINT32_MAX||u32(row+0x88)!=UINT32_MAX||selected!=mj_u32(&object,"selected",UINT32_MAX)||(!selected&&!legal)||
           u32(u32(root)+0x118)!=0xbebd18u) { valid=0;reason="exact owned active legal simple negotiation term required"; }
        else {
            ((void(__attribute__((thiscall)) *)(void *,void *,int))0xbebd18u)((void *)root,(void *)row,1);
            invoked=1;reason="ordinary negotiation term click issued; no proposal sent";
        }
    }
    else if(valid && action && !strcmp(action,"diplomacy_set_amount")) {
        /* Terms with an amount, set as the scroll's own amount choice does (0xbebd18): the proposal's stock setters
         * (payment 0x5aef30/0x5aef48, tribute 0x5aeebc/0x5aeef4, region 0x5aef60/0x5af0e4; side 0 = the proposer
         * gives), then the scroll's refresh (+0x180 on root+0x2e4, 0xbf175c). The setters validate ownership. */
        uintptr_t root=named_campaign_ui("diplomacy_scroll"),manager=u32(0x2738488u),proposal=root+0x318;unsigned char flags=0;int8_t priority=0;
        const char *term=mj_str(&object,"term");unsigned int side=mj_u32(&object,"side",UINT32_MAX),amount=mj_u32(&object,"amount",0),turns=mj_u32(&object,"turns",0);
        uintptr_t settlement=mj_u32(&object,"settlement_identity",0);unsigned int region=UINT32_MAX;
        if(settlement&&readable(settlement,0x1c8))region=u32(settlement+0x1c4);
        int kind=term?(!strcmp(term,"payment")?6:!strcmp(term,"tribute")?7:!strcmp(term,"region")?5:-1):-1;
        if(!campaign_all_npc||u32(root)!=0x2a3ada0u||mj_u32(&object,"root_identity",0)!=(uint32_t)root||u32(root+0x318)!=id||u32(root+0x314)!=1||
           !rd(root+0x28,&flags,1)||(flags&0x18)!=0x18||!rd(root+0x2a,&priority,1)||priority<(int32_t)u32(manager+0x58)||u32(u32(root)+0x118)!=0xbebd18u||
           kind<0||side>1||(kind==6&&(amount==0||amount>1000000u||(side==0&&amount>u32(faction+0x508))))||
           (kind==7&&(amount==0||amount>100000u||turns==0||turns>50))||(kind==5&&region>=200)) { valid=0;reason="exact owned active negotiation and a bounded amount term required"; }
        else {
            typedef void(__attribute__((thiscall)) *one_fn)(void *,unsigned int);typedef void(__attribute__((thiscall)) *two_fn)(void *,unsigned int,unsigned int);
            if(kind==6)((one_fn)(side?0x5aef48u:0x5aef30u))((void *)proposal,amount);
            else if(kind==7)((two_fn)(side?0x5aeef4u:0x5aeebcu))((void *)proposal,amount,turns);
            else ((one_fn)(side?0x5af0e4u:0x5aef60u))((void *)proposal,region);
            uintptr_t view=u32(root+0x2e4);unsigned char fresh=0;rd(root+0x2ec,&fresh,1);
            if(view)((void(__attribute__((thiscall)) *)(void *,void *,int))u32(u32(view)+0x180))((void *)view,(void *)proposal,fresh==0);
            ((void(__attribute__((thiscall)) *)(void *,void *))0xbf175cu)((void *)root,(void *)proposal);
            int set=kind==6?u32(proposal+(side?0x34:0x30))==amount:kind==7?(u32(proposal+(side?0x3c:0x38))==amount&&u32(proposal+(side?0x44:0x40))==turns):
                ((u32(proposal+(side?0x74:0x54)+4*(region>>5))>>(region&31))&1);
            invoked=1;valid=set;reason=set?"stock proposal amount term set":"stock setter refused the amount term (ownership or bounds)";
        }
    }
    else if(valid && action && !strcmp(action,"diplomacy_model_status")) {
        char reply[768];snprintf(reply,sizeof reply,"{\"type\":\"campaign_diplomacy_model_status\",\"request\":\"%s\",\"ok\":true,\"sequence\":%u,\"armed\":%s,\"binding_accepted\":%s,\"source_faction\":%u,\"target_faction\":%u,\"decision\":%d,\"expected_sha256\":\"%s\",\"observed_sha256\":\"%s\",\"receiver_swaps\":%u,\"receiver_skips\":%u}\n",request,model_diplomacy.sequence,model_diplomacy.armed?"true":"false",model_diplomacy.binding_accepted?"true":"false",model_diplomacy.source,model_diplomacy.target,model_diplomacy.decision,model_diplomacy.expected,model_diplomacy.observed,model_receiver_swaps,model_receiver_skips);send_line(reply);return;
    }
    else if(valid && action && !strcmp(action,"human_diplomacy_requests")) {
        char *reply=(char *)malloc(MAX_LINE);size_t n=0;int ok=reply!=NULL;
        if(ok)ok=append(reply,&n,"{\"type\":\"campaign_human_diplomacy\",\"request\":\"%s\",\"ok\":true,\"human_faction\":%d,\"answers_applied\":%u,\"requests\":[",request,hotseat_human,human_answer_applied);
        for(unsigned int i=0;ok&&i<human_request_count;i++)
            ok=append(reply,&n,"%s{\"sequence\":%u,\"source\":%u,\"target\":%u,\"turn\":%u,\"signature\":\"%s\"}",i?",":"",human_requests[i].sequence,human_requests[i].source,human_requests[i].target,human_requests[i].turn,human_requests[i].signature);
        if(ok)ok=append(reply,&n,"],\"answers\":[");
        for(unsigned int i=0;ok&&i<human_answer_count;i++)
            ok=append(reply,&n,"%s{\"source\":%u,\"target\":%u,\"turn\":%u,\"decision\":%u,\"used\":%s,\"signature\":\"%s\"}",i?",":"",human_answers[i].source,human_answers[i].target,human_answers[i].turn,human_answers[i].decision,human_answers[i].used?"true":"false",human_answers[i].signature);
        if(ok&&append(reply,&n,"]}\n")) { send_line(reply);free(reply);return; }
        free(reply);valid=0;reason="human diplomacy record unavailable";
    }
    else if(valid && action && !strcmp(action,"register_human_diplomacy_answer")) {
        /* Bridge state only (no game mutation): the answer a model faction gives to the human's terms, applied when
         * the human proposes them; re-registered by the harness after a restart from its own records. */
        unsigned int target=mj_u32(&object,"target_faction",UINT32_MAX),answer_turn=mj_u32(&object,"answer_turn",UINT32_MAX);
        const char *signature=mj_str(&object,"signature"),*choice=mj_str(&object,"choice"),*message=mj_str(&object,"message");
        if(!campaign_all_npc||!test_human_end_limit||hotseat_human<0||target>=20||target==(unsigned int)hotseat_human||answer_turn==UINT32_MAX||
           !signature||!*signature||strlen(signature)>=256||!choice||(strcmp(choice,"accept")&&strcmp(choice,"reject"))) { valid=0;reason="exact human-diplomacy answer required"; }
        else {
            int slot=-1;
            for(unsigned int i=0;i<human_answer_count;i++)if(human_answers[i].target==target&&!strcmp(human_answers[i].signature,signature)) { slot=(int)i;break; }
            if(slot<0) {
                if(human_answer_count==64) { memmove(human_answers,human_answers+1,63*sizeof *human_answers);human_answer_count=63; }
                slot=(int)human_answer_count++;
            }
            human_diplomacy_answer *a=&human_answers[slot];memset(a,0,sizeof *a);
            a->source=(uint32_t)hotseat_human;a->target=target;a->turn=answer_turn;a->decision=!strcmp(choice,"accept")?4u:3u;
            strcpy(a->signature,signature);
            /* minijson strings hold 127 characters: the message comes in parts message, message1, message2. */
            char text[400]={0};snprintf(text,sizeof text,"%s%s%s",message?message:"",mj_str(&object,"message1")?mj_str(&object,"message1"):"",mj_str(&object,"message2")?mj_str(&object,"message2"):"");
            if(!text[0])snprintf(text,sizeof text,"%s",a->decision==4?"We accept these terms.":"We reject these terms.");
            for(unsigned int i=0;i<299&&text[i];i++)a->message[i]=(WCHAR)(unsigned char)text[i];
            char reply[256];snprintf(reply,sizeof reply,"{\"type\":\"campaign_human_diplomacy_answer\",\"request\":\"%s\",\"ok\":true,\"slot\":%d}\n",request,slot);
            note("human diplomacy answer registered target=%u turn=%u signature=%s decision=%u",target,answer_turn,signature,a->decision);
            send_line(reply);return;
        }
    }
    else if(valid && action && !strcmp(action,"diplomacy_policy_status")) {
        char reply[512];snprintf(reply,sizeof reply,"{\"type\":\"campaign_diplomacy_policy_status\",\"request\":\"%s\",\"ok\":true,\"sequence\":%u,\"source_faction\":%u,\"target_faction\":%u,\"native_result\":%d,\"policy_replaced\":%s}\n",request,diplomacy_policy_sequence,diplomacy_policy_source,diplomacy_policy_target,diplomacy_policy_result,diplomacy_policy_last_replaced?"true":"false");send_line(reply);return;
    }
    else if(valid && action && (!strcmp(action,"probe_offer_diplomacy")||!strcmp(action,"submit_diplomacy_model_reply"))) {
        int model_reply=!strcmp(action,"submit_diplomacy_model_reply");
        uintptr_t root=named_campaign_ui("diplomacy_scroll"),rows[256];unsigned int count=negotiation_rows(root,rows),mask=0;
        unsigned int peer=mj_u32(&object,"target_faction",UINT32_MAX);int simple=count<=256;unsigned char flags=0,button_flags=0;int8_t priority=0;uintptr_t manager=u32(0x2738488u);
        for(unsigned int i=0;simple&&i<count;i++) {
            unsigned char selected=0;rd(rows[i]+0x8e,&selected,1);if(!selected)continue;
            unsigned int type=u32(rows[i]+0x80);
            /* Terms without amounts or regions: alliance0, ceasefire1, military access2, trade rights3, map information9,
             * protectorate11, and the engine's own demand rows: "Name your price to our reasonable demands"12, which it
             * adds when one side only asks, and "Accept or we will attack"8, offered once there is a demand. */
            if(type>12||!((1u<<type)&0x1b0fu)||u32(rows[i]+0x84)!=UINT32_MAX||u32(rows[i]+0x88)!=UINT32_MAX) {
                /* An amount row (payment, tribute, region) shown for amounts set by diplomacy_set_amount, or the engine's
                 * own demand rows (8, 12), which carry values (e.g. "Something suitable in return for our offer", 12
                 * with 0/0, added when a proposal only gives: cheap-natural-20r-v1-x1 turn 34). */
                if((type<5||type>8)&&type!=12) { simple=0;break; }
            }
            mask|=1u<<type;
        }
        /* Amounts set in the proposal count as terms even when the scroll shows no row for them. */
        if(u32(root+0x318+0x30)||u32(root+0x318+0x34))mask|=1u<<6;
        if(u32(root+0x318+0x38)||u32(root+0x318+0x3c))mask|=1u<<7;
        /* Region bitsets: 200 map regions from +0x54 (proposer gives) and +0x74 (other gives); the words past
         * region 200 hold other data. */
        for(unsigned int r=0;r<200;r++)if(((u32(root+0x318+0x54+4*(r>>5))>>(r&31))&1)||((u32(root+0x318+0x74+4*(r>>5))>>(r&31))&1)) { mask|=1u<<5;break; }
        if(!test_human_end_limit||!campaign_all_npc||!simple||!mask||mask!=mj_u32(&object,"term_mask",0)||
           peer>=20||peer==(unsigned int)hotseat_human||peer==id||u32(root)!=0x2a3ada0u||
           mj_u32(&object,"root_identity",0)!=(uint32_t)root||u32(root+0x318)!=id||u32(root+0x31c)!=peer||u32(root+0x314)!=1||
           !rd(root+0x28,&flags,1)||(flags&0x18)!=0x18||!rd(root+0x2a,&priority,1)||priority<(int32_t)u32(manager+0x58)||
           !u32(root+0x2dc)||!rd(u32(root+0x308)+0x28,&button_flags,1)||(button_flags&0x18)!=0x18||
           !u32(root+0x308)||u32(u32(root)+0x118)!=0xbebd18u) {
            uintptr_t button=u32(root+0x308);unsigned char bflags=0;int bread=button&&rd(button+0x28,&bflags,1);
            note("diplomacy proposal refused action=%s model=%d simple=%d count=%u mask=%u requested=%u limit=%d all_npc=%d peer=%u hotseat=%d id=%u root=%p vtable=%08x event=%08x root_id=%u source=%u target=%u mode=%u flags=%02x flags_r=%d priority=%d manager_priority=%d open=%u button=%p button_readable=%d button_flags=%02x",
                action,model_reply,simple,count,mask,mj_u32(&object,"term_mask",0),test_human_end_limit,campaign_all_npc,peer,hotseat_human,id,(void *)root,
                root&&readable(root,4)?u32(root):0,root&&readable(root,4)?u32(u32(root)+0x118):0,mj_u32(&object,"root_identity",0),
                root?u32(root+0x318):0,root?u32(root+0x31c):0,root?u32(root+0x314):0,flags,flags?1:0,priority,manager?(int32_t)u32(manager+0x58):-1,
                root?u32(root+0x2dc):0,(void *)button,bread?1:0,bflags);
            valid=0;reason="exact private NPC-only simple proposal required for policy observation";
        }
        else {
            char expected[65]={0};const char *digest=mj_str(&object,"proposal_sha256"),*choice=mj_str(&object,"choice");
            if(model_reply&&(model_diplomacy.armed||!digest||strlen(digest)!=64||!canonical_proposal_hash(root+0x318,expected)||strcmp(expected,digest)||
               !choice||(strcmp(choice,"accept")&&strcmp(choice,"reject")))) { valid=0;reason="one exact unchanged draft and an explicit NPC model reply required"; }
            else {
                if(!diplomacy_policy_observer_ready)diplomacy_policy_observer_ready=install_diplomacy_policy_observer();
                if(!model_receiver_ready)model_receiver_ready=install_model_receiver();
                if(!diplomacy_policy_observer_ready||!model_receiver_ready) { valid=0;reason="native diplomacy policy observer or model receiver binding unavailable"; }
                else {
                    if(model_reply) {
                        model_diplomacy.source=id;model_diplomacy.target=peer;model_diplomacy.turn=turn;model_diplomacy.serial=campaign_event_serial;
                        model_diplomacy.decision=!strcmp(choice,"accept")?4:3;model_diplomacy.binding_accepted=0;
                        memcpy(model_diplomacy.expected,expected,65);model_diplomacy.observed[0]=0;rd(root+0x318,model_diplomacy.prefix,sizeof model_diplomacy.prefix);model_diplomacy.armed=1;
                    }
                    ((void(__attribute__((thiscall)) *)(void *,void *,int))0xbebd18u)((void *)root,(void *)u32(root+0x308),1);
                    invoked=1;reason=model_reply?"bound NPC model response armed; ordinary proposal issued once":"stock NPC proposal issued once; native policy is observed without replacement";
                }
            }
        }
    }
    else if(valid && take_human && action && !strcmp(action,"take_human_turn")) {
        if(hotseat_human<0)hotseat_human=(int)id;
        if(hotseat_human!=(int)id||!clear_model_city_automation(faction)) { valid=0;reason="original human or its manual city policies are unqualified"; }
        else { hotseat_target=(int)id;hotseat_taken=1;hotseat_complete=0;invoked=1;reason="original human turn handed to the model; no switch"; }
    }
    else if(valid && action && !strcmp(action,"decline_incoming_diplomacy")) {
        /* Stock AI proposal to the inactive human: mode5, parties NPC->human,
         * answered with the ordinary decline button. After the reply the
         * negotiation is finished (mode0, parties human->NPC) and only the
         * ordinary scroll close remains, the same event as close_diplomacy. */
        uintptr_t root=named_campaign_ui("diplomacy_scroll"),manager=u32(0x2738488u);unsigned char flags=0;int8_t priority=0;
        int visible=root&&readable(root,0x320)&&u32(root)==0x2a3ada0u&&rd(root+0x28,&flags,1)&&(flags&0x18)==0x18&&
            rd(root+0x2a,&priority,1)&&priority>=(int32_t)u32(manager+0x58);
        unsigned int mode=visible?u32(root+0x314):UINT32_MAX,a=visible?u32(root+0x318):UINT32_MAX,b=visible?u32(root+0x31c):UINT32_MAX;
        if(visible)note("native incoming negotiation check root=%u mode=%u parties=%u,%u current=%u human=%d",(unsigned int)root,mode,a,b,id,hotseat_human);
        if(!campaign_native_npc||!visible) { valid=0;reason="visible incoming NPC-to-human negotiation required"; }
        else if(mode==5&&a==id&&b==(unsigned int)hotseat_human) {
            if(!ready_campaign_button("diplomacy_decline_offer_button")) { valid=0;reason="incoming proposal decline button is not ready"; }
            else {
                invoked=invoke_campaign_button("diplomacy_decline_offer_button");valid=invoked;
                reason=invoked?"ordinary incoming proposal decline invoked; no acceptance":"decline button changed before invocation";
            }
        }
        else if(mode==0&&a==(unsigned int)hotseat_human&&b==id&&u32(root+0x68)&&u32(u32(root)+0x118)==0xbebd18u) {
            ((void(__attribute__((thiscall)) *)(void *,void *,int))0xbebd18u)((void *)root,(void *)u32(root+0x68),1);
            invoked=1;reason="finished incoming negotiation closed through the ordinary scroll close event";
        }
        else { valid=0;reason="negotiation is not an incoming NPC proposal to the human or its finished reply"; }
    }
    else if(valid && action && !strcmp(action,"close_diplomacy")) {
        uintptr_t root=named_campaign_ui("diplomacy_scroll"),rows[256];unsigned int count=negotiation_rows(root,rows);int selected=0;
        unsigned char flags=0;int8_t priority=0;uintptr_t manager=u32(0x2738488u);
        unsigned int mode=u32(root+0x314);int completed=(mode==0||mode==10)&&model_diplomacy.binding_accepted&&
            !model_diplomacy.armed&&model_diplomacy.source==id&&model_diplomacy.target==u32(root+0x31c)&&
            model_diplomacy.turn==turn&&model_diplomacy.serial==campaign_event_serial;
        /* The human seat's stock proposal was answered by the delayed path (request recorded or answer applied). */
        if((mode==0||mode==10)&&human_diplomacy_last.valid&&human_diplomacy_last.source==id&&human_diplomacy_last.target==u32(root+0x31c)&&
           human_diplomacy_last.turn==turn&&human_diplomacy_last.serial==campaign_event_serial)completed=1;
        if(count<=256)for(unsigned int i=0;i<count;i++) { unsigned char flag=0;if(!rd(rows[i]+0x8e,&flag,1)||flag)selected=1; }
        if(!campaign_all_npc||u32(root)!=0x2a3ada0u||mj_u32(&object,"root_identity",0)!=(uint32_t)root||
           u32(root+0x318)!=id||u32(root+0x31c)!=mj_u32(&object,"target_faction",UINT32_MAX)||
           (mode!=1&&!completed)||mode!=mj_u32(&object,"mode",UINT32_MAX)||count>256||selected||
           !rd(root+0x28,&flags,1)||(flags&0x18)!=0x18||!rd(root+0x2a,&priority,1)||priority<(int32_t)u32(manager+0x58)||
           !u32(root+0x68)||u32(u32(root)+0x118)!=0xbebd18u) { valid=0;reason="exact owned empty active negotiation required for ordinary cancellation"; }
        else {
            ((void(__attribute__((thiscall)) *)(void *,void *,int))0xbebd18u)((void *)root,(void *)u32(root+0x68),1);
            invoked=1;reason="ordinary empty negotiation close event issued; no proposal sent";
        }
    }
    else if(valid && action && !strcmp(action,"diplomacy_state")) {
        uintptr_t root=named_campaign_ui("diplomacy_scroll");unsigned char flags=0;
        if(!campaign_all_npc||u32(root)!=0x2a3ada0u||!rd(root+0x28,&flags,1)||(flags&0x18)!=0x18||
           !readable(root+0x318,0x2c)) { valid=0;reason="visible stock private negotiation required"; }
        else {
            char *buffer=(char *)malloc(MAX_LINE);size_t n=0;int ok=buffer!=NULL,written=0;
            char digest[65]={0};canonical_proposal_hash(root+0x318,digest);
            uintptr_t proposal=root+0x318;
            if(ok)ok=append(buffer,&n,"{\"type\":\"campaign_diplomacy_state\",\"request\":\"%s\",\"ok\":true,\"root_identity\":%u,\"mode\":%u,\"participant_ids\":[%u,%u],\"proposal_sha256\":\"%s\","
                "\"amounts\":{\"payment_from_proposer\":%u,\"payment_from_other\":%u,\"tribute_from_proposer\":%u,\"tribute_turns_proposer\":%u,\"tribute_from_other\":%u,\"tribute_turns_other\":%u,\"regions_from_proposer\":[",
                request,(unsigned int)root,u32(root+0x314),u32(root+0x318),u32(root+0x31c),digest,
                u32(proposal+0x30),u32(proposal+0x34),u32(proposal+0x38),u32(proposal+0x40),u32(proposal+0x3c),u32(proposal+0x44));
            for(unsigned int r=0,w=0;ok&&r<200;r++)if((u32(proposal+0x54+4*(r>>5))>>(r&31))&1)ok=append(buffer,&n,"%s%u",w++?",":"",r);
            if(ok)ok=append(buffer,&n,"],\"regions_from_other\":[");
            for(unsigned int r=0,w=0;ok&&r<200;r++)if((u32(proposal+0x74+4*(r>>5))>>(r&31))&1)ok=append(buffer,&n,"%s%u",w++?",":"",r);
            if(ok)ok=append(buffer,&n,"]},\"terms\":[");
            uintptr_t rows[256];unsigned int count=negotiation_rows(root,rows);
            if(count>256)ok=0;
            for(unsigned int i=0;ok&&i<count;i++) {
                uintptr_t row=rows[i];unsigned char data[0x1c]={0};
                if(!rd(row+0x80,data,sizeof data)) { ok=0;break; }
                ok=append(buffer,&n,"%s{\"row_identity\":%u,\"list\":%u,\"type\":%u,\"value\":%d,\"value2\":%d,\"side_raw\":%u,\"selected_raw\":%u,\"legal\":%s,\"label\":",written++?",":"",(unsigned int)row,data[0xe]?1u:0u,*(uint32_t *)data,*(int32_t *)(data+4),*(int32_t *)(data+8),data[0xd],data[0xe],data[0xf]?"true":"false");
                if(ok)ok=append_ui_label(buffer,&n,row+0x68)&&append(buffer,&n,"}");
            }
            if(ok&&append(buffer,&n,"]}\n")) { send_line(buffer);free(buffer);return; }
            free(buffer);valid=0;reason="native negotiation term vectors unavailable";
        }
    }
    else if(valid && action && !strcmp(action,"bribe_agent_quote")) {
        uintptr_t actor=owned_campaign_character(faction,(int)mj_num(&object,"character",-1));int other_id=(int)mj_num(&object,"target_faction",-1);
        uintptr_t other=other_id>=0&&other_id<21?u32(campaign+0x1bc+other_id*4):0,target=owned_campaign_character(other,(int)mj_num(&object,"target",-1));
        if(!actor||!target||other==faction||u32(u32(actor+0x80))!=2||u32(u32(target+0x80))>2||
           mj_u32(&object,"identity",0)!=(uint32_t)actor||mj_u32(&object,"target_identity",0)!=(uint32_t)target||
           !visible_campaign_target(faction,target,1)) { valid=0;reason="exact owned diplomat and perceived foreign agent required for quote"; }
        else {
            int cost=native_agent_bribe_quote(faction,target);char reply[512];
            snprintf(reply,sizeof reply,"{\"type\":\"campaign_bribe_agent_quote\",\"request\":\"%s\",\"ok\":true,\"cost\":%d,\"eligible\":%s,\"affordable\":%s,\"target_identity\":%u,\"execution_admitted\":false}\n",request,cost,cost>0?"true":"false",cost>0&&balance>=cost?"true":"false",(unsigned int)target);send_line(reply);return;
        }
    }
    else if(valid && action && !strcmp(action,"bribe_agent")) {
        uintptr_t actor=owned_campaign_character(faction,(int)mj_num(&object,"character",-1));int other_id=(int)mj_num(&object,"target_faction",-1);
        uintptr_t other=other_id>=0&&other_id<21?u32(campaign+0x1bc+4*other_id):0,target=owned_campaign_character(other,(int)mj_num(&object,"target",-1));
        unsigned int cap=mj_u32(&object,"max_cost",0);unsigned char future=0;rd(actor+0x2f1,&future,1);
        if(!campaign_all_npc||immediate_bribe.active||!actor||!target||other==faction||u32(u32(actor+0x80))!=2||
           mj_u32(&object,"identity",0)!=(unsigned int)actor||mj_u32(&object,"target_identity",0)!=(unsigned int)target||
           !visible_campaign_target(faction,target,1)||abs((int)u32(actor+12)-(int)u32(target+12))>1||abs((int)u32(actor+16)-(int)u32(target+16))>1||
           !cap||cap>2147483647u||balance<(int)cap||native_agent_bribe_quote(faction,target)!=(int)cap||
           f32(actor+0xc4)<32||u32(actor+0x2e8)||future||u32(actor+0xf0)||
           ((int(__attribute__((thiscall)) *)(void *))0x8ee84cu)((void *)(actor+0x108))) {
            valid=0;reason="one idle owned diplomat, adjacent perceived individual agent and exact affordable native cost cap required";
        } else {
            if(!bribe_hooks_ready)bribe_hooks_ready=install_bribe_hooks();
            if(!bribe_hooks_ready) { valid=0;reason="native bribe result/payment guard binding unavailable; no mission invoked"; }
            else {
                uintptr_t order=((uintptr_t(__attribute__((thiscall)) *)(void *,void *,int,int))0x595058u)((void *)actor,(void *)target,21,0);
                if(!order) { valid=0;reason="native individual-bribe action factory refused"; }
                else {
                    int prepared=((int(__attribute__((thiscall)) *)(void *,void *,int))0x595ca4u)((void *)actor,(void *)order,0);
                    if(!prepared||u32(order+0x370)>72||((int(__attribute__((thiscall)) *)(void *))0x57b5ecu)((void *)order)) {
                        valid=0;reason="immediate native bribe path unavailable; no multi-season bribery is admitted";
                    } else {
                        memset(&immediate_bribe,0,sizeof immediate_bribe);
                        immediate_bribe=(immediate_bribe_binding){.actor=actor,.record=u32(actor+0x78),.owner=faction,.target=target,
                            .target_record=u32(target+0x78),.target_owner=other,.active=1,.max_cost=(int)cap,.money_before=balance,
                            .native_chance=-1,.native_roll=-1};
                        ((void(__attribute__((thiscall)) *)(void *,void *))0x59f940u)((void *)actor,(void *)order);
                        invoked=1;reason="stock immediate individual bribery issued with bound native payment cap; wait for actual outcome";
                    }
                    ((void(__attribute__((thiscall)) *)(void *,int))0x57aab8u)((void *)order,0);
                }
            }
        }
    }
    else if(valid && action && (!strcmp(action,"probe_assassin_skill_fixture")||!strcmp(action,"probe_diplomat_skill_fixture"))) {
        int diplomat=!strcmp(action,"probe_diplomat_skill_fixture");
        uintptr_t *trained_record=diplomat?&diplomat_fixture_trained_record:&assassin_fixture_trained_record;
        int *trained_turn=diplomat?&diplomat_fixture_trained_turn:&assassin_fixture_trained_turn;
        uintptr_t actor=owned_campaign_character(faction,(int)mj_num(&object,"character",-1)),record=u32(actor+0x78);
        const char *fixture=mj_str(&object,"fixture");char name[96]={0},command[160],error[256]={0};
        int safe=actor&&record&&campaign_all_npc&&test_human_end_limit==(diplomat?10:5)&&id!=(unsigned int)hotseat_human&&
            u32(u32(actor+0x80))==(unsigned int)(diplomat?2:1)&&mj_u32(&object,"identity",0)==actor&&fixture&&
            !strcmp(fixture,diplomat?"native-bribe-skilled-component-v2":"native-sabotage-skilled-component-v1")&&
            !(record==*trained_record&&*trained_turn==(int)turn)&&rd(u32(record+0x24),name,95);
        for(unsigned int i=0;safe&&name[i];i++)if(!((name[i]>='a'&&name[i]<='z')||(name[i]>='A'&&name[i]<='Z')||(name[i]>='0'&&name[i]<='9')||name[i]==' '||name[i]=='_'||name[i]=='-'||name[i]=='.'))safe=0;
        if(!safe||!name[0]) { valid=0;reason="explicit private owned-agent trait fixture required; no normal/model training action"; }
        else {
            unsigned int skill=diplomat?0x30u:0x38u;
            snprintf(command,sizeof command,"\"%s\" %s 5",name,diplomat?"GoodDiplomat":"GoodAssassin");*trained_record=record;*trained_turn=(int)turn;
            int before=(int32_t)u32(record+skill);invoked=1;
            int result=((int(__attribute__((stdcall)) *)(const char *,char *))0xd8a3d8u)(command,error);
            if(result&&diplomat) {
                snprintf(command,sizeof command,"\"%s\" NaturalDiplomatSkill 3",name);
                result=((int(__attribute__((stdcall)) *)(const char *,char *))0xd8a3d8u)(command,error);
            }
            valid=result&&(diplomat?(component_trait_level(record,"GoodDiplomat")==5&&component_trait_level(record,"NaturalDiplomatSkill")==3):
                (component_trait_level(record,"GoodAssassin")==5&&(int32_t)u32(record+skill)>=5));
            reason=valid?"stock agent traits applied only to explicit private component fixture":"native agent fixture training needs reconciliation; no replay";
            note("private skilled-agent fixture role=%s record=%u before=%d after=%d native_result=%d error=%.160s",diplomat?"diplomat":"assassin",(unsigned int)record,before,(int32_t)u32(record+skill),result,error);
        }
    }
    else if(valid && action && !strcmp(action,"sabotage_targets")) {
        char *reply=(char *)malloc(MAX_LINE);size_t n=0;int ok=reply!=NULL,written=0;
        if(ok)ok=append(reply,&n,"{\"type\":\"campaign_sabotage_targets\",\"request\":\"%s\",\"ok\":true,\"targets\":[",request);
        int agent_x[64],agent_y[64];unsigned int agents=own_assassin_positions(faction,agent_x,agent_y,64);
        for(unsigned int other_id=0;ok&&agents&&other_id<21;other_id++) {
            uintptr_t other=u32(campaign+0x1bc+other_id*4);unsigned int count=u32(other+0x118);
            if(!other||other==faction)continue;
            if(count>256) { ok=0;break; }
            for(unsigned int i=0;ok&&i<count;i++) {
                uintptr_t city=owned_campaign_city(other,(int)i);
                if(!city||!near_own_assassin((int)u32(city+12),(int)u32(city+16),agent_x,agent_y,agents))continue;
                if(!visible_campaign_target(faction,city,0)||!city_has_sabotage_target(city))continue;
                char name[96]={0};rd(u32(city+0x188),name,95);
                for(unsigned int j=0;name[j];j++)if(name[j]=='"'||name[j]=='\\'||(unsigned char)name[j]<32)name[j]='?';
                ok=append(reply,&n,"%s{\"kind\":\"city\",\"faction\":%u,\"id\":%u,\"identity\":%u,\"name\":\"%s\",\"x\":%u,\"y\":%u}",written++?",":"",other_id,i,(unsigned int)city,name,u32(city+12),u32(city+16));
            }
        }
        if(ok&&append(reply,&n,"]}\n")) { send_line(reply);free(reply);return; }
        free(reply);valid=0;reason="native eligible perceived sabotage targets unavailable";
    }
    else if(valid && action && !strcmp(action,"assassination_targets")) {
        char *reply=(char *)malloc(MAX_LINE);size_t n=0;unsigned int written=0;int ok=reply!=NULL;
        if(ok)ok=append(reply,&n,"{\"type\":\"campaign_assassination_targets\",\"request\":\"%s\",\"ok\":true,\"targets\":[",request);
        int agent_x[64],agent_y[64];unsigned int agents=own_assassin_positions(faction,agent_x,agent_y,64);
        for(unsigned int other_id=0;ok&&agents&&other_id<21;other_id++) {
            uintptr_t other=u32(campaign+0x1bc+4*other_id);unsigned int count=u32(other+0xf4);
            if(!other||other==faction)continue;
            if(count>512) { ok=0;break; }
            for(unsigned int i=0;ok&&i<count;i++) {
                uintptr_t c=owned_campaign_character(other,(int)i);
                if(!c||!near_own_assassin((int)u32(c+12),(int)u32(c+16),agent_x,agent_y,agents))continue;
                if(!perceived_assassination_target(campaign,faction,c))continue;
                char name[96]={0};rd(u32(u32(c+0x78)+0x24),name,95);
                for(unsigned int j=0;name[j];j++)if(name[j]=='"'||name[j]=='\\'||(unsigned char)name[j]<32)name[j]='?';
                ok=append(reply,&n,"%s{\"faction\":%u,\"id\":%u,\"identity\":%u,\"name\":\"%s\",\"kind\":%u,\"x\":%u,\"y\":%u",written++?",":"",other_id,i,(unsigned int)c,name,u32(u32(c+0x80)),u32(c+12),u32(c+16));
                /* A general's command and influence only once this faction's spying disclosed his army (bodyguard at
                 * level 3, as for the unit list): what the player could then read off the character. */
                {
                    uintptr_t bodyguard=u32(c+0xec),named=u32(c+0x78);int8_t level=-1;unsigned int me=u32(faction+0xa0);
                    if(ok&&bodyguard&&named&&me<21&&u32(bodyguard+0x278)==c&&rd(bodyguard+0x10+me,&level,1)&&level==3)
                        ok=append(reply,&n,",\"disclosed\":{\"command\":%d,\"influence\":%d}",(int32_t)u32(named+0x2c),(int32_t)u32(named+0x30));
                }
                if(ok)ok=append(reply,&n,"}");
            }
        }
        if(ok&&append(reply,&n,"]}\n")) { send_line(reply);free(reply);return; }
        free(reply);valid=0;reason="perceived named-character targets unavailable";
    }
    else if(valid && action && !strcmp(action,"visibility_audit")) {
        char reply[8192];size_t n=0;unsigned int rows=0;int ok=append(reply,&n,"{\"type\":\"campaign_visibility_audit\",\"request\":\"%s\",\"ok\":true,\"viewers\":[",request);
        for(unsigned int viewer_id=0;ok&&viewer_id<21;viewer_id++) {
            uintptr_t viewer=u32(campaign+0x1bc+4*viewer_id);unsigned int width=0,height=0;
            if(!viewer)continue;
            unsigned char *fog=copy_faction_fog(viewer,&width,&height);if(!fog)continue;
            char before[65]={0},after[65]={0};unsigned int visible=0,uncached=0,concealed=0,own_field=0;
            if(!observation_state_hash(viewer,before)) { free(fog);ok=0;break; }
            for(unsigned int other_id=0;ok&&other_id<21;other_id++) {
                uintptr_t other=u32(campaign+0x1bc+4*other_id);unsigned int count=u32(other+0xf4);
                if(!other)continue;
                if(count>512) { ok=0;break; }
                for(unsigned int i=0;i<count;i++) {
                    uintptr_t c=owned_campaign_character(other,(int)i);unsigned int x=u32(c+12),y=u32(c+16);
                    if(!c) { ok=0;break; }
                    if(other==viewer) { if(u32(c+0xe4)&&character_on_map(c))own_field++;continue; }
                    if(x>=width||y>=height||fog[(size_t)y*width+x]<2||!character_on_map(c))continue;
                    if(passive_character_visible(viewer,c)) { visible++;if(!detected_character(viewer,c))uncached++; }
                    else concealed++;
                }
            }
            if(!observation_state_hash(viewer,after)||strcmp(before,after))ok=0;
            if(ok)ok=append(reply,&n,"%s{\"faction\":%u,\"visible\":%u,\"visible_without_cache_entry\":%u,\"concealed_or_undetected\":%u,\"own_field_actors_on_map\":%u,\"observation_state_sha256\":\"%s\",\"state_unchanged\":true}",rows++?",":"",viewer_id,visible,uncached,concealed,own_field,before);
            free(fog);
        }
        if(ok&&append(reply,&n,"]}\n")) { send_line(reply);return; }
        valid=0;reason="visibility audit state/layout changed; no observer promotion";
    }
    else if(valid && action && !strcmp(action,"diplomacy")) {
        char reply[4096];size_t n=0;unsigned int written=0;int ok=append(reply,&n,"{\"type\":\"campaign_diplomacy\",\"request\":\"%s\",\"ok\":true,\"faction\":%u,\"relations\":[",request,id);
        for(unsigned int other=0;ok&&other<21;other++) {
            if(other==id||!u32(campaign+0x1bc+4*other))continue;
            uintptr_t row=campaign+0x540+(id*21+other)*0x74,reverse=campaign+0x540+(other*21+id)*0x74;
            unsigned int state=u32(row+4),rights=u32(row+8);unsigned char flags=0,back=0;
            if(!rd(row+12,&flags,1)||!rd(reverse+12,&back,1)||(state!=0&&state!=200&&state!=600)) { ok=0;break; }
            ok=append(reply,&n,"%s{\"faction\":%u,\"state\":\"%s\",\"met\":%s,\"trade_rights\":%s,\"military_access\":%s,\"protectorate_of\":%s,\"our_protectorate\":%s}",written++?",":"",other,state==0?"alliance":state==200?"peace":"war",flags&1?"true":"false",rights&1?"true":"false",rights&2?"true":"false",flags&8?"true":"false",back&8?"true":"false");
        }
        if(ok&&append(reply,&n,"]}\n")) { send_line(reply);return; }
        valid=0;reason="native own-faction diplomatic state layout differs";
    }
    else if(valid && action && !strcmp(action,"disband_options")) {
        uintptr_t army=owned_campaign_army(faction,mj_u32(&object,"army_identity",0));unsigned int count=u32(army+0x64);char digest[65]={0};
        if(!army||count>20||!army_roster_hash(army,digest)) { valid=0;reason="owned army and stable unit roster required"; }
        else {
            char reply[8192];size_t n=0;int ok=append(reply,&n,"{\"type\":\"campaign_disband_options\",\"request\":\"%s\",\"ok\":true,\"army_identity\":%u,\"roster_sha256\":\"%s\",\"options\":[",request,(unsigned int)army,digest);
            for(unsigned int i=0;ok&&i<count;i++) {
                uintptr_t unit=u32(u32(army+0x5c)+4*i);char name[192];const char *category,*unit_class;
                if(u32(unit+0x40)!=army) { ok=0;break; }
                type_name(unit,name,sizeof name,&category,&unit_class);
                int validation=((int(__attribute__((thiscall)) *)(void *))0x772b40u)((void *)unit);
                ok=append(reply,&n,"%s{\"index\":%u,\"identity\":%u,\"unit\":\"%s\",\"soldiers\":%u,\"validation\":%d,\"enabled\":%s}",i?",":"",i,(unsigned int)unit,name,u32(unit+0x280),validation,validation==0?"true":"false");
            }
            if(ok&&append(reply,&n,"]}\n")) { send_line(reply);return; }
            valid=0;reason="owned disband quote could not be read exactly";
        }
    }
    else if(valid && action && !strcmp(action,"disband_unit_native")) {
        /* The stock disband (card handler 0xb393fc) without the displayed card: the unit's owner from its
         * +0xc interface, then 0x6fb030(owner,unit), or 0x772c54(unit) without one - the same calls the
         * handler makes with the card's unit. Same roster and stock-eligibility checks as disband_unit. */
        uintptr_t army=owned_campaign_army(faction,mj_u32(&object,"army_identity",0)),unit=mj_u32(&object,"identity",0);unsigned int count=u32(army+0x64);int found=0;
        char digest[65]={0};const char *quoted=mj_str(&object,"roster_sha256");
        if(army&&count<=20)for(unsigned int i=0;i<count;i++)if(u32(u32(army+0x5c)+4*i)==unit)found=1;
        if(!army||!found||!quoted||!army_roster_hash(army,digest)||strcmp(quoted,digest)||u32(unit+0x40)!=army||
           ((int(__attribute__((thiscall)) *)(void *))0x772b40u)((void *)unit)!=0) { valid=0;reason="exact owned unit/roster and stock disband eligibility required"; }
        else {
            uintptr_t face=unit+0xc,owner=((uintptr_t(__attribute__((thiscall)) *)(void *))u32(u32(face)+0xc))((void *)face);
            if(owner)((void(__attribute__((thiscall)) *)(void *,void *))0x6fb030u)((void *)owner,(void *)unit);
            else ((void(__attribute__((thiscall)) *)(void *))0x772c54u)((void *)unit);
            invoked=1;
            uintptr_t remaining=owned_campaign_army(faction,army);unsigned int after=remaining?u32(remaining+0x64):0;
            valid=after+1==count;
            if(remaining&&after<=20)for(unsigned int i=0;i<after;i++)if(u32(u32(remaining+0x5c)+4*i)==unit)valid=0;
            reason=valid?"stock unit disband committed with exact one-unit removal":"disband invocation needs effect reconciliation; no replay";
        }
    }
    else if(valid && action && !strcmp(action,"disband_unit")) {
        uintptr_t army=owned_campaign_army(faction,mj_u32(&object,"army_identity",0)),unit=mj_u32(&object,"identity",0);unsigned int count=u32(army+0x64);int found=0;
        char digest[65]={0};const char *quoted=mj_str(&object,"roster_sha256");
        if(army&&count<=20)for(unsigned int i=0;i<count;i++)if(u32(u32(army+0x5c)+4*i)==unit)found=1;
        if(!army||!found||!quoted||!army_roster_hash(army,digest)||strcmp(quoted,digest)||u32(unit+0x40)!=army||
           ((int(__attribute__((thiscall)) *)(void *))0x772b40u)((void *)unit)!=0) { valid=0;reason="exact owned unit/roster and stock disband eligibility required"; }
        else {
            uint32_t handle[4]={0};
            if(!displayed_unit_handle(army,unit,handle)) { valid=0;reason="complete displayed owned unit handle with valid native lifetime required"; }
            else {
            ((void(__attribute__((thiscall)) *)(void *))0xb393fcu)(handle);invoked=1;
            uintptr_t remaining=owned_campaign_army(faction,army);unsigned int after=remaining?u32(remaining+0x64):0;
            valid=after+1==count;
            if(remaining&&after<=20)for(unsigned int i=0;i<after;i++)if(u32(u32(remaining+0x5c)+4*i)==unit)valid=0;
            reason=valid?"stock unit disband committed with exact one-unit removal":"disband invocation needs effect reconciliation; no replay";
            }
        }
    }
    else if(valid && action && !strcmp(action,"garrison_move_options")) {
        uintptr_t city=owned_campaign_city(faction,(int)mj_num(&object,"city",-1)),army=u32(city+0x40),map=u32(0x2738314u);
        unsigned int fw=0,fh=0;unsigned char *fog=copy_faction_fog(faction,&fw,&fh);char digest[65]={0};
        if(!city||u32(army+0x54)!=faction||!army_roster_hash(army,digest)||!fog) { valid=0;reason="owned garrison roster and native visibility required"; }
        else {
            char reply[2048];size_t n=0;unsigned int written=0;int ok=append(reply,&n,"{\"type\":\"campaign_garrison_move_options\",\"request\":\"%s\",\"ok\":true,\"army_identity\":%u,\"unit_count\":%u,\"roster_sha256\":\"%s\",\"targets\":[",request,(unsigned int)army,u32(army+0x64),digest);
            for(int dy=-1;ok&&dy<=1;dy++)for(int dx=-1;ok&&dx<=1;dx++) {
                int x=(int)u32(city+12)+dx,y=(int)u32(city+16)+dy;unsigned char land=0;
                if((!dx&&!dy)||x<0||y<0||x>=(int)fw||y>=(int)fh||fog[(size_t)y*fw+x]<2)continue;
                uintptr_t tile=u32(map+0x48)+((uintptr_t)y*fw+x)*0x34;int8_t blocked=0;
                if(!rd(tile+0xa,&land,1)||!rd(tile+0x25,&blocked,1)||blocked==-1||!land||u32(tile)||river_tile(tile))continue;
                ok=append(reply,&n,"%s{\"x\":%d,\"y\":%d}",written++?",":"",x,y);
            }
            if(ok&&append(reply,&n,"]}\n")) { free(fog);send_line(reply);return; }
            valid=0;reason="owned garrison target serialization failed";
        }
        free(fog);
    }
    else if(valid && action && !strcmp(action,"garrison_selection")) {
        uintptr_t city=owned_campaign_city(faction,(int)mj_num(&object,"city",-1));unsigned int chosen=0;
        uintptr_t army=owned_garrison_cards(city,faction,&chosen),selector=u32(0x2738480u);
        if(!army) {
            uintptr_t expected=u32(city+0x40),manager=u32(0x2738480u);unsigned int count=u32(manager+0x3c);
            char reply[8192];size_t n=0;int ok=city&&count<=64&&append(reply,&n,"{\"type\":\"campaign_garrison_selection\",\"request\":\"%s\",\"ok\":false,\"invoked\":false,\"reason\":\"complete visible owned garrison cards required\",\"expected_count\":%u,\"displayed_count\":%u,\"selected_city_identity\":%u,\"cards\":[",request,u32(expected+0x64),count,u32(manager+0x16c));
            for(unsigned int i=0;ok&&i<count;i++) {
                uintptr_t card=u32(u32(manager+0x34)+4*i);unsigned char flags=0;rd(card+0x28,&flags,1);
                ok=append(reply,&n,"%s{\"unit_identity\":%u,\"vtable\":%u,\"flags\":%u}",i?",":"",u32(card+0x310),u32(card),(unsigned int)flags);
            }
            if(ok&&append(reply,&n,"]}\n")) { send_line(reply);return; }
            valid=0;reason="complete visible owned garrison cards required";
        }
        else {
            char reply[1024];size_t n=0;int ok=append(reply,&n,"{\"type\":\"campaign_garrison_selection\",\"request\":\"%s\",\"ok\":true,\"city_identity\":%u,\"army_identity\":%u,\"unit_count\":%u,\"selected_count\":%u,\"selected_character_identity\":%u,\"units\":[",request,(unsigned int)city,(unsigned int)army,u32(army+0x64),chosen,u32(selector+0x17c));
            for(unsigned int i=0;ok&&i<chosen;i++)ok=append(reply,&n,"%s%u",i?",":"",u32(u32(u32(selector+0x10)+4*i)+0x310));
            if(ok&&append(reply,&n,"]}\n")) { send_line(reply);return; }
            valid=0;reason="garrison selection serialization failed";
        }
    }
    else if(valid && action && !strcmp(action,"select_garrison_all")) {
        uintptr_t city=owned_campaign_city(faction,(int)mj_num(&object,"city",-1));unsigned int chosen=0;
        uintptr_t army=owned_garrison_cards(city,faction,&chosen),selector=u32(0x2738480u);
        if(!army||mj_u32(&object,"identity",0)!=(uint32_t)city||mj_u32(&object,"army_identity",0)!=(uint32_t)army||
           mj_u32(&object,"from_selected_count",UINT32_MAX)!=chosen||!ready_campaign_button("end_turn")||
           u32(selector)!=0x2a03d00u||u32(u32(selector)+0x2c)!=0xb7bcd4u||!u32(selector+0x1a0)) { valid=0;reason="exact unchanged owned garrison selection and enabled native card-manager component required"; }
        else {
            /* This is a UI component, not a widget. Its primary-vtable key
             * handler is the stock route; widget flags/secondary interfaces
             * have different layouts. Preserve its native+1a0 enable gate. */
            uint32_t shortcut[2]={0};
            ((void(__attribute__((thiscall)) *)(void *,const char *))AI_HASHED_STRING_CTOR)(shortcut,"select_all");
            ((void(__attribute__((thiscall)) *)(void *,void *))0xb7bcd4u)((void *)selector,shortcut);
            ((void(__attribute__((thiscall)) *)(void *))AI_HASHED_STRING_DTOR)(shortcut);
            invoked=1;reason="ordinary card-manager select-all requested; verify exact selected unit set";
        }
    }
    else if(valid && action && !strcmp(action,"move_garrison_native")) {
        /* The same stock group move as move_garrison (0xb29b00 -> faction::group_move 0x4e7bc8), without
         * the settlement selection and garrison card view: the wrapper reads only the first dword of each
         * 16-byte handle, which is the unit itself (move_garrison matches card+0x310 against the unit). */
        uintptr_t city=owned_campaign_city(faction,(int)mj_num(&object,"city",-1)),army=city?u32(city+0x40):0,map=u32(0x2738314u);
        int x=(int)mj_u32(&object,"x",UINT32_MAX),y=(int)mj_u32(&object,"y",UINT32_MAX);unsigned int width=u32(map+0x2c),height=u32(map+0x30);
        unsigned int fw=0,fh=0,total=army?u32(army+0x64):0,mask=mj_u32(&object,"unit_mask",0);
        unsigned char *fog=copy_faction_fog(faction,&fw,&fh),land=0;int8_t blocked=-1;char digest[65]={0};const char *quoted=mj_str(&object,"roster_sha256");
        int inside=x>=0&&y>=0&&x<(int)width&&y<(int)height;
        uintptr_t tile=inside?u32(map+0x48)+((uintptr_t)y*width+x)*0x34:0;
        if(inside) { rd(tile+0xa,&land,1);rd(tile+0x25,&blocked,1); }
        if(!campaign_all_npc||!test_human_end_limit||!army||u32(army+0x54)!=faction||!mask||total>20||mask>=(1u<<total)||!quoted||
           !army_roster_hash(army,digest)||strcmp(quoted,digest)||
           mj_u32(&object,"identity",0)!=(uint32_t)city||mj_u32(&object,"army_identity",0)!=(uint32_t)army||mj_u32(&object,"unit_count",0)!=total||
           (mask==(1u<<total)-1&&!mj_bool(&object,"allow_empty_city",0))||!ready_campaign_button("end_turn")||!inside||!land||blocked==-1||u32(tile)||river_tile(tile)||
           abs(x-(int)u32(city+12))>8||abs(y-(int)u32(city+16))>8||(x==(int)u32(city+12)&&y==(int)u32(city+16))||
           !fog||fw!=width||fh!=height||fog[(size_t)y*fw+x]<2) {
            valid=0;reason="exact owned garrison unit-mask/roster, explicit empty-city intent when full, and bounded visible empty non-river land target required";
        } else {
            uint32_t handles[20][4],group[3],owner[1]={(uint32_t)faction},xy[2]={(uint32_t)x,(uint32_t)y};unsigned int chosen=0;
            memset(handles,0,sizeof handles);
            for(unsigned int i=0;i<total;i++)if(mask&(1u<<i))handles[chosen++][0]=u32(u32(army+0x5c)+4*i);
            group[0]=(uint32_t)(uintptr_t)handles;group[1]=chosen;group[2]=chosen;
            ((void(__attribute__((thiscall)) *)(void *,void *,void *))0xb29b00u)(owner,group,xy);
            invoked=1;reason="stock group movement requested from the garrison roster; verify owned unit conservation and actual position";
        }
        free(fog);
    }
    else if(valid && action && !strcmp(action,"move_garrison")) {
        uintptr_t city=owned_campaign_city(faction,(int)mj_num(&object,"city",-1));unsigned int chosen=0;
        uintptr_t army=owned_garrison_cards(city,faction,&chosen),selector=u32(0x2738480u),map=u32(0x2738314u);
        int x=(int)mj_u32(&object,"x",UINT32_MAX),y=(int)mj_u32(&object,"y",UINT32_MAX);unsigned int width=u32(map+0x2c),height=u32(map+0x30);
        unsigned int fw=0,fh=0,total=u32(army+0x64),mask=mj_u32(&object,"unit_mask",0);
        unsigned char *fog=copy_faction_fog(faction,&fw,&fh),land=0;int8_t blocked=-1;char digest[65]={0};const char *quoted=mj_str(&object,"roster_sha256");
        int inside=x>=0&&y>=0&&x<(int)width&&y<(int)height;
        uintptr_t tile=inside?u32(map+0x48)+((uintptr_t)y*width+x)*0x34:0;
        if(inside) { rd(tile+0xa,&land,1);rd(tile+0x25,&blocked,1); }
        if(!army||!mask||total>20||mask>=(1u<<total)||!quoted||!army_roster_hash(army,digest)||strcmp(quoted,digest)||
           mj_u32(&object,"identity",0)!=(uint32_t)city||mj_u32(&object,"army_identity",0)!=(uint32_t)army||mj_u32(&object,"unit_count",0)!=total||
           (mask==(1u<<total)-1&&!mj_bool(&object,"allow_empty_city",0))||!ready_campaign_button("end_turn")||!inside||!land||blocked==-1||u32(tile)||river_tile(tile)||
           abs(x-(int)u32(city+12))>8||abs(y-(int)u32(city+16))>8||(x==(int)u32(city+12)&&y==(int)u32(city+16))||
           !fog||fw!=width||fh!=height||fog[(size_t)y*fw+x]<2) {
            valid=0;reason="exact owned unit-mask/roster, explicit empty-city intent when full, and bounded visible empty non-river land target required";
        } else {
            uint32_t handles[20][4],group[3],owner[1]={(uint32_t)faction},xy[2]={(uint32_t)x,(uint32_t)y};int copied=1;
            chosen=0;
            for(unsigned int i=0;i<total;i++)if(mask&(1u<<i)) {
                uintptr_t unit=u32(u32(army+0x5c)+4*i),card=0;
                unsigned int cached=u32(selector+0x3c);
                for(unsigned int j=0;j<cached;j++) { uintptr_t candidate=u32(u32(selector+0x34)+4*j);unsigned char flags=0;rd(candidate+0x28,&flags,1);if((flags&8)&&u32(candidate+0x310)==unit) { card=candidate;break; } }
                if(!card||!rd(card+0x310,handles[chosen++],16)) { copied=0;break; }
            }
            if(!copied) { valid=0;reason="owned unit handle copy failed; no order issued"; }
            else {
                group[0]=(uint32_t)(uintptr_t)handles;group[1]=chosen;group[2]=chosen;
                /* Stock empty-field selected-unit wrapper. It borrows the
                 * owner pointer/handle vector, allocates its own native unit
                 * vector, and calls faction::group_move0x4e7bc8 with flag1.
                 * Do not pass a stack allocation to that mutable core vector.
                 * A full mask requires explicit intent to leave the city empty. */
                ((void(__attribute__((thiscall)) *)(void *,void *,void *))0xb29b00u)(owner,group,xy);
                invoked=1;reason="stock selected-unit group movement requested; verify owned unit conservation and actual position";
            }
        }
        free(fog);
    }
    else if(valid && action && !strcmp(action,"select_city")) {
        uintptr_t city=owned_campaign_city(faction,(int)mj_num(&object,"city",-1));
        if(city) {
            uintptr_t selection=u32(0x2738480u);unsigned int before=u32(selection+0x16c);
            ((void(__attribute__((cdecl)) *)(void *))AI_UI_SELECT_CITY)((void *)city);
            note("owned city selection request=%s city=%u before=%u immediate_after=%u",request,(unsigned int)city,before,u32(selection+0x16c));
            invoked=1;reason="owned settlement selection invoked";
        }
        else { valid=0;reason="owned settlement ID required"; }
    }
    else if(valid && action && !strcmp(action,"characters")) {
        unsigned int count=u32(faction+0xf4);char *buffer=(char *)malloc(MAX_LINE);size_t n=0;int ok=buffer&&count<=512;
        int include_moves=(int)mj_num(&object,"include_moves",1);
        uintptr_t map=u32(0x2738314u),tiles=u32(map+0x48);unsigned int width=u32(map+0x2c),height=u32(map+0x30);
        if(ok)ok=append(buffer,&n,"{\"type\":\"campaign_characters\",\"request\":\"%s\",\"ok\":true,\"faction\":%u,\"turn\":%u,\"serial\":%u,\"characters\":[",request,id,turn,campaign_event_serial);
        for(unsigned int i=0;ok&&i<count;i++) {
            uintptr_t character=owned_campaign_character(faction,(int)i);char name[128]={0};
            if(!character) { ok=0;break; }
            uintptr_t named=u32(character+0x78);rd(u32(named+0x24),name,sizeof name-1);
            for(unsigned int j=0;name[j];j++)if(name[j]=='"'||name[j]=='\\'||(unsigned char)name[j]<32)name[j]='?';
            unsigned int type=u32(u32(character+0x80)),x=u32(character+0xc),y=u32(character+0x10);float movement=f32(character+0xc4);
            if(type>5||x>=width||y>=height||!isfinite(movement)) { ok=0;break; }
            uintptr_t army=u32(character+0xe4);unsigned char in_zoc=0;rd(character+0xa2,&in_zoc,1);
            ok=append(buffer,&n,"%s{\"id\":%u,\"identity\":%u,\"name\":\"%s\",\"kind\":%u,\"named_record_identity\":%u,\"army_identity\":%u,\"x\":%u,\"y\":%u,\"movement\":%.3f,\"army_movement\":%.3f,\"leading_units\":%u,\"bodyguard\":%s,\"in_enemy_zoc\":%s,\"move_candidates\":[",i?",":"",i,(unsigned int)character,name,type,(unsigned int)named,(unsigned int)army,x,y,movement,isfinite(f32(character+0x14c))?f32(character+0x14c):0.,u32(army+AI_ARMY_UNIT_COUNT),u32(character+0xec)?"true":"false",in_zoc?"true":"false");
            int written=0;
            if(include_moves)for(int dy=-1;ok&&dy<=1;dy++)for(int dx=-1;ok&&dx<=1;dx++) {
                int tx=(int)x+dx,ty=(int)y+dy;if((!dx&&!dy)||tx<0||ty<0||tx>=(int)width||ty>=(int)height)continue;
                uintptr_t tile=tiles+((uintptr_t)ty*width+tx)*0x34;unsigned char land=0;rd(tile+0xa,&land,1);
                unsigned int owner=u32(tile+0x1c)&31u;
                if(!u32(tile)&&(type==3?!land:land)) {
                    uintptr_t view=u32(faction+0x184);unsigned char visibility=0;char owner_text[16]="null";
                    if(u32(view+4)==width&&u32(view+8)==height)rd(u32(view)+(size_t)ty*width+tx,&visibility,1);
                    if(visibility>=2)snprintf(owner_text,sizeof owner_text,"%u",owner);
                    ok=append(buffer,&n,"%s{\"x\":%d,\"y\":%d,\"owner\":%s}",written++?",":"",tx,ty,owner_text);
                }
            }
            unsigned int route_count=u32(character+0x2e8);uintptr_t route=u32(character+0x2e0);
            if(route_count>4096||(route_count&&!readable(route,route_count*8))) { ok=0;break; }
            if(ok)ok=append(buffer,&n,"],\"moving\":%s,\"route_points\":%u,\"route_destination\":",((int(__attribute__((thiscall)) *)(void *))0x8ee84cu)((void *)(character+0x108))?"true":"false",route_count);
            uint32_t destination[2]={0};
            if(route_count&&rd(route+(route_count-1)*8,destination,8)&&destination[0]<width&&destination[1]<height) {
                if(ok)ok=append(buffer,&n,"{\"x\":%u,\"y\":%u}",destination[0],destination[1]);
            } else if(ok)ok=append(buffer,&n,"null");
            unsigned char future_count=0,future_capacity=0;uintptr_t future=u32(character+0x2ec);
            if(!rd(character+0x2f0,&future_capacity,1)||!rd(character+0x2f1,&future_count,1)||future_count>future_capacity||
               (future_count&&!readable(future,future_count*12))) { ok=0;break; }
            if(ok)ok=append(buffer,&n,",\"native_order_type\":%u,\"queued_route_segments\":%u,\"queued_route_destination\":",u32(character+0xb4),(unsigned int)future_count);
            unsigned int future_points=future_count?u32(future+(future_count-1)*12+8):0;
            uintptr_t future_coords=future_count?u32(future+(future_count-1)*12):0;
            if(future_points&&future_points<=4096&&rd(future_coords+(future_points-1)*8,destination,8)&&destination[0]<width&&destination[1]<height) {
                if(ok)ok=append(buffer,&n,"{\"x\":%u,\"y\":%u}",destination[0],destination[1]);
            } else if(ok)ok=append(buffer,&n,"null");
            uintptr_t movement_manager=u32(0x2738348u),active=movement_manager+0x6c;unsigned int queued=u32(active+8);int member=0;
            int order_known=movement_manager&&readable(active,12)&&u32(character+0x16c)==character&&queued<=512&&(!queued||readable(u32(active),queued*4));
            if(order_known)for(unsigned int j=0;j<queued;j++)if(u32(u32(active)+4*j)==character)member=1;
            if(ok)ok=append(buffer,&n,",\"order_idle\":%s",!order_known?"null":!member&&!u32(character+0x170)&&!u32(character+0x174)&&!route_count&&!future_count?"true":"false");
            if(ok)ok=append(buffer,&n,",\"attributes\":");
            if(ok&&named&&u32(named+0x18c)==faction)ok=append(buffer,&n,"{\"command\":%d,\"influence\":%d,\"management\":%d,\"subterfuge\":%d,\"loyalty\":%d}",(int32_t)u32(named+0x2c),(int32_t)u32(named+0x30),(int32_t)u32(named+0x34),(int32_t)u32(named+0x38),(int32_t)u32(named+0x3c));
            else if(ok)ok=append(buffer,&n,"null");
            /* Traits as name:[level,points]; ruler and heir from the faction
             * record (+0xac, +0xb0); EB adds its Factionheir trait only later. */
            if(ok)ok=append(buffer,&n,",\"faction_leader\":%s,\"faction_heir\":%s,\"heir_eligible\":%s,\"traits\":",named&&named==u32(faction+0xac)?"true":"false",named&&named==u32(faction+0xb0)?"true":"false",heir_eligible(character,faction)?"true":"false");
            if(ok)ok=append_character_traits(buffer,&n,named,faction);
            if(ok&&named&&u32(named+0x18c)==faction)ok=append_character_ancillaries(buffer,&n,named);
            if(ok)ok=append(buffer,&n,"}");
        }
        if(ok&&append(buffer,&n,"]}\n")) { send_line(buffer);free(buffer);return; }
        free(buffer);valid=0;reason="owned character inventory or tile layout not qualified";
    }
    else if(valid && action && !strcmp(action,"transfer_ancillary")) {
        /* The stock ancillary drag-and-drop between two generals of one stack (UI 0x593D94 -> 0x5A6E44): the engine
         * checks the same stack, fewer than 8 ancillaries, no duplicate, the faction mask and every exclusion, then
         * removes the ancillary from the giver and adds it to the receiver with its effects. Private model campaigns
         * only; the result is read back from both records. */
        uintptr_t giver=owned_campaign_character(faction,(int)mj_num(&object,"from",-1)),taker=owned_campaign_character(faction,(int)mj_num(&object,"to",-1));
        uintptr_t from=u32(giver+0x78),to=u32(taker+0x78);const char *wanted=mj_str(&object,"ancillary");uintptr_t definition=0;
        if(giver&&from&&u32(from+0x18c)==faction&&wanted)for(unsigned int i=0;i<u32(from+0x118)&&i<8;i++) {
            char name[96];uintptr_t d=named_ancillary(from,i);if(ancillary_name(d,name)&&!strcmp(name,wanted))definition=d;
        }
        if(!campaign_all_npc||!giver||!taker||giver==taker||!from||!to||u32(to+0x18c)!=faction||
           mj_u32(&object,"from_identity",0)!=(uint32_t)giver||mj_u32(&object,"to_identity",0)!=(uint32_t)taker||!definition) {
            valid=0;reason="two distinct own named characters and an ancillary the giver holds are required";
        } else {
            invoked=1;
            char moved=((char(__attribute__((thiscall)) *)(void *,void *,void *,char))0x5a6e44u)((void *)from,(void *)definition,(void *)to,0);
            int held=0,kept=0;
            for(unsigned int i=0;i<u32(to+0x118)&&i<8;i++)if(named_ancillary(to,i)==definition)held=1;
            for(unsigned int i=0;i<u32(from+0x118)&&i<8;i++)if(named_ancillary(from,i)==definition)kept=1;
            valid=moved&&held&&!kept;
            reason=valid?"stock ancillary transfer completed":moved?"ancillary transfer needs effect reconciliation; no retry":
                "the engine refused: not in the same stack, receiver full (8), duplicate, not allowed for the faction, or excluded by one of the receiver's ancillaries";
            if(!moved)invoked=0;
            note("ancillary transfer %s from=%u to=%u moved=%d held=%d kept=%d",wanted,(unsigned int)giver,(unsigned int)taker,(int)moved,held,kept);
        }
    }
    else if(valid && action && !strcmp(action,"infrastructure_options")) {
        uintptr_t character=owned_campaign_character(faction,(int)mj_num(&object,"character",-1)),army=u32(character+0xe4);
        char reply[1024];size_t n=0;int ok=character!=0;
        int x=(int)mj_num(&object,"build_x",(int)u32(character+12)),y=(int)mj_num(&object,"build_y",(int)u32(character+16));
        uintptr_t view=u32(faction+0x184);unsigned int width=u32(view+4),height=u32(view+8);unsigned char visibility=0;
        if(x<0||y<0||x>=(int)width||y>=(int)height||!rd(u32(view)+(size_t)y*width+x,&visibility,1)||visibility<2)ok=0;
        if(ok)ok=append(reply,&n,"{\"type\":\"campaign_infrastructure_options\",\"request\":\"%s\",\"ok\":true,\"character_identity\":%u,\"army_identity\":%u,\"x\":%u,\"y\":%u,\"at_current_position\":%s,\"options\":[",request,(unsigned int)character,(unsigned int)army,(unsigned int)x,(unsigned int)y,x==(int)u32(character+12)&&y==(int)u32(character+16)?"true":"false");
        if(ok&&army&&u32(army+0x54)==faction&&u32(army+0xf0)==character&&u32(u32(character+0x80))==5) {
            uint32_t xy[2]={(uint32_t)x,(uint32_t)y};
            int fort=((int(__attribute__((thiscall)) *)(void *,void *))0x6fe658u)((void *)army,xy);
            int tower=((int(__attribute__((thiscall)) *)(void *,void *))0x6fe8b8u)((void *)army,xy);
            int fort_cost=((int(__attribute__((cdecl)) *)(void *))0x896978u)((void *)faction);
            int tower_cost=((int(__attribute__((cdecl)) *)(void *))0x8969a8u)((void *)faction);
            ok=append(reply,&n,"{\"kind\":\"fort\",\"cost\":%d,\"validation\":%d,\"enabled\":%s},{\"kind\":\"watchtower\",\"cost\":%d,\"validation\":%d,\"enabled\":%s}",fort_cost,fort,fort==0&&fort_cost>=0?"true":"false",tower_cost,tower,tower==0&&tower_cost>=0?"true":"false");
        }
        if(ok&&append(reply,&n,"]}\n")) { send_line(reply);return; }
        valid=0;reason="owned character required for native infrastructure quotes";
    }
    else if(valid && action && !strcmp(action,"build_infrastructure")) {
        uintptr_t character=owned_campaign_character(faction,(int)mj_num(&object,"character",-1)),army=u32(character+0xe4);
        const char *kind=mj_str(&object,"kind");int tower=kind&&!strcmp(kind,"watchtower"),fort=kind&&!strcmp(kind,"fort");
        int cost=0;
        if(!character||(!tower&&!fort)||!army||u32(army+0x54)!=faction||u32(army+0xf0)!=character||u32(u32(character+0x80))!=5||
           mj_u32(&object,"identity",0)!=(uint32_t)character||mj_u32(&object,"army_identity",0)!=(uint32_t)army||
           (int)mj_num(&object,"x",-1)!=(int)u32(character+12)||(int)mj_num(&object,"y",-1)!=(int)u32(character+16)) {
            valid=0;reason="exact owned field general, army and quoted position required";
        } else {
            uint32_t xy[2]={u32(character+12),u32(character+16)};
            cost=((int(__attribute__((cdecl)) *)(void *))(tower?0x8969a8u:0x896978u))((void *)faction);
            int check=((int(__attribute__((thiscall)) *)(void *,void *))(tower?0x6fe8b8u:0x6fe658u))((void *)army,xy);
            if(cost<0||cost!=(int)mj_num(&object,"cost",-1)||balance<cost||check) { valid=0;reason="native infrastructure price/terrain/general validation changed"; }
            else {
                unsigned int offset=tower?0x130u:0x124u,before=u32(faction+offset);invoked=1;
                int result=((int(__attribute__((thiscall)) *)(void *))(tower?0x6fe7ccu:0x6fe534u))((void *)army);
                valid=result!=0&&u32(faction+offset)==before+1&&(int32_t)u32(faction+0x508)==balance-cost;
                reason=valid?"stock infrastructure build committed with exact roster and native-price debit":"infrastructure invocation needs effect reconciliation; no retry";
                note("infrastructure effect kind=%s actor=%u army=%u native_result=%d cost=%d roster_before=%u roster_after=%u money_before=%d money_after=%d",kind,(unsigned int)character,(unsigned int)army,result,cost,before,u32(faction+offset),balance,(int32_t)u32(faction+0x508));
            }
        }
    }
    else if(valid && action && !strcmp(action,"embark_army")) {
        uintptr_t actor=owned_campaign_character(faction,(int)mj_num(&object,"character",-1)),target=owned_campaign_character(faction,(int)mj_num(&object,"fleet_character",-1));
        uintptr_t land=u32(actor+0xe4),fleet=u32(target+0xe4);unsigned int kind=u32(u32(actor+0x80));
        char digest[65];const char *expected=mj_str(&object,"roster_sha256");
        if(!campaign_all_npc||!actor||!target||kind<4||kind>5||u32(u32(target+0x80))!=3||!land||!fleet||land==fleet||
           u32(land+0x54)!=faction||u32(fleet+0x54)!=faction||!u32(land+0x64)||u32(land+0x64)>20||!u32(fleet+0x64)||u32(fleet+0x64)>20||
           u32(fleet+0xb4)||u32(land+0xbc)||mj_u32(&object,"identity",0)!=actor||mj_u32(&object,"fleet_identity",0)!=target||
           mj_u32(&object,"army_identity",0)!=land||mj_u32(&object,"fleet_army_identity",0)!=fleet||!expected||!army_roster_hash(land,digest)||strcmp(expected,digest)||
           abs((int)u32(actor+12)-(int)u32(target+12))>8||abs((int)u32(actor+16)-(int)u32(target+16))>8) {
            valid=0;reason="exact owned field army and empty friendly fleet within native approach range required";
        } else {
            uintptr_t order=((uintptr_t(__attribute__((thiscall)) *)(void *,void *,int,int))0x595058u)((void *)actor,(void *)target,0,0);
            if(!order) { valid=0;reason="native friendly-fleet action factory refused; no embarkation claim"; }
            else {
                int prepared=((int(__attribute__((thiscall)) *)(void *,void *,int))0x595ca4u)((void *)actor,(void *)order,0);
                /* Evidence in the reply (2026-12-16 audit: an accepted embark whose army never moved, turn 177). */
                snprintf(prepared_action,sizeof prepared_action,",\"prepared_action\":{\"vtable\":\"%08x\",\"type\":%u,\"path_count\":%u,\"order_field\":%g,\"movement\":%g,\"prepared\":%d}",
                    u32(order),u32(order+4),u32(order+0x370),f32(order+0x374),f32(actor+0xc4),prepared);
                if(prepared&&
                   u32(order+0x370)<=72&&!((int(__attribute__((thiscall)) *)(void *))0x57b5ecu)((void *)order)) {
                    ((void(__attribute__((thiscall)) *)(void *,void *))0x59f940u)((void *)actor,(void *)order);
                    invoked=1;reason="native friendly-fleet approach issued; exact cargo/unit endpoint must be observed";
                } else { valid=0;reason="native friendly-fleet path refused; no embarkation claim"; }
                ((void(__attribute__((thiscall)) *)(void *,int))0x57aab8u)((void *)order,0);
            }
        }
    }
    else if(valid && action && !strcmp(action,"disembark_army")) {
        uintptr_t actor=owned_campaign_character(faction,(int)mj_num(&object,"character",-1)),fleet=u32(actor+0xe4),cargo=u32(fleet+0xb4);
        char digest[65];const char *expected=mj_str(&object,"roster_sha256");float movement=cargo_unit_movement_min(cargo);
        int x=(int)mj_num(&object,"x",-1),y=(int)mj_num(&object,"y",-1);uintptr_t map=u32(0x2738314u);unsigned int width=u32(map+0x2c),height=u32(map+0x30);
        unsigned char visibility=0;uintptr_t view=u32(faction+0x184),tile=x>=0&&y>=0&&x<(int)width&&y<(int)height?u32(map+0x48)+((size_t)y*width+x)*0x34:0;
        if(tile)rd(u32(view)+(size_t)y*width+x,&visibility,1);
        unsigned int ground=u32(tile+0x10);int8_t pass=-1;rd(tile+0x25,&pass,1);
        if(!campaign_all_npc||!actor||u32(u32(actor+0x80))!=3||!fleet||!cargo||u32(fleet+0x54)!=faction||u32(cargo+0x54)!=faction||u32(cargo+0xbc)!=fleet||
           mj_u32(&object,"identity",0)!=actor||mj_u32(&object,"cargo_identity",0)!=cargo||!tile||u32(tile)||visibility<2||pass==-1||(ground>=10&&ground<=12)||
           mj_u32(&object,"fleet_army_identity",0)!=fleet||!expected||!army_roster_hash(cargo,digest)||strcmp(expected,digest)||!isfinite(movement)||movement<=0||
           abs((int)u32(actor+12)-x)>1||abs((int)u32(actor+16)-y)>1) {
            valid=0;reason="bound owned fleet/cargo and visible empty passable shore required";
        } else {
            ((void(__attribute__((thiscall)) *)(void *,int,int))0x599ac8u)((void *)actor,x,y);
            invoked=1;reason="stock disembark method invoked; observe actual cargo detachment and landing, not just invocation";
        }
    }
    else if(valid && action && !strcmp(action,"select_character")) {
        uintptr_t character=owned_campaign_character(faction,(int)mj_num(&object,"character",-1));
        if(character) { ((void(__attribute__((cdecl)) *)(void *))AI_UI_SELECT_CHAR)((void *)character);invoked=1;reason="owned character selection invoked"; }
        else { valid=0;reason="owned character ID required"; }
    }
    else if(valid && action && !strcmp(action,"move_character")) {
        uintptr_t character=owned_campaign_character(faction,(int)mj_num(&object,"character",-1));
        int x=(int)mj_num(&object,"x",-1),y=(int)mj_num(&object,"y",-1);
        uintptr_t map=u32(0x2738314u),tiles=u32(map+0x48),view=u32(faction+0x184);unsigned int width=u32(map+0x2c),height=u32(map+0x30);
        int before_x=(int)u32(character+0xc),before_y=(int)u32(character+0x10);
        int admiral=u32(u32(character+0x80))==3;
        if(!character||x<0||y<0||x>=(int)width||y>=(int)height||abs(x-before_x)>32||abs(y-before_y)>32||(x==before_x&&y==before_y)||
           (mj_num(&object,"identity",0)!=0&&mj_u32(&object,"identity",0)!=(uint32_t)character)) {
            valid=0;reason="bounded destination required (on the map, 1-32 tiles from the character)";
        } else {
            /* The requested tile first, then the nearest usable tile within two
             * tiles of it (closest to the character first), each checked the way
             * the stock order is: matching land/sea, passable, no river for land
             * armies, nothing standing there, a native path. Only charted tiles
             * are tried in place of the requested one (no hidden-map probing). */
            const char *first_refusal=NULL;int moved=0,nearby_tried=0,nearby_unreachable=0;static char move_reason[256];
            for(int radius=0;radius<=2&&!moved;radius++) {
                int cx[25],cy[25],count=0;
                for(int dy=-radius;dy<=radius;dy++)for(int dx=-radius;dx<=radius;dx++) {
                    if((abs(dx)>abs(dy)?abs(dx):abs(dy))!=radius)continue;
                    cx[count]=x+dx;cy[count]=y+dy;count++;
                }
                for(int i=1;i<count;i++)for(int j=i;j>0;j--) {
                    int a=abs(cx[j]-before_x)>abs(cy[j]-before_y)?abs(cx[j]-before_x):abs(cy[j]-before_y);
                    int b=abs(cx[j-1]-before_x)>abs(cy[j-1]-before_y)?abs(cx[j-1]-before_x):abs(cy[j-1]-before_y);
                    if(a>=b)break;
                    int t=cx[j];cx[j]=cx[j-1];cx[j-1]=t;t=cy[j];cy[j]=cy[j-1];cy[j-1]=t;
                }
                for(int i=0;i<count&&!moved;i++) {
                    int tx=cx[i],ty=cy[i];const char *why=NULL;
                    if(tx<0||ty<0||tx>=(int)width||ty>=(int)height||abs(tx-before_x)>32||abs(ty-before_y)>32||(tx==before_x&&ty==before_y))continue;
                    uintptr_t tile=tiles+((uintptr_t)ty*width+tx)*0x34;unsigned char land=0,seen=0;int8_t pass=0;
                    rd(tile+0xa,&land,1);rd(tile+0x25,&pass,1);rd(u32(view)+(size_t)ty*width+tx,&seen,1);
                    if(radius&&!seen)continue;
                    if(admiral?land:!land)why=admiral?"destination is land; a fleet needs sea":"destination is water; use a fleet or a contextual order";
                    else if(pass==-1)why="destination is impassable terrain";
                    else if(!admiral&&river_tile(tile))why="destination is a river (impassable except at crossings)";
                    else if(u32(tile)&&!(radius==0&&!admiral&&own_settlement_without_garrison(faction,u32(tile))))why="destination is occupied; use a contextual order (attack, join, enter) for occupied tiles";
                    if(!why) {
                        unsigned char move[0x37c] __attribute__((aligned(16)));
                        ((void *(__attribute__((thiscall)) *)(void *,int))AI_MOVE_ACTION_CTOR)(move,0);
                        int prepared=((int(__attribute__((thiscall)) *)(void *,void *,int,int,int,int))AI_PREPARE_CHAR_MOVE)((void *)character,move,tx,ty,0,0);
                        if(prepared) { ((void(__attribute__((thiscall)) *)(void *,void *))AI_EXEC_CHAR_MOVE)((void *)character,move);moved=1;move_destination_x=tx;move_destination_y=ty; }
                        else { why="no native path to the destination";if(radius)nearby_unreachable++; }
                        ((void(__attribute__((thiscall)) *)(void *,int))AI_MOVE_ACTION_DTOR)(move,0);
                    }
                    if(radius)nearby_tried++;
                    if(!radius&&why)first_refusal=why;
                }
            }
            if(moved) { invoked=1;reason=move_destination_x==x&&move_destination_y==y?"native path-planned movement issued":"native path-planned movement issued to the nearest usable tile"; }
            else {
                valid=0;
                snprintf(move_reason,sizeof move_reason,"%s; %s",first_refusal?first_refusal:"destination unusable",
                    nearby_unreachable?"no nearby tile has a native path either (another landmass, or blocked): use a fleet or another route":
                    nearby_tried?"no usable charted tile within two tiles of it":"no charted tile within two tiles of it");
                reason=move_reason;
            }
        }
    }
    else if(valid && action && (!strcmp(action,"garrison_city")||!strcmp(action,"attack_city")||!strcmp(action,"attack_character")||!strcmp(action,"join_army"))) {
        uintptr_t character=owned_campaign_character(faction,(int)mj_num(&object,"character",-1));
        int target_id=(int)mj_num(&object,"target_faction",-1),target_index=(int)mj_num(&object,"target",-1);
        uintptr_t other=target_id>=0&&target_id<21?u32(campaign+0x1bc+4*target_id):0;
        int join=!strcmp(action,"join_army"),against_character=!strcmp(action,"attack_character")||join;
        uintptr_t target=join?owned_campaign_character(faction,target_index):!strcmp(action,"garrison_city")?owned_campaign_city(faction,(int)mj_num(&object,"city",-1)):
            (against_character?owned_campaign_character(other,target_index):owned_campaign_city(other,target_index));
        if(!character||!target||!u32(character+0xe4)||(!join&&(strcmp(action,"garrison_city")!=0)&&(!other||other==faction))||
           ((int)mj_num(&object,"identity",0)!=0&&(uintptr_t)mj_u32(&object,"identity",0)!=character)||
           ((int)mj_num(&object,"target_identity",0)!=0&&(uintptr_t)mj_u32(&object,"target_identity",0)!=target)) { valid=0;reason="exact owned leading army and contextual target required"; }
        else if(join&&(mj_u32(&object,"identity",0)!=(uint32_t)character||mj_u32(&object,"target_identity",0)!=(uint32_t)target||
                u32(u32(character+0x80))<4||u32(u32(target+0x80))<4||
                character==target||!u32(target+0xe4)||u32(character+0xe4)==u32(target+0xe4)||
                u32(u32(character+0xe4)+0x54)!=faction||u32(u32(target+0xe4)+0x54)!=faction||
                u32(u32(character+0xe4)+0x64)>20||u32(u32(target+0xe4)+0x64)>20||
                u32(u32(character+0xe4)+0x64)+u32(u32(target+0xe4)+0x64)>20||
                abs((int)u32(character+12)-(int)u32(target+12))>8||abs((int)u32(character+16)-(int)u32(target+16))>8)) {
            valid=0;reason="distinct owned field armies within range and combined native20-unit capacity required";
        }
        else if(!strcmp(action,"garrison_city")&&u32(u32(character+0xe4)+AI_ARMY_UNIT_COUNT)+u32(u32(target+0x40)+AI_ARMY_UNIT_COUNT)>20) {
            valid=0;reason="whole-army entry exceeds the native20-unit limit; an explicit exchange is required";
        }
        else if(!join&&strcmp(action,"garrison_city")&&!visible_campaign_target(faction,target,against_character)) {
            valid=0;reason="contextual enemy target is no longer currently visible/detected; replan";
        }
        else {
            uintptr_t factory=against_character?AI_ACTION_FOR_CHAR:AI_ACTION_FOR_CITY;
            uintptr_t order=((uintptr_t(__attribute__((thiscall)) *)(void *,void *,int,int))factory)((void *)character,(void *)target,0,0);
            if(!order) { valid=0;reason="native settlement action factory refused"; }
            else {
                ((void(__attribute__((thiscall)) *)(void *,void *,int))AI_PREPARE_CONTEXT)((void *)character,(void *)order,0);
                unsigned char actor_zoc=0;rd(character+0xa2,&actor_zoc,1);
                note("owned settlement action prepared vtable=%08x type=%u path_count=%u order_field=%g zoc=%u",u32(order),u32(order+4),u32(order+0x370),f32(order+0x374),(unsigned int)actor_zoc);
                /* Evidence in the reply: prepared_action exposes path/cost and native character+0xa2 (in_enemy_zoc),
                 * which stays stale across compound walk+enter/join orders until the queue empties (0x59c627 -> 0x597b84). */
                snprintf(prepared_action,sizeof prepared_action,",\"prepared_action\":{\"vtable\":\"%08x\",\"type\":%u,\"path_count\":%u,\"order_field\":%g,\"movement\":%g,\"in_enemy_zoc\":%s}",
                    u32(order),u32(order+4),u32(order+0x370),f32(order+0x374),f32(character+0xc4),actor_zoc?"true":"false");
                /* The qualified UI consumer0xb25e68 ->0xb26013 executes the
                 * contextual action after preparation; it does not require the
                 * move-only preview's immediate path count. Judge the actual
                 * garrison effect from subsequent world state. */
                /* The unit exchange panel (2026-12-16 audit): all six cases were an entry or merge prepared with no path and no
                 * cost by an army that had already moved this turn (the harness says so with "moved"); the same actions by
                 * unmoved armies entered normally. Such an action is refused before the engine runs it. */
                if(mj_num(&object,"moved",0)!=0&&u32(order+0x370)==0&&f32(order+0x374)==0) {
                    valid=0;reason="no native route this turn for an army that already moved (prepared path 0, cost 0; the engine would open the unit exchange panel); nothing invoked";
                }
                else { ((void(__attribute__((thiscall)) *)(void *,void *))AI_EXEC_CHAR_MOVE)((void *)character,(void *)order);invoked=1;reason="native owned-settlement order issued"; }
                uintptr_t destroy=u32(u32(order));
                if(destroy>=0x401000u&&destroy<0xfaf000u)((void(__attribute__((thiscall)) *)(void *,int))destroy)((void *)order,1);
                else note("owned contextual action destructor unavailable; object retained=%p",(void *)order);
            }
        }
    }
    else if(valid && action && (!strcmp(action,"spy_city")||!strcmp(action,"spy_character")||!strcmp(action,"diplomacy_city")||!strcmp(action,"diplomacy_character"))) {
        int talk=!strncmp(action,"diplomacy_",10);
        uintptr_t actor=owned_campaign_character(faction,(int)mj_num(&object,"character",-1));int against_character=!strcmp(action,"spy_character")||!strcmp(action,"diplomacy_character");
        int other_id=(int)mj_num(&object,"target_faction",-1),index=(int)mj_num(&object,"target",-1);
        uintptr_t other=other_id>=0&&other_id<21?u32(campaign+0x1bc+4*other_id):0;
        uintptr_t target=against_character?owned_campaign_character(other,index):owned_campaign_city(other,index);
        if((!talk&&!spy_result_hook_ready)||!campaign_all_npc||!actor||!target||other==faction||
           u32(u32(actor+0x80))!=(talk?2u:0u)||(talk&&other_id==20)||
           mj_u32(&object,"identity",0)!=(uint32_t)actor||mj_u32(&object,"target_identity",0)!=(uint32_t)target||
           !isfinite(f32(actor+0xc4))||f32(actor+0xc4)<=0||abs((int)u32(actor+12)-(int)u32(target+12))>32||
           abs((int)u32(actor+16)-(int)u32(target+16))>32||!visible_campaign_target(faction,target,against_character)||
           (!talk&&against_character&&!u32(target+0xe4))) { valid=0;reason="exact owned mobile agent and perceived eligible foreign target required"; }
        else if(!talk&&!against_character&&*(unsigned char *)(target+0x84)) {
            valid=0;reason="spy entry into a besieged city is not admitted by this harness; no mission or movement invoked";
        }
        else {
            uintptr_t order=((uintptr_t(__attribute__((thiscall)) *)(void *,void *,int,int))(against_character?AI_ACTION_FOR_CHAR:AI_ACTION_FOR_CITY))((void *)actor,(void *)target,talk?20:25,0);
            if(!order) { valid=0;reason="stock agent mission factory refused"; }
            else {
                int prepared=((int(__attribute__((thiscall)) *)(void *,void *,int))AI_PREPARE_CONTEXT)((void *)actor,(void *)order,0);
                note("agent action prepared actor=%u target=%u vtable=%08x native_type=%u path_count=%u prepared=%d movement=%g",(unsigned int)actor,(unsigned int)target,u32(order),u32(order+4),u32(order+0x370),prepared,f32(actor+0xc4));
                unsigned int steps=u32(order+0x370),head=u32(order+0x368);
                if(steps<=72)for(unsigned int i=0;i<steps;i++) {
                    uintptr_t point=order+8+((head+i)%72)*12;
                    note("agent prepared step=%u x=%u y=%u kind=%u",i,u32(point),u32(point+4),(unsigned int)*(unsigned char *)(point+8));
                }
                if(!prepared||steps>72||(!talk&&((int(__attribute__((thiscall)) *)(void *))0x57b5ecu)((void *)order))) {
                    valid=0;reason="unprepared agent approach or non-ordinary spy steps not admitted; no movement or mission invoked";
                } else {
                    ((void(__attribute__((thiscall)) *)(void *,void *))AI_EXEC_CHAR_MOVE)((void *)actor,(void *)order);
                    invoked=1;reason=talk?"stock diplomatic approach issued; inspect native negotiation before further orders":"stock spy travel/mission issued; await native result, no replay";
                }
                uintptr_t destroy=u32(u32(order));
                if(destroy>=0x401000u&&destroy<0xfaf000u)((void(__attribute__((thiscall)) *)(void *,int))destroy)((void *)order,1);
            }
        }
    }
    else if(valid && action && !strcmp(action,"sabotage_city")) {
        if(!sabotage_result_hook_ready&&campaign_all_npc)sabotage_result_hook_ready=install_sabotage_result_hook();
        uintptr_t actor=owned_campaign_character(faction,(int)mj_num(&object,"character",-1));int other_id=(int)mj_num(&object,"target_faction",-1);
        uintptr_t other=other_id>=0&&other_id<21?u32(campaign+0x1bc+4*other_id):0,city=owned_campaign_city(other,(int)mj_num(&object,"target",-1));
        if(!campaign_all_npc||!sabotage_result_hook_ready||!actor||!city||other==faction||u32(u32(actor+0x80))!=1||
           mj_u32(&object,"identity",0)!=(uint32_t)actor||mj_u32(&object,"target_identity",0)!=(uint32_t)city||
           !isfinite(f32(actor+0xc4))||f32(actor+0xc4)<=0||abs((int)u32(actor+12)-(int)u32(city+12))>32||abs((int)u32(actor+16)-(int)u32(city+16))>32||
           !visible_campaign_target(faction,city,0)||!city_has_sabotage_target(city)) { valid=0;reason="exact mobile owned assassin and native-eligible perceived foreign city required"; }
        else {
            uintptr_t order=((uintptr_t(__attribute__((thiscall)) *)(void *,void *,int,int))AI_ACTION_FOR_CITY)((void *)actor,(void *)city,28,0);
            if(!order) { valid=0;reason="stock sabotage action factory refused"; }
            else {
                ((int(__attribute__((thiscall)) *)(void *,void *,int))AI_PREPARE_CONTEXT)((void *)actor,(void *)order,0);
                ((void(__attribute__((thiscall)) *)(void *,void *))AI_EXEC_CHAR_MOVE)((void *)actor,(void *)order);
                invoked=1;reason="stock sabotage travel/mission issued; native building choice and risk retained; no replay";
                uintptr_t destroy=u32(u32(order));if(destroy>=0x401000u&&destroy<0xfaf000u)((void(__attribute__((thiscall)) *)(void *,int))destroy)((void *)order,1);
            }
        }
    }
    else if(valid && action && !strcmp(action,"assassinate_character")) {
        if(!assassination_result_hook_ready&&campaign_all_npc)assassination_result_hook_ready=install_assassination_result_hook();
        uintptr_t actor=owned_campaign_character(faction,(int)mj_num(&object,"character",-1));
        int other_id=(int)mj_num(&object,"target_faction",-1),index=(int)mj_num(&object,"target",-1);
        uintptr_t other=other_id>=0&&other_id<21?u32(campaign+0x1bc+4*other_id):0,target=owned_campaign_character(other,index);
        if(!assassination_result_hook_ready||!campaign_all_npc||!actor||!target||other==faction||
           u32(u32(actor+0x80))!=1||!u32(target+0x78)||mj_u32(&object,"identity",0)!=(uint32_t)actor||
           mj_u32(&object,"target_identity",0)!=(uint32_t)target||!isfinite(f32(actor+0xc4))||f32(actor+0xc4)<=0||
           abs((int)u32(actor+12)-(int)u32(target+12))>32||abs((int)u32(actor+16)-(int)u32(target+16))>32||
           !perceived_assassination_target(campaign,faction,target)) { valid=0;reason="exact owned mobile assassin and perceived foreign named character required"; }
        else {
            uintptr_t order=((uintptr_t(__attribute__((thiscall)) *)(void *,void *,int,int))AI_ACTION_FOR_CHAR)((void *)actor,(void *)target,26,0);
            if(!order) { valid=0;reason="stock assassination action factory refused"; }
            else {
                ((void(__attribute__((thiscall)) *)(void *,void *,int))AI_PREPARE_CONTEXT)((void *)actor,(void *)order,0);
                ((void(__attribute__((thiscall)) *)(void *,void *))AI_EXEC_CHAR_MOVE)((void *)actor,(void *)order);
                invoked=1;reason="stock assassination travel/mission issued; await native result, no replay";
                uintptr_t destroy=u32(u32(order));
                if(destroy>=0x401000u&&destroy<0xfaf000u)((void(__attribute__((thiscall)) *)(void *,int))destroy)((void *)order,1);
            }
        }
    }
    else if(valid && action && !strcmp(action,"open_construction")) {
        int selected=select_campaign_tab("settlement_info_construction_tab");
        invoked=selected==1||(selected==0&&invoke_campaign_button("construction_button"));valid=invoked;reason=invoked?"construction panel selected":"construction panel unavailable or blocked";
    }
    else if(valid && action && !strcmp(action,"open_garrison")) {
        uintptr_t city=owned_campaign_city(faction,(int)mj_num(&object,"city",-1));
        if(!city||mj_u32(&object,"identity",0)!=(uint32_t)city||u32(u32(0x2738480u)+0x16c)!=city||
           !ready_campaign_button("end_turn")) { valid=0;reason="exact selected owned city and interactive map required for garrison view"; }
        else {
            invoked=select_campaign_tab("hud_show_units_tab")==1;valid=invoked;
            reason=invoked?"ordinary enabled garrison-unit tab requested; verify owned card bindings":"native garrison-unit tab unavailable or blocked";
        }
    }
    else if(valid && action && !strcmp(action,"open_city_details")) {
        uintptr_t city=owned_campaign_city(faction,(int)mj_num(&object,"city",-1));
        uintptr_t selection=u32(0x2738480u),root=named_campaign_ui("strat_ui"),ui=u32(0x2740cccu),panel=named_campaign_ui("own_settlement_info_scroll");
        if(!city||u32(selection+0x16c)!=city||!root||u32(root)!=0x2a566e0u||ui!=root) {
            valid=0;reason="exact selected owned city and native map controller required";
        } else if(panel) {
            valid=u32(panel)==0x2a4a7c0u&&u32(panel+0x2e0)==city;
            reason=valid?"exact owned city details already open":"different details panel remains open";
        } else if(!ready_campaign_button("end_turn")) { valid=0;reason="interactive native map required before city details"; }
        else {
            uint32_t xy[2]={u32(city+12),u32(city+16)},handle[4]={0};
            int classification=((int(__attribute__((stdcall)) *)(void *,void *))0xc3bba0u)(xy,handle);
            if(classification!=0||handle[0]!=(uint32_t)city) { valid=0;reason="native selected-city ownership classification differs"; }
            else {
                /* Ordinary stock settlement-info request queues the native
                 * deferred UI action. Five stack arguments, RET14h, thiscall.
                 * No pixel targeting or direct dialog construction. */
                ((void(__attribute__((thiscall)) *)(void *,uint32_t,uint32_t,uint32_t,uint32_t,unsigned char))0xc3bc48u)
                    ((void *)ui,handle[0],handle[1],handle[2],handle[3],0);
                invoked=1;reason="ordinary owned settlement-details request queued; verify exact panel";
            }
        }
    }
    else if(valid && action && !strcmp(action,"construction_automation")) {
        uintptr_t city=owned_campaign_city(faction,(int)mj_num(&object,"city",-1));
        if(city) {
            ((void(__attribute__((thiscall)) *)(void *,int))AI_CITY_AUTO_BUILD)((void *)city,mj_bool(&object,"enabled",1));
            invoked=1;reason="native construction automation setter invoked";
        } else { valid=0;reason="owned settlement ID required"; }
    }
    else if(valid && action && !strcmp(action,"recruitment_automation")) {
        uintptr_t city=owned_campaign_city(faction,(int)mj_num(&object,"city",-1));
        if(city) {
            ((void(__attribute__((thiscall)) *)(void *,int))AI_CITY_AUTO_RECRUIT)((void *)city,mj_bool(&object,"enabled",1));
            invoked=1;reason="native recruitment automation setter invoked";
        } else { valid=0;reason="owned settlement ID required"; }
    }
    else if(valid && action && !strcmp(action,"open_recruitment")) {
        int selected=select_campaign_tab("settlement_info_recruitment_tab");
        invoked=selected==1||(selected==0&&invoke_campaign_button("recruitment_button"));valid=invoked;reason=invoked?"recruitment panel selected":"recruitment panel unavailable or blocked";
    }
    else if(valid && action && (!strcmp(action,"open_repair")||!strcmp(action,"open_retraining"))) {
        const char *name=!strcmp(action,"open_repair")?"settlement_info_repair_tab":"settlement_info_retrain_tab";
        invoked=select_campaign_tab(name)==1;valid=invoked;reason=invoked?"native settlement tab selection event issued":"enabled owned settlement tab required";
    }
    else if(valid && action && !strcmp(action,"autoresolve")) {
        uintptr_t button=named_campaign_ui("prebattle_auto_resolve_button");unsigned char flags=0;
        if(!button||!rd(button+0x28,&flags,1)||(flags&0x18)!=0x18) { valid=0;reason="enabled native autoresolve choice required"; }
        else if(invoke_campaign_button("prebattle_auto_resolve_button")) { invoked=1;reason="ordinary native autoresolve requested"; }
        else { valid=0;reason="autoresolve blocked by native UI input priority"; }
    }
    else if(valid && action && !strcmp(action,"dismiss_advisor")) {
        invoked=invoke_campaign_button("advisor_dismiss_button");valid=invoked;reason=invoked?"NPC advisor bubble dismissed":"no enabled NPC advisor dismissal";
    }
    else if(valid && action && !strcmp(action,"close_enemy_panel")) {
        uintptr_t root=named_campaign_ui("enemy_settlement_info_scroll"),city=root?u32(root+0x304):0;
        if(!root||u32(root)!=0x2a494c0u||!city||u32(city+0x194)==faction||u32(u32(root)+0x118)!=0xc15d30u) {
            static char detail[192];
            uintptr_t vt=root?u32(root):0;
            snprintf(detail,sizeof detail,"exact current foreign settlement information panel required (root=%u vtable=%x city=%u owner=%u faction=%u handler=%x)",
                (unsigned int)root,(unsigned int)vt,(unsigned int)city,city?(unsigned int)u32(city+0x194):0u,(unsigned int)faction,vt&&readable(vt+0x118,4)?(unsigned int)u32(vt+0x118):0u);
            valid=0;reason=detail;
        } else {
            ((void(__attribute__((thiscall)) *)(void *,void *,int))0xc15d30u)((void *)root,NULL,9);
            invoked=1;reason="ordinary enemy information-panel close event issued";
        }
    }
    else if(valid && action && !strcmp(action,"close_exchange_panel")) {
        /* The player's army exchange panel: event 9 reaches its handler 0xbf4f80, which closes it
         * through the stock close path 0xcdd0a8 (as Escape does). No units are moved. */
        uintptr_t root=named_campaign_ui("exchange_scroll");
        if(!campaign_all_npc||!test_human_end_limit||!root||u32(root)!=0x2a3cee0u||u32(u32(root)+0x118)!=0xbf4f80u) {
            valid=0;reason="exact open army exchange panel in a private model turn required";
        } else {
            ((void(__attribute__((thiscall)) *)(void *,void *,int))0xbf4f80u)((void *)root,NULL,9);
            invoked=1;reason="army exchange panel close event issued; no units moved";
        }
    }
    else if(valid && action && !strcmp(action,"close_city_panel")) {
        uintptr_t root=named_campaign_ui("own_settlement_info_scroll"),city=u32(root+0x2e0);
        if(!root||u32(root)!=0x2a4a7c0u||u32(city+0x194)!=faction) { valid=0;reason="exact owned settlement panel required"; }
        else {
            /* The ordinary settlement dialog forwards event9 to its native
             * close handler0xcdd0a8, as with Escape on this particular panel. */
            uintptr_t method=u32(u32(root)+0x118);
            if(method!=0xc1aca4u) { valid=0;reason="unsupported owned panel event binding"; }
            else { ((void(__attribute__((thiscall)) *)(void *,void *,int))method)((void *)root,NULL,9);invoked=1;reason="owned settlement panel close event issued"; }
        }
    }
    else if(valid && test_human_save) {
        uintptr_t root=named_campaign_ui("strat_ui"),receiver=root+0x18,method=u32(u32(receiver)+0x2c);
        if(pending_test_report(campaign,faction)) { valid=0;reason="mandatory private report remains pending; checkpoint not invoked"; }
        else if(queued_test_notification(campaign,faction)) { valid=0;reason="passive notification queued; checkpoint not invoked"; }
        else if(!root||u32(root)!=0x2a566e0u||!ready_campaign_button("end_turn")||method<0x401000u||method>=0xfaf000u) {
            valid=0;reason="safe human map boundary required for private checkpoint";
        } else {
            test_save_sequence++;test_save_serial=campaign_event_serial;test_save_requested=1;test_save_result=-1;test_save_result_request=0;
            uint32_t key[2]={0};
            ((void(__attribute__((thiscall)) *)(void *,const char *))AI_HASHED_STRING_CTOR)(key,"save_stratmap");
            ((void(__attribute__((thiscall)) *)(void *,void *))method)((void *)receiver,key);
            ((void(__attribute__((thiscall)) *)(void *))AI_HASHED_STRING_DTOR)(key);
            invoked=1;reason="ordinary quicksave shortcut issued to private test save directory";
        }
    }
    else if(valid && action && !strcmp(action,"construction_options")) {
        uintptr_t city=owned_campaign_city(faction,(int)mj_num(&object,"city",-1));
        uintptr_t list=named_campaign_ui("available_construction_options");unsigned int count=u32(list+0x54);
        char *buffer=(char *)malloc(MAX_LINE);size_t n=0;int ok=buffer&&city&&list&&count<=256;
        int automatic=(int)(u32(u32(city+0xa74)+0x60)>>16)&255;
        if(ok)ok=append(buffer,&n,"{\"type\":\"campaign_construction_options\",\"request\":\"%s\",\"ok\":true,\"money\":%d,\"city\":%d,\"automatic\":%s,\"queue_count\":%u,\"options\":[",request,balance,(int)mj_num(&object,"city",-1),automatic?"true":"false",u32(city+0x318+0x1dc));
        for(unsigned int i=0;ok&&i<count;i++) {
            uint32_t data[14];char type[96];unsigned char flags;
            if(!construction_preview(city,(int)i,data,type,&flags)) { ok=0;break; }
            int validation=((int(__attribute__((thiscall)) *)(void *))AI_BUILD_VALIDATE)(data);
            ok=append(buffer,&n,"%s{\"id\":%u,\"type\":\"%s\",\"operation_raw\":%u,\"level\":%u,\"cost\":%u,\"base_cost\":%u,\"turns\":%u,\"enabled\":%s,\"validation\":%d}",i?",":"",i,type,data[0],data[4],data[6],data[12],data[8],!automatic&&(flags&0x18)==0x18&&validation==0?"true":"false",validation);
        }
        if(ok&&append(buffer,&n,"]}\n")) { note("campaign construction catalog %s",buffer);send_line(buffer);free(buffer);return; }
        free(buffer);valid=0;reason="select the exact owned settlement before reading options";
    }
    else if(valid && action && !strcmp(action,"queue_construction")) {
        uintptr_t city=owned_campaign_city(faction,(int)mj_num(&object,"city",-1));
        uint32_t data[14];char type[96];unsigned char flags=0;const char *expected=mj_str(&object,"building");
        int automatic=(int)(u32(u32(city+0xa74)+0x60)>>16)&255;
        if(!city||!construction_preview(city,(int)mj_num(&object,"option",-1),data,type,&flags)) { valid=0;reason="exact owned construction option required"; }
        else if(!expected||strcmp(expected,type)||(int)mj_num(&object,"cost",-1)!=(int)data[6]||(int)mj_num(&object,"level",-1)!=(int)data[4]) { valid=0;reason="construction quote changed"; }
        else if(automatic||(flags&0x18)!=0x18||balance<0||data[6]>(unsigned int)balance||data[0]>2) { valid=0;reason="construction or repair unavailable under current policy or funds"; }
        else if(((int(__attribute__((thiscall)) *)(void *))AI_BUILD_VALIDATE)(data)!=0) { valid=0;reason="native construction validation refused"; }
        else {
            int ok=((int(__attribute__((thiscall)) *)(void *,void *))AI_CITY_QUEUE_BUILD)((void *)city,data);
            invoked=ok!=0;valid=ok!=0;reason=ok?"native paid construction queued":"native paid queue refused";
        }
    }
    else if(valid && action && (!strcmp(action,"queue_construction_native")||!strcmp(action,"queue_recruitment_native"))) {
        /* The same native validation and queue calls as queue_construction/queue_recruitment, with
         * the option descriptor from the engine's enumerator (as the native AI queues: 0x51c0c4)
         * instead of the panel's card: no selection, no panel. The quote must match exactly. */
        uintptr_t city=owned_campaign_city(faction,(int)mj_num(&object,"city",-1));int build=!strcmp(action,"queue_construction_native");
        const char *expected=mj_str(&object,build?"building":"unit");int found=-1;
        int build_auto=city?(int)(u32(u32(city+0xa74)+0x60)>>16)&255:1,recruit_auto=city?(int)(u32(u32(city+0xa74)+0x60)>>8)&255:1;
        if(!city||!expected||(unsigned int)mj_num(&object,"identity",0)!=(unsigned int)city) { valid=0;reason="exact owned settlement required"; }
        else if(build) {
            enum { CAP=512 };uint32_t *entries=(uint32_t *)calloc(CAP,0x38);uint32_t list[5]={(uint32_t)(uintptr_t)entries,0,0,CAP,0};
            if(entries)((void(__attribute__((thiscall)) *)(void *,void *,int,int,int))0x5cc0c4u)((void *)city,list,1,1,0);
            for(unsigned int i=0;entries&&!list[1]&&i<list[4]&&i<CAP&&found<0;i++) {
                uint32_t *data=entries+i*14;char type[96]={0};
                if(data[3]==city&&rd(u32(data[1]+0x68),type,95)&&!strcmp(type,expected)&&(int)data[4]==(int)mj_num(&object,"level",-1)&&
                   (int)data[6]==(int)mj_num(&object,"cost",-1)&&(int)data[0]==(int)mj_num(&object,"operation_raw",-1))found=(int)i;
            }
            if(found<0) {
                /* Name what changed (the audit of 2026-12-16: a bare "quote changed" hid its cause). */
                static char changed[192];int same=-1;
                for(unsigned int i=0;entries&&!list[1]&&i<list[4]&&i<CAP&&same<0;i++) {
                    uint32_t *data=entries+i*14;char type[96]={0};
                    if(data[3]==city&&rd(u32(data[1]+0x68),type,95)&&!strcmp(type,expected))same=(int)i;
                }
                if(same<0)snprintf(changed,sizeof changed,"construction quote changed: %.60s is no longer offered in this settlement",expected);
                else { uint32_t *data=entries+same*14;snprintf(changed,sizeof changed,"construction quote changed: %.60s now level %d cost %d operation %d (quoted level %d cost %d operation %d)",
                    expected,(int)data[4],(int)data[6],(int)data[0],(int)mj_num(&object,"level",-1),(int)mj_num(&object,"cost",-1),(int)mj_num(&object,"operation_raw",-1)); }
                valid=0;reason=changed;
            }
            else {
                uint32_t *data=entries+found*14;
                if(build_auto||balance<0||data[6]>(unsigned int)balance||data[0]>2||u32(city+0x318+0x1dc)>=6) { valid=0;reason="construction or repair unavailable under current policy, funds or queue"; }
                else if(((int(__attribute__((thiscall)) *)(void *))AI_BUILD_VALIDATE)(data)!=0) { valid=0;reason="native construction validation refused"; }
                else {
                    int ok=((int(__attribute__((thiscall)) *)(void *,void *))AI_CITY_QUEUE_BUILD)((void *)city,data);
                    invoked=ok!=0;valid=ok!=0;reason=ok?"native paid construction queued":"native paid queue refused";
                }
            }
            free(entries);
        }
        else {
            unsigned char *recruit=(unsigned char *)calloc(1,0x2010);
            if(recruit) { *(uint32_t *)(recruit+0x2000)=(uint32_t)(uintptr_t)recruit;((void(__attribute__((thiscall)) *)(void *,void *))0x5cf4acu)((void *)city,recruit); }
            unsigned int options=recruit?*(uint32_t *)(recruit+0x2004):0;
            for(unsigned int i=0;recruit&&options<=256&&i<options&&found<0;i++) {
                unsigned char *data=recruit+i*0x20;char type[96]={0};unsigned int kind=data[0xd];uintptr_t entry=*(uint32_t *)data;unsigned short cost,men;
                memcpy(&cost,data+0x16,2);memcpy(&men,data+0x18,2);
                if(*(uint32_t *)(data+8)!=city)continue;
                if(kind==0||kind==1) { if(entry<0x10000||!rd(u32(entry),type,95))continue; }
                else if(kind==2&&entry<=2) { static const char *agents[]={"agent:spy","agent:assassin","agent:diplomat"};strcpy(type,agents[entry]); }
                else continue;
                if(!strcmp(type,expected)&&(int)kind==(int)mj_num(&object,"kind",-1)&&(int)cost==(int)mj_num(&object,"cost",-1)&&(int)men==(int)mj_num(&object,"soldiers",-1))found=(int)i;
            }
            if(found<0) {
                static char changed[192];int same=-1;unsigned short now_cost=0,now_men=0;
                for(unsigned int i=0;recruit&&options<=256&&i<options&&same<0;i++) {
                    unsigned char *data=recruit+i*0x20;char type[96]={0};unsigned int kind=data[0xd];uintptr_t entry=*(uint32_t *)data;
                    if(*(uint32_t *)(data+8)!=city)continue;
                    if(kind==0||kind==1) { if(entry<0x10000||!rd(u32(entry),type,95))continue; }
                    else if(kind==2&&entry<=2) { static const char *agents[]={"agent:spy","agent:assassin","agent:diplomat"};strcpy(type,agents[entry]); }
                    else continue;
                    if(!strcmp(type,expected)) { same=(int)i;memcpy(&now_cost,data+0x16,2);memcpy(&now_men,data+0x18,2); }
                }
                if(same<0)snprintf(changed,sizeof changed,"recruitment quote changed: %.60s is no longer offered in this settlement (%u options)",expected,options);
                else snprintf(changed,sizeof changed,"recruitment quote changed: %.60s now cost %u men %u (quoted cost %d men %d)",expected,now_cost,now_men,(int)mj_num(&object,"cost",-1),(int)mj_num(&object,"soldiers",-1));
                valid=0;reason=changed;
            }
            else {
                unsigned char data[32] __attribute__((aligned(4)));memcpy(data,recruit+found*0x20,32);unsigned short cost;memcpy(&cost,data+0x16,2);
                if(recruit_auto||balance<0||cost>(unsigned int)balance||u32(city+0x1e0+0x128)>=9) { valid=0;reason="recruitment unavailable under current policy, funds or queue"; }
                else { int refused=((int(__attribute__((thiscall)) *)(void *,void *))AI_RECRUIT_VALIDATE)((void *)(city+0x1e0),data);
                if(refused!=0) {
                    /* The validator 0x5d489c: 1 queue full, 2 population (0x5cdfe0: the level's minimum population
                     * (table 0x104d528, 16 bytes per level at settlement+0x1b4) plus these men exceeds the population at
                     * +0x1030; seen after an earlier recruit in the same city drew it down), 3 funds, 5 duplicate, 6 not
                     * this turn or owner. */
                    static char why[192];uintptr_t place=u32(city+0x1e0+0x130);unsigned short men;memcpy(&men,data+0x18,2);
                    if(refused==2&&place)snprintf(why,sizeof why,"native recruitment validation refused (code 2: population %u cannot spare %u men above the settlement's minimum %u; queue %u)",
                        u32(place+0x1030),men,u32(0x104d528u+u32(place+0x1b4)*16),u32(city+0x1e0+0x128));
                    else snprintf(why,sizeof why,"native recruitment validation refused (code %d, queue %u)",refused,u32(city+0x1e0+0x128));
                    valid=0;reason=why;
                }
                else {
                    int ok=((int(__attribute__((thiscall)) *)(void *,void *))AI_CITY_QUEUE_RECRUIT)((void *)city,data);
                    invoked=ok!=0;valid=ok!=0;reason=ok?"native paid recruitment queued":"native paid recruitment refused";
                }
                }
            }
            free(recruit);
        }
    }
    else if(valid && action && !strcmp(action,"native_city_options")) {
        /* Build and recruit options of every owned settlement from the engine's own enumerators,
         * the calls the settlement panel makes to fill its card lists (0xb2c390 -> 0x5cc0c4
         * (city,list,1,1,0); 0xb2c3c4 -> 0x5cf4ac(city,list)), without opening a panel.
         * "enabled" is the panel's card state, reproduced from logged panel catalogs (2026-12-14:
         * build 14,311/14,311, recruit 5,896/5,896): not automated, native validation 0, cost
         * within the treasury, queue below 6 (build) or 9 (recruit). Execution keeps the panel path. */
        unsigned int count=u32(faction+0x118);char *buffer=(char *)malloc(MAX_LINE);size_t n=0;
        enum { BUILD_CAPACITY=512 };
        uint32_t *build_entries=(uint32_t *)calloc(BUILD_CAPACITY,0x38);unsigned char *recruit=(unsigned char *)calloc(1,0x2010);
        int ok=buffer&&build_entries&&recruit&&count<=256;const char *failure=NULL;
        if(ok)ok=append(buffer,&n,"{\"type\":\"campaign_native_city_options\",\"request\":\"%s\",\"ok\":true,\"money\":%d,\"cities\":[",request,balance);
        for(unsigned int c=0;ok&&c<count;c++) {
            uintptr_t city=owned_campaign_city(faction,(int)c);if(!city) { ok=0;break; }
            uint32_t list[5]={(uint32_t)(uintptr_t)build_entries,0,0,BUILD_CAPACITY,0};
            ((void(__attribute__((thiscall)) *)(void *,void *,int,int,int))0x5cc0c4u)((void *)city,list,1,1,0);
            if(list[1]||list[4]>BUILD_CAPACITY) { ok=0;failure="native construction list overflowed its first chunk";break; }
            int build_auto=(int)(u32(u32(city+0xa74)+0x60)>>16)&255,recruit_auto=(int)(u32(u32(city+0xa74)+0x60)>>8)&255;
            unsigned int build_queue=u32(city+0x318+0x1dc),recruit_queue=u32(city+0x1e0+0x128);
            ok=append(buffer,&n,"%s{\"city\":%u,\"identity\":%u,\"build_automatic\":%s,\"build_queue\":%u,\"build\":[",c?",":"",c,(unsigned int)city,build_auto?"true":"false",build_queue);
            for(unsigned int i=0;ok&&i<list[4];i++) {
                uint32_t *data=build_entries+i*14;char type[96]={0};
                if(data[3]!=city||!rd(u32(data[1]+0x68),type,95)) { ok=0;break; }
                for(unsigned int j=0;type[j];j++)if(!((type[j]>='a'&&type[j]<='z')||(type[j]>='A'&&type[j]<='Z')||(type[j]>='0'&&type[j]<='9')||type[j]=='_')) { ok=0;break; }
                if(!ok||!type[0]||data[4]>16||data[6]>10000000u) { ok=0;break; }
                int validation=((int(__attribute__((thiscall)) *)(void *))AI_BUILD_VALIDATE)(data);
                int enabled=!build_auto&&validation==0&&balance>=0&&data[6]<=(uint32_t)balance&&build_queue<6;
                ok=append(buffer,&n,"%s{\"id\":%u,\"type\":\"%s\",\"operation_raw\":%u,\"level\":%u,\"cost\":%u,\"base_cost\":%u,\"turns\":%u,\"enabled\":%s,\"validation\":%d}",i?",":"",i,type,data[0],data[4],data[6],data[12],data[8],enabled?"true":"false",validation);
            }
            if(ok)ok=append(buffer,&n,"],\"recruit_automatic\":%s,\"recruit_queue\":%u,\"population_recruited\":%u,\"recruit\":[",recruit_auto?"true":"false",recruit_queue,u32(city+0xdd8+0x18));
            memset(recruit,0,0x2010);*(uint32_t *)(recruit+0x2000)=(uint32_t)(uintptr_t)recruit;
            if(ok)((void(__attribute__((thiscall)) *)(void *,void *))0x5cf4acu)((void *)city,recruit);
            unsigned int options=*(uint32_t *)(recruit+0x2004);
            if(ok&&options>256) { ok=0;failure="native recruitment list exceeded its 256 entries";break; }
            for(unsigned int i=0;ok&&i<options;i++) {
                unsigned char *data=recruit+i*0x20;char type[96]={0};unsigned int kind=data[0xd];uintptr_t entry=*(uint32_t *)data;
                if(*(uint32_t *)(data+8)!=city) { ok=0;break; }
                if(kind==0||kind==1) {
                    if(entry<0x10000||!rd(u32(entry),type,95)) { ok=0;break; }
                    for(unsigned int j=0;type[j];j++)if(type[j]=='"'||type[j]=='\\'||(unsigned char)type[j]<32) { ok=0;break; }
                } else if(kind==2&&entry<=2) {
                    static const char *agents[]={"agent:spy","agent:assassin","agent:diplomat"};strcpy(type,agents[entry]);
                } else { ok=0;break; }
                if(!ok||!type[0])break;
                unsigned short cost,men;memcpy(&cost,data+0x16,2);memcpy(&men,data+0x18,2);
                int validation=((int(__attribute__((thiscall)) *)(void *,void *))AI_RECRUIT_VALIDATE)((void *)(city+0x1e0),data);
                int enabled=!recruit_auto&&validation==0&&balance>=0&&cost<=(unsigned int)balance&&recruit_queue<9;
                ok=append(buffer,&n,"%s{\"id\":%u,\"unit\":\"%s\",\"kind\":%u,\"cost\":%u,\"soldiers\":%u,\"turns\":%u,\"experience\":%u,\"armour\":%u,\"weapon\":%u,\"enabled\":%s,\"validation\":%d}",i?",":"",i,type,kind,cost,men,data[0x14],data[0xe],data[0xf],data[0x10],enabled?"true":"false",validation);
            }
            if(ok)ok=append(buffer,&n,"]}");
        }
        free(build_entries);free(recruit);
        if(ok&&append(buffer,&n,"]}\n")) { send_line(buffer);free(buffer);return; }
        free(buffer);valid=0;reason=failure?failure:"native settlement option enumeration failed";
    }
    else if(valid && action && !strcmp(action,"all_city_extras")) {
        /* Batched per-city retraining and garrison-move options for all owned settlements in one RPC,
         * sharing a single copy_faction_fog() call (replaces ~570 individual per-city RPCs per round). */
        unsigned int count=u32(faction+0x118);uintptr_t map=u32(0x2738314u);
        unsigned int fw=0,fh=0;unsigned char *fog=copy_faction_fog(faction,&fw,&fh);
        char *buffer=(char *)malloc(MAX_LINE);size_t n=0;int ok=buffer&&fog&&count<=256;
        if(ok)ok=append(buffer,&n,"{\"type\":\"campaign_all_city_extras\",\"request\":\"%s\",\"ok\":true,\"money\":%d,\"cities\":[",request,balance);
        for(unsigned int c=0;ok&&c<count;c++) {
            uintptr_t city=owned_campaign_city(faction,(int)c);if(!city) { ok=0;break; }
            uintptr_t army=u32(city+0x40);unsigned int ucount=army?u32(army+AI_ARMY_UNIT_COUNT):0;
            if(ucount>20) { ok=0;break; }
            ok=append(buffer,&n,"%s{\"city\":%u,\"identity\":%u,\"retrain\":{\"ok\":true,\"money\":%d,\"city\":%u,\"queue_count\":%u,\"options\":[",c?",":"",c,(unsigned int)city,balance,c,u32(city+0x1e0+0x128));
            for(unsigned int i=0;ok&&i<ucount;i++) {
                uintptr_t unit=owned_garrison_unit(city,(int)i);uint32_t quote[13];char name[192];const char *category,*unit_class;
                if(!unit) { ok=0;break; }
                int validation=retrain_quote(city,unit,quote);type_name(unit,name,sizeof name,&category,&unit_class);
                ok=append(buffer,&n,"%s{\"id\":%u,\"identity\":%u,\"unit\":\"%s\",\"cost\":%u,\"soldiers\":%u,\"enabled\":%s,\"validation\":%d,\"quote\":[",i?",":"",i,(unsigned int)unit,name,quote[2],quote[12],validation==0?"true":"false",validation);
                for(unsigned int j=0;ok&&j<13;j++)ok=append(buffer,&n,"%s%u",j?",":"",quote[j]);
                if(ok)ok=append(buffer,&n,"]}");
            }
            if(ok)ok=append(buffer,&n,"]},\"garrison\":");
            char digest[65]={0};
            if(ok&&army&&ucount>1&&u32(army+0x54)==faction&&army_roster_hash(army,digest)) {
                unsigned int written=0;
                ok=append(buffer,&n,"{\"ok\":true,\"army_identity\":%u,\"unit_count\":%u,\"roster_sha256\":\"%s\",\"targets\":[",(unsigned int)army,ucount,digest);
                for(int dy=-1;ok&&dy<=1;dy++)for(int dx=-1;ok&&dx<=1;dx++) {
                    int x=(int)u32(city+12)+dx,y=(int)u32(city+16)+dy;unsigned char land=0;
                    if((!dx&&!dy)||x<0||y<0||x>=(int)fw||y>=(int)fh||fog[(size_t)y*fw+x]<2)continue;
                    uintptr_t tile=u32(map+0x48)+((uintptr_t)y*fw+x)*0x34;int8_t blocked=0;
                    if(!rd(tile+0xa,&land,1)||!rd(tile+0x25,&blocked,1)||blocked==-1||!land||u32(tile)||river_tile(tile))continue;
                    ok=append(buffer,&n,"%s{\"x\":%d,\"y\":%d}",written++?",":"",x,y);
                }
                if(ok)ok=append(buffer,&n,"]}");
            } else if(ok)ok=append(buffer,&n,"null");
            if(ok) {
                unsigned int bcount=u32(city+0x704);
                if(bcount<=64) {
                    ok=append(buffer,&n,",\"demolition\":{\"ok\":true,\"city\":%u,\"city_identity\":%u,\"execution_admitted\":%s,\"options\":[",c,(unsigned int)city,campaign_all_npc&&test_human_end_limit?"true":"false");
                    for(unsigned int b=0;ok&&b<bcount;b++) {
                        uintptr_t building=u32(city+0x604+4*b),definition=u32(building+0x2c);char bname[96]={0};unsigned char blevel=0;
                        if(u32(building+0x60)!=city||u32(u32(building)+0x14)!=0x6df37cu||!rd(u32(definition+0x68),bname,95)||!rd(building+0x30,&blevel,1)||blevel>16) { ok=0;break; }
                        for(unsigned int j=0;bname[j];j++)if(!((bname[j]>='a'&&bname[j]<='z')||(bname[j]>='A'&&bname[j]<='Z')||(bname[j]>='0'&&bname[j]<='9')||bname[j]=='_')) { ok=0;break; }
                        if(!ok)break;
                        int allowed=((unsigned char(__attribute__((thiscall)) *)(void *))0x5e4578u)((void *)building)!=0;
                        unsigned int refund=allowed?((unsigned int(__attribute__((thiscall)) *)(void *))0x5e4538u)((void *)building):0;
                        uint32_t reference[4]={(uint32_t)building,u32(building+0x20),u32(building+0x24),u32(building+0x28)};char bdigest[65];
                        int bound=((unsigned char(__attribute__((thiscall)) *)(void *))0xb2acf0u)(reference)!=0;
                        if(!bound||!hash_memory_bytes(reference,sizeof reference,bdigest)) { ok=0;break; }
                        ok=append(buffer,&n,"%s{\"id\":%u,\"identity\":%u,\"type\":\"%s\",\"level\":%u,\"health_raw\":%d,\"native_can_demolish\":%s,\"native_refund\":%u,\"native_ref_sha256\":\"%s\"}",b?",":"",b,(unsigned int)building,bname,(unsigned int)blevel,(int32_t)u32(building+0x4c),allowed?"true":"false",refund,bdigest);
                    }
                    if(ok)ok=append(buffer,&n,"]}");
                } else ok=append(buffer,&n,",\"demolition\":null");
            }
            if(ok)ok=append(buffer,&n,"}");
        }
        if(ok)ok=append(buffer,&n,"],\"infrastructure\":[");
        if(ok) {
            unsigned int ccount=u32(faction+0xf4),iwritten=0;
            if(ccount>512)ok=0;
            int fort_cost=ok?((int(__attribute__((cdecl)) *)(void *))0x896978u)((void *)faction):-1;
            int tower_cost=ok?((int(__attribute__((cdecl)) *)(void *))0x8969a8u)((void *)faction):-1;
            for(unsigned int ci=0;ok&&ci<ccount;ci++) {
                uintptr_t ch=owned_campaign_character(faction,(int)ci);if(!ch)continue;
                uintptr_t army=u32(ch+0xe4);
                if(!army||u32(army+0x54)!=faction||u32(army+0xf0)!=ch||u32(u32(ch+0x80))!=5||!u32(army+0x64))continue;
                int x=(int)u32(ch+12),y=(int)u32(ch+16);
                if(x<0||y<0||x>=(int)fw||y>=(int)fh||fog[(size_t)y*fw+x]<2)continue;
                uint32_t xy[2]={(uint32_t)x,(uint32_t)y};
                int fort=((int(__attribute__((thiscall)) *)(void *,void *))0x6fe658u)((void *)army,xy);
                int tower=((int(__attribute__((thiscall)) *)(void *,void *))0x6fe8b8u)((void *)army,xy);
                ok=append(buffer,&n,"%s{\"ok\":true,\"character_identity\":%u,\"army_identity\":%u,\"x\":%u,\"y\":%u,\"at_current_position\":true,\"options\":[{\"kind\":\"fort\",\"cost\":%d,\"validation\":%d,\"enabled\":%s},{\"kind\":\"watchtower\",\"cost\":%d,\"validation\":%d,\"enabled\":%s}]}",
                    iwritten++?",":"",(unsigned int)ch,(unsigned int)army,(unsigned int)x,(unsigned int)y,fort_cost,fort,fort==0&&fort_cost>=0?"true":"false",tower_cost,tower,tower==0&&tower_cost>=0?"true":"false");
            }
        }
        if(ok)ok=append(buffer,&n,"],\"sieges\":[");
        if(ok&&campaign_all_npc&&test_human_end_limit) {
            unsigned int listed=u32(faction+0x100),swritten=0;uintptr_t aarr=u32(faction+0xf8);
            if(listed>512||(listed&&!readable(aarr,listed*4)))ok=0;
            for(unsigned int ai=0;ok&&ai<listed;ai++) {
                uintptr_t army=u32(aarr+4*ai);if(!army||u32(army+0x54)!=faction)continue;
                uintptr_t siege=u32(army+0xc8);if(!siege||!readable(siege,0x240))continue;
                ok=append(buffer,&n,"%s{\"ok\":true,\"army_identity\":%u,\"siege\":%u,\"options\":[",swritten++?",":"",(unsigned int)army,(unsigned int)siege);
                for(unsigned int t=0;ok&&t<4;t++) {
                    uint32_t info[8]={0};
                    ((void(__attribute__((thiscall)) *)(void *,unsigned int,void *))0x6f1ed8u)((void *)siege,t,info);
                    ok=append(buffer,&n,"%s{\"type\":%u,\"available\":%u,\"cost\":%u,\"value\":%u}",t?",":"",t,(unsigned int)((unsigned char *)info)[5],info[2],info[4]);
                }
                unsigned int queued=readable(siege+0x208,4)?u32(siege+0x208):0;if(queued>25)queued=0;
                int points=ok&&u32(siege+0x10)==army?((int(__attribute__((thiscall)) *)(void *))0x6f1e0cu)((void *)siege):-1;
                unsigned char built[8]={0};if(ok)rd(army+0xd0,built,8);
                if(ok)ok=append(buffer,&n,"],\"target\":%u,\"army\":%u,\"build_points\":%d,\"built\":[%u,%u,%u,%u],\"built_total\":[%u,%u,%u,%u],\"turns_besieged\":%u,\"queue_count\":%u,\"queue\":[",
                    u32(siege+0xc),u32(siege+0x10),points,built[1],built[0],built[2],built[3],built[5],built[4],built[6],built[7],u32(siege+0x22c),queued);
                for(unsigned int q=0;ok&&q<queued;q++) {
                    uintptr_t item=siege+0x14+q*0x14;
                    ok=append(buffer,&n,"%s[%u,%u,%u,%u,%u]",q?",":"",u32(item),u32(item+4),u32(item+8),u32(item+12),u32(item+16));
                }
                if(ok)ok=append(buffer,&n,"]}");
            }
        }
        free(fog);
        if(ok&&append(buffer,&n,"]}\n")) { send_line(buffer);free(buffer);return; }
        free(buffer);valid=0;reason="batched city extras unavailable";
    }
    else if(valid && action && !strcmp(action,"all_disband_options")) {
        /* Batched disband options for all owned armies/garrisons in one RPC (replaces ~430 RPCs/round). */
        unsigned int listed=u32(faction+0x100),cities_n=u32(faction+0x118),fort_count=u32(faction+0x124),count=0;uintptr_t array=u32(faction+0xf8);
        uintptr_t armies[1280]={0};
        char *buffer=(char *)malloc(MAX_LINE);size_t n=0;int ok=buffer&&listed<=512&&cities_n<=256&&fort_count<=512&&(!listed||readable(array,listed*4));
        for(unsigned int i=0;ok&&i<listed;i++) {
            uintptr_t army=u32(array+4*i);int found=0;
            for(unsigned int j=0;j<count;j++)if(armies[j]==army)found=1;
            if(!found&&army)armies[count++]=army;
        }
        for(unsigned int i=0;ok&&i<cities_n;i++) {
            uintptr_t city=owned_campaign_city(faction,(int)i),army=u32(city+0x40);if(!city) { ok=0;break; }if(!army)continue;
            int found=0;for(unsigned int j=0;j<count;j++)if(armies[j]==army)found=1;
            if(!found) { if(count>=1280) { ok=0;break; }armies[count++]=army; }
        }
        for(unsigned int i=0;ok&&i<fort_count;i++) {
            uintptr_t fort=u32(u32(faction+0x11c)+4*i),army=u32(fort+0x40);
            if(!fort||u32(fort+0xe8)!=faction) { ok=0;break; }if(!army)continue;
            int found=0;for(unsigned int j=0;j<count;j++)if(armies[j]==army)found=1;
            if(!found) { if(count>=1280) { ok=0;break; }armies[count++]=army; }
        }
        if(ok)ok=append(buffer,&n,"{\"type\":\"campaign_all_disband_options\",\"request\":\"%s\",\"ok\":true,\"armies\":[",request);
        unsigned int written=0;
        for(unsigned int a=0;ok&&a<count;a++) {
            uintptr_t army=armies[a];if(u32(army+0x54)!=faction)continue;
            if(u32(army+0xbc)||u32(army+0xb4))continue; /* skip embarked cargo and carrier fleets */
            unsigned int ucount=u32(army+0x64);char digest[65]={0};
            if(ucount>20||!army_roster_hash(army,digest))continue;
            ok=append(buffer,&n,"%s{\"ok\":true,\"army_identity\":%u,\"roster_sha256\":\"%s\",\"options\":[",written++?",":"",(unsigned int)army,digest);
            for(unsigned int i=0;ok&&i<ucount;i++) {
                uintptr_t unit=u32(u32(army+0x5c)+4*i);char name[192];const char *category,*unit_class;
                if(u32(unit+0x40)!=army) { ok=0;break; }
                type_name(unit,name,sizeof name,&category,&unit_class);
                int validation=((int(__attribute__((thiscall)) *)(void *))0x772b40u)((void *)unit);
                ok=append(buffer,&n,"%s{\"index\":%u,\"identity\":%u,\"unit\":\"%s\",\"soldiers\":%u,\"validation\":%d,\"enabled\":%s}",i?",":"",i,(unsigned int)unit,name,u32(unit+0x280),validation,validation==0?"true":"false");
            }
            if(ok)ok=append(buffer,&n,"]}");
        }
        if(ok&&append(buffer,&n,"]}\n")) { send_line(buffer);free(buffer);return; }
        free(buffer);valid=0;reason="batched disband options unavailable";
    }
    else if(valid && action && !strcmp(action,"retraining_options")) {
        int index=(int)mj_num(&object,"city",-1);uintptr_t city=owned_campaign_city(faction,index),army=u32(city+0x40);
        unsigned int count=u32(army+AI_ARMY_UNIT_COUNT);char *buffer=(char *)malloc(MAX_LINE);size_t n=0;int ok=buffer&&city&&count<=20;
        if(ok)ok=append(buffer,&n,"{\"type\":\"campaign_retraining_options\",\"request\":\"%s\",\"ok\":true,\"money\":%d,\"city\":%d,\"queue_count\":%u,\"options\":[",request,balance,index,u32(city+0x1e0+0x128));
        for(unsigned int i=0;ok&&i<count;i++) {
            uintptr_t unit=owned_garrison_unit(city,(int)i);uint32_t quote[13];char name[192];const char *category,*unit_class;
            if(!unit) { ok=0;break; }
            int validation=retrain_quote(city,unit,quote);type_name(unit,name,sizeof name,&category,&unit_class);
            ok=append(buffer,&n,"%s{\"id\":%u,\"identity\":%u,\"unit\":\"%s\",\"cost\":%u,\"soldiers\":%u,\"enabled\":%s,\"validation\":%d,\"quote\":[",i?",":"",i,(unsigned int)unit,name,quote[2],quote[12],validation==0?"true":"false",validation);
            for(unsigned int j=0;ok&&j<13;j++)ok=append(buffer,&n,"%s%u",j?",":"",quote[j]);
            if(ok)ok=append(buffer,&n,"]}");
        }
        if(ok&&append(buffer,&n,"]}\n")) { send_line(buffer);free(buffer);return; }
        free(buffer);valid=0;reason="owned retraining inventory unavailable";
    }
    else if(valid && action && !strcmp(action,"queue_retraining")) {
        uintptr_t city=owned_campaign_city(faction,(int)mj_num(&object,"city",-1));
        uintptr_t unit=owned_garrison_unit(city,(int)mj_num(&object,"option",-1));uint32_t quote[13];
        const char *expected=mj_str(&object,"unit");char name[192];const char *category,*unit_class;
        if(!city||!unit||mj_u32(&object,"identity",0)!=(uint32_t)unit) { valid=0;reason="exact owned garrison unit required"; }
        else {
            int validation=retrain_quote(city,unit,quote);type_name(unit,name,sizeof name,&category,&unit_class);
            if(validation||!expected||strcmp(expected,name)||quote[2]>(unsigned int)(balance<0?0:balance)||
               (int)mj_num(&object,"cost",-1)!=(int)quote[2]||(int)mj_num(&object,"soldiers",-1)!=(int)quote[12]) { valid=0;reason="native retraining unavailable or quote changed"; }
            else {
                unsigned int before=u32(city+0x1e0+0x128);
                ((void(__attribute__((thiscall)) *)(void *,void *))AI_CITY_QUEUE_RETRAIN)((void *)city,(void *)unit);
                invoked=1;valid=u32(city+0x1e0+0x128)==before+1&&(int32_t)u32(faction+0x508)==balance-(int32_t)quote[2];
                reason=valid?"native paid retraining queued":"native retraining effect did not match exact quote and queue; inspect before retry";
            }
        }
    }
    else if(valid && action && !strcmp(action,"recruitment_options")) {
        uintptr_t city=owned_campaign_city(faction,(int)mj_num(&object,"city",-1));
        uintptr_t list=named_campaign_ui("available_training_options");unsigned int count=u32(list+0x54);
        char *buffer=(char *)malloc(MAX_LINE);size_t n=0;int ok=buffer&&city&&list&&count<=256;
        int automatic=(int)(u32(u32(city+0xa74)+0x60)>>8)&255;
        if(ok)ok=append(buffer,&n,"{\"type\":\"campaign_recruitment_options\",\"request\":\"%s\",\"ok\":true,\"money\":%d,\"city\":%d,\"automatic\":%s,\"queue_count\":%u,\"population_recruited\":%u,\"options\":[",request,balance,(int)mj_num(&object,"city",-1),automatic?"true":"false",u32(city+0x1e0+0x128),u32(city+0xdd8+0x18));
        for(unsigned int i=0;ok&&i<count;i++) {
            unsigned char data[32] __attribute__((aligned(4)));char type[96];unsigned char flags;
            if(!recruitment_preview(city,(int)i,data,type,&flags)) { ok=0;break; }
            unsigned short cost,men;memcpy(&cost,data+0x16,2);memcpy(&men,data+0x18,2);
            int validation=((int(__attribute__((thiscall)) *)(void *,void *))AI_RECRUIT_VALIDATE)((void *)(city+0x1e0),data);
            ok=append(buffer,&n,"%s{\"id\":%u,\"unit\":\"%s\",\"kind\":%u,\"cost\":%u,\"soldiers\":%u,\"turns\":%u,\"experience\":%u,\"armour\":%u,\"weapon\":%u,\"enabled\":%s,\"validation\":%d}",i?",":"",i,type,data[0xd],cost,men,data[0x14],data[0xe],data[0xf],data[0x10],!automatic&&(flags&0x18)==0x18&&validation==0?"true":"false",validation);
        }
        if(ok&&append(buffer,&n,"]}\n")) { note("campaign recruitment catalog %s",buffer);send_line(buffer);free(buffer);return; }
        free(buffer);valid=0;reason="select the exact owned settlement before reading recruitment";
    }
    else if(valid && action && !strcmp(action,"queue_recruitment")) {
        uintptr_t city=owned_campaign_city(faction,(int)mj_num(&object,"city",-1));
        unsigned char data[32] __attribute__((aligned(4)));char type[96];unsigned char flags=0;const char *expected=mj_str(&object,"unit");
        unsigned short cost=0,men=0;int automatic=(int)(u32(u32(city+0xa74)+0x60)>>8)&255;
        if(!city||!recruitment_preview(city,(int)mj_num(&object,"option",-1),data,type,&flags)) { valid=0;reason="exact owned recruitment option required"; }
        else {
            memcpy(&cost,data+0x16,2);memcpy(&men,data+0x18,2);
            if(!expected||strcmp(expected,type)||(int)mj_num(&object,"cost",-1)!=cost||(int)mj_num(&object,"soldiers",-1)!=men) { valid=0;reason="recruitment quote changed"; }
            else if(automatic||(flags&0x18)!=0x18||balance<0||cost>(unsigned int)balance||u32(city+0x1e0+0x128)>=9) { valid=0;reason="recruitment unavailable under current policy, funds or queue"; }
            else if(((int(__attribute__((thiscall)) *)(void *,void *))AI_RECRUIT_VALIDATE)((void *)(city+0x1e0),data)!=0) { valid=0;reason="native recruitment validation refused"; }
            else {
                int ok=((int(__attribute__((thiscall)) *)(void *,void *))AI_CITY_QUEUE_RECRUIT)((void *)city,data);
                invoked=ok!=0;valid=ok!=0;reason=ok?"native paid recruitment queued":"native paid recruitment refused";
            }
        }
    }
    else if(valid && action && !strcmp(action,"inspect_ui")) {
        static const char *names[]={"strat_ui","construction_button","available_construction_options","construction_scroll","recruitment_button","available_training_options","recruitment_queue","own_settlement_info_scroll","settlement_info_repair_tab","settlement_info_retrain_tab","prebattle_auto_resolve_button","siege_assault_button","loot_settlement_occupy_button"};
        char *buffer=(char *)malloc(MAX_LINE);size_t n=0;int ok=buffer!=NULL;
        if(ok)ok=append(buffer,&n,"{\"type\":\"campaign_ui_debug\",\"request\":\"%s\",\"ok\":true,\"items\":[",request);
        for(unsigned int i=0;ok&&i<sizeof names/sizeof names[0];i++) {
            uintptr_t widget=named_campaign_ui(names[i]);
            ok=append(buffer,&n,"%s{\"name\":\"%s\",\"pointer\":%u,\"words\":[",i?",":"",names[i],(unsigned int)widget);
            if(readable(widget,0x180))for(unsigned int j=0;ok&&j<0x60;j++)ok=append(buffer,&n,"%s%u",j?",":"",u32(widget+j*4));
            if(ok)ok=append(buffer,&n,"],\"children\":[");
            uintptr_t children=u32(widget+0x4c);unsigned int count=u32(widget+0x54);
            if(widget&&count<=64&&readable(children,count*4))for(unsigned int j=0;ok&&j<count;j++) {
                uintptr_t child=u32(children+j*4);char name[128]={0};rd(u32(child+0x1c),name,sizeof name-1);
                for(unsigned int k=0;name[k];k++)if(name[k]=='"'||name[k]=='\\'||(unsigned char)name[k]<32)name[k]='?';
                ok=append(buffer,&n,"%s{\"id\":%u,\"name\":\"%s\",\"pointer\":%u,\"words\":[",j?",":"",j,name,(unsigned int)child);
                if(readable(child,0x280))for(unsigned int k=0;ok&&k<0xa0;k++)ok=append(buffer,&n,"%s%u",k?",":"",u32(child+k*4));
                if(ok)ok=append(buffer,&n,"]}");
            }
            if(ok)ok=append(buffer,&n,"]}");
        }
        if(ok&&append(buffer,&n,"]}\n")) { note("campaign UI debug %s",buffer);send_line(buffer);free(buffer);return; }
        free(buffer);valid=0;reason="UI inventory could not be read";
    }
    else if(valid && action && (!strcmp(action,"end_turn")||test_human_end)) {
        const char *route=mj_str(&object,"route");
        int model_human_end=campaign_model_human&&!test_human_end&&(int)id==hotseat_human;
        if(model_human_end&&test_human_ends>=test_human_end_limit) { valid=0;reason="explicit human End Season budget exhausted"; }
        else if(test_human_end_limit&&!end_gate_hook_ready) { valid=0;reason="private native End Season gate observer unavailable"; }
        else if(campaign_end_pending) { valid=0;reason="turn completion already pending"; }
        else if(!route||!strcmp(route,"button")) {
            if(ready_campaign_button("end_turn")&&(!campaign_all_npc||!test_human_end_limit||(int)id==hotseat_human||clear_model_city_automation(faction))) {
                unsigned int serial=campaign_event_serial,gate_before=end_gate_sequence;campaign_end_pending=1;
                if(model_human_end)test_human_end=1;
                if(test_human_end)test_human_pending=1;
                invoked=invoke_campaign_button("end_turn");valid=invoked;reason=invoked?"named button default invoked":"end-turn native input changed";
                if(!invoked&&serial==campaign_event_serial)campaign_end_pending=0;
                /* c32ce8 queues b39cbc only when this gate returns AL==0.
                 * A nonzero return opens an event without queuing a turn. */
                if(invoked&&end_gate_hook_ready&&end_gate_sequence==gate_before+1&&end_gate_blocked&&serial==campaign_event_serial) {
                    end_turn_blocked=1;campaign_end_pending=0;
                    if(test_human_end)test_human_pending=0;
                    reason="native pending-event gate blocked End Season; no turn was queued";
                }
            } else { valid=0;reason="end-turn button unavailable or blocked by a native modal"; }
        } else { valid=0;reason="unknown end-turn route"; }
    } else if(valid) { valid=0;reason="unsupported campaign action"; }
    uintptr_t after_campaign=u32(u32(0x27381f0u)),after_faction=u32(after_campaign+0x22c);
    char destination[64]="";if(move_destination_x>=0)snprintf(destination,sizeof destination,",\"destination\":{\"x\":%d,\"y\":%d}",move_destination_x,move_destination_y);
    char reply[1024];snprintf(reply,sizeof reply,"{\"type\":\"campaign_reply\",\"request\":\"%s\",\"ok\":%s,\"reason\":\"%s\",\"invoked\":%s,\"faction_before\":%u,\"turn_before\":%u,\"faction_after\":%u,\"turn_after\":%u,\"actor_balance\":%d,\"actor_balance_after\":%d,\"thread\":%u,\"serial\":%u,\"test_human_ends\":%d,\"test_human_end_limit\":%d,\"save_sequence\":%u,\"end_turn_blocked\":%s%s%s}\n",
        request,valid?"true":"false",reason,invoked?"true":"false",id,turn,u32(after_faction+0xa0),u32(after_campaign+0x24c),balance,(int32_t)u32(faction+0x508),(unsigned int)GetCurrentThreadId(),campaign_event_serial,test_human_ends,test_human_end_limit,test_save_sequence,end_turn_blocked?"true":"false",destination,prepared_action);
    if(reservation) {
        if(invoked&&campaign_event_serial==(unsigned int)mj_num(&object,"serial",-1)) {
            memcpy(reservation->reply,reply,strlen(reply)+1);reservation->next=campaign_receipts;campaign_receipts=reservation;
        } else free(reservation);
    }
    note("campaign reply %s",reply);send_line(reply);
}
/* Model factions animate at the AI's campaign speed-up. FUN_00454b60 turns the speed-up flag
 * ([0x02738324]+0x239) on only for factions that are not player-controlled, and the movement code
 * clears it around moves, so under the hotseat harness every model march, assault approach and
 * capture walk played at 1x (2026-12-14 probe: flag 0 through the 6.5 s walk into a captured city).
 * The flag's only reader is FUN_00455870, the animation-timer speed factor: orders, paths and
 * outcomes are unchanged. Private all-model campaigns only; re-asserted on every request and status tick. */
void model_animation_speed_up(void) {
    /* Suspended for the length of a friendly merge: at full speed the joining army arrives while
     * still selected and the engine opens the player's exchange panel (never seen at 1x). */
    if(!(campaign_all_npc&&test_human_end_limit)||InterlockedCompareExchange(&model_speed_up_suspended,0,0))return;
    uintptr_t speed=u32(0x2738324u);
    if(speed&&readable(speed+0x239,1)&&*(volatile unsigned char *)(speed+0x239)!=1)*(volatile unsigned char *)(speed+0x239)=1;
}
