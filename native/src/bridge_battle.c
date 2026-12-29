/* Real-time 3D battle state observation, unit ownership, native orders, street & wall graphs. */
#include "bridge_internal.h"

static unit_ref *find_unit(int id) {
    for(int i=0;i<nunits;i++)if(units[i].id==id && units[i].seen==scan_generation)return &units[i];
    return NULL;
}
static int live(unit_ref *u) {
    return u && readable(u->pointer,AI_UNIT_MODE+4) && u32(u->pointer+AI_UNIT_ID)==u->identity &&
        u32(u->pointer+AI_UNIT_ALLIANCE)==(uint32_t)u->side &&
        u32(u->pointer+AI_UNIT_STATE)!=18 && u32(u->pointer+AI_UNIT_STATE)!=19 && u32(u->pointer+AI_UNIT_STATE)!=21;
}
static int withdrawal_allowed(unit_ref *u) {
    /* The actual per-army permission cached by BATTLE_SIDE::add_army:
     * 0x604e08 -> 0x60ec88 -> 0x60ed18. The final argument is stored
     * at tracked army +0x15. It includes campaign repeat-retreat rules. */
    unsigned char allowed=2;
    if(!u || !readable(u->tracked,0x16) || u32(u->tracked+4)!=u32(u->pointer+0x40) ||
       !rd(u->tracked+0x15,&allowed,1) || allowed>1)return -1;
    return allowed;
}
static void release_side(int side) {
    for(int i=0;i<nunits;i++) {
        unit_ref *u=&units[i];
        if(side>=0 && u->side!=side)continue;
        if(u->saved && live(u) && u32(u->pointer+AI_UNIT_CONTROLLER)==2) {
            *(uint32_t *)(u->pointer+AI_UNIT_CONTROLLER)=u->original;
            note("released control unit=%d side=%d controller=%u",u->id,u->side,u32(u->pointer+AI_UNIT_CONTROLLER));
        }
        u->saved=0;
    }
    if(side<0)wanted_sides=0;else wanted_sides&=~(1u<<side);
}
static void release_control(void) { release_side(-1); }
static int enumerate(uintptr_t battle) {
    unsigned int sides=u32(battle+AI_SIDE_COUNT);
    if(sides<2 || sides>8 || !readable(battle,AI_SIDE_BASE+8*AI_SIDE_STRIDE))return 0;
    scan_generation++;
    for(unsigned int side=0;side<sides;side++) {
        uintptr_t base=battle+AI_SIDE_BASE+side*AI_SIDE_STRIDE;
        /* The side's aggregate unit vector is empty during live deployment.
         * Follow its tracked armies and their live Unit** arrays, as the
         * reference hook does. The retail constructor creates all 64 slots. */
        for(unsigned int army_index=0;army_index<64;army_index++) {
        uintptr_t army=u32(base+AI_SIDE_ARMIES+army_index*AI_TRACKED_ARMY_STRIDE+AI_TRACKED_ARMY_PTR);
        if(!army)continue;
        if(!readable(army,AI_ARMY_UNIT_COUNT+4))return 0;
        uintptr_t array=u32(army+AI_ARMY_UNITS);unsigned int count=u32(army+AI_ARMY_UNIT_COUNT);
        if(count>64 || (count && !readable(array,count*4)))return 0;
        for(unsigned int j=0;j<count;j++) {
            uintptr_t pointer=u32(array+j*4);
            if(!readable(pointer,AI_UNIT_MODE+4) || u32(pointer+0x40)!=army || u32(pointer+AI_UNIT_ALLIANCE)!=side)return 0;
            uint32_t identity=u32(pointer+AI_UNIT_ID);int found=-1;
            for(int k=0;k<nunits;k++)if(units[k].pointer==pointer && units[k].identity==identity) { found=k;break; }
            if(found<0) {
                if(nunits>=MAX_UNITS)return 0;
                found=nunits++;units[found]=(unit_ref){.pointer=pointer,.identity=identity,.side=(int)side,
                    .id=next_id++,.initial_men=u32(pointer+AI_UNIT_START_MEN)+u32(pointer+0x2b8)};
            }
            units[found].seen=scan_generation;
            units[found].tracked=base+AI_SIDE_ARMIES+army_index*AI_TRACKED_ARMY_STRIDE;
        }
        }
    }
    return 1;
}
static int detect_sides(void) {
    int ai[8]={0},player[8]={0},candidates=0;ai_side=human_side=-1;
    for(int i=0;i<nunits;i++)if(units[i].seen==scan_generation) {
        uint32_t controller=u32(units[i].pointer+AI_UNIT_CONTROLLER);
        if(controller==1)ai[units[i].side]++;
        if(controller==0)player[units[i].side]++;
    }
    for(int i=0;i<8;i++) {
        if(player[i])human_side=i;
        if(ai[i] && !player[i]) { ai_side=i;candidates++; }
    }
    return candidates==1 && human_side>=0 && human_side!=ai_side;
}
static int allowed_side(int side) { return side>=0 && side<8 && (spectator ? side<2 : side==ai_side); }
static int model_controls(unit_ref *u) {
    if(!u||!control_enabled||probe_only||!allowed_side(u->side)||!(wanted_sides&(1u<<u->side)))return 0;
    unsigned int controller=u32(u->pointer+AI_UNIT_CONTROLLER);
    return controller==2 ||
        (spectator && u->side==human_side && controller==0);
}
static void take_control(void) {
    if(!wanted_sides || !control_enabled || probe_only)return;
    for(int i=0;i<nunits;i++) {
        unit_ref *u=&units[i];
        if(u->seen!=scan_generation || !allowed_side(u->side) || !(wanted_sides&(1u<<u->side)) || !live(u))continue;
        uint32_t value=u32(u->pointer+AI_UNIT_CONTROLLER);
        /* Human units already have no autonomous army AI to suppress. Keep
         * their controller0 and use explicit side-bound script orders. Only
         * native AI units need controller2 to prevent competing decisions. */
        if(value==1) { if(!u->saved)u->original=value;u->saved=1;*(uint32_t *)(u->pointer+AI_UNIT_CONTROLLER)=2;
            note("took control unit=%d side=%d controller=%u",u->id,u->side,u32(u->pointer+AI_UNIT_CONTROLLER)); }
    }
}
void type_name(uintptr_t unit,char *name,size_t capacity,const char **category,const char **cls) {
    static const char *classes[]={"heavy","light","skirmish","spearmen","missile"};
    uintptr_t description=u32(unit+AI_UNIT_DESCRIPTION),text=description?u32(description):0;
    size_t i=0;
    if(text)for(;i+1<capacity;i++) {
        char c=0;if(!rd(text+i,&c,1)||!c)break;
        name[i]=(c>=32 && c<127 && c!='"' && c!='\\')?c:'_';
    }
    name[i]=0;
    unsigned int cat=description?u32(description+0x2c):99,cl=description?u32(description+0x30):99;
    *cls=cl<5?classes[cl]:"other";
    *category=cat==0?((cl==2 || cl==4)?"missile":"infantry"):cat==1?"cavalry":cat==2?"siege":"other";
    uintptr_t army=u32(unit+0x40);
    if(u32(unit+AI_UNIT_GENERAL)||(army&&u32(army+AI_ARMY_COMMANDER_UNIT)==unit))*category="general";
}
static const char *action(uint32_t value) {
    switch(value) {
    case 6:case 7:return "moving";case 10:return "running";case 8:case 9:return "shooting";
    case 11:case 12:case 14:case 15:case 16:return "melee";case 13:return "routing";
    case 18:case 19:case 21:return "dead";default:return "idle";
    }
}
int get_unit_value(uintptr_t unit,unsigned int offset,int *result) {
    uintptr_t table=u32(unit),function=u32(table+offset);
    if(function<0x401000u||function>=0xfaf000u||!readable(function,8))return 0;
    *result=((getter_fn)function)((void *)unit);return 1;
}
static int center_position(uintptr_t unit,float *xy) {
    /* The tactical data's +0x40/+0x48 is a formation corner, not its centre.
     * Use the engine helper called by its own relative-move implementation. */
    xy[0]=xy[1]=NAN;
    if(!readable(unit,0x770) || !u32(unit+AI_UNIT_FORMATION))return 0;
    ((position_fn)AI_UNIT_POSITION)((void *)unit,xy);
    return isfinite(xy[0])&&isfinite(xy[1]);
}
static const char *formation_name(uintptr_t unit) {
    static const char *names[]={"horde","column","square","wedge","square_hollow","testudo","phalanx","schiltrom","shield_wall"};
    uintptr_t shape=u32(unit+AI_UNIT_FORMATION),fn=u32(u32(shape)+4);unsigned char code[6];int kind=-1;
    /* Engine callers at 0x77b67c use slot1. Read the constant getter; do
     * not invoke additional virtual functions on an unqualified subtype. */
    if(rd(fn,code,sizeof code)) {
        if(code[0]==0xb8 && code[5]==0xc3)memcpy(&kind,code+1,4);
        else if(code[0]==0x33 && code[1]==0xc0 && code[2]==0xc3)kind=0;
    }
    return kind>=0&&kind<9?names[kind]:"unknown";
}
static int emit_state(uintptr_t battle) {
    static const double morale[]={1.,1.,.9,.7,.45,.25,0.};
    char *buffer=(char *)malloc(MAX_LINE);if(!buffer)return 0;
    size_t p=0;float t=f32(battle+0x5c);int written=0,valid=isfinite(t)&&t>=0;
    if(valid)valid=append(buffer,&p,"{\"type\":\"%s\",\"t\":%.3f,\"stage\":%u,\"engine_context_depth\":%u,\"units\":[",probe_only?"raw_state":"state",t,u32(battle+4),u32(0x1528ed0u));
    for(int i=0;valid && i<nunits;i++) {
        unit_ref *u=&units[i];if(u->seen!=scan_generation||!live(u))continue;
        uintptr_t v=u->pointer;
        if(probe_only) {
            uintptr_t data=u32(v+AI_UNIT_DATA);float x=f32(data+AI_DATA_X),y=f32(data+AI_DATA_Y);
            char position[80];
            if(isfinite(x)&&isfinite(y))snprintf(position,sizeof position,"%.3f,\"y\":%.3f",x,y);
            else strcpy(position,"null,\"y\":null");
            char name[192];const char *category,*cls;type_name(v,name,sizeof name,&category,&cls);
            valid=append(buffer,&p,"%s{\"id\":%d,\"alliance\":%d,\"army\":0,\"index\":%d,\"controller\":%u,\"flags\":%u,\"name\":\"%s\",\"x\":%s,\"body_soldiers\":%u,\"max_soldiers\":%u,\"officers\":%u,\"fatigue\":%u,\"morale\":%u,\"head\":[",written?",":"",u->id,u->side,i,u32(v+AI_UNIT_CONTROLLER),u32(v+AI_UNIT_MODE),name,position,u32(v+AI_UNIT_ALIVE_MEN),u32(v+AI_UNIT_START_MEN),u32(v+0x2b8),u32(v+AI_UNIT_FATIGUE),u32(v+AI_UNIT_MORALE));
            for(unsigned int j=0;valid&&j<32;j++)valid=append(buffer,&p,"%s%u",j?",":"",u32(v+4*j));
            if(valid)valid=append(buffer,&p,"]}");
        } else {
            uint32_t state=u32(v+AI_UNIT_STATE),fatigue=u32(v+AI_UNIT_FATIGUE),ml=u32(v+AI_UNIT_MORALE);
            uint32_t bodies=u32(v+AI_UNIT_ALIVE_MEN),officers=u32(v+0x2b8),count=bodies+officers,max=u->initial_men;
            uintptr_t data=u32(v+AI_UNIT_DATA);uint16_t heading=0;
            float xy[2];int positioned=center_position(v,xy);float x=xy[0],y=xy[1];
            if(!rd(data+AI_DATA_HEADING,&heading,2)||!positioned||fabsf(x)>100000||fabsf(y)>100000||fatigue>5||ml>6||bodies>10000||officers>16||count>10000||max>10000) { valid=0;break; }
            char name[192];const char *category,*cls;type_name(v,name,sizeof name,&category,&cls);
            if(!name[0]) { valid=0;break; }
            char ammunition[32]="null";int missiles=0,left=0,total=0;
            uint16_t width_men=0;rd(v+0x792,&width_men,2);int withdraw=withdrawal_allowed(u);
            int engines=0,engine_type=-1,ability=0,ability_on=0;
            if(!get_unit_value(v,AI_VF_ENGINE_COUNT,&engines)||engines<0||engines>64)engines=0;
            if(engines && (!get_unit_value(v,AI_VF_ENGINE_TYPE,&engine_type)||engine_type<0||engine_type>3)) { engines=0;engine_type=-1; }
            /* Only the two continuous infantry formation toggles are exposed.
             * The engine's primary-ability getter accounts for siege equipment
             * taking precedence over the unit's usual formation ability. */
            uintptr_t description=u32(v+AI_UNIT_DESCRIPTION);unsigned char phalanx=0,schiltrom=0;
            rd(description+0x92,&phalanx,1);rd(description+0x93,&schiltrom,1);
            if(phalanx||schiltrom) {
                int type=((getter_fn)AI_UNIT_ABILITY_TYPE)((void *)v);
                if(type==2||type==17) { ability=type;ability_on=(((getter_fn)AI_UNIT_ABILITY_ON)((void *)v)&255)!=0; }
            }
            if(get_unit_value(v,AI_VF_HAS_MISSILES,&missiles)&&(missiles&255)&&get_unit_value(v,AI_VF_AMMO_LEFT,&left)&&get_unit_value(v,AI_VF_AMMO_MAX,&total)&&total>0&&left>=0&&left<=total)snprintf(ammunition,sizeof ammunition,"%.3f",(double)left/total);
            valid=append(buffer,&p,"%s{\"id\":%d,\"alliance\":%d,\"name\":\"%s\",\"category\":\"%s\",\"class\":\"%s\",\"x\":%.3f,\"y\":%.3f,\"heading\":%.3f,\"soldiers\":%u,\"max_soldiers\":%u,\"morale\":%.3f,\"fatigue\":%.3f,\"ammo\":%s,\"action\":\"%s\",\"formation\":\"%s\",\"width_men\":%u,\"engines\":%d,\"engine_type\":%d,\"game_ai\":%s,\"ability\":%d,\"ability_ready\":%s,\"ability_on\":%s,\"raw\":{\"state\":%u,\"controller\":%u,\"model_controlled\":%s,\"can_withdraw\":%s,\"fatigue_level\":%u,\"morale_level\":%u,\"body_soldiers\":%u,\"officers\":%u}}",written?",":"",u->id,u->side,name,category,cls,x,y,heading*360.0/65536.0,count,max,morale[ml],fatigue/5.,ammunition,action(state),formation_name(v),width_men,engines,engine_type,"false",ability,ability?"true":"false",ability_on?"true":"false",state,u32(v+AI_UNIT_CONTROLLER),model_controls(u)?"true":"false",withdraw<0?"null":withdraw?"true":"false",fatigue,ml,bodies,officers);
        }
        written++;
    }
    if(valid && append(buffer,&p,"]}\n"))send_line(buffer);
    else { release_control();send_line("{\"type\":\"bridge_fault\",\"reason\":\"invalid snapshot\"}\n");note("snapshot invalid; original AI retained/restored"); }
    if(valid && last_logged_stage!=u32(battle+4)) { last_logged_stage=u32(battle+4);note("snapshot stage=%u units=%d",last_logged_stage,written); }
    free(buffer);return valid;
}
static int order_origin(unit_ref *u) {
    /* The reference commands controller2 NPCs with script-origin1. Our
     * spectator extension keeps the human army at controller0; use the same
     * origin0 as its actual UI callbacks (e.g.0xb3800d and0xb3805d). This
     * branch is unreachable for the protected human army in normal mode. */
    return spectator && u->side==human_side && u32(u->pointer+AI_UNIT_CONTROLLER)==0 ? 0 : 1;
}
static void move_to(unit_ref *u,float x,float y,int run,double facing,int width,int coordinate_mode) {
    unsigned char description[0x50]={0};float xy[2]={x,y};
    ((ctor_fn)AI_ORDER_MOVE_CTOR)(description);((dest_fn)AI_ORDER_MOVE_DEST)(description,xy,coordinate_mode);
    if(width>0&&width<10000)((integer_fn)AI_ORDER_MOVE_WIDTH)(description,width);
    if(isfinite(facing)) {
        double angle=fmod(facing,360.);if(angle<0)angle+=360.;
        ((integer_fn)AI_ORDER_MOVE_FACING)(description,(int)(angle*65536./360.));
    }
    ((move_fn)AI_UNIT_MOVE)((void *)u->pointer,order_origin(u),0,description,run,1);
}
static void apply_order(const char *line) {
    mj_obj o;if(!mj_parse_flat(line,&o))return;
    const char *type=mj_str(&o,"type");
    if(type && !strcmp(type,"inspect")) {
        unit_ref *u=find_unit((int)mj_num(&o,"unit",-1));if(!live(u)||!readable(u->pointer,0x7a0))return;
        uintptr_t shape=u32(u->pointer+AI_UNIT_FORMATION),table=u32(shape);if(!readable(table,0xe8))return;
        typedef float (__attribute__((thiscall)) *measure_fn)(void *,void *);
        typedef void (__attribute__((thiscall)) *point_fn)(void *,void *,float *);
        float width=((measure_fn)u32(table+0xa0))((void *)shape,(void *)(u->pointer+0x76c));
        float depth=((measure_fn)u32(table+0xa4))((void *)shape,(void *)(u->pointer+0x76c));
        float points[8]={0};unsigned int offsets[]={0xd4,0xdc,0xe0,0xe4};
        for(int i=0;i<4;i++)((point_fn)u32(table+offsets[i]))((void *)shape,(void *)(u->pointer+0x76c),points+2*i);
        char buffer[4096];size_t n=0;
        append(buffer,&n,"{\"type\":\"unit_debug\",\"unit\":%d,\"width\":%.3f,\"depth\":%.3f,\"points\":[",u->id,width,depth);
        for(int i=0;i<8;i++)append(buffer,&n,"%s%.3f",i?",":"",points[i]);
        append(buffer,&n,"],\"formation_words\":[");
        for(int i=0;i<13;i++)append(buffer,&n,"%s%u",i?",":"",u32(u->pointer+0x76c+4*i));
        append(buffer,&n,"]}\n");send_line(buffer);return;
    }
    if(type && !strcmp(type,"observe")) { probe_only=mj_bool(&o,"raw",1);if(probe_only)release_control();return; }
    int owner=(int)mj_num(&o,"owner_side",spectator?-1:ai_side);
    if(type && !strcmp(type,"control")) {
        if(!allowed_side(owner))return;
        if(!mj_bool(&o,"take",0))release_side(owner);
        else { wanted_sides|=1u<<owner;take_control(); }
        return;
    }
    const char *cmd=mj_str(&o,"cmd");unit_ref *u=find_unit((int)mj_num(&o,"unit",-1));
    if(!control_enabled||probe_only||!allowed_side(owner)||!(wanted_sides&(1u<<owner))||!cmd||!live(u)||u->side!=owner) {
        if(cmd)note("rejected order owner=%d unit=%d",owner,u?u->id:-1);
        return;
    }
    if(strcmp(cmd,"move")&&strcmp(cmd,"turn")&&strcmp(cmd,"attack")&&strcmp(cmd,"attack_building")&&strcmp(cmd,"drop_engine")&&strcmp(cmd,"halt")&&strcmp(cmd,"withdraw")&&strcmp(cmd,"formation")&&strcmp(cmd,"fire_at_will")&&strcmp(cmd,"skirmish")&&strcmp(cmd,"special_ability"))return;
    take_control();if(!model_controls(u))return;
    void *unit=(void *)u->pointer;int origin=order_origin(u);
    if(!strcmp(cmd,"move")) {
        double x=mj_num(&o,"x",NAN),y=mj_num(&o,"y",NAN);if(!isfinite(x)||!isfinite(y)||fabs(x)>100000||fabs(y)>100000)return;
        int mode=(int)mj_num(&o,"coordinate_mode",1);if(mode<0||mode>4)return;
        move_to(u,(float)x,(float)y,mj_bool(&o,"run",0),mj_num(&o,"facing",NAN),(int)mj_num(&o,"width",0),mode);
    } else if(!strcmp(cmd,"turn")) {
        float xy[2];if(center_position(u->pointer,xy))move_to(u,xy[0],xy[1],0,mj_num(&o,"facing",NAN),0,1);
    } else if(!strcmp(cmd,"formation")) {
        const char *name=mj_str(&o,"formation");
        static const char *names[]={"horde","column","square","wedge","square_hollow","testudo","phalanx","schiltrom","shield_wall"};
        if(name)for(int i=0;i<9;i++)if(!strcmp(name,names[i])) { ((mode_fn)AI_UNIT_SET_FORMATION)(unit,origin,0,(unsigned int)i);break; }
    } else if(!strcmp(cmd,"attack")) {
        unit_ref *target=find_unit((int)mj_num(&o,"target",-1));if(!live(target)||target->side==u->side)return;
        int missiles=0,ammunition=0,attack_type=0;
        if(get_unit_value(u->pointer,AI_VF_HAS_MISSILES,&missiles)&&(missiles&255)) {
            if(!get_unit_value(u->pointer,AI_VF_AMMO_LEFT,&ammunition))return;
            attack_type=mj_bool(&o,"melee",0)||ammunition==0;
        }
        ((attack_fn)AI_UNIT_ATTACK)(unit,origin,0,(void *)target->pointer,attack_type,mj_bool(&o,"run",1));
    } else if(!strcmp(cmd,"attack_building")) {
        uintptr_t objects[4096];int count=collect_buildings(objects,4096);
        int id=(int)mj_num(&o,"building",-1);
        if(id<0||id>=count)return;
        uintptr_t target=objects[id];int kind=building_kind(target);
        if(kind<2||!readable(target,0x80)||!u32(target+0x4c)||u32(target+0x7c)==(unsigned int)owner)return;
        if(kind==4) { unsigned int hp=u32(target+0x4c),max=u32(target+0x50);gate_state(target,&hp,&max);if(!hp)return; }
        ((building_attack_fn)AI_UNIT_ATTACK_BUILDING)(unit,origin,0,(void *)target,mj_bool(&o,"run",0));
    } else if(!strcmp(cmd,"drop_engine")) {
        int n=0,type=-1;
        if(!get_unit_value(u->pointer,AI_VF_ENGINE_COUNT,&n)||n<=0||!get_unit_value(u->pointer,AI_VF_ENGINE_TYPE,&type)||type<0||type>3)return;
        ((halt_fn)AI_UNIT_DROP_ENGINE)(unit,origin,0);
    } else if(!strcmp(cmd,"withdraw")) {
        if(withdrawal_allowed(u)!=1) {
            char rejected[192];snprintf(rejected,sizeof rejected,"{\"type\":\"order_rejected\",\"unit\":%d,\"owner_side\":%d,\"cmd\":\"withdraw\",\"reason\":\"withdrawal forbidden or unknown\"}\n",u->id,owner);send_line(rejected);return;
        }
        ((halt_fn)AI_UNIT_WITHDRAW)(unit,origin,0);
    } else if(!strcmp(cmd,"halt"))((halt_fn)AI_UNIT_HALT)(unit,origin,0);
    else if(!strcmp(cmd,"fire_at_will")) {
        /* Classic's unit_set_fire_at_will_mode callback0xb01370 passes the
         * inverse boolean to this dedicated three-argument order API. */
        ((mode_fn)AI_UNIT_FIRE_AT_WILL)(unit,origin,0,!mj_bool(&o,"on",1));
    } else if(!strcmp(cmd,"skirmish")) {
        /* Classic script callback0xb0127c uses bit2. Bit4 is guard mode,
         * unlike the corresponding Remastered layout. */
        unsigned int flags=u32(u->pointer+AI_UNIT_MODE);flags=mj_bool(&o,"on",1)?flags|2u:flags&~2u;
        ((mode_fn)AI_UNIT_SET_MODE)(unit,origin,0,flags);
    } else if(!strcmp(cmd,"special_ability")) {
        int type=((getter_fn)AI_UNIT_ABILITY_TYPE)(unit);
        if(type==2||type==17)((halt_fn)AI_UNIT_ABILITY)(unit,origin,0);
        else return;
    }
    note("executed order t=%.3f owner=%d unit=%d cmd=%s context=%u origin=%d",previous_game_time,owner,u->id,cmd,u32(0x1528ed0u),origin);
}
static void emit_map(void) {
    /* Alexander's own bilinear height reader (0x631b80..0x631ce6):
     * 1000x1000 cells, 16 bytes, u16 height +6, scale .1 and base
     * immediately following the cells. Do not reuse Remastered's 32-byte cells. */
    uintptr_t grid=u32(0x273843cu);float base=f32(grid+16000000u);
    if(readable(grid,16000012u) && isfinite(base)) {
        char *buffer=(char *)malloc(MAX_LINE);size_t n=0;int ok=buffer!=NULL;
        if(ok)ok=append(buffer,&n,"{\"type\":\"terrain\",\"n\":100,\"step\":20,\"origin\":-1000,\"base\":%.3f,\"heights_dm\":[",base);
        for(int y=0;ok && y<100;y++)for(int x=0;ok && x<100;x++) {
            uint16_t h=0;rd(grid+((y*10u)*1000u+x*10u)*16u+6u,&h,2);
            ok=append(buffer,&n,"%s%d",(x||y)?",":"",(int)lround(base*10.)+h);
        }
        if(ok && append(buffer,&n,"]}\n"))send_line(buffer);
        free(buffer);
    }
    if(spectator) {
        uintptr_t areas=u32(0x27383e8u),map=u32(0x2738438u);
        char *buffer=(char *)malloc(MAX_LINE);size_t n=0;int ok=buffer!=NULL;
        if(ok)ok=append(buffer,&n,"{\"type\":\"map_debug\",\"stage\":%u,\"areas_head\":[",u32(u32(AI_BATTLE_PTR)+4));
        for(int i=0;ok&&i<80;i++)ok=append(buffer,&n,"%s%u",i?",":"",u32(areas+4*i));
        if(ok)ok=append(buffer,&n,"],\"map_head\":[");
        for(int i=0;ok&&i<32;i++)ok=append(buffer,&n,"%s%u",i?",":"",u32(map+4*i));
        if(ok)ok=append(buffer,&n,"],\"ford_sources\":[");
        uintptr_t bridges=u32(0x27383ecu),script=u32(0x2738200u)+0x298;
        uintptr_t tables[]={u32(bridges+0x498),u32(script)};
        unsigned int counts[]={u32(bridges+0x4a0),u32(script+8)},strides[]={24,20};
        for(int source=0;ok&&source<2;source++) {
            int valid=counts[source]<=100 && (!counts[source]||readable(tables[source],counts[source]*strides[source]));
            ok=append(buffer,&n,"%s{\"source\":\"%s\",\"count\":%u,\"readable\":%s,\"words\":[",source?",":"",source?"battle-script":"bridge-manager",counts[source],valid?"true":"false");
            for(unsigned int i=0;ok&&valid&&i<counts[source];i++) {
                ok=append(buffer,&n,"%s[",i?",":"");
                for(unsigned int j=0;ok&&j<strides[source]/4;j++)ok=append(buffer,&n,"%s%u",j?",":"",u32(tables[source]+i*strides[source]+j*4));
                if(ok)ok=append(buffer,&n,"]");
            }
            if(ok)ok=append(buffer,&n,"]}");
        }
        if(ok && append(buffer,&n,"]}\n"))send_line(buffer);
        free(buffer);
    }
    /* BATTLE_MAP_AREAS::allocate_link 0x638724 and add_link 0x6384d4
     * establish this separate retail x86 layout (not the x64 reference). */
    uintptr_t areas=u32(0x27383e8u),links=u32(areas+0xcu);unsigned int count=u32(areas+0x34u);
    if(count<=100 && (!count || readable(links,count*0x5cu))) {
        char *buffer=(char *)malloc(MAX_LINE);size_t n=0;int ok=buffer!=NULL,written=0;
        if(ok)ok=append(buffer,&n,"{\"type\":\"crossings\",\"links\":[");
        for(unsigned int i=0;ok && i<count;i++) {
            uintptr_t l=links+i*0x5cu;unsigned int kind=u32(l+4);
            float x1=f32(l+0xc),y1=f32(l+0x10),x2=f32(l+0x28),y2=f32(l+0x2c),width=f32(l+0x44);
            if(!isfinite(x1)||!isfinite(y1)||!isfinite(x2)||!isfinite(y2)||!isfinite(width)||fabsf(x1)>10000||fabsf(y1)>10000||fabsf(x2)>10000||fabsf(y2)>10000||width<0||width>2000)continue;
            ok=append(buffer,&n,"%s{\"kind\":%u,\"p1\":[%.3f,%.3f],\"p2\":[%.3f,%.3f],\"width\":%.3f,\"a1\":%u,\"a2\":%u}",written?",":"",kind,x1,y1,x2,y2,width,u32(u32(l+8)),u32(u32(l+0x24)));
            written++;
        }
        if(ok && append(buffer,&n,"]}\n"))send_line(buffer);
        free(buffer);
    }
}
int building_kind(uintptr_t pointer) {
    switch(u32(pointer)) {
        case 0x29c4060:case 0x29c42a0:return 0;
        case 0x29c44c0:return 1;
        case 0x29c4100:case 0x29c46e0:return 2;
        case 0x29c4600:return 3;
        case 0x29c4380:return 4;
        default:return -1;
    }
}
int collect_buildings(uintptr_t *out,int capacity) {
    uintptr_t manager=u32(0x2738440u);
    for(int i=0;i<0xd4;i++) {
        uintptr_t rec=manager+0x37c0+i*0x94;unsigned char used=0;
        /* +0x2c is not an inactivity flag: a live fort record has value3.
         * The retail iterator at0x6eafd3 includes nonzero values as well. */
        if(!rd(rec,&used,1)||!used)continue;
        uintptr_t holder=u32(rec+0x30),array=u32(holder+0x14);unsigned int count=u32(holder+0x1c);
        if(!count)continue;
        if(count>(unsigned int)capacity||!readable(array,count*4))return 0;
        for(unsigned int j=0;j<count;j++)out[j]=u32(array+4*j);
        return (int)count;
    }
    return 0;
}
int gate_state(uintptr_t b,unsigned int *hp,unsigned int *max_hp) {
    /* Constructor0x6df4ed initializes door strength at+0x2d8/+0x2dc/+0x2e0.
     * Update0x6dfa50 applies damage to current+0x2dc; at zero it sets+0x2c4.
     * Passability0x6dff8b tests that byte or opening fraction+0x2d0 >0.25.
     * Base+0x4c is the gatehouse, not the door. No virtual getter is invoked. */
    if(!readable(b,0x2e8))return -1;
    unsigned int current=u32(b+0x2dc),maximum=u32(b+0x2d8);
    if(maximum>0&&maximum<=1000000&&current<=maximum) { *hp=current;*max_hp=maximum; }
    unsigned char broken=2;if(!rd(b+0x2c4,&broken,1)||broken>1)return -1;
    float opening=f32(b+0x2d0);if(!isfinite(opening))return -1;
    return broken||opening>.25f;
}
static void emit_buildings(int initial) {
    uintptr_t objects[4096];int count=collect_buildings(objects,4096),written=0;
    char *buffer=(char *)malloc(MAX_LINE);size_t n=0;int ok=buffer!=NULL;
    if(ok)ok=append(buffer,&n,"{\"type\":\"%s\",\"items\":[",initial?"buildings":"building_status");
    for(int i=0;ok&&i<count;i++) {
        uintptr_t b=objects[i];int kind=building_kind(b);float x=f32(b+0x30),y=f32(b+0x38);
        if(kind<0||!readable(b,0x80)||!isfinite(x)||!isfinite(y)||fabsf(x)>2000||fabsf(y)>2000)continue;
        unsigned char flag=0;rd(b+0x58,&flag,1);unsigned int hp=u32(b+0x4c),max=u32(b+0x50),owner=u32(b+0x7c);
        int open=kind==4?gate_state(b,&hp,&max):-1;
        if(hp>1000000||max>1000000)continue;
        if(initial)ok=append(buffer,&n,"%s{\"id\":%d,\"kind\":%d,\"x\":%.3f,\"y\":%.3f,\"damage\":%u,\"max_hp\":%u,\"flag74\":%u}",written?",":"",i,kind,x,y,hp,max,flag);
        else ok=append(buffer,&n,"%s[%d,%u,%u,%u,%d,%d]",written?",":"",i,hp,max,flag,open,owner<8?(int)owner:-1);
        written++;
    }
    if(ok && append(buffer,&n,"]}\n"))send_line(buffer);
    free(buffer);
}
static void emit_building_debug(void) {
    if(!spectator)return;
    uintptr_t manager=u32(0x273835cu);
    char *buffer=(char *)malloc(MAX_LINE);size_t n=0;int ok=buffer!=NULL;
    if(ok)ok=append(buffer,&n,"{\"type\":\"building_debug\",\"plaza_words\":[");
    uintptr_t plaza=u32(manager+0x14);
    for(int i=0;ok&&i<32;i++)ok=append(buffer,&n,"%s%u",i?",":"",u32(plaza+i*4));
    if(ok)ok=append(buffer,&n,"],\"items\":[");
    int written=0;unsigned int total=0;
    for(int record=0;ok&&record<0xd4;record++) {
        uintptr_t rec=manager+0x37c0+record*0x94;unsigned char used=0;
        if(!rd(rec,&used,1)||!used)continue;
        uintptr_t holder=u32(rec+0x30),list=u32(holder+0x14);unsigned int count=u32(holder+0x1c);
        if(!count)continue;
        if(count>4096||!readable(list,count*4))break;
        total=count;
        for(unsigned int i=0;ok&&i<count&&i<512;i++) {
            uintptr_t b=u32(list+i*4);
            if(!readable(b,128))continue;
            ok=append(buffer,&n,"%s{\"id\":%u,\"vtable\":%u,\"kind\":%d,\"words\":[",written?",":"",i,u32(b),building_kind(b));
            for(int j=0;ok&&j<32;j++)ok=append(buffer,&n,"%s%u",j?",":"",u32(b+4*j));
            if(ok)ok=append(buffer,&n,"]}");
            written++;
        }
        break;
    }
    if(ok && append(buffer,&n,"],\"total\":%u,\"diagnostic_limit\":512}\n",total))send_line(buffer);
    free(buffer);
}
static void street_world_xy(float lx,float ly,float ox,float oy,unsigned int rot,float *wx,float *wy) {
    /* Exact transform from BATTLE_MAP_STREETS::show_battle_street_plan (0x654b80). */
    if(rot==1) { *wx=ly+ox;*wy=-lx+oy; }
    else if(rot==2) { *wx=-lx+ox;*wy=-ly+oy; }
    else if(rot==3) { *wx=-ly+ox;*wy=lx+oy; }
    else { *wx=lx+ox;*wy=ly+oy; }
}
static void emit_streets(void) {
    /* BATTLE_MAP_STREETS singleton at 0x2738400 (0x654b80): +0xf8 = instance count,
     * +0x80 + i*0x18 = { plan_ptr, float ox, float oy, uint32 rot, ... };
     * plan +0x08 = links array, +0x0c = link count, stride 0x18:
     *   +0x00 = float width, +0x08 = node_a*, +0x0c = node_b* (each {float lx, float ly}). */
    uintptr_t streets=u32(0x2738400u);
    if(!readable(streets,0x100))return;
    int inst_count=(int)u32(streets+0xf8);
    if(inst_count<=0||inst_count>16)return;
    char *buffer=malloc(MAX_LINE);size_t n=0;
    if(!buffer)return;
    int ok=append(buffer,&n,"{\"type\":\"streets\",\"instances\":[");
    int emitted=0;
    for(int i=0;ok&&i<inst_count;i++) {
        uintptr_t inst=streets+0x80+(uintptr_t)i*0x18;
        if(!readable(inst,0x18))continue;
        uintptr_t plan=u32(inst);
        if(!readable(plan,0x10))continue;
        float ox=f32(inst+4),oy=f32(inst+8);
        unsigned int rot=u32(inst+0xc);
        uintptr_t links=u32(plan+8);
        int lcount=(int)u32(plan+0xc);
        if(!isfinite(ox)||!isfinite(oy)||lcount<=0||lcount>1024||!readable(links,(size_t)lcount*0x18))continue;
        uintptr_t nodes[512];float nx[512],ny[512];int ncount=0;
        int la[1024],lb[1024];float lw[1024],ll[1024];int valid_links=0;
        for(int j=0;j<lcount;j++) {
            uintptr_t lk=links+(uintptr_t)j*0x18;
            uintptr_t na=u32(lk+8),nb=u32(lk+0xc);
            if(!readable(na,8)||!readable(nb,8))continue;
            float ax=f32(na),ay=f32(na+4),bx=f32(nb),by=f32(nb+4),w=f32(lk);
            if(!isfinite(ax)||!isfinite(ay)||!isfinite(bx)||!isfinite(by)||!isfinite(w))continue;
            int ia=-1,ib=-1;
            for(int k=0;k<ncount;k++) { if(nodes[k]==na)ia=k; if(nodes[k]==nb)ib=k; }
            if(ia<0) {
                if(ncount>=512)continue;
                ia=ncount++;nodes[ia]=na;street_world_xy(ax,ay,ox,oy,rot,&nx[ia],&ny[ia]);
            }
            if(ib<0) {
                if(ncount>=512)continue;
                ib=ncount++;nodes[ib]=nb;street_world_xy(bx,by,ox,oy,rot,&nx[ib],&ny[ib]);
            }
            if(ia==ib)continue;
            float dx=nx[ib]-nx[ia],dy=ny[ib]-ny[ia],len=sqrtf(dx*dx+dy*dy);
            if(!isfinite(len))continue;
            la[valid_links]=ia;lb[valid_links]=ib;lw[valid_links]=w>0?w:8.0f;ll[valid_links]=len;valid_links++;
        }
        if(!ncount||!valid_links)continue;
        ok=append(buffer,&n,"%s{\"nodes\":[",emitted?",":"");
        for(int k=0;ok&&k<ncount;k++)ok=append(buffer,&n,"%s[%.2f,%.2f]",k?",":"",nx[k],ny[k]);
        if(ok)ok=append(buffer,&n,"],\"links\":[");
        for(int j=0;ok&&j<valid_links;j++)ok=append(buffer,&n,"%s[%d,%d,%.2f,%.2f]",j?",":"",la[j],lb[j],lw[j],ll[j]);
        if(ok)ok=append(buffer,&n,"]}");
        emitted++;
    }
    if(ok&&emitted&&append(buffer,&n,"]}\n")) {
        send_line(buffer);
        note("streets emitted: %d plan instance(s)",emitted);
    }
    free(buffer);
}
static void emit_walls_raw(void) {
    /* BATTLE_MAP_WALLS singleton at 0x2738408 (0x6599c8/0x659ad0):
     *   +0x0c = platform pointer array (up to 400 entries), +0x64c = count.
     * Each BATTLE_MAP_WALL (0xc8 bytes): +0x04 = global platform id,
     *   +0x58 = PLATFORM_LINK* list head (next at +0x08), +0xa8..+0xb4 = x0,y0,x1,y1.
     * Each PLATFORM_LINK (0x48 bytes, 0x64d064/0x64e212/0x64ecdf):
     *   +0x00 = is_free (0=active), +0x08 = next*, +0x0c = from_gid, +0x10 = to_gid (-1=ground),
     *   +0x14/+0x18 = x,y, +0x1c/+0x20 = nx,ny, +0x24 = width (>0.5 direct wall-wall), +0x28 = dz.
     * Packed into the 64-bit layout expected by rome_ai.town_graph.decode_walls():
     *   platform raw (0x100 bytes): x0,y0,x1,y1 at 0xF0..0xFC;
     *   link raw (0x38 bytes): from@0x18, other@0x1C, x@0x20, y@0x24, nx@0x28, ny@0x2C, width@0x30, dz@0x34. */
    uintptr_t walls=u32(0x2738408u);
    uint32_t gplats=u32(0x11a83bcu);
    if(!readable(walls,0x650)) { note("walls_raw skipped: walls=%08x unreadable global_plats=%u",(unsigned int)walls,gplats);return; }
    int raw_count=(int)u32(walls+0x64c);
    if(raw_count<=0||raw_count>400) { note("walls_raw skipped: walls=%08x raw_count=%d global_plats=%u",(unsigned int)walls,raw_count,gplats);return; }
    uintptr_t plats[400];int32_t gids[400];float segs[400][4];int nplat=0;
    for(int j=0;j<raw_count;j++) {
        uintptr_t p=u32(walls+0x0c+(uintptr_t)j*4);
        if(!readable(p,0xc8))continue;
        float x0=f32(p+0xa8),y0=f32(p+0xac),x1=f32(p+0xb0),y1=f32(p+0xb4);
        if(!isfinite(x0)||!isfinite(y0)||!isfinite(x1)||!isfinite(y1))continue;
        if(fabsf(x0)>2000||fabsf(y0)>2000||fabsf(x1)>2000||fabsf(y1)>2000)continue;
        plats[nplat]=p;gids[nplat]=(int32_t)u32(p+4);
        segs[nplat][0]=x0;segs[nplat][1]=y0;segs[nplat][2]=x1;segs[nplat][3]=y1;
        nplat++;
    }
    if(!nplat) { note("walls_raw skipped: walls=%08x raw_count=%d nplat=0 global_plats=%u",(unsigned int)walls,raw_count,gplats);return; }
    char *buffer=(char *)malloc(MAX_LINE);size_t n=0;
    if(!buffer)return;
    int ok=append(buffer,&n,"{\"type\":\"walls_raw\",\"platforms\":[");
    int total_links=0,downs=0,doors=0;
    for(int i=0;ok&&i<nplat;i++) {
        unsigned char praw[0x100];memset(praw,0,sizeof praw);
        memcpy(praw+0xf0,segs[i],16);
        ok=append(buffer,&n,"%s{\"i\":%d,\"raw\":\"",i?",":"",i);
        if(ok)ok=append_hex(buffer,&n,praw,sizeof praw);
        if(ok)ok=append(buffer,&n,"\",\"links\":[");
        int emitted_l=0,steps=0;
        uintptr_t lk=u32(plats[i]+0x58);
        while(ok&&lk&&steps<64&&readable(lk,0x48)) {
            steps++;
            if(u8(lk)==0) {
                int32_t to_gid=(int32_t)u32(lk+0x10);
                int32_t other=-2;
                if(to_gid==-1)other=-1;
                else {
                    for(int k=0;k<nplat;k++) { if(gids[k]==to_gid) { other=k;break; } }
                }
                float lx=f32(lk+0x14),ly=f32(lk+0x18),nx=f32(lk+0x1c),ny=f32(lk+0x20),w=f32(lk+0x24),dz=f32(lk+0x28);
                if(other>=-1&&isfinite(lx)&&isfinite(ly)&&fabsf(lx)<=2000&&fabsf(ly)<=2000&&isfinite(w)) {
                    unsigned char lraw[0x38];memset(lraw,0,sizeof lraw);
                    int32_t from_i=(int32_t)i;
                    memcpy(lraw+0x18,&from_i,4);memcpy(lraw+0x1c,&other,4);
                    memcpy(lraw+0x20,&lx,4);memcpy(lraw+0x24,&ly,4);
                    if(isfinite(nx))memcpy(lraw+0x28,&nx,4);
                    if(isfinite(ny))memcpy(lraw+0x2c,&ny,4);
                    memcpy(lraw+0x30,&w,4);
                    if(isfinite(dz))memcpy(lraw+0x34,&dz,4);
                    ok=append(buffer,&n,"%s{\"raw\":\"",emitted_l?",":"");
                    if(ok)ok=append_hex(buffer,&n,lraw,sizeof lraw);
                    if(ok)ok=append(buffer,&n,"\"}");
                    emitted_l++;total_links++;
                    if(other==-1)downs++;
                    else if(fabsf(w)>0.5f)doors++;
                }
            }
            lk=u32(lk+8);
        }
        if(ok)ok=append(buffer,&n,"]}");
    }
    if(ok&&append(buffer,&n,"]}\n")) {
        send_line(buffer);
        note("walls_raw emitted: %d platforms, %d links (%d downs, %d doors)",nplat,total_links,downs,doors);
    }
    free(buffer);
}
static int legacy_custom_metadata(uintptr_t battle) {
    /* The actual source mode used by withdrawal policy0x604e08 is0 campaign,
     * 1 historical,2 custom. Do not apply custom-file checks to a campaign. */
    if(u32(battle+0x20)!=2)return 0;
    FILE *file=fopen("EB\\custom\\previous battle.cbt","rb");if(!file)return 0;
    unsigned char header[67];size_t count=fread(header,1,sizeof header,file);fclose(file);
    if(count!=sizeof header)return 0;
    uint32_t version;memcpy(&version,header,4);
    return version==3 && !header[61]&&!header[62]&&!header[63]&&!header[64]&&!header[66];
}
static void begin_battle(uintptr_t battle) {
    char line[768];event_battle++;
    if(control_enabled&&!probe_only&&legacy_custom_metadata(battle)) {
        release_control();ai_side=-1;
        send_line("{\"type\":\"bridge_fault\",\"reason\":\"legacy saved-custom metadata is unsupported for AI control; native AI retained, save a new copy through the custom-battle UI\"}\n");
        note("legacy saved custom refused; native AI retained");return;
    }
    if(!detect_sides() || (spectator && (u32(battle+AI_SIDE_COUNT)!=2 || human_side<0 || ai_side<0))) {
        ai_side=-1;
        if(!probe_only) { note("ambiguous sides; original AI retained");return; }
        note("probe: ambiguous controllers; units=%d",nunits);
    }
    int type=(int)u32(battle+8);int human_defender=(int)u32(battle+AI_SIDE_BASE+human_side*AI_SIDE_STRIDE)&1;
    uintptr_t map=u32(0x2738438u);float hx=f32(map+0x14),hy=f32(map+0x18);
    char bounds[96]="null";
    char plaza_json[128]="null";
    if(isfinite(hx)&&isfinite(hy)&&hx>0&&hy>0&&hx<=1000&&hy<=1000)snprintf(bounds,sizeof bounds,"[%.3f,%.3f]",hx,hy);
    if(type==3||type==4) {
        uintptr_t residence=u32(u32(0x2738440u)+0x14),location=u32(residence+0x60);
        float px=f32(location+0x28),py=f32(location+0x2c),a=f32(location+0x48),b=f32(location+0x4c);
        if(isfinite(px)&&isfinite(py)&&isfinite(a)&&isfinite(b)&&fabsf(px)<1000&&fabsf(py)<1000&&a>0&&a<1000&&b>0&&b<1000)
            snprintf(plaza_json,sizeof plaza_json,"[%.3f,%.3f,%.3f]",px,py,2*fminf(a,b));
    }
    snprintf(line,sizeof line,"{\"type\":\"battle_start\",\"spectator\":%s,\"human_alliance\":%d,\"side_defenders\":[%u,%u],\"ai_alliance\":%d,\"player_is_attacker\":%s,\"battle_type\":%d,\"map\":{\"width\":2000,\"height\":2000,\"playable\":%s,\"plaza\":%s,\"settlement\":%s,\"notes\":\"Alexander: terrain, area links, native building positions and street graph follow.\"}}\n",spectator?"true":"false",human_side,u32(battle+AI_SIDE_BASE)&1,u32(battle+AI_SIDE_BASE+AI_SIDE_STRIDE)&1,ai_side,human_defender?"false":"true",type,bounds,plaza_json,(type==3||type==4)?"true":"false");
    send_line(line);emit_map();if(type==3||type==4) { emit_building_debug();emit_buildings(1);emit_streets();emit_walls_raw(); }
    if(campaign_fight_battles)end_battle_prompt_invoked=0;
    InterlockedExchange(&in_battle,1);last_logged_stage=99;note("battle %u, AI side %d, mode %s, stage=%u",event_battle,ai_side,probe_only?"probe":"control",u32(battle+4));
}
static void after_tick(void *self) {
    if(InterlockedCompareExchange(&ending_battle,0,0))return;
    uintptr_t battle=u32(AI_BATTLE_PTR);uint64_t now=GetTickCount64();InterlockedExchange64(&last_tick,(LONG64)now);
    static unsigned int diagnostic_stage=0xffffffffu;
    unsigned int observed_stage=u32(battle+4);
    if(observed_stage!=diagnostic_stage) {
        note("tick self=%p battle=%08x stage=%u sides=%u",self,(unsigned int)battle,observed_stage,u32(battle+AI_SIDE_COUNT));
        diagnostic_stage=observed_stage;
    }
    if((uintptr_t)self!=battle || battle!=AI_BATTLE_OBJECT || !readable(battle,AI_SIDE_BASE+8*AI_SIDE_STRIDE))return;
    unsigned int stage=u32(battle+4);
    if(stage<3||stage>5) {
        /* A campaign session fights many battles: each gets its own native
         * continue and end-of-deployment press. */
        if(stage>5&&campaign_fight_battles) { delay_continue_invoked=0;end_deployment_invoked=0; }
        if(InterlockedCompareExchange(&in_battle,0,0)) { release_control();send_line("{\"type\":\"battle_end\"}\n");InterlockedExchange(&in_battle,0);clear_queue(&incoming);nunits=0; }
        previous_stage=stage;previous_game_time=0;
        return;
    }
    if(now-last_state<500)return;
    last_state=now;
    float game_time=f32(battle+0x5c);
    int entered_combat=stage==5 && previous_stage!=5;
    if(InterlockedCompareExchange(&in_battle,0,0) && (stage<previous_stage || (isfinite(game_time)&&game_time<previous_game_time))) {
        /* The loader can reuse pointers/IDs without ticking between battles.
         * Forget stale ownership; never restore a freed prior battle's units. */
        send_line("{\"type\":\"battle_end\"}\n");InterlockedExchange(&in_battle,0);
        nunits=0;wanted_sides=0;clear_queue(&incoming);
    }
    previous_stage=stage;if(isfinite(game_time))previous_game_time=game_time;
    if(!enumerate(battle)) { release_control();return; }
    if(InterlockedExchange(&release_pending,0))release_control();
    if(!InterlockedCompareExchange(&connected,0,0))return;
    if(InterlockedExchange(&resync_pending,0)) {
        release_control();InterlockedExchange(&in_battle,0);clear_queue(&incoming);
    }
    if(!InterlockedCompareExchange(&in_battle,0,0))begin_battle(battle);
    if(ai_side<0 && !probe_only)return;
    if(entered_combat)emit_map();
    if(InterlockedExchange(&paused,0))send_line("{\"type\":\"resume\"}\n");
    if(!emit_state(battle)) { clear_queue(&incoming);return; }
    if((u32(battle+8)==3||u32(battle+8)==4) && (now/500)%4==0)emit_buildings(0);
    char *command;
    while((command=pop(&incoming))!=NULL) { apply_order(command);free(command); }
    take_control();
}
void __attribute__((fastcall,force_align_arg_pointer)) hooked_tick(void *self,void *unused,unsigned char flag) {
    (void)unused;original_tick(self,flag);
    { static ULONGLONG window_start;static unsigned int ticks;ULONGLONG now=GetTickCount64();ticks++;
      if(!window_start)window_start=now;
      if(now-window_start>=10000) { uintptr_t b=u32(AI_BATTLE_PTR);float t=b==AI_BATTLE_OBJECT?f32(b+0x5c):NAN;
          note("battle ticks %.1f per s over %.1f s; battle time %.1f",ticks*1000.0/(double)(now-window_start),(now-window_start)/1000.0,isfinite(t)?t:-1.0);
          ticks=0;window_start=now; } }
    /* The legacy game guarantees only four-byte caller alignment. GCC's local
     * aligned(16) alone assumes an already aligned incoming stack and crashed
     * on the first real battle tick. Align the address explicitly as well. */
    unsigned char scratch[512+15];
    void *floating_state=(void *)(((uintptr_t)scratch+15u)&~(uintptr_t)15u);
    __asm__ __volatile__("fxsave (%0)"::"r"(floating_state):"memory");
    after_tick(self);
    __asm__ __volatile__("fxrstor (%0)"::"r"(floating_state):"memory");
}
int __attribute__((fastcall,force_align_arg_pointer)) hooked_battle_end(void *self,void *unused,int reason) {
    (void)unused;
    if((uintptr_t)self!=AI_BATTLE_OBJECT || InterlockedCompareExchange(&ending_battle,0,0))return original_battle_end(self,reason);
    InterlockedExchange(&ending_battle,1);
    unsigned char scratch[512+15];void *floating_state=(void *)(((uintptr_t)scratch+15u)&~(uintptr_t)15u);
    __asm__ __volatile__("fxsave (%0)"::"r"(floating_state):"memory");
    release_control();clear_queue(&incoming);
    char *buffer=(char *)malloc(MAX_LINE);size_t n=0;int ok=buffer!=NULL,written=0;
    if(ok)ok=append(buffer,&n,"{\"type\":\"control_restored\",\"event_battle\":%u,\"source\":\"before-native-battle-end\",\"units\":[",event_battle);
    for(int i=0;ok&&i<nunits;i++)if(units[i].seen==scan_generation&&live(&units[i])) {
        ok=append(buffer,&n,"%s{\"id\":%d,\"side\":%d,\"controller\":%u}",written?",":"",units[i].id,units[i].side,u32(units[i].pointer+AI_UNIT_CONTROLLER));written++;
    }
    if(ok&&append(buffer,&n,"]}\n"))send_line(buffer);
    free(buffer);send_line("{\"type\":\"battle_end\"}\n");InterlockedExchange(&in_battle,0);
    note("controllers restored before native battle end; units=%d reason=%d",written,reason);
    __asm__ __volatile__("fxrstor (%0)"::"r"(floating_state):"memory");
    int result=original_battle_end(self,reason);
    __asm__ __volatile__("fxsave (%0)"::"r"(floating_state):"memory");
    clear_queue(&incoming);nunits=0;wanted_sides=0;previous_stage=0;previous_game_time=0;
    if(campaign_fight_battles) { delay_continue_invoked=0;end_deployment_invoked=0;end_battle_prompt_invoked=0; }
    InterlockedExchange(&ending_battle,0);
    __asm__ __volatile__("fxrstor (%0)"::"r"(floating_state):"memory");
    return result;
}
int install_battle_end_hook(uintptr_t entry) {
    /* Seven bytes of five complete non-relative retail instructions: four pushes
     * and sub esp,0x2c. The generated whole-image and entry anchors also match. */
    const unsigned char displaced[7]={0x57,0x56,0x55,0x53,0x83,0xec,0x2c};
    if(memcmp((void *)entry,displaced,7))return 0;
    unsigned char *trampoline=(unsigned char *)VirtualAlloc(NULL,12,MEM_COMMIT|MEM_RESERVE,PAGE_READWRITE);
    if(!trampoline)return 0;
    memcpy(trampoline,displaced,7);trampoline[7]=0xe9;
    uint32_t back=(uint32_t)(entry+7)-(uint32_t)(uintptr_t)(trampoline+12);memcpy(trampoline+8,&back,4);
    DWORD protection;
    if(!VirtualProtect(trampoline,12,PAGE_EXECUTE_READ,&protection)) { VirtualFree(trampoline,0,MEM_RELEASE);return 0; }
    FlushInstructionCache(GetCurrentProcess(),trampoline,12);
    unsigned char patch[7]={0xe9,0,0,0,0,0x90,0x90};uint32_t jump=(uint32_t)(uintptr_t)&hooked_battle_end-(entry+5);memcpy(patch+1,&jump,4);
    if(!VirtualProtect((void *)entry,7,PAGE_EXECUTE_READWRITE,&protection)) { VirtualFree(trampoline,0,MEM_RELEASE);return 0; }
    original_battle_end=(battle_end_fn)trampoline;memcpy((void *)entry,patch,7);FlushInstructionCache(GetCurrentProcess(),(void *)entry,7);
    VirtualProtect((void *)entry,7,protection,&protection);return 1;
}
