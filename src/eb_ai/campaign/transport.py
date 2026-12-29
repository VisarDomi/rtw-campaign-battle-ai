"""Owned fleet transport offers and observed native endpoints, private campaigns."""
import asyncio
import json
import hashlib
import struct
from eb_ai.campaign.anomaly import UnexplainedStop,stop_cause,foreign_beside,mover_evidence
from eb_ai.storage.receipt import atomic_json


def roster(army):
    return hashlib.sha256(struct.pack('<'+'I'*len(army['units']),*[u['identity'] for u in army['units']])).hexdigest()


def census(armies):
    result={}
    for army in armies:
        for unit in army['units']:
            if unit['identity'] in result:raise RuntimeError('Owned troop inventory contains a duplicate unit')
            result[unit['identity']]=unit['campaign_soldiers']
    return result


def offer_actions(packet,armies,characters,offer):
    by_army={a['identity']:a for a in armies}
    for fleet in packet['fleets']:
        if fleet['cargo_identity']:
            cargo=by_army.get(fleet['cargo_identity'])
            if not cargo or cargo.get('transport_fleet_identity')!=fleet['fleet_identity']:
                raise RuntimeError('Owned transport and troop observations disagree')
            for point in fleet['landing_options']:
                offer('disembark','Land army '+str(cargo['id'])+' at '+str((point['x'],point['y'])),
                    {'identity':fleet['identity'],'fleet_army_identity':fleet['fleet_identity'],
                     'cargo_identity':cargo['identity'],'fleet_character_id':fleet['character'],'roster_sha256':roster(cargo),**point},
                    army=cargo['id'],fleet_character_id=fleet['character'],scope='Ordinary native landing; exact troop conservation is checked.')
        else:
            for actor in characters:
                army=by_army.get(actor.get('army_identity'))
                if actor['kind'] not in (4,5) or not army or not army['units'] or army.get('transport_fleet_identity') or actor['movement']<=0 or actor.get('moving') or actor.get('route_points') or actor.get('queued_route_segments'):continue
                if max(abs(actor['x']-fleet['x']),abs(actor['y']-fleet['y']))>8:continue
                offer('embark','Board army '+str(army['id'])+' on fleet '+str(fleet['character']),
                    {'identity':actor['identity'],'army_identity':army['identity'],
                     'fleet_identity':fleet['identity'],'fleet_army_identity':fleet['fleet_identity'],
                     'fleet_character_id':fleet['character'],'roster_sha256':roster(army)},army=army['id'],fleet_character_id=fleet['character'],
                    scope='Native same-season boarding; an unavailable path is refused before invocation.')


async def execute(controller,context,action):
    client=controller.client
    char_fn=getattr(controller,'char_read',None)
    read_chars=(lambda:char_fn(context)) if char_fn else (lambda:controller.rpc(context,'characters'))
    char_pkt,armies_pkt=await asyncio.gather(read_chars(),controller.rpc(context,'armies'))
    actors=char_pkt['characters']
    before=armies_pkt['armies'];counts=census(before)
    actor=next((a for a in actors if a['identity']==action['identity']),None)
    army=next((a for a in before if a['identity']==action.get('army_identity',action.get('cargo_identity'))),None)
    if not actor or not army or roster(army)!=action['roster_sha256']:
        return {'ok':False,'invoked':False,'reason':'Exact transport actor or troop roster changed; replan'}
    target=next((a for a in actors if a['identity']==action.get('fleet_identity')),None)
    if action['kind']=='embark' and not target:return {'ok':False,'invoked':False,'reason':'Owned target fleet disappeared; replan'}
    # The bridge's native friendly-fleet order factories work on the actor/fleet pointers directly; selecting
    # the character is unnecessary and can open the exchange_scroll panel when two own stacks share a tile
    # (2026-12-17 ds-none-5r-v10: Captain Tabnit selected beside another stack; exchange_scroll held the map
    # and the accepted embark never moved).
    arguments={k:v for k,v in action.items() if k not in ('kind','fleet_identity','fleet_character_id')}
    if target:arguments.update(fleet_identity=target['identity'],fleet_character=target['id'])
    reply=await client.request(context,action['kind']+'_army',character=actor['id'],**arguments,require_ok=False)
    if not reply.get('ok'):
        if reply.get('invoked'):raise RuntimeError('Transport effect is uncertain; no further orders')
        return reply
    last={};exchange_closed=False
    try:
        stamp=None;unchanged=0
        async with asyncio.timeout(90):
            while True:
                if client.failure:raise client.failure
                packet,armies_pkt,actors_pkt,ui=await asyncio.gather(
                    controller.rpc(context,'transport_inventory'),
                    controller.rpc(context,'armies'),
                    read_chars(),
                    controller.rpc(context,'ui_state'))
                current=armies_pkt['armies']
                # Accepted but not carried out: the army stops short of the fleet and nothing changes (2026-12-16,
                # cheap-natural-20r-v1-x8 turn 177: a Ptolemaic embark waited 90 s with the fleet's cargo empty). After ~4 s
                # with the actor, the fleet and the owned armies unchanged on a ready map, stop waiting; nothing is resent.
                actors_now=actors_pkt['characters']
                mover=next((c for c in actors_now if c['identity']==action['identity']),None)
                last={'mover':mover_evidence(mover),'ui_end_turn_ready':ui.get('end_turn_ready'),'fleets':packet.get('fleets'),
                      'roots':[r.get('name') for r in ui.get('roots',[])]}
                if any(r.get('name')=='exchange_scroll' for r in ui.get('roots',[])) and getattr(client,'close_exchange_supported',False):
                    await client.request(context,'close_exchange_panel',require_ok=False)
                    exchange_closed=True;await asyncio.sleep(.1);continue
                state=(json.dumps(packet.get('fleets'),sort_keys=True),census(current),tuple((mover or {}).get(k) for k in ('x','y','movement','moving')))
                unchanged=unchanged+1 if state==stamp and ui.get('end_turn_ready') and not (mover or {}).get('moving') else 0;stamp=state
                if unchanged>=20:
                    if census(current)!=counts:raise RuntimeError('Transport changed owned unit identities or soldier counts')
                    fleet_at=next(((f['x'],f['y']) for f in packet.get('fleets',[]) if f.get('fleet_identity')==action.get('fleet_army_identity')),None)
                    here=((mover or {}).get('x'),(mover or {}).get('y'))
                    gap=max(abs(here[0]-fleet_at[0]),abs(here[1]-fleet_at[1])) if fleet_at and None not in here else None
                    # Stopped short of the fleet with nothing changing. A normal outcome only with a known cause (movement
                    # spent, or beside another faction's army or settlement). The first case (2026-12-16, turn 177: the
                    # army 7 tiles from its fleet with 80 movement) matched neither, so any such stop ends the run with
                    # its evidence for the root cause.
                    seen=(await controller.rpc(context,'nearby_targets'))['targets']
                    prepared=reply.get('prepared_action') or {}
                    # The engine opened the unit exchange panel for the approach (the armed army is already
                    # present on the fleet's land tile / has moved this turn): close keeps the roster; the
                    # approach order was consumed with no movement. Also, a prepared friendly-fleet order with
                    # no path and no cost (path_count 0, order_field 0) is a native no-op. Both are known
                    # replan outcomes, never an unexplained stop (v15i turn 18 faction 5: fleet 8 tiles away,
                    # accepted approach with path_count 0 / order_field 0 opened exchange_scroll and never moved).
                    if exchange_closed or (prepared.get('path_count')==0 and prepared.get('order_field')==0):
                        if census(current)!=counts:raise RuntimeError('Transport changed owned unit identities or soldier counts')
                        why=('The engine opened the unit exchange panel; closed it with no units moved'
                             if exchange_closed else
                             'The native friendly-fleet approach prepared no path (path_count 0, order_field 0) and did not move')
                        return {**reply,'ok':False,'invoked':True,'replan_required':True,'transport_endpoint_verified':False,
                            'owned_troop_census_conserved':True,'stopped_at':{'x':here[0],'y':here[1],'movement':(mover or {}).get('movement')},
                            'fleet_at':fleet_at,'tiles_to_fleet':gap,'exchange_panel_closed':exchange_closed,
                            'reason':why+'; no boarding this turn. Replan from current positions.'}
                    cause=stop_cause(mover,seen,context['faction'])
                    if cause is None:
                        raise UnexplainedStop('An accepted '+action['kind']+' did not happen and the army stands still',
                            {'order':action.get('description') or action.get('id'),'army':mover_evidence(mover,(actor['x'],actor['y'],actor.get('movement'))),
                             'fleet_at':fleet_at,'tiles_to_fleet':gap,'destination':(action.get('x'),action.get('y')),'reply':reply.get('reason'),'prepared_action':reply.get('prepared_action'),
                             'fleets':packet.get('fleets'),'contacts_within_4':foreign_beside(seen,here[0],here[1],context['faction'],reach=4) if None not in here else None})
                    return {**reply,'ok':False,'invoked':True,'replan_required':True,'transport_endpoint_verified':False,'owned_troop_census_conserved':True,
                        'stopped_at':{'x':here[0],'y':here[1],'movement':(mover or {}).get('movement')},'fleet_at':fleet_at,'tiles_to_fleet':gap,'stop_cause':cause,
                        'reason':'The army stopped '+(str(gap)+' tiles ' if gap is not None else '')+'short of the fleet '+
                            ('beside another faction (movement stops next to one)' if cause['cause']=='zone-of-control' else 'with its movement spent')+
                            '; no boarding this turn. Board next turn or bring the fleet closer.'}
                fleet=next((f for f in packet['fleets'] if f['fleet_identity']==action['fleet_army_identity']),None)
                if fleet:
                    if action['kind']=='embark':
                        carried=next((a for a in current if a['identity']==fleet['cargo_identity'] and a.get('transport_fleet_identity')==fleet['fleet_identity']),None)
                        complete=carried and {u['identity'] for u in fleet['cargo_units']}=={u['identity'] for u in army['units']}
                        if complete and {u['identity'] for u in carried['units']}!={u['identity'] for u in army['units']}:
                            raise RuntimeError('Transport unit identities or soldier counts disagree between owned inventories')
                    else:
                        landed=next((a for a in current if not a.get('transport_fleet_identity') and {u['identity'] for u in a['units']}=={u['identity'] for u in army['units']}),None)
                        complete=not fleet['cargo_identity'] and landed and any(c.get('army_identity')==landed['identity'] and (c['x'],c['y'])==(action['x'],action['y']) for c in actors_now)
                    if complete:
                        if census(current)!=counts:raise RuntimeError('Transport changed owned unit identities or soldier counts')
                        return {**reply,'transport_endpoint_verified':True,'owned_troop_census_conserved':True}
                await asyncio.sleep(.2)
    except TimeoutError:
        evidence={'kind':action['kind'],'order':action.get('description') or action.get('id'),'character':actor.get('id'),
                  'fleet_character_id':action.get('fleet_character_id'),'reply':reply,'last':last}
        atomic_json(controller.directory/('transport-wait-timeout-'+str(action.get('id','order'))[:40]+'.json'),evidence)
        raise UnexplainedStop('An accepted '+action['kind']+' did not complete within 90 s',evidence) from None
