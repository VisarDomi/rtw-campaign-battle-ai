"""Pure deterministic campaign plan compilation, validation, land-link and state helpers."""
from __future__ import annotations
import asyncio
import collections
import struct
from contextlib import asynccontextmanager
import hashlib
import json
from pathlib import Path
import re
import time

from eb_ai.campaign.general import CampaignGeneral,CampaignPlan,DEMOLITION_PER_CITY
from eb_ai.transport.model_choice import CAMPAIGN_MODEL,CAMPAIGN_EFFORT
from eb_ai.storage.receipt import atomic_json
from eb_ai.storage.session_store import read_document,store_for,LineSink
from eb_ai.campaign.terminal import CampaignTerminal,raise_if_terminal
from eb_ai.campaign.anomaly import UnexplainedStop,stop_cause,foreign_beside,mover_evidence
from eb_ai.campaign.characters import character_rows,remember_start,quality
from eb_ai.campaign.recruitment import adds
from eb_ai.campaign.map import river_set
from eb_ai.campaign.ledger import faction_budget,closing_record,economy_history

# A faction turn has the model's budget (model_choice.TURN_BOUNDS). No new decision starts with
# less than MIN_DECISION_SECONDS left; TIME_LIMIT_END_SECONDS is the extra hard room for the
# catalog and the native end of turn after the budget is used.
MIN_DECISION_SECONDS=20
TIME_LIMIT_END_SECONDS=180
DEMOLITION_REREAD_TURNS=4
# Wall bound for one fought campaign battle (no native time limit since 2026-12-14): at
# BATTLE_SECONDS the attacker is withdrawn as a last resort (normally its commander judges
# when the objective is out of reach and withdraws itself); a battle still
# running CONCEDE_SECONDS later faults (the native battle AI finishes it).
BATTLE_SECONDS=2700
CONCEDE_SECONDS=300
TAX_LEVELS=('low','normal','high','very_high') # the bridge's tax_options labels, by native level
SETTLE_FPS=60 # frame rate the fixed campaign waits were tuned at (settle())
FRAME=1/SETTLE_FPS # settle() for exactly one frame
QUIET_READS=4 # consecutive quiet reads before an encounter counts as finished
BATTLE_GONE_READS=30 # quiet map reads after an assault or autoresolve press before the battle counts as over without a scroll
CLOSING_NOTIFICATION_SECONDS=3 # an acknowledged popup is treated as gone this long while it animates closed
FINAL_CHOICES=('siege_maintain_button','loot_settlement_occupy_button') # choices after which no further battle scroll follows
GARRISON_IDLE_READS=36 # idle polls (one frame each) before a garrison move counts as having no effect
PANEL_FRAMES=4 # frames between opening a panel and reading its option list (see frames())


@asynccontextmanager
async def measured_phase(stream,name,**facts):
    wall=time.time();began=time.monotonic();outcome='completed'
    stream.write(json.dumps({'event':'started','phase':name,'wall':wall,**facts})+'\n');stream.flush()
    try:yield
    except BaseException:
        outcome='interrupted';raise
    finally:
        stream.write(json.dumps({'event':'finished','phase':name,'started_at':wall,'finished_at':time.time(),
                                 'seconds':time.monotonic()-began,'outcome':outcome,**facts})+'\n');stream.flush()


def unit_reference(definition):
    result={k:v for k,v in definition.items() if k in
        ('category','class','attributes','stat_cost','stat_pri','stat_pri_attr','stat_sec','stat_sec_attr','stat_pri_armour','stat_sec_armour','stat_mental','stat_health','mount','mount_effect','formation')}
    try:
        costs=[int(part.strip()) for part in definition.get('stat_cost','').split(',')]
        if len(costs)!=6 or any(value<0 for value in costs):raise ValueError('Unqualified base cost tuple')
    except (ValueError,AttributeError):result['base_costs']=None
    else:
        result['base_costs']=dict(zip(('recruit_turns','recruitment','upkeep','weapon_upgrade','armour_upgrade','custom_battle'),costs))
    return result


class RepeatedOrder(ValueError):
    """A plan resubmitted an order already attempted this turn; name it."""
    def __init__(self,key,command):
        self.key=key;self.command=command
        described=(command['action_id'] if command['kind']=='action' else
            json.dumps({k:v for k,v in command.items()},sort_keys=True,separators=(',',':')))
        super().__init__('An unchanged campaign order cannot be repeated: '+described+
            ' was already attempted this turn. Omit it; choose a different target or order if still needed')


def compact_catalogs(state):
    """Available catalog entries are already offered actions; keep only what is not available yet."""
    for city in state.get('cities',[]):
        for kind in ('recruit','build','retrain','repair'):
            catalog=city.pop(kind+'_catalog',None)
            waiting=[{'type':o['type'],'level':o['level'],'cost':o['cost']} if 'type' in o else o.get('unit') for o in catalog or [] if not o.get('enabled')]
            if waiting:city[kind+'_not_available_now']=waiting


def current_standing(standing,identities):
    """Standing orders re-keyed to this turn's list indices by native identity; orders whose army or
    settlement is gone are dropped (an order without identity keeps its key if that key still exists)."""
    by_identity={v:k for k,v in identities.items()}
    out={}
    for key,order in standing.items():
        identity=order.get('identity')
        if identity:
            now=by_identity.get(identity)
            if now:out[now]={**order,'id':int(now.split(':')[1])}
        elif key in identities:out[key]=order
    return out


# Concurrent bridge reads in flight at once: the bridge queues at most 64 campaign requests
# (MAX_QUEUE; a full queue answers campaign_api_unavailable) and answers 16 per dispatch, posting
# itself again while more are queued, so whatever is queued is answered in one frame. Two catalog
# groups (disband quotes, per-city options) can run at once, and replies share the bridge's 64-line
# outgoing queue (full: a release is requested), so 2 x 16 keeps a wide margin; a typical faction's
# per-army and per-city reads each fit in one wave (2026-12-15: at 12 they took 2-5 frames).
CONCURRENT_READS=16


async def bounded_gather(calls,limit=CONCURRENT_READS):
    """Run the read coroutines made by calls, at most limit at a time, results in order."""
    gate=asyncio.Semaphore(limit)
    async def run(call):
        async with gate:return await call()
    return await asyncio.gather(*(run(c) for c in calls))


# Orders that change no position or roster beyond what the plan-ahead exclusions cover.
def quiet_encounter(response,closing=None)->bool:
    """Nothing for the encounter loop to do: no choice, nothing pending, no popup (other than one already
    acknowledged and closing), no report or queued icon to open."""
    if response.get('choices') or response.get('pending') or response.get('map_ready') is False:return False
    if response.get('capture_pending'):return False # a capture's settlement-taken choice is still to come
    if (response.get('pending_test_report') or {}).get('can_open') or (response.get('queued_notification') or {}).get('can_open'):return False
    popup=response.get('test_notification')
    return not popup or ('notification',popup.get('identity'),popup.get('event_type')) in (closing or {})


def speculative_reads_valid(first)->bool:
    """Catalog reads made during the turn-start waits stand for the turn only if every read answered and
    every city was already manual: the readiness wait re-applies the manual policy, so a city read as
    automatic (or unknown) then would be read differently now."""
    if not first or any(part is not None and not isinstance(part,dict) for part in first):return False
    cities=first[0]
    if not cities or not isinstance(cities.get('cities'),list):return False
    return all(c.get('auto_construction') is False and c.get('auto_recruitment') is False for c in cities['cities'])


STATIC_ORDERS=('build','repair','recruit','retrain','tax','heir','demolish','disband','end_turn','planned_ahead','order_note','plan_refused')
def identities_of(action):
    """The native armies and characters an order commands or targets."""
    found=set()
    for key,value in action.items():
        if key.endswith('identity') and key not in ('city_identity',) and type(value) is int and value:found.add(value)
        elif key=='target' and isinstance(value,dict) and type(value.get('identity')) is int:found.add(value['identity'])
    return found


SIEGE_EQUIPMENT={0:'ram',1:'ladders',2:'siege tower',3:'sapping point'} # the engine's types (0x6f1ed8, 0x6f218c)
RAM_ONLY_WALLS=frozenset({'wooden_pallisade'}) # EB wall_level 0 has no walkable parapet; battle engine discards ladders/towers/sap (v19 f7-t4-2, f0-t7-6)
# Native EB 1.2 playable faction turn order (verified in campaign turn 0..296); used to prioritize background plan-ahead.
EB_TURN_ORDER=(0,9,17,3,4,16,6,5,8,7,10,11,12,2,14,15,1,13,18,19)
MAX_RECHECKS=2 # replacement plans per faction turn from rechecks
BUILD_QUEUE_LIMIT=6;RECRUIT_QUEUE_LIMIT=9 # the settlement panel's queue sizes (bridge native_city_options)


def manual_options(own,money):
    """Native options of an automated city as they are once automation is off: validation 0, affordable,
    room in the queue (the bridge's enabled rule, 14,311/14,311 builds and 5,896/5,896 recruits)."""
    def judged(options,queue,limit):
        return [{**o,'enabled':o.get('validation')==0 and o['cost']<=(money or 0) and queue<limit} for o in options]
    return {**own,'build_automatic':False,'recruit_automatic':False,
            'build':judged(own['build'],own['build_queue'],BUILD_QUEUE_LIMIT),
            'recruit':judged(own['recruit'],own['recruit_queue'],RECRUIT_QUEUE_LIMIT)}


async def choose_ahead(general,state):
    """A background plan gets the same one correction as a plan asked during the turn: the exact
    validation refusal goes back to the model (2026-12-14: one out-of-range march lost a whole plan)."""
    try:return await general.choose(state)
    except ValueError as error:
        return await general.choose({**state,'plan_validation_feedback':str(error)})


UNREACHABLE=('no native path','impassable terrain')
REFUSED_TRAVEL_TURNS=4


def refused_travel_targets(refusals,character):
    """Targets the game refused for this character from the tile it still stands on (2026-12-15: a captain
    re-sent the same refused march from the same tile the next turn)."""
    return [r['target'] for r in refusals if r.get('identity')==character.get('identity') and r.get('from')==[character.get('x'),character.get('y')]]


def travel_refusal(action,outcome,turn):
    """A character march the game refused for lack of a land path, as memory keeps it; None otherwise."""
    reason=str((outcome or {}).get('reason') or '')
    if action.get('kind')!='move' or 'from_x' not in action or (outcome or {}).get('invoked') or not any(u in reason for u in UNREACHABLE):return None
    return {'identity':action['identity'],'from':[action['from_x'],action['from_y']],'target':[action['x'],action['y']],'turn':turn}


def soldiers_of(state):
    return sum(u.get('campaign_soldiers',0) for a in state.get('armies',[]) for u in a.get('units',[]) if isinstance(u,dict))


def garrison_march_available(city):
    """A besieged settlement cannot sortie a garrison group move (the stock group move silently does nothing)."""
    return isinstance(city,dict) and not city.get('under_siege') and not city.get('siege_count')


LAND_LINK_RADIUS=24


def land_linked(cells,width,height,origin,goal,reach_cache=None,radius=LAND_LINK_RADIUS):
    """False only when charted terrain plainly separates two same-turn land targets (water/impassable),
    for example offering Enter Gader to an army across the sea 7 tiles away. Unexplored cells count
    passable; a direct charted land line is accepted without a search; a detour is searched within radius."""
    if cells is None or width is None or height is None:return True
    if origin==goal:return True
    if not (0<=goal[0]<width and 0<=goal[1]<height):return False
    from eb_ai.campaign.advisor import open_line,land_reach
    if open_line(cells,width,origin,goal):return True
    reach=None
    if reach_cache is not None:
        cache_key=(origin,radius)
        reach=reach_cache.get(cache_key)
        if reach is None:
            reach=land_reach(cells,width,height,origin,radius);reach_cache[cache_key]=reach
    else:reach=land_reach(cells,width,height,origin,radius)
    return goal[1]*width+goal[0] in reach


def ancillary_plan_errors(state,orders,reference):
    """Per-plan ancillary transfer conflicts: simulate inventory and capacity across the plan so
    the model's bulk transfer choices cannot spend an item twice or overfill a receiver (v15l: 52 of
    272 transfers refused; the model listed the same giver's item for several receivers at once)."""
    relevant=[(key,action) for key,action in orders if isinstance(action,dict) and action.get('kind')=='ancillary']
    if not relevant or not reference:return {}
    from eb_ai.campaign.ancillaries import MAX_ANCILLARIES,clashes,describe
    raw_of={describe(name,reference):name for name in reference}
    held={}
    for character in state.get('characters',[]) or []:
        if not isinstance(character,dict):continue
        items=[]
        for text in character.get('ancillaries') or []:
            if not isinstance(text,str):continue
            raw=raw_of.get(text)
            if raw is None:
                bare=text.split(' (',1)[0];raw=bare if bare in reference else text
            items.append(raw)
        held[character.get('id')]=items
    errors={}
    for key,action in relevant:
        giver,taker,raw=action.get('from'),action.get('to'),action.get('ancillary')
        if giver not in held or taker not in held or giver==taker:
            errors[key]='ancillary transfer needs one owned named giver and a different named receiver';continue
        if raw not in held[giver]:
            errors[key]='ancillary no longer held by the giver after earlier transfers in this plan';continue
        if len(held[taker])>=MAX_ANCILLARIES:errors[key]='receiver ancillary capacity full (8)';continue
        if raw in held[taker] or clashes(raw,held[taker],reference):
            errors[key]='ancillary duplicate or exclusion clash with the receiver';continue
        held[giver].remove(raw);held[taker].append(raw)
    return errors


def join_plan_errors(state,orders):
    """Per-plan join conflicts: simulate army sizes (cap 20), merged stacks and garrison entries across the plan
    so impossible second joins (reciprocal, >20 combined units, or already garrisoned) are dropped before any bridge
    call with visible feedback (v15q: 25 capacity + 19 commandership refusals across 22 rounds)."""
    relevant=[(key,action) for key,action in orders if isinstance(action,dict) and action.get('kind') in ('join','garrison','move')]
    if not any(a.get('kind')=='join' for _,a in relevant):return {}
    sizes={}
    for army in state.get('armies',[]) or []:
        if not isinstance(army,dict):continue
        cmd=(army.get('commander') or {}).get('name')
        units=army.get('units')
        if cmd and isinstance(units,list):sizes[cmd]=len(units)
    for c in state.get('characters',[]) or []:
        if isinstance(c,dict) and c.get('name') and c.get('leading_units'):
            sizes.setdefault(c['name'],int(c['leading_units']))
    # Resolve character identity -> current merged leader identity via union-find.
    parent={}
    leader_size={}
    garrisoned=set()
    merged_away={}
    for _,action in relevant:
        if action.get('kind')=='join':
            for id_key,name_key in (('identity','name'),('target_identity','target_name')):
                ident=action.get(id_key)
                if ident is not None and ident not in leader_size:
                    nm=action.get(name_key)
                    if nm in sizes:leader_size[ident]=sizes[nm]
    def root(ident):
        while parent.get(ident,ident)!=ident:ident=parent[ident]
        return ident
    errors={}
    for key,action in relevant:
        kind=action.get('kind')
        if kind in ('garrison','move'):
            ident=action.get('identity')
            if ident is not None and ident in merged_away:
                errors[key]='order skipped because '+str(action.get('name') or ident)+' was merged into '+str(merged_away[ident])+' by an earlier join in this plan; issue orders to the merged army next turn'
                continue
            if kind=='garrison' and ident is not None:garrisoned.add(root(ident))
            continue
        src,dst=action.get('identity'),action.get('target_identity')
        if src is None or dst is None:continue
        rsrc,rdst=root(src),root(dst)
        if rsrc in garrisoned or rdst in garrisoned:
            errors[key]='join skipped because one of the armies already entered a settlement earlier in this plan'
            continue
        if rsrc==rdst:
            errors[key]='join skipped because these two armies are already merged by an earlier join in this plan'
            continue
        s1,s2=leader_size.get(rsrc),leader_size.get(rdst)
        if s1 is not None and s2 is not None and s1+s2>20:
            errors[key]=f'join would exceed 20-unit army capacity ({s1}+{s2}={s1+s2}) after earlier merges in this plan'
            continue
        parent[rsrc]=rdst
        src_name=str(action.get('name') or '')
        dst_name=str(action.get('target_name') or '')
        if src_name.startswith('Captain '):
            merged_away[src]=dst_name or str(rdst)
        if s1 is not None and s2 is not None:leader_size[rdst]=s1+s2
    return errors


def compile_plan_orders(plan,actions,attempted,skipped=None):
    """skipped: a list to collect orders already attempted this turn instead of refusing the plan."""
    sequence=getattr(plan,'order_sequence',None)
    if sequence is None:
        sequence=[{'kind':'garrison_march',**m.model_dump()} for m in getattr(plan,'garrison_marches',[])]+[
            {'kind':'character_march',**m.model_dump()} for m in getattr(plan,'character_marches',[])]+[
            {'kind':'action','action_id':key} for key in plan.actions]
    orders=[];tax_cities=set();demolition_cities=set()
    for command in sequence:
        if command['kind']=='action':
            key=command['action_id'];action=actions[key]
        elif command['kind']=='garrison_march':
            action={**actions['march-city-'+str(command['city_id'])],
                'unit_mask':sum(1<<i for i in command['unit_indices']),'x':command['target_x'],
                'y':command['target_y'],'allow_empty_city':command['allow_empty_city']}
            key='march-'+hashlib.sha256(json.dumps(action,sort_keys=True).encode()).hexdigest()[:16]
        elif command['kind']=='character_march':
            action={**actions['march-character-'+str(command['character_id'])],
                'x':command['target_x'],'y':command['target_y'],'character_id':command['character_id']}
            key='travel-'+hashlib.sha256(json.dumps(action,sort_keys=True).encode()).hexdigest()[:16]
        else:raise ValueError('Unknown campaign order kind')
        if key in attempted:
            if skipped is None:raise RepeatedOrder(key,command)
            skipped.append(RepeatedOrder(key,command));continue
        if action['kind']=='tax':
            city=action['city_identity']
            if city in tax_cities:raise ValueError('Choose at most one tax level per settlement in a plan')
            tax_cities.add(city)
        if action['kind']=='demolish':
            city=action['city_identity']
            if city in demolition_cities:raise ValueError(DEMOLITION_PER_CITY)
            demolition_cities.add(city)
        orders.append((key,action))
    return orders


def drop_stale_transport_orders(orders):
    """Board/land offers are computed from the fleet's position at catalog time. If the plan moves that
    fleet character earlier, the offer is stale: drop the transport order with feedback instead of invoking
    a native approach from the old offer (2026-12-17 ds-none-2r-v7-conc4: Greek plan moved Admiral
    Nikandros to (146,91), then boarded army 1 on that fleet; bridge accepted the approach but the cargo
    never changed for 90 s and the turn timed out). Returns (kept, skipped)."""
    moved=set();kept=[];skipped=[]
    for key,action in orders:
        if action.get('kind')=='move' and action.get('character_id') is not None:
            moved.add(action['character_id'])
        if action.get('kind') in ('embark','disembark') and action.get('fleet_character_id') in moved:
            skipped.append((key,action));continue
        kept.append((key,action))
    return kept,skipped


def pending_agent_travel(before,after,ui):
    return bool(after and after.get('identity')==before.get('identity') and not after.get('moving',False) and
        (after.get('route_points',0)>0 or after.get('queued_route_segments',0)>0) and ui.get('end_turn_ready') and
        ((after.get('x'),after.get('y'))!=(before.get('x'),before.get('y')) or
         after.get('route_points',0)>before.get('route_points',0) or
         after.get('queued_route_segments',0)>before.get('queued_route_segments',0) or
         (isinstance(after.get('movement'),(int,float)) and isinstance(before.get('movement'),(int,float)) and after['movement']<before['movement'])))


def stopped_spy_approach(after,target,ui):
    # A stopped approach is not a mission result or a queued future order.
    # Native order_idle requires the bound actor's empty task stack AND no
    # entry in the movement queue. Missing/older evidence stays unknown.
    return bool(after and after.get('order_idle') is True and not after.get('moving') and
        not after.get('route_points') and not after.get('queued_route_segments') and
        ui.get('end_turn_ready') and max(abs(after['x']-target['x']),abs(after['y']-target['y']))>1)


