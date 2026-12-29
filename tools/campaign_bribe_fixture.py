"""Quarantined Rome/German diplomat rendezvous using paid recruitment and travel.

Geometry is from the retained turn38 audit. No model receives privileged data;
the actual quote still requires native current perception of the foreign agent.
"""
import asyncio
from campaign_probe_memory import owned_memory


async def approach(client,controller,context,record_id,goal,state):
    long_refused=False
    for _ in range(16):
        actors=(await client.request(context,'characters'))['characters']
        actor=next((a for a in actors if a['named_record_identity']==record_id),None)
        if actor is None:raise RuntimeError('Rendezvous diplomat disappeared; no substitution or replay')
        if (actor['x'],actor['y'])==goal or actor['movement']<=0 or actor.get('moving') or actor.get('route_points') or actor.get('queued_route_segments'):return
        x=actor['x']+max(-32,min(32,goal[0]-actor['x']));y=actor['y']+max(-32,min(32,goal[1]-actor['y']))
        adjacent=sorted(actor['move_candidates'],key=lambda p:max(abs(p['x']-goal[0]),abs(p['y']-goal[1])))
        prior_positions={(s['from'][0],s['from'][1]) for s in state.get('travel',[]) if s.get('actor_record')==record_id and s.get('result',{}).get('invoked') and 'from' in s}
        adjacent=[(p['x'],p['y']) for p in adjacent if (p['x'],p['y']) not in prior_positions]
        long_destinations=[] if long_refused else [(x,y),(x-1,y),(x+1,y),(x,y-1),(x,y+1)]
        destinations=long_destinations+adjacent
        for target in destinations:
            if max(abs(target[0]-actor['x']),abs(target[1]-actor['y']))>32:continue
            if target==(actor['x'],actor['y']):continue
            moved=await controller.execute(context,{'kind':'move','identity':actor['identity'],'name':actor['name'],
                'from_x':actor['x'],'from_y':actor['y'],'movement':actor['movement'],'x':target[0],'y':target[1]})
            state.setdefault('travel',[]).append({'context':context,'actor_record':record_id,'from':[actor['x'],actor['y']],'destination':target,'result':moved})
            if moved.get('ok'):
                if not moved.get('reached_requested_destination'):return
                break
            if moved.get('invoked'):raise RuntimeError('Rendezvous movement effect is uncertain; no further orders')
            with owned_memory(client.record,context) as (read,u,campaign):
                actor_ptr=actor['identity'];game_map=u(0x2738314);width=u(game_map+0x2c)
                tile=u(game_map+0x48)+(target[1]*width+target[0])*0x34
                state['travel'][-1]['quarantined_diagnostic']={
                    'native_move_guard_a2':read(actor_ptr+0xa2,1)[0],
                    'actor_flags_a0_a1':list(read(actor_ptr+0xa0,2)),
                    'native_path_context_actor_matches':u(u(0x27381ec)+0x24)==actor_ptr,
                    'card_manager_character_matches':u(u(0x2738480)+0x17c)==actor_ptr,
                    'native_path_result_code':u(u(0x27381ec)+0x14),
                    'actor_vtable':u(actor_ptr),'actor_virtual54':u(u(actor_ptr)+0x54),
                    'destination_land':read(tile+0xa,1)[0],
                    'destination_passability_raw':read(tile+0x25,1)[0]}
            if target in long_destinations and target==long_destinations[-1]:long_refused=True
        else:
            # No effect is uncertain. Preserve the refusal and await a fresh
            # native season within the existing finite rendezvous budget.
            return


async def prepare(client,controller,context,state):
    if context['faction'] not in (6,11):return
    actors=(await client.request(context,'characters'))['characters']
    if context['faction']==6:
        if 'meeting_roman' not in state:
            with owned_memory(client.record,context) as (read,u,campaign):
                faction=u(campaign+0x1bc+4*6);view=u(faction+0x184);m=u(0x2738314);w=u(m+0x2c);tiles=u(m+0x48)
                candidates=[]
                for y in range(132,140):
                    for x in range(89,97):
                        tile=tiles+(y*w+x)*0x34;ground=u(tile+0x10)
                        concealed=ground in (7,8) and not read(tile+0x20,1)[0]&8
                        if (x,y) not in ((91,135),(93,135)) and read(u(view)+y*w+x,1)[0]>=2 and not u(tile) and ground not in (10,11,12) and not concealed and read(tile+0x25,1)[0]!=255:
                            candidates.append((x,y))
                pairs=sorted((max(abs(a[0]-92),abs(a[1]-135)),a,b) for a in candidates for b in candidates if a!=b and max(abs(a[0]-b[0]),abs(a[1]-b[1]))==1)
                if not pairs:raise RuntimeError('No actually visible adjacent open-land rendezvous; no concealment override')
                _,a,b=pairs[0];state['meeting_roman']=a;state['meeting_german']=b
        spy=next((a for a in actors if a['kind']==0 and a['name']=='Spvrivs'),None)
        if spy and spy['movement']>0 and not (spy.get('moving') or spy.get('route_points') or spy.get('queued_route_segments')):
            goal=(91,135) if context['turn']%2==0 else (93,135)
            if (spy['x'],spy['y'])!=goal:
                moved=await controller.execute(context,{'kind':'move','identity':spy['identity'],'name':spy['name'],
                    'from_x':spy['x'],'from_y':spy['y'],'movement':spy['movement'],'x':goal[0],'y':goal[1]})
                state.setdefault('native_counterintelligence_patrol',[]).append({'context':context,'before':spy,'result':moved})
                if moved.get('invoked') and not moved.get('ok'):raise RuntimeError('Native spy patrol effect is uncertain')
        if state.get('german_diplomat_record'):
            with owned_memory(client.record,context) as (read,u,campaign):
                record=state['german_diplomat_record'];target=u(record+0x16c);viewer=u(campaign+0x1bc+4*6)
                if target:
                    x,y=u(target+12),u(target+16);m=u(0x2738314);w=u(m+0x2c);h=u(m+0x30)
                    if x>=w or y>=h:raise RuntimeError('Private rendezvous target coordinates are unqualified')
                    tile=u(m+0x48)+(y*w+x)*0x34;view=u(viewer+0x184)
                    count=u(viewer+0x1c0);array=u(viewer+0x1b8)
                    if count>4096:raise RuntimeError('Private detection vector bounds differ')
                    nodes=[];node=u(tile)
                    while node and len(nodes)<16 and node not in [n['identity'] for n in nodes]:
                        nodes.append({'identity':node,'vtable':u(node),'character_getter':u(u(node)+0x28),
                            'words':[u(node+4*i) for i in range(10)]});node=u(node+4)
                    state.setdefault('quarantined_visibility',[]).append({'context':context,'target':target,'record':record,'x':x,'y':y,
                        'fog':read(u(view)+y*w+x,1)[0],'detected_membership':any(u(array+8*i+4)==target for i in range(count)),
                        'ground_type':u(tile+0x10),'concealment_disabled':bool(read(tile+0x20,1)[0]&8),'tile_nodes':nodes,
                        'character_place_proxy':u(target+0xd4),'native_target_kind':u(u(target+0x80))})
        if 'recruitment' not in state:
            if 'demobilization' not in state:
                state['demobilization']=[]
                armies=(await client.request(context,'armies'))['armies']
                naval={a['army_identity'] for a in actors if a['kind']==3 and a.get('army_identity')}
                # Native demobilization provides real upkeep savings. Large
                # city garrisons retain at least five cards; small garrisons,
                # forts, fleets and named bodyguards stay protected.
                for army in armies:
                    if army.get('fort_garrison') or army['identity'] in naval:continue
                    limit=max(0,len(army['units'])-5) if army.get('garrison_city_identity') else len(army['units'])
                    if not limit:continue
                    quote=await client.request(context,'disband_options',army_identity=army['identity'])
                    removed=0
                    for option in quote['options']:
                        if not option['enabled']:continue
                        if removed>=limit or len(state['demobilization'])>=28:break
                        result=await controller.execute(context,{'kind':'disband','army_identity':army['identity'],
                            'unit_identity':option['identity'],'unit_type':option['unit'],
                            'garrison_city_identity':army.get('garrison_city_identity'),'commander_identity':army.get('commander_identity')})
                        state['demobilization'].append({'option':option,'result':result})
                        if not result.get('ok'):raise RuntimeError('Native field demobilization refused; no further fixture orders')
                        removed+=1
            city=next(c for c in (await client.request(context,'cities'))['cities'] if c['name']=='Rome')
            quote=await controller.paid_catalog(context,city,'recruit')
            option=next((o for o in quote['options'] if o['enabled'] and o.get('unit')=='agent:diplomat'),None)
            if option is None:raise RuntimeError('Rome has no affordable native diplomat; fixture remains unexecuted')
            reply=await client.request(context,'queue_recruitment',city=city['id'],option=option['id'],
                cost=option['cost'],unit=option['unit'],soldiers=option['soldiers'])
            state['recruitment']={'context':context,'city':city,'quote':option,'reply':reply,
                'previous_records':[a['named_record_identity'] for a in actors if a['kind']==2]}
            return
        old=state['recruitment']
        if context['turn']<=old['context']['turn']:return
        actor=next((a for a in actors if a['kind']==2 and a['named_record_identity'] not in old['previous_records']),None)
        if actor:
            state['roman_diplomat_record']=actor['named_record_identity']
            await approach(client,controller,context,actor['named_record_identity'],tuple(state['meeting_roman']),state)
    else:
        actor=next((a for a in actors if a['kind']==2 and a['name'].startswith('Hludaz')),None)
        if actor is None:raise RuntimeError('Retained German rendezvous diplomat is absent; no hidden actor is created')
        state['german_diplomat_record']=actor['named_record_identity']
        if 'meeting_german' not in state:raise RuntimeError('The Roman-side open-ground fixture has not been bound')
        await approach(client,controller,context,actor['named_record_identity'],tuple(state['meeting_german']),state)
