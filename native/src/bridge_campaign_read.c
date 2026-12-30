/* Honest fog-of-war campaign observation: settlements, economy, characters, intelligence & UI probes. */
#include "bridge_internal.h"

int faction_name(uintptr_t faction,char *out) {
    if(!readable(faction,0x50c)||u32(faction+0xa0)>=21)return 0;
    uintptr_t descriptor=u32(faction+0xb4),name=u32(descriptor+4);
    memset(out,0,96);if(!rd(name,out,95))return 0;
    for(unsigned int i=0;out[i];i++)if(!((out[i]>='a'&&out[i]<='z')||
        (out[i]>='0'&&out[i]<='9')||out[i]=='_'))return 0;
    return out[0]!=0;
}

uintptr_t owned_campaign_city(uintptr_t faction,int index) {
    unsigned int count=u32(faction+0x118);uintptr_t array=u32(faction+0x110);
    if(index<0||count>256||(unsigned int)index>=count||!readable(array,count*4))return 0;
    uintptr_t city=u32(array+index*4);
    return readable(city,0x198)&&u32(city+0x194)==faction?city:0;
}
/* An own settlement with no garrison army (city +0x40 null): the stock "enter settlement" factory 0x595534 builds
 * its action only when that army exists (0x4AF594), so 82 of 83 refused entries were empty settlements
 * (2026-12-15). A player moves an army onto the settlement's tile instead; the march allows exactly that. */
int own_settlement_without_garrison(uintptr_t faction,uintptr_t occupant) {
    unsigned int count=u32(faction+0x118);
    for(unsigned int i=0;i<count&&i<256;i++) {
        uintptr_t city=owned_campaign_city(faction,(int)i);
        if(city&&city==occupant)return u32(city+0x40)==0;
    }
    return 0;
}
/* Ancillaries of an own named character (record +0x110: up to 8 pointers to instances whose first word is the
 * ancillary definition; count +0x118; definition name +0xC; table 0x125189C, stride 0x74), as the add/remove
 * code reads them (0x5A7184, 0x5A6FBC). Effects and exclusions come from EB's export_descr_ancillaries.txt. */
int ancillary_name(uintptr_t definition,char name[96]) {
    name[0]=0;if(!definition||!rd(u32(definition+0xc),name,95))return 0;name[95]=0;
    for(unsigned int k=0;name[k];k++)if(!((name[k]>='A'&&name[k]<='Z')||(name[k]>='a'&&name[k]<='z')||name[k]=='_'||name[k]=='-'||(name[k]>='0'&&name[k]<='9'))){name[0]=0;return 0;}
    return name[0]!=0;
}
uintptr_t named_ancillary(uintptr_t named,unsigned int index) {
    unsigned int count=u32(named+0x118);uintptr_t list=u32(named+0x110);
    if(count>8||index>=count||!readable(list,count*4))return 0;
    return u32(u32(list+4*index));
}
int append_character_ancillaries(char *buffer,size_t *n,uintptr_t named) {
    unsigned int count=u32(named+0x118);int wrote=0;
    if(count>8)return append(buffer,n,",\"ancillaries\":null");
    if(!append(buffer,n,",\"ancillaries\":["))return 0;
    for(unsigned int i=0;i<count;i++) {
        char name[96];if(!ancillary_name(named_ancillary(named,i),name))continue;
        if(!append(buffer,n,"%s\"%s\"",wrote++?",":"",name))return 0;
    }
    return append(buffer,n,"]");
}
uintptr_t owned_campaign_character(uintptr_t faction,int index) {
    unsigned int count=u32(faction+0xf4);uintptr_t array=u32(faction+0xec);
    if(index<0||count>512||(unsigned int)index>=count||!readable(array,count*4))return 0;
    uintptr_t character=u32(array+index*4);
    if(!readable(character,0x3c0)||u32(u32(character+0x7c))!=faction)return 0;
    return character;
}
int append_city_economy(char *buffer,size_t *n,uintptr_t city,uintptr_t faction) {
    /* Stock cached stats: owner/city, previous112-word record, current record.
     * Keep projections distinct from observed cash and do not recompute or
     * modify a settlement from an observer. Layout/field semantics remain a
     * private candidate until checked against the ordinary native UI. */
    uintptr_t manager=city+0xdd8;int32_t last[112],current[112];unsigned char temporary=1;
    if(!readable(manager,0x3d8)||u32(manager)!=faction||u32(manager+4)!=city||
       !rd(manager+0x3d4,&temporary,1)||temporary||!rd(manager+0x54,last,sizeof last)||
       !rd(manager+0x214,current,sizeof current)||(uint32_t)last[0]!=(uint32_t)city||(uint32_t)current[0]!=(uint32_t)city)
        return append(buffer,n,",\"economy\":null,\"economy_unavailable\":\"cached native stats are not stable/owned\"");
    int64_t sum=0;for(int i=44;i<=51;i++)sum+=current[i];
    if(current[17]<0||current[43]<-1000||current[43]>1000||sum!=current[61])
        return append(buffer,n,",\"economy\":null,\"economy_unavailable\":\"cached native stats consistency check failed\"");
    int64_t costs=0;for(int i=53;i<=60;i++)costs+=current[i];
    /* Raw settlement-scroll rows (FUN_00c218cc income, FUN_00c22b18 public order;
     * labels in eb_ai/campaign_ledger.py): record[44..60] money lines, this turn's
     * projection and last turn's record; record[18..42] public order in 5% steps. */
    if(!append(buffer,n,",\"ledger_lines\":["))return 0;
    for(int i=44;i<=60;i++)if(!append(buffer,n,"%s%d",i>44?",":"",current[i]))return 0;
    if(!append(buffer,n,"],\"last_ledger_lines\":["))return 0;
    for(int i=44;i<=60;i++)if(!append(buffer,n,"%s%d",i>44?",":"",last[i]))return 0;
    if(!append(buffer,n,"],\"order_lines\":["))return 0;
    for(int i=18;i<=42;i++)if(!append(buffer,n,"%s%d",i>18?",":"",current[i]))return 0;
    if(!append(buffer,n,"]"))return 0;
    return append(buffer,n,",\"economy\":{\"scope\":\"cached native settlement projection; includes one-time expenses, not a guaranteed cashflow forecast\",\"population\":%d,\"last_population\":%d,\"public_order_percent\":%d,\"gross_income_without_admin\":%d,\"administration_income\":%d,\"wages\":%d,\"upkeep\":%d,\"construction_expense\":%d,\"recruitment_expense\":%d,\"diplomacy_expense\":%d,\"corruption_expense\":%d,\"entertainment_expense\":%d,\"devastation_expense\":%d,\"net_after_listed_costs\":%lld}",
        current[17],last[17],current[43],current[61],current[52],current[53],current[54],current[55],current[56],current[57],current[58],current[59],current[60],(long long)((int64_t)current[61]+current[52]-costs));
}
/* Region -> owning settlement, built once per cities request (region_names_ready) instead of a scan of every
 * faction's settlements per trade partner (2026-12-15: cities reads 1.0-1.4 -> 2.0 ms on an idle host). */
static uintptr_t region_settlements[200];int region_names_ready;
void index_region_settlements(uintptr_t campaign) {
    memset(region_settlements,0,sizeof region_settlements);region_names_ready=1;
    for(unsigned int f=0;f<21&&campaign;f++) {
        uintptr_t faction=u32(campaign+0x1bc+f*4);if(!faction)continue;
        unsigned int cities=u32(faction+0x118);uintptr_t array=u32(faction+0x110);if(cities>256||!readable(array,cities*4))continue;
        for(unsigned int j=0;j<cities;j++) {
            uintptr_t c=u32(array+4*j);unsigned int r=readable(c,0x1c8)?u32(c+0x1c4):200;
            if(r<200&&!region_settlements[r])region_settlements[r]=c;
        }
    }
}
void region_settlement_name(uintptr_t campaign,unsigned int region,char name[96]) {
    /* The settlement name of a map region, from whichever faction holds it; empty if none. */
    name[0]=0;
    if(region_names_ready) {
        uintptr_t c=region<200?region_settlements[region]:0;
        if(c&&rd(u32(c+0x188),name,95)) {
            name[95]=0;
            for(unsigned int k=0;name[k];k++)if(name[k]=='"'||name[k]=='\\'||(unsigned char)name[k]<32){name[0]=0;break;}
        } else name[0]=0;
        return;
    }
    for(unsigned int f=0;f<21&&!name[0]&&campaign;f++) {
        uintptr_t faction=u32(campaign+0x1bc+f*4);if(!faction)continue;
        unsigned int cities=u32(faction+0x118);uintptr_t array=u32(faction+0x110);if(cities>256||!readable(array,cities*4))continue;
        for(unsigned int j=0;j<cities;j++) {
            uintptr_t c=u32(array+4*j);
            if(readable(c,0x1c8)&&u32(c+0x1c4)==region) {
                if(!rd(u32(c+0x188),name,95))name[0]=0;
                name[95]=0;
                for(unsigned int k=0;name[k];k++)if(name[k]=='"'||name[k]=='\\'||(unsigned char)name[k]<32){name[0]=0;break;}
                break;
            }
        }
    }
}
int append_city_trade(char *buffer,size_t *n,uintptr_t city) {
    /* The settlement trade scroll's partner rows (0x5CE438, drawn by the 0xC2ACCF loop): the
     * settlement's map region (map 0x2738204, regions at +0x70, stride 0x1D8) lists partner
     * records (array +0x164, count +0x16C, stride 0x54): partner region +4, value +0x14; a row is
     * shown when the partner region has an owner and the value is non-zero. Raw words are kept
     * while the record's other fields are identified. */
    uintptr_t map=u32(0x2738204u);unsigned int rid=u32(city+0x1c4);
    if(!map||rid>=200||!readable(map+0x70+rid*0x1d8,0x1d8)||u32(map+0x70+rid*0x1d8+0x1c)!=rid)
        return append(buffer,n,",\"trade_partners\":null");
    uintptr_t region=map+0x70+rid*0x1d8,entries=u32(region+0x164);unsigned int count=u32(region+0x16c);
    if(count>64||(count&&!readable(entries,count*0x54)))return append(buffer,n,",\"trade_partners\":null");
    uintptr_t campaign=u32(u32(0x27381f0u));
    if(!append(buffer,n,",\"trade_map_matches_audit\":%s,\"trade_partners\":[",map==u32(0x2738314u)?"true":"false"))return 0;
    int written=0;
    for(unsigned int i=0;i<count;i++) {
        uint32_t w[21];if(!rd(entries+i*0x54,w,sizeof w))continue;
        unsigned int partner=w[1];if(partner>=200)continue;
        uintptr_t other=map+0x70+partner*0x1d8;if(!u32(other+0x1a8)||!w[5])continue;
        char name[96];region_settlement_name(campaign,partner,name);
        if(!append(buffer,n,"%s{\"region\":%u,\"settlement\":\"%s\",\"value\":%d,\"raw\":[",written++?",":"",partner,name,(int)w[5]))return 0;
        for(int k=0;k<21;k++)if(!append(buffer,n,"%s%d",k?",":"",(int)w[k]))return 0;
        if(!append(buffer,n,"]}"))return 0;
    }
    /* Sea rows (0x5CE5E0 / 0x5CE6F4, drawn by the 0xC2AA2A / 0xC2A785 loops): pointer lists at
     * region +0x6C (inline, count +0x84; partner +0, value +0x10) and region +0x78 (count +0x80;
     * partner +0, value +0x14). */
    if(!append(buffer,n,"],\"sea_trade_partners\":["))return 0;
    written=0;
    for(int list=0;list<2;list++) {
        unsigned int items=u32(region+(list?0x80:0x84));uintptr_t base=list?u32(region+0x78):region+0x6c;
        if(items>64||(items&&!readable(base,items*4)))continue;
        for(unsigned int i=0;i<items;i++) {
            uint32_t w[8];uintptr_t item=u32(base+i*4);if(!item||!rd(item,w,sizeof w))continue;
            int value=(int)w[list?5:4];unsigned int partner=w[0];
            char name[96];region_settlement_name(campaign,partner<200?partner:0xffffffffu,name);
            if(!append(buffer,n,"%s{\"list\":%d,\"region\":%u,\"settlement\":\"%s\",\"value\":%d,\"raw\":[",written++?",":"",list,partner,name,value))return 0;
            for(int k=0;k<8;k++)if(!append(buffer,n,"%s%d",k?",":"",(int)w[k]))return 0;
            if(!append(buffer,n,"]}"))return 0;
        }
    }
    return append(buffer,n,"]");
}
int append_city_queues(char *buffer,size_t *n,uintptr_t city) {
    uintptr_t build=city+0x318,recruit=city+0x1e0;
    unsigned int bc=u32(build+0x1dc),bh=u32(build+0x1d4),rc=u32(recruit+0x128),rh=u32(recruit+0x120);
    if(bc>6||rc>9||(bc&&bh>=6)||(rc&&rh>=9))return append(buffer,n,",\"queues\":null,\"queue_detail_unavailable\":\"native ring bounds differ\"");
    if(!append(buffer,n,",\"queues\":{\"construction\":["))return 0;
    for(unsigned int i=0;i<bc;i++) {
        uint32_t data[14];char name[96]={0};uintptr_t item=build+0x84+((bh+i)%6)*0x38;
        if(!rd(item,data,sizeof data)||data[3]!=(uint32_t)city||!rd(u32(data[1]+0x68),name,95))return 0;
        for(unsigned int j=0;name[j];j++)if(!((name[j]>='a'&&name[j]<='z')||(name[j]>='A'&&name[j]<='Z')||(name[j]>='0'&&name[j]<='9')||name[j]=='_'))return 0;
        if(!append(buffer,n,"%s{\"type\":\"%s\",\"operation_raw\":%u,\"target_level\":%u,\"original_quote_cost\":%u,\"quoted_total_turns\":%u}",i?",":"",name,data[0],data[4],data[6],data[8]))return 0;
    }
    if(!append(buffer,n,"],\"recruitment\":["))return 0;
    for(unsigned int i=0;i<rc;i++) {
        unsigned char data[32];char name[192]={0};uintptr_t item=recruit+((rh+i)%9)*0x20;
        if(!rd(item,data,sizeof data)||*(uint32_t *)(data+8)!=(uint32_t)city)return 0;
        unsigned int kind=data[0xd];uint32_t entry=*(uint32_t *)data;
        if(kind<=1) { if(!rd(u32(entry),name,95))return 0; }
        else if(kind==2&&entry<=2) { static const char *names[]={"agent:spy","agent:assassin","agent:diplomat"};strcpy(name,names[entry]); }
        else if((kind==3||kind==4)&&readable(entry,AI_UNIT_ALIVE_MEN+4)&&u32(entry+0x48)==city) {
            /* Retail5c0e20 stores the live unit for paid retraining (3 land,
             *4 naval), rather than the recruitment definition used by0/1. */
            const char *category,*unit_class;type_name(entry,name,sizeof name,&category,&unit_class);
            if(!name[0])return 0;
        }
        else return 0;
        for(unsigned int j=0;name[j];j++)if(name[j]=='"'||name[j]=='\\'||(unsigned char)name[j]<32)return 0;
        unsigned short cost,men;memcpy(&cost,data+0x16,2);memcpy(&men,data+0x18,2);
        if(!append(buffer,n,"%s{\"unit\":\"%s\",\"kind\":%u,\"original_quote_cost\":%u,\"soldiers\":%u,\"quoted_total_turns\":%u}",i?",":"",name,kind,cost,men,data[0x14]))return 0;
    }
    return append(buffer,n,"]}");
}
/* The walls of a settlement (EB's "defenses" chain: wooden_pallisade .. epic_stone_wall),
 * shown on the campaign map model of any visible settlement; "none" without the chain. */
int append_city_walls(char *buffer,size_t *n,uintptr_t city) {
    static const char *levels[]={"wooden_pallisade","wooden_wall","stone_wall","large_stone_wall","epic_stone_wall"};
    unsigned int count=u32(city+0x704);
    if(count>64)return append(buffer,n,",\"walls\":null");
    for(unsigned int i=0;i<count;i++) {
        uintptr_t building=u32(city+0x604+4*i),entry=u32(building+0x2c);char name[96]={0};unsigned char tier=0;
        if(!building||!entry||!rd(u32(entry+0x68),name,95)||!rd(building+0x30,&tier,1))return append(buffer,n,",\"walls\":null");
        if(!strcmp(name,"defenses"))return tier<5?append(buffer,n,",\"walls\":\"%s\"",levels[tier]):append(buffer,n,",\"walls\":null");
    }
    return append(buffer,n,",\"walls\":\"none\"");
}
int append_city_buildings(char *buffer,size_t *n,uintptr_t city) {
    unsigned int count=u32(city+0x704),level=u32(city+0x1b4);
    if(count>64||level>5)return append(buffer,n,",\"buildings\":null,\"building_detail_unavailable\":\"native building/level bounds differ\"");
    if(!append(buffer,n,",\"settlement_level\":%u,\"region_id\":%u,\"buildings\":[",level,u32(city+0x1c4)))return 0;
    for(unsigned int i=0;i<count;i++) {
        uintptr_t building=u32(city+0x604+4*i),entry=u32(building+0x2c);char name[96]={0};unsigned char tier=0;
        if(!building||!entry||!rd(u32(entry+0x68),name,95)||!rd(building+0x30,&tier,1)||tier>16)return 0;
        for(unsigned int j=0;name[j];j++)if(!((name[j]>='a'&&name[j]<='z')||(name[j]>='A'&&name[j]<='Z')||(name[j]>='0'&&name[j]<='9')||name[j]=='_'))return 0;
        if(!append(buffer,n,"%s{\"type\":\"%s\",\"level\":%u,\"health_raw\":%d,\"original_faction_id\":%u}",i?",":"",name,tier,(int32_t)u32(building+0x4c),u32(building+0x48)))return 0;
    }
    return append(buffer,n,"]");
}
int append_city_governance(char *buffer,size_t *n,uintptr_t city,uintptr_t faction) {
    unsigned int tax=u32(city+0xac8);uintptr_t governor=u32(city+0xa98);int governor_id=-1;
    if(!append(buffer,n,",\"tax_level_raw\":%u",tax))return 0;
    if(!governor)return append(buffer,n,",\"governor\":null");
    unsigned int count=u32(faction+0xf4);
    if(count<=512)for(unsigned int i=0;i<count;i++)if(owned_campaign_character(faction,(int)i)==governor) { governor_id=(int)i;break; }
    if(governor_id<0||u32(governor+12)!=u32(city+12)||u32(governor+16)!=u32(city+16))
        return append(buffer,n,",\"governor\":null,\"governor_unavailable\":\"native governor does not match the owned character roster/location\"");
    return append(buffer,n,",\"governor\":{\"character_id\":%d}",governor_id);
}
uintptr_t named_campaign_ui_timed(const char *name);
unsigned int named_ui_calls;
/* During a read-only request the UI cannot change, so a name looked up twice (encounter reads
 * every choice twice) is answered from this per-request memo (2026-12-15 profile: 38k lookups,
 * 0.5 ms each, 56% of all bridge time). Cleared at every request; off for mutations. */
unsigned int named_memo_count;
static struct { char name[48];uintptr_t widget; } named_memo[48];
int in_campaign_request;unsigned int outside_calls;
outside_caller_entry outside_callers[16];
uintptr_t __attribute__((noinline)) named_campaign_ui(const char *name) {
    if(!in_campaign_request) {
        uintptr_t caller=(uintptr_t)__builtin_return_address(0);unsigned int i=0;outside_calls++;
        while(i<16&&outside_callers[i].caller&&(outside_callers[i].caller!=caller||strncmp(outside_callers[i].name,name,31)))i++;
        if(i<16) { if(!outside_callers[i].caller) { outside_callers[i].caller=caller;strncpy(outside_callers[i].name,name,31); }outside_callers[i].count++; }
    }
    if(named_memo_active)for(unsigned int i=0;i<named_memo_count;i++)if(!strcmp(named_memo[i].name,name))return named_memo[i].widget;
    double started=qpc_ms();uintptr_t result=named_campaign_ui_timed(name);
    section_ms[5]+=qpc_ms()-started;named_ui_calls++;
    if(named_memo_active&&named_memo_count<48&&strlen(name)<48) { strcpy(named_memo[named_memo_count].name,name);named_memo[named_memo_count++].widget=result; }
    return result;
}
uintptr_t named_campaign_ui_timed(const char *name) {
    uint32_t string[2]={0};
    ((void(__attribute__((thiscall)) *)(void *,const char *))AI_HASHED_STRING_CTOR)(string,name);
    uintptr_t manager=u32(0x2738488u),holder=u32(manager+0x40),root=0,result=0;
    typedef uintptr_t(__attribute__((thiscall)) *root_fn)(void *);
    typedef uintptr_t(__attribute__((thiscall)) *find_fn)(void *,void *);
    if(readable(holder,4)) {
        uintptr_t method=u32(u32(holder)+8);
        if(method>=0x401000u&&method<0xfaf000u)root=((root_fn)method)((void *)holder);
    }
    if(readable(root,4)) {
        uintptr_t method=u32(u32(root)+0x114);
        if(method>=0x401000u&&method<0xfaf000u)result=((find_fn)method)((void *)root,string);
    }
    if(!result) {
        uintptr_t array=u32(manager+0x18);unsigned int count=u32(manager+0x20);
        if(count<=64&&readable(array,count*4))for(unsigned int i=0;i<count&&!result;i++) {
            root=u32(array+i*4);uintptr_t method=u32(u32(root)+0x114);
            if(method>=0x401000u&&method<0xfaf000u)result=((find_fn)method)((void *)root,string);
        }
    }
    ((void(__attribute__((thiscall)) *)(void *))AI_HASHED_STRING_DTOR)(string);
    return result;
}
uintptr_t owned_tax_control(uintptr_t city,int *enabled) {
    uintptr_t root=named_campaign_ui("own_settlement_info_scroll"),widget=u32(root+0x314);
    uintptr_t manager=u32(0x2738488u);unsigned char flags=0,root_flags=0;int8_t priority=0;
    if(!city||u32(root)!=0x2a4a7c0u||u32(root+0x2e0)!=city||
       u32(u32(0x2738480u)+0x16c)!=city||u32(widget)!=0x2a58b80u||
       u32(widget+0x78)!=4||u32(widget+0x7c)>3||u32(widget+0x7c)!=u32(city+0xac8)||
       !rd(widget+0x28,&flags,1)||!rd(root+0x28,&root_flags,1)||(root_flags&0x18)!=0x18||
       !rd(root+0x2a,&priority,1)||(u32(manager+0x5c)&&priority<(int32_t)u32(manager+0x58)))return 0;
    *enabled=(flags&0x18)==0x18;
    return widget;
}
int visible_army_cards(uintptr_t army,uintptr_t visible[20]) {
    uintptr_t selector=u32(0x2738480u),units=u32(army+0x5c),cards=u32(selector+0x34);
    unsigned int count=u32(army+0x64),cached=u32(selector+0x3c),shown=0;uint32_t seen=0;
    if(!count||count>20||cached>256||!readable(units,count*4)||(!readable(cards,cached*4)&&cached))return 0;
    /* The array is a reusable pool, not just the current deck. Hidden cards
     * survive view changes; they confer no ownership or selection authority. */
    for(unsigned int i=0;i<cached;i++) {
        uintptr_t card=u32(cards+i*4),unit=u32(card+0x310);unsigned char flags=0;int found=-1;
        if(!rd(card+0x28,&flags,1))return 0;
        if(!(flags&8))continue;
        if(shown>=count||u32(card)!=0x2a04500u||(flags&0x10)==0)return 0;
        for(unsigned int j=0;j<count;j++)if(u32(units+j*4)==unit) { found=(int)j;break; }
        if(found<0||(seen&(1u<<found)))return 0;
        seen|=1u<<found;visible[shown++]=card;
    }
    return shown==count;
}
uintptr_t owned_garrison_cards(uintptr_t city,uintptr_t faction,unsigned int *selected_count) {
    uintptr_t selector=u32(0x2738480u),army=u32(city+0x40),visible[20];
    unsigned int count=u32(army+0x64),chosen=u32(selector+0x18);uint32_t seen=0;
    if(!city||u32(city+0x194)!=faction||u32(selector+0x16c)!=city||u32(army+0x54)!=faction||
       chosen>count||!visible_army_cards(army,visible)||(chosen&&!readable(u32(selector+0x10),chosen*4)))return 0;
    for(unsigned int i=0;i<chosen;i++) {
        uintptr_t card=u32(u32(selector+0x10)+4*i);int found=-1;
        for(unsigned int j=0;j<count;j++)if(visible[j]==card) { found=(int)j;break; }
        if(found<0||(seen&(1u<<found)))return 0;
        seen|=1u<<found;
    }
    *selected_count=chosen;return army;
}

int army_roster_hash(uintptr_t army,char hex[65]) {
    uint32_t units[20];unsigned int count=u32(army+0x64);
    return count&&count<=20&&rd(u32(army+0x5c),units,count*4)&&hash_memory_bytes(units,count*4,hex);
}
int canonical_proposal_hash(uintptr_t proposal,char hex[65]) {
    unsigned char data[0x150];if(!rd(proposal,data,0x140))return 0;
    unsigned int source=*(uint32_t *)data,target=*(uint32_t *)(data+4);
    uintptr_t campaign=u32(u32(0x27381f0u));if(source>=21||target>=21||source==target||!readable(campaign,0x300))return 0;
    /* Message phase/high padding are not treaty terms. The first0x140 bytes
     * contain the stock proposal's defined fields and fixed region vectors;
     * the following inline UTF16 speech is deliberately excluded. */
    data[0x2d]=0;data[0x2e]=0;data[0x2f]=0;
    uintptr_t forward=campaign+0x540+source*0x984+target*0x74,reverse=campaign+0x540+target*0x984+source*0x74;
    uint32_t relation[4]={u32(forward+4),u32(forward+8),u32(reverse+4),u32(reverse+8)};
    memcpy(data+0x140,relation,sizeof relation);return hash_memory_bytes(data,sizeof data,hex);
}
uintptr_t owned_campaign_army(uintptr_t faction,uintptr_t wanted) {
    unsigned int count=u32(faction+0x100);uintptr_t array=u32(faction+0xf8);
    if(!wanted||u32(wanted+0x54)!=faction||count>512||(!readable(array,count*4)&&count))return 0;
    for(unsigned int i=0;i<count;i++)if(u32(array+4*i)==wanted)return wanted;
    count=u32(faction+0x118);if(count>256)return 0;
    for(unsigned int i=0;i<count;i++)if(u32(owned_campaign_city(faction,(int)i)+0x40)==wanted)return wanted;
    count=u32(faction+0x124);if(count>512)return 0;
    for(unsigned int i=0;i<count;i++) { uintptr_t fort=u32(u32(faction+0x11c)+4*i);if(u32(fort+0xe8)==faction&&u32(fort+0x40)==wanted)return wanted; }
    return 0;
}
unsigned int negotiation_rows(uintptr_t root,uintptr_t rows[256]) {
    uintptr_t todo[2048];unsigned int first=0,last=1,found=0;todo[0]=root;
    while(first<last) {
        uintptr_t widget=todo[first++];
        if(u32(widget)==0x2a39840u&&u32(widget+4)==0x26) {
            if(found>=256)return UINT32_MAX;
            rows[found++]=widget;
        }
        unsigned int count=u32(widget+0x54);uintptr_t children=u32(widget+0x4c);
        if(count>256||(!readable(children,count*4)&&count))return UINT32_MAX;
        for(unsigned int i=0;i<count;i++) {
            uintptr_t child=u32(children+4*i);int seen=0;
            for(unsigned int j=0;j<last;j++)if(todo[j]==child) { seen=1;break; }
            if(child&&!seen) { if(last>=2048)return UINT32_MAX;todo[last++]=child; }
        }
    }
    return found;
}
int displayed_unit_handle(uintptr_t army,uintptr_t wanted,uint32_t handle[4]) {
    uintptr_t visible[20];unsigned int count=u32(army+0x64);int found=0;
    if(!visible_army_cards(army,visible))return 0;
    for(unsigned int i=0;i<count;i++) {
        uintptr_t card=visible[i],unit=u32(card+0x310);
        if(unit==wanted) { if(!rd(card+0x310,handle,16))return 0;found=1; }
    }
    return found&&((int(__attribute__((thiscall)) *)(void *))0xb2acf0u)(handle)!=0;
}
int construction_preview(uintptr_t city,int index,uint32_t *description,char *type,unsigned char *flags) {
    uintptr_t list=named_campaign_ui("available_construction_options");
    unsigned int count=u32(list+0x54);uintptr_t array=u32(list+0x4c);
    if(index<0||count>256||(unsigned int)index>=count||!readable(array,count*4))return 0;
    uintptr_t card=u32(array+index*4),data=u32(card+0xe8);
    if(u32(card)!=0x2a03040u||u32(card+0xc8)!=city||!rd(data,description,0x38)||description[3]!=city)return 0;
    if(!rd(card+0x28,flags,1)||!rd(u32(description[1]+0x68),type,95))return 0;
    type[95]=0;
    for(unsigned int i=0;type[i];i++)if(!((type[i]>='a'&&type[i]<='z')||(type[i]>='A'&&type[i]<='Z')||
        (type[i]>='0'&&type[i]<='9')||type[i]=='_'))return 0;
    return type[0]!=0&&description[4]<=16&&description[6]<=10000000u;
}
int recruitment_preview(uintptr_t city,int index,unsigned char *description,char *type,unsigned char *flags) {
    uintptr_t list=named_campaign_ui("available_training_options");unsigned int count=u32(list+0x54);uintptr_t array=u32(list+0x4c);
    if(index<0||count>256||(unsigned int)index>=count||!readable(array,count*4))return 0;
    uintptr_t card=u32(array+index*4),data=u32(card+0xd8);
    if(u32(card)!=0x2a516e0u||!rd(data,description,32)||*(uint32_t *)(description+8)!=city||!rd(card+0x28,flags,1))return 0;
    unsigned int kind=description[0xd];uintptr_t entry=*(uint32_t *)description;
    if(kind==0||kind==1) {
        if(entry<0x10000||!rd(u32(entry),type,95))return 0;
        type[95]=0;
        for(unsigned int i=0;type[i];i++)if(type[i]=='"'||type[i]=='\\'||(unsigned char)type[i]<32)return 0;
    } else if(kind==2 && entry<=2) {
        static const char *agents[]={"agent:spy","agent:assassin","agent:diplomat"};strcpy(type,agents[entry]);
    } else return 0;
    return type[0]!=0;
}
int near_owned_position(uintptr_t faction,int x,int y) {
    unsigned int count=u32(faction+0xf4);uintptr_t array=u32(faction+0xec);
    if(count>512||!readable(array,count*4))return 0;
    for(unsigned int i=0;i<count;i++) {
        uintptr_t c=owned_campaign_character(faction,(int)i);
        if(c&&abs((int)u32(c+0xc)-x)<=2&&abs((int)u32(c+0x10)-y)<=2)return 1;
    }
    count=u32(faction+0x118);
    if(count>256)return 0;
    for(unsigned int i=0;i<count;i++) {
        uintptr_t c=owned_campaign_city(faction,(int)i);
        if(c&&abs((int)u32(c+0xc)-x)<=2&&abs((int)u32(c+0x10)-y)<=2)return 1;
    }
    return 0;
}
unsigned char *copy_faction_fog(uintptr_t faction,unsigned int *width,unsigned int *height) {
    uintptr_t view=u32(faction+0x184),map=u32(0x2738314u);*width=u32(view+4);*height=u32(view+8);
    if(!*width||!*height||*width>1024||*height>1024||*width!=u32(map+0x2c)||*height!=u32(map+0x30))return NULL;
    size_t size=(size_t)*width**height;unsigned char *data=(unsigned char *)malloc(size);
    if(data&&!rd(u32(view),data,size)) { free(data);data=NULL; }return data;
}
int detected_character(uintptr_t faction,uintptr_t character) {
    /* Passive membership test used at0x4e2bbc. Do not call0x4c42f8:
     * that broader UI query can add newly discovered characters to the list. */
    uintptr_t array=u32(faction+0x1b8);unsigned int count=u32(faction+0x1c0);
    if(count>4096||!readable(array,count*8))return 0;
    for(unsigned int i=0;i<count;i++)if(u32(array+i*8+4)==character)return 1;
    return 0;
}
int character_on_map(uintptr_t character) {
    uintptr_t map=u32(0x2738314u);unsigned int x=u32(character+12),y=u32(character+16),width=u32(map+0x2c),height=u32(map+0x30);
    if(x>=width||y>=height)return 0;
    uintptr_t node=u32(u32(map+0x48)+((size_t)y*width+x)*0x34),seen[256];unsigned int count=0;
    while(node&&count<256) {
        if(node==character)return 1;
        if(!readable(node,8))return 0;
        /* Tile entries are map-object proxies. Stock lookup0x4c0094
         * obtains their character through this read-only virtual accessor. */
        uintptr_t getter=u32(u32(node)+0x28);
        if(getter<0x401000u||getter>=0xfaf000u)return 0;
        if(((uintptr_t(__attribute__((thiscall)) *)(void *))getter)((void *)node)==character)return 1;
        for(unsigned int i=0;i<count;i++)if(seen[i]==node)return 0;
        seen[count++]=node;node=u32(node+4);
    }
    return 0;
}
int constant_model_type(uintptr_t model,unsigned int *type) {
    uintptr_t method=u32(u32(model)+8);unsigned char code[6];
    if(method<0x401000u||method>=0xfaf000u||!rd(method,code,sizeof code))return 0;
    /* Read a verified constant getter without invoking an unknown virtual. */
    if(code[0]!=0xb8||code[5]!=0xc3)return 0;
    memcpy(type,code+1,4);return 1;
}
int passive_character_visible(uintptr_t faction,uintptr_t character) {
    if(!character_on_map(character))return 0;
    if(detected_character(faction,character))return 1;
    unsigned int kind=u32(u32(character+0x80));uintptr_t army=u32(character+0xe4);
    /* Literal read-only early-return rules from0x4c42f8. That broader query
     * also discovers spies/small concealed armies, so never call it here.
     * Ordinary open-terrain actors and unconcealable armies do not need a
     * detected-list entry; filtering all actors by that list loses them. */
    if(army&&!((unsigned char(__attribute__((thiscall)) *)(void *))0x6fdab4u)((void *)army))return 1;
    uint32_t xy[2]={u32(character+12),u32(character+16)};
    int concealed=((int(__attribute__((stdcall)) *)(void *))0x4c4904u)(xy)!=0;
    if(concealed) {
        unsigned int type=0;
        if((u32(character+0x174)&0xfffffffeu)&&constant_model_type(u32(character+0x170),&type)&&(type==14||type==8))concealed=0;
        if(army&&u32(army+0xc8))concealed=0;
        if(((int(__attribute__((thiscall)) *)(void *))0x8ee84cu)((void *)(character+0x108))) {
            unsigned int count=u32(character+0x2e8);uintptr_t route=u32(character+0x2e0);
            if(count<=4096&&(!count||readable(route,count*8)))for(unsigned int i=0;concealed&&i<count;i++) {
                uint32_t point[2]={u32(route+i*8),u32(route+i*8+4)};
                if(!((int(__attribute__((stdcall)) *)(void *))0x4c4904u)(point))concealed=0;
            }
        }
    }
    return kind>=2&&!concealed;
}
int observation_state_hash(uintptr_t faction,char digest[65]) {
    unsigned int width=0,height=0,count=u32(faction+0x1c0);unsigned char *fog=copy_faction_fog(faction,&width,&height);
    if(!fog||count>4096) { free(fog);return 0; }
    size_t size=12+(size_t)width*height+count*8;unsigned char *data=(unsigned char *)malloc(size);
    int ok=data!=NULL;
    if(ok) { memcpy(data,&width,4);memcpy(data+4,&height,4);memcpy(data+8,&count,4);memcpy(data+12,fog,(size_t)width*height); }
    if(ok&&count)ok=rd(u32(faction+0x1b8),data+12+(size_t)width*height,count*8);
    if(ok)ok=hash_memory_bytes(data,(DWORD)size,digest);
    free(data);free(fog);return ok;
}
int visible_campaign_target(uintptr_t faction,uintptr_t target,int character) {
    unsigned int width=0,height=0;unsigned char *fog=copy_faction_fog(faction,&width,&height);
    unsigned int x=u32(target+12),y=u32(target+16);
    int visible=fog&&x<width&&y<height&&fog[(size_t)y*width+x]>=2&&(!character||passive_character_visible(faction,target));
    free(fog);return visible;
}
int own_spy_inside_city(uintptr_t faction,uintptr_t city) {
    unsigned int count=u32(faction+0xf4);if(count>512)return 0;
    for(unsigned int i=0;i<count;i++) {
        uintptr_t c=owned_campaign_character(faction,(int)i);
        if(!c||u32(u32(c+0x80))!=0||u32(c+12)!=u32(city+12)||u32(c+16)!=u32(city+16))continue;
        uintptr_t place=u32(c+0xd4),getter=u32(u32(place)+0x20);
        if(place&&getter>=0x401000u&&getter<0xfaf000u&&
           ((uintptr_t(__attribute__((thiscall)) *)(void *))getter)((void *)place)==city)return 1;
    }
    return 0;
}
/* Positions of the faction's own assassins (character kind 1). The harness offers a sabotage or
 * assassination only within 8 tiles of one of them, so targets farther away are skipped before the
 * visibility checks (2026-12-15 profile: assassination_targets 26 ms per catalog, mostly visibility
 * checks of every character in the world, also for factions with no assassin). */
#define AGENT_TARGET_RANGE 8
unsigned int own_assassin_positions(uintptr_t faction,int *xs,int *ys,unsigned int limit) {
    unsigned int count=u32(faction+0xf4),found=0;if(count>512)return 0;
    for(unsigned int i=0;i<count&&found<limit;i++) {
        uintptr_t c=owned_campaign_character(faction,(int)i);
        if(c&&u32(u32(c+0x80))==1) { xs[found]=(int)u32(c+12);ys[found++]=(int)u32(c+16); }
    }
    return found;
}
int near_own_assassin(int x,int y,const int *xs,const int *ys,unsigned int count) {
    for(unsigned int i=0;i<count;i++) {
        int dx=x-xs[i],dy=y-ys[i];if(dx<0)dx=-dx;
        if(dy<0)dy=-dy;
        if((dx>dy?dx:dy)<=AGENT_TARGET_RANGE)return 1;
    }
    return 0;
}
int perceived_assassination_target(uintptr_t campaign,uintptr_t viewer,uintptr_t target) {
    if(!target||!u32(target+0x78))return 0;
    if(visible_campaign_target(viewer,target,1))return 1;
    uintptr_t other=u32(u32(target+0x7c)),bodyguard=u32(target+0xec);unsigned int id=u32(viewer+0xa0);
    if(!other||other==viewer||!bodyguard||u32(bodyguard+0x278)!=target||id>=21)return 0;
    int8_t level=-1;if(!rd(bodyguard+0x10+id,&level,1)||level!=3)return 0;
    unsigned int count=u32(other+0x118);if(count>256)return 0;
    for(unsigned int i=0;i<count;i++) {
        uintptr_t city=owned_campaign_city(other,(int)i);
        if(city&&u32(city+0x40)==u32(bodyguard+0x40)&&visible_campaign_target(viewer,city,0)&&own_spy_inside_city(viewer,city))return 1;
    }
    (void)campaign;return 0;
}
int city_has_sabotage_target(uintptr_t city) {
    unsigned int count=u32(city+0x704);if(!city||count>64)return 0;
    for(unsigned int i=0;i<count;i++) {
        uintptr_t building=u32(city+0x604+4*i);
        if(!building||u32(building+0x60)!=city||u32(u32(building)+0x14)!=0x6df37cu)return 0;
        if(((unsigned char(__attribute__((thiscall)) *)(void *))0x5e4a3cu)((void *)building))return 1;
    }
    return 0;
}
float cargo_unit_movement_min(uintptr_t cargo) {
    unsigned int count=u32(cargo+0x64);uintptr_t array=u32(cargo+0x5c);float minimum=10000.0f;
    if(!cargo||!count||count>20||!readable(array,count*4))return -1.0f;
    for(unsigned int i=0;i<count;i++) {
        float value=f32(u32(array+4*i)+0x27c);
        if(!isfinite(value)||value<0||value>10000)return -1.0f;
        if(value<minimum)minimum=value;
    }
    return minimum;
}
int component_trait_level(uintptr_t record,const char *wanted) {
    uintptr_t node=u32(record+0x108);
    for(unsigned int i=0;node&&i<1024;i++) {
        uintptr_t trait=u32(node),entry=u32(trait),level=u32(trait+4);char name[96]={0};
        if(!readable(node,12)||!readable(trait,12)||!readable(level,4)||!rd(u32(entry+4),name,95))return -1;
        if(!strcmp(name,wanted))return (int)u32(level);
        node=u32(node+8);
    }
    return -1;
}
int native_agent_bribe_quote(uintptr_t faction,uintptr_t target) {
    if(!target||u32(u32(target+0x80))>2||u32(target+0xe4)||u32(target+0xf0))return -1;
    /* The retail price helpers use EAX/EDX, not thiscall. Native586870
     * performs this same target-price / wealth-factor calculation without
     * using the diplomat's mission-risk RNG. */
    int base=((int(__attribute__((regparm(2))) *)(uintptr_t,int))0x586ea8u)(target,(int)u32(faction+0xa4));
    if(base<1)return -1;
    int difficulty=((int(__attribute__((thiscall)) *)(void *,int))0x455730u)((void *)u32(0x2738200u),(int)u32(faction+0xa0));
    long double multiplier=((long double(__attribute__((regparm(2))) *)(uintptr_t,int))0x587274u)(faction,difficulty);
    float price=(float)((float)base*multiplier);
    if(!isfinite(price)||price<1||price>=2147483647.0f)return -1;
    return (int)price;
}

int append_enemy_intelligence(char *buffer,size_t *n,uintptr_t viewer,uintptr_t army,uintptr_t city) {
    unsigned int id=u32(viewer+0xa0),count=u32(army+0x64),known=0;int8_t level=-1;
    int infiltrated=city&&own_spy_inside_city(viewer,city),all_known=1;
    if(id>=21||count>20||(army&&(!readable(u32(army+0x5c),count*4)&&count)))return 0;
    if(army&&!rd(army+0x10+id,&level,1))return 0;
    for(unsigned int i=0;i<count;i++) {
        int8_t grade=-1;if(!rd(u32(u32(army+0x5c)+4*i)+0x10+id,&grade,1))return 0;
        if(grade==3)known++;else all_known=0;
    }
    int count_known=infiltrated||(army&&level==3&&all_known);
    if(!append(buffer,n,",\"military_intel\":{\"source\":\"cached native disclosure; full unit details only at level3\",\"active_own_spy\":%s,\"native_army_level\":%d,\"unit_slots\":",infiltrated?"true":"false",(int)level))return 0;
    if(!(count_known?append(buffer,n,"%u",count):append(buffer,n,"null")))return 0;
    if(!append(buffer,n,",\"complete_unit_details\":%s,\"known_units\":[",count_known&&all_known?"true":"false"))return 0;
    known=0;
    for(unsigned int i=0;i<count;i++) {
        uintptr_t unit=u32(u32(army+0x5c)+4*i);int8_t grade=-1;
        if(!rd(unit+0x10+id,&grade,1))return 0;
        if(grade!=3)continue;
        char name[192];const char *category,*unit_class;type_name(unit,name,sizeof name,&category,&unit_class);
        unsigned int officers=0;for(unsigned int j=0;j<4;j++)if(u32(unit+0x298+4*j))officers++;
        if(!append(buffer,n,"%s{\"type\":\"%s\",\"category\":\"%s\",\"class\":\"%s\",\"campaign_soldiers\":%u,\"officers\":%u}",known++?",":"",name,category,unit_class,u32(unit+0x280),officers))return 0;
    }
    return append(buffer,n,"]}");
}
uintptr_t ready_campaign_button(const char *name) {
    uintptr_t widget=named_campaign_ui(name),manager=u32(0x2738488u);unsigned char flags=0;int8_t priority=0;
    if(!widget||!rd(widget+0x28,&flags,1)||!rd(widget+0x2a,&priority,1)||(flags&0x18)!=0x18||
       (u32(manager+0x5c)&&priority<(int32_t)u32(manager+0x58)))return 0;
    uintptr_t method=u32(u32(widget)+0xcc);
    if(method<0x401000u||method>=0xfaf000u||method==0xc8fa1cu)return 0;
    /* Scroll close0xcdced4 clears+0x2dc immediately, while child buttons
     * remain registered/enabled during the closing animation. Reinvoking an
     * autoresolve child then starts a second battle against freed references. */
    uintptr_t parent=widget;unsigned int depth=0;
    for(;parent&&depth<32;depth++) {
        if(u32(u32(parent)+0x15c)==0xcdced4u&&(!readable(parent,0x2e0)||!u32(parent+0x2dc)))return 0;
        parent=u32(parent+0x48);
    }
    if(parent)return 0;
    return widget;
}
int invoke_campaign_button(const char *name) {
    uintptr_t widget=ready_campaign_button(name);if(!widget)return 0;
    uintptr_t method=u32(u32(widget)+0xcc);
    /* Same exact-widget default action called by the stock shortcut dispatcher
     *0xcb4168, with its enabled/visible/modal-priority guards preserved. */
    ((void(__attribute__((thiscall)) *)(void *))method)((void *)widget);
    return 1;
}
int select_campaign_tab(const char *name) {
    uintptr_t tab=named_campaign_ui(name),parent=u32(tab+0x48),manager=u32(0x2738488u);
    unsigned char flags=0;int8_t priority=0;int registered=0;
    if(!tab)return 0;
    unsigned int count=u32(parent+0x54);uintptr_t children=u32(parent+0x4c);
    if(count<=16&&readable(children,count*4))for(unsigned int i=0;i<count;i++)if(u32(children+4*i)==tab)registered=1;
    int hud=!strcmp(name,"hud_show_units_tab");
    if(u32(tab)!=(hud?0x2a57680u:0x2a573c0u)||(hud&&u32(u32(parent)+0x118)!=AI_UI_TAB_EVENT)||
       !registered||!rd(tab+0x28,&flags,1)||!rd(tab+0x2a,&priority,1)||
       (flags&0x18)!=0x18||(u32(manager+0x5c)&&priority<(int32_t)u32(manager+0x58)))return -1;
    ((void(__attribute__((thiscall)) *)(void *,void *,int))AI_UI_TAB_EVENT)((void *)parent,(void *)tab,1);
    return 1;
}
uintptr_t owned_garrison_unit(uintptr_t city,int index) {
    uintptr_t army=u32(city+0x40),units=u32(army+AI_ARMY_UNITS);unsigned int count=u32(army+AI_ARMY_UNIT_COUNT);
    if(index<0||count>20||(unsigned int)index>=count||!readable(units,count*4))return 0;
    uintptr_t unit=u32(units+4*index);
    return readable(unit,AI_UNIT_ALIVE_MEN+4)?unit:0;
}
int retrain_quote(uintptr_t city,uintptr_t unit,uint32_t *quote) {
    /* Exactly the temporary52-byte quote initialized by the normal native
     * paid retraining entry0x5cdcc8, not a recruitment32-byte descriptor. */
    memset(quote,0,52);quote[4]=1;
    return ((int(__attribute__((thiscall)) *)(void *,void *,void *))AI_RETRAIN_QUOTE)((void *)city,(void *)unit,quote);
}
uintptr_t ready_postbattle_result(void) {
    uintptr_t root=named_campaign_ui("post_battle_scroll"),button=u32(root+0x68),manager=u32(0x2738488u);
    unsigned char flags=0;int8_t priority=0;
    /* The live autosolve dialog has no button object. Stock Return reaches
     *0xc9ad4c with(sender=NULL,event=1), captured in watch-result-event.log.
     * Other styles can supply the ordinary accept-button object at+0x68. */
    uintptr_t enabled=button?button:root;
    if(!root||u32(root)!=0x2a64ea0u||!u32(root+0x2dc)||u32(u32(root)+0x118)!=0xc9ad4cu||(button&&!readable(button,0x60))||
       !rd(enabled+0x28,&flags,1)||!rd(root+0x2a,&priority,1)||(flags&0x18)!=0x18||
       (u32(manager+0x5c)&&priority<(int32_t)u32(manager+0x58)))return 0;
    return root;
}
int current_is_original_human(uintptr_t campaign,uintptr_t faction) {
    if(!readable(faction,0x50c)||u32(faction+0xb8)!=1)return 0;
    if(hotseat_human>=0)return u32(faction+0xa0)==(unsigned int)hotseat_human;
    if(hotseat_taken)return 0;
    int count=0;uintptr_t found=0;
    for(int i=0;i<21;i++) {
        uintptr_t f=u32(campaign+0x1bc+4*i);
        if(f&&u32(f+0xa0)==(unsigned int)i&&u32(f+0xb8)==1) { found=f;count++; }
    }
    return count==1&&found==faction;
}
uintptr_t current_save_result_scroll(void) {
    uintptr_t root=named_campaign_ui("file_io_result_scroll"),request=u32(root+0x2dc);
    unsigned char flags=0,is_load=1;
    if(!root||u32(root)!=0x2a6bea0u||u32(u32(root)+0x118)!=0xcbb5e4u||
       !rd(root+0x28,&flags,1)||(flags&0x18)!=0x18||!readable(request,0x3c)||
       u32(request)!=0x29ff32cu||!rd(request+0x34,&is_load,1)||is_load)return 0;
    return root;
}
void observe_test_save_result(void) {
    /* Also called from the script tick (every frame) so a briefly shown result is not missed. Once
     * the result is known there is nothing left to observe: the name lookup (0.5 ms) used to run
     * every frame for the rest of the turn (2026-12-15 profile: 24,751 lookups, ~12 s in 2 rounds). */
    if(!test_save_requested||test_save_serial!=campaign_event_serial||test_save_result>=0)return;
    uintptr_t root=current_save_result_scroll();if(!root)return;
    uintptr_t request=u32(root+0x2dc);unsigned int result=u32(request+0x38);
    if(test_save_result<0) {
        test_save_result=(int)result;test_save_result_request=request;
        note("private save result sequence=%u result=%u request=%p",test_save_sequence,result,(void *)request);
    }
}
uintptr_t family_response_button(uintptr_t root,int accept) {
    uintptr_t todo[2048];unsigned int first=0,last=0;todo[last++]=root;
    while(first<last) {
        uintptr_t widget=todo[first++];unsigned char flags=0,choice=2;
        if(u32(widget)==0x2a55580u&&rd(widget+0x15c,&choice,1)&&choice==(unsigned char)accept&&
           rd(widget+0x28,&flags,1)&&(flags&0x18)==0x18&&u32(u32(widget)+0xcc)==0xc3370cu) {
            uintptr_t callback=u32(widget+0x158),method=u32(u32(callback)+(accept?0:4));
            if(readable(callback,4)&&method>=0x401000u&&method<0xfaf000u)return widget;
        }
        unsigned int count=u32(widget+0x54);uintptr_t children=u32(widget+0x4c);
        if(count<=256&&readable(children,count*4))for(unsigned int i=0;i<count&&last<2048;i++) {
            uintptr_t child=u32(children+4*i);int seen=0;
            for(unsigned int j=0;j<last;j++)if(todo[j]==child) { seen=1;break; }
            if(child&&!seen)todo[last++]=child;
        }
    }
    return 0;
}
uintptr_t ready_player_family_reject(uintptr_t campaign,uintptr_t faction) {
    /* The original human's offers, and (all-faction model runs) those of the model faction whose turn it is: a
     * family offer left open blocks its End Season at the pending-event gate (2026-12-16, cheap-natural-20r-v1-x7
     * turn 152: Lusotana's general adoption, event 83). Accepting them waits on the user's decision. */
    int model_turn=campaign_all_npc&&hotseat_taken&&!hotseat_complete&&(int)u32(faction+0xa0)==hotseat_target&&u32(faction+0xb8)==1;
    if(!player_reject_family||!(current_is_original_human(campaign,faction)||model_turn))return 0;
    uintptr_t manager=u32(0x2738488u),roots=u32(manager+0x18);unsigned int count=u32(manager+0x20);
    if(count>256||!readable(roots,count*4))return 0;
    for(unsigned int i=0;i<count;i++) {
        uintptr_t root=u32(roots+4*i);unsigned char flags=0;unsigned int type=u32(root+0x34c);
        /* Exact stock event enums: suitor81, general-adoption83,
         * character/man-of-hour adoption84. Not generic message dismissal. */
        if(u32(root)==0x2a6fe40u&&(type==81||type==83||type==84)&&
           rd(root+0x28,&flags,1)&&(flags&0x18)==0x18) {
            uintptr_t button=family_response_button(root,0);if(button)return button;
        }
    }
    return 0;
}
/* Read-only probe (2026-12-15): a family-offer popup (suitor 81, adoption 83,
 * man of the hour 84) shows ~2.2 s before its reject button accepts input.
 * Reports the popup's flags, scroll words +0x2bc..+0x2dc and the reject
 * button's flags while one is up, to find what gates it. */
int append_family_probe(char *buffer,size_t *n) {
    uintptr_t manager=u32(0x2738488u),roots=u32(manager+0x18);unsigned int count=u32(manager+0x20);
    if(count>256||!readable(roots,count*4))return 1;
    for(unsigned int i=0;i<count;i++) {
        uintptr_t root=u32(roots+4*i);unsigned int type=u32(root+0x34c);
        if(u32(root)!=0x2a6fe40u||(type!=81&&type!=83&&type!=84)||!readable(root,0x350))continue;
        uintptr_t todo[256];unsigned int first=0,last=0,button=0;todo[last++]=root;
        while(first<last&&!button) {
            uintptr_t widget=todo[first++];
            if(u32(widget)==0x2a55580u&&u32(u32(widget)+0xcc)==0xc3370cu) { unsigned char choice=2;rd(widget+0x15c,&choice,1);if(choice==0)button=(unsigned int)widget; }
            unsigned int kids=u32(widget+0x54);uintptr_t children=u32(widget+0x4c);
            if(kids<=64&&readable(children,kids*4))for(unsigned int j=0;j<kids&&last<256;j++)if(u32(children+4*j))todo[last++]=u32(children+4*j);
        }
        unsigned char flags[4]={0},bflags[4]={0};rd(root+0x28,flags,4);if(button)rd(button+0x28,bflags,4);
        return append(buffer,n,",\"family_probe\":{\"type\":%u,\"flags\":[%u,%u,%u,%u],\"words\":[%u,%u,%u,%u,%u,%u,%u,%u,%u],\"input_floor\":%d,\"input_owner\":%u,\"button\":%u,\"button_flags\":[%u,%u,%u,%u],\"widgets\":%u}",
            type,flags[0],flags[1],flags[2],flags[3],u32(root+0x2bc),u32(root+0x2c0),u32(root+0x2c4),u32(root+0x2c8),u32(root+0x2cc),u32(root+0x2d0),u32(root+0x2d4),u32(root+0x2d8),u32(root+0x2dc),
            (int)u32(manager+0x58),u32(manager+0x5c),button,bflags[0],bflags[1],bflags[2],bflags[3],last);
    }
    return 1;
}
/* Read-only probe (2026-12-15): every message icon in both vectors of the icon manager
 * 0x2738484 (the ones pending_test_report scans), to see what announces the next popup of
 * the turn-start message series and why a pending report icon can vanish for ~0.3 s. */
int append_icon_probe(char *buffer,size_t *n) {
    uintptr_t manager=u32(0x2738484u);
    const unsigned int arrays[]={0x0c,0x30},counts[]={0x14,0x38};
    int ok=append(buffer,n,",\"icons\":[");unsigned int written=0;
    for(unsigned int vector=0;ok&&vector<2;vector++) {
        unsigned int count=u32(manager+counts[vector]);uintptr_t array=u32(manager+arrays[vector]);
        if(count>64||!readable(array,count*4))continue;
        for(unsigned int i=0;ok&&i<count;i++) {
            uintptr_t icon=u32(array+4*i);unsigned char b[12]={0},flags=0,popup=0;
            if(!readable(icon,0x450))continue;
            rd(icon+0x440,b,12);rd(icon+0x28,&flags,1);rd(icon+0xb0+0x28,&popup,1);
            ok=append(buffer,n,"%s[%u,%u,%u,%u,%u,%u,%u,%u,%u,%u]",written++?",":"",vector,(unsigned int)icon,u32(icon),u32(icon+0xb0)==0x2a6fe40u?u32(icon+0xb0+0x34c):0xffffffffu,
                b[1],b[8],b[9],flags,popup,u32(icon+0x43c));
        }
    }
    return ok&&append(buffer,n,"],\"icon_counts\":[%u,%u]",u32(manager+0x14),u32(manager+0x38));
}
uintptr_t ready_test_notification(uintptr_t campaign,uintptr_t faction) {
    if(!test_human_end_limit||!campaign_all_npc||(!current_is_original_human(campaign,faction)&&
       !(hotseat_taken&&!hotseat_complete&&(int)u32(faction+0xa0)==hotseat_target)))return 0;
    uintptr_t manager=u32(0x2738488u),roots=u32(manager+0x18);unsigned int count=u32(manager+0x20);
    if(count>256||!readable(roots,count*4))return 0;
    for(unsigned int i=0;i<count;i++) {
        uintptr_t root=u32(roots+4*i);unsigned char flags=0;int8_t level=0;unsigned int type=u32(root+0x34c);
        /* Passive stock unrest/revolt/riot/plague reports. Family choices,
         * diplomacy, save errors and defeat are deliberately not included. */
        if(u32(root)==0x2a6fe40u&&(type==14||type==15||type==35||type==36||type==37||type==38||type==41||type==49||type==51||
           type==71||type==72||type==75||type==76||type==77||type==78||type==79||type==80||type==87||type==88||type==89||type==90||type==91||type==92||type==120)&&
           u32(u32(root)+0x118)==0xccd7a8u&&rd(root+0x28,&flags,1)&&(flags&0x18)==0x18&&
           rd(root+0x2a,&level,1)&&level>=(int32_t)u32(manager+0x58)&&!family_response_button(root,0))return root;
    }
    return 0;
}
int known_test_report(unsigned int type) {
    return type==14||type==15||type==35||type==36||type==37||type==38||type==41||type==49||type==51||
        type==71||type==72||type==75||type==76||type==77||type==78||type==79||type==80||type==81||type==83||type==84||
        type==87||type==88||type==89||type==90||type==91||type==92||type==120;
}
uintptr_t pending_test_report(uintptr_t campaign,uintptr_t faction) {
    if(!test_human_end_limit||!campaign_all_npc||(!current_is_original_human(campaign,faction)&&
       !(hotseat_taken&&!hotseat_complete&&(int)u32(faction+0xa0)==hotseat_target)))return 0;
    uintptr_t manager=u32(0x2738484u);
    const unsigned int arrays[]={0x0c,0x30},counts[]={0x14,0x38};
    for(unsigned int vector=0;vector<2;vector++) {
        unsigned int count=u32(manager+counts[vector]);uintptr_t array=u32(manager+arrays[vector]);
        /* An empty vector is not an unreadable one: the first vector holds only the popup on
         * screen, so returning here hid a required report in the second whenever no popup was
         * open (2026-12-15: a checkpoint saved with a family offer pending). */
        if(!count)continue;
        if(count>512||!readable(array,count*4))return 0;
        for(unsigned int i=0;i<count;i++) {
            uintptr_t icon=u32(array+4*i);unsigned char required=0;
            if(u32(icon)==0x2a704c0u&&u32(icon+0xb0)==0x2a6fe40u&&rd(icon+0x441,&required,1)&&required)return icon;
        }
    }
    return 0;
}
int passive_notification_type(unsigned int type) {
    return type==14||type==15||type==35||type==36||type==37||type==38||type==41||type==49||type==51||
        type==71||type==72||type==75||type==76||type==77||type==78||type==79||type==80||type==87||type==88||type==89||type==90||type==91||type==92||type==120;
}
/* A passive notification still waiting in the message bar (not yet shown, +0x448 clear). The
 * turn-start series pops these one at a time, 0.3-1.2 s apart; one that popped up during a
 * checkpoint save hid the save result. Opening them as a player clicks the icons drains the
 * series at once. */
uintptr_t queued_test_notification(uintptr_t campaign,uintptr_t faction) {
    if(!test_human_end_limit||!campaign_all_npc||(!current_is_original_human(campaign,faction)&&
       !(hotseat_taken&&!hotseat_complete&&(int)u32(faction+0xa0)==hotseat_target)))return 0;
    uintptr_t manager=u32(0x2738484u);
    const unsigned int arrays[]={0x0c,0x30},counts[]={0x14,0x38};
    for(unsigned int vector=0;vector<2;vector++) {
        unsigned int count=u32(manager+counts[vector]);uintptr_t array=u32(manager+arrays[vector]);
        if(!count)continue;
        if(count>512||!readable(array,count*4))return 0;
        for(unsigned int i=0;i<count;i++) {
            uintptr_t icon=u32(array+4*i);unsigned char shown=1;
            if(u32(icon)==0x2a704c0u&&u32(icon+0xb0)==0x2a6fe40u&&passive_notification_type(u32(icon+0xb0+0x34c))&&
               rd(icon+0x448,&shown,1)&&!shown)return icon;
        }
    }
    return 0;
}
int test_report_can_open(uintptr_t icon) {
    unsigned char flags=0,popup_flags=0,busy=0;int8_t priority=0;uintptr_t manager=u32(0x2738488u);
    return icon&&known_test_report(u32(icon+0xb0+0x34c))&&u32(u32(icon)+0xdc)==0xccdf7cu&&
        rd(icon+0x28,&flags,1)&&(flags&0x18)==0x18&&rd(icon+0xb0+0x28,&popup_flags,1)&&!(popup_flags&8)&&
        rd(icon+0x449,&busy,1)&&!busy&&rd(icon+0x2a,&priority,1)&&priority>=(int32_t)u32(manager+0x58);
}
/* Which readiness check a mandatory report icon fails, for refusal receipts. */
const char *test_report_blocker(uintptr_t icon) {
    unsigned char flags=0,popup_flags=0,busy=0;int8_t priority=0;uintptr_t manager=u32(0x2738488u);
    if(!icon)return "no mandatory report icon pending";
    if(!known_test_report(u32(icon+0xb0+0x34c)))return "report event type is not a known test report";
    if(u32(u32(icon)+0xdc)!=0xccdf7cu)return "icon click handler is not the stock report opener";
    if(!rd(icon+0x28,&flags,1)||(flags&0x18)!=0x18)return "icon not visible and enabled";
    if(!rd(icon+0xb0+0x28,&popup_flags,1)||(popup_flags&8))return "report popup already shown";
    if(!rd(icon+0x449,&busy,1)||busy)return "icon open already in progress";
    if(!rd(icon+0x2a,&priority,1)||priority<(int32_t)u32(manager+0x58))return "a higher-priority dialog blocks the report";
    return "ready";
}
int append_test_report(char *buffer,size_t *n,uintptr_t campaign,uintptr_t faction) {
    uintptr_t icon=pending_test_report(campaign,faction),queued=queued_test_notification(campaign,faction);
    int ok=icon?append(buffer,n,"{\"identity\":%u,\"event_type\":%u,\"can_open\":%s}",(unsigned int)icon,u32(icon+0xb0+0x34c),test_report_can_open(icon)?"true":"false"):append(buffer,n,"null");
    return ok&&append(buffer,n,",\"queued_notification\":")&&(queued?append(buffer,n,"{\"identity\":%u,\"event_type\":%u,\"can_open\":%s}",(unsigned int)queued,u32(queued+0xb0+0x34c),test_report_can_open(queued)?"true":"false"):append(buffer,n,"null"));
}
int append_campaign_terminal(char *buffer,size_t *n,uintptr_t campaign,uintptr_t faction) {
    uintptr_t manager=u32(0x2738488u),array=u32(manager+0x18);unsigned int count=u32(manager+0x20);
    if(!campaign_all_npc||!test_human_end_limit)return append(buffer,n,"null");
    if(count>256||!readable(array,count*4))return append(buffer,n,"{\"phase\":\"unqualified\",\"reason\":\"terminal UI vector differs\"}");
    for(unsigned int i=0;i<count;i++) {
        uintptr_t root=u32(array+4*i);unsigned char flags=0,victory=0;int8_t priority=0;
        if(u32(root)!=0x2a5a540u||!rd(root+0x28,&flags,1)||(flags&0x18)!=0x18||
           !rd(root+0x2a,&priority,1)||priority<(int32_t)u32(manager+0x58))continue;
        uintptr_t result=u32(root+0x2e8),human=hotseat_human>=0?u32(campaign+0x1bc+4*hotseat_human):0;
        /* The stock result artwork reads this player-reference via61fdd0.
         * The currently executing hotseat faction is a separate identity. */
        uintptr_t player=u32(0x2738340u);unsigned int viewer=u32(player);
        uintptr_t message=u32(root+0x2dc);int declared_victory=u32(message)==0x2a59780u;
        unsigned int winner=u32(result+0x2bc);
        if(!player||viewer>=21||!u32(campaign+0x1bc+4*viewer)||u32(result)!=0x2a6e220u||winner>21||!rd(result+0x2c0,&victory,1)||victory>1)
            return append(buffer,n,"{\"phase\":\"unqualified\",\"reason\":\"terminal result variant differs\",\"root_identity\":%u}",(unsigned int)root);
        if(declared_victory&&(winner>=21||u32(message+0x38)!=u32(campaign+0x1bc+4*winner)||u32(u32(message)+0x28)!=0xc473f0u))
            return append(buffer,n,"{\"phase\":\"unqualified\",\"reason\":\"native declared winner binding differs\"}");
        return append(buffer,n,"{\"phase\":\"observed\",\"root_identity\":%u,\"result_identity\":%u,\"message_identity\":%u,\"message_vtable\":%u,\"cause\":\"%s\",\"screen_victory\":%s,\"winner_faction\":%d,\"viewer_faction\":%u,\"current_faction\":%u,\"original_human\":%d,\"human_settlements\":%u,\"human_armies\":%u,\"turn\":%u}",
            (unsigned int)root,(unsigned int)result,(unsigned int)message,u32(message),declared_victory?"declared-faction-victory":"other-terminal-screen",victory?"true":"false",winner<21?(int)winner:-1,viewer,u32(faction+0xa0),hotseat_human,u32(human+0x118),u32(human+0x100),u32(campaign+0x24c));
    }
    return append(buffer,n,"null");
}
int campaign_terminal_active(void) {
    if(!campaign_all_npc||!test_human_end_limit)return 0;
    uintptr_t manager=u32(0x2738488u),array=u32(manager+0x18);unsigned int count=u32(manager+0x20);
    if(count>256||!readable(array,count*4))return 1;
    for(unsigned int i=0;i<count;i++) {
        uintptr_t root=u32(array+4*i);unsigned char flags=0;
        if(u32(root)==0x2a5a540u&&rd(root+0x28,&flags,1)&&(flags&0x18)==0x18)return 1;
    }
    return 0;
}

const char *campaign_choices[8]={"prebattle_auto_resolve_button","prebattle_fight_button","siege_assault_button","siege_maintain_button",
    "siege_end_button","loot_settlement_occupy_button","loot_settlement_enslave_button","loot_settlement_extermintate_button"};
/* Campaign tile byte +0x1c: 0x40 marks a river, 0x80 with it a crossing.
 * Matches map_features.tga exactly (4069 river, 370 ford tiles). A stock
 * group move onto a river tile deletes the general who leads it. */
int river_tile(uintptr_t tile) {
    unsigned char feature=0;
    return rd(tile+0x1c,&feature,1)&&(feature&0xC0)==0x40;
}

/* The engine's own heir eligibility (faction::set_heir 0x4e0848 auto-pick):
 * an owned family member flagged at named+0x1e2 bit0, not the leader (named
 * +0x1e0 bit3), whose character byte +0xa0 is clear. */
int heir_eligible(uintptr_t character,uintptr_t faction) {
    uintptr_t named=character?u32(character+0x78):0;unsigned char family=0,flags=0,off=1;
    return named&&readable(named,0x1e4)&&u32(named+0x18c)==faction&&rd(named+0x1e2,&family,1)&&(family&1)&&
        rd(named+0x1e0,&flags,1)&&!(flags&8)&&rd(character+0xa0,&off,1)&&!off;
}

/* Read-only trait chain of one owned named character, as leader_traits reads
 * the ruler's. Appends null when the chain is unavailable or changes. */
int append_character_traits(char *buffer,size_t *n,uintptr_t named,uintptr_t faction) {
    size_t start=*n;int ok=1,written=0;
    if(!named||!readable(named,0x190)||u32(named+0x18c)!=faction)return append(buffer,n,"null");
    uintptr_t head=u32(named+0x108),tail=u32(named+0x10c),node=head,previous=0,seen[256];unsigned int visited=0;
    ok=append(buffer,n,"{");
    while(ok&&node) {
        int duplicate=0;for(unsigned int i=0;i<visited;i++)if(seen[i]==node)duplicate=1;
        if(duplicate||visited>=256||!readable(node,12)||u32(node+4)!=previous) { ok=0;break; }seen[visited++]=node;
        uintptr_t trait=u32(node),entry=readable(trait,12)?u32(trait):0,level=entry?u32(trait+4):0;char name[96]={0};
        if(!entry||!readable(entry,8)||!readable(level,4)||!rd(u32(entry+4),name,sizeof name)||!memchr(name,0,sizeof name)||!name[0]||u32(level)>10) { ok=0;break; }
        for(unsigned int i=0;name[i];i++)if(!((name[i]>='A'&&name[i]<='Z')||(name[i]>='a'&&name[i]<='z')||name[i]=='_'||(i&&name[i]>='0'&&name[i]<='9'))) { ok=0;break; }
        if(!ok)break;
        ok=append(buffer,n,"%s\"%s\":[%u,%d]",written++?",":"",name,u32(level),(int32_t)u32(trait+8));
        previous=node;node=u32(node+8);
    }
    if(ok&&previous==tail&&u32(named+0x108)==head&&u32(named+0x10c)==tail)return append(buffer,n,"}");
    *n=start;buffer[start]=0;return append(buffer,n,"null");
}

