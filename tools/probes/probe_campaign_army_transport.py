#!/usr/bin/env python3
"""Qualify ordinary friendly-fleet boarding/landing with exact troop conservation."""
import argparse
import asyncio
import json
import hashlib
import struct
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2] / 'src'))
from eb_ai.campaign.bootstrap import load_campaign
from eb_ai.campaign.client import CampaignClient
from eb_ai.campaign.controller import CampaignController
from eb_ai.campaign.validation import end_human_turn
from eb_ai.storage.receipt import atomic_json
from eb_ai.runtime.session import ROOT,start,stop
from campaign_probe_memory import owned_memory


def shore_fixture(record,context,admiral,origin):
    """Read only currently visible empty foot-passable cells beside this fleet."""
    with owned_memory(record,context) as (read,u,campaign):
        faction=u(campaign+0x1bc+4*context['faction']);view=u(faction+0x184)
        game_map=u(0x2738314);width=u(game_map+0x2c);height=u(game_map+0x30);tiles=u(game_map+0x48)
        points=[]
        for y in range(max(0,admiral['y']-1),min(height,admiral['y']+2)):
            for x in range(max(0,admiral['x']-1),min(width,admiral['x']+2)):
                tile=tiles+(y*width+x)*0x34;visibility=read(u(view)+y*width+x,1)[0]
                ground=u(tile+0x10);passability=read(tile+0x25,1)[0]
                if visibility>=2 and not u(tile) and ground not in (10,11,12) and passability!=255:
                    points.append({'x':x,'y':y,'visibility_raw':visibility,'ground_type':ground,'foot_passability_raw':passability})
        return min(points,key=lambda p:max(abs(p['x']-origin['x']),abs(p['y']-origin['y'])),default=None)


def census(armies,transport):
    result={}
    for army in armies['armies']:
        for unit in army['units']:result[unit['identity']]=unit['campaign_soldiers']
    for fleet in transport['fleets']:
        for unit in fleet['cargo_units']:
            if unit['identity'] in result and result[unit['identity']]!=unit['soldiers']:raise RuntimeError('Cargo troop census disagrees with ordinary army inventory')
            result[unit['identity']]=unit['soldiers']
    return result


async def run(args):
    seed=args.seed.read_bytes()
    record=start(ROOT/'runtime/battle-ai/images/live-v1/RomeTW-ALX.exe',args.dll,seconds=1800,control=False,
        port=7778,mode='sp',campaign_observe=True,campaign_factions='all-npc',autoresolve_all=True,
        test_human_turns=3,reject_player_family=True)
    case=Path(record['run']);binding=ROOT/'runtime/battle-ai/army-transport-probe-start.json';atomic_json(binding,record)
    result={'phase':'running','unit':record['unit'],'invocation':record['invocation'],'model_calls':0,
        'fixture_only':True,'normal_game_modified':False};atomic_json(case/'army-transport-probe.json',result);auto=None
    print(json.dumps({'case':str(case),'binding':str(binding)}),flush=True)
    try:
        (case/'mutable/EB/saves/AI_transport.sav').write_bytes(seed)
        async with asyncio.timeout(1680),CampaignClient(record,case/'campaign-transport') as client:
            auto=asyncio.create_task(client.autoresolve_unmanaged_battles())
            await load_campaign(client,binding,'AI_transport.sav',ROOT/'battle-ai/tools/start_campaign.py')
            while not client.campaign_state:await asyncio.sleep(.1)
            initial=client.campaign_state;human=initial['faction'];turn=initial['turn']
            factions=json.loads((case/'campaign-start.json').read_text())['snapshot']['factions']
            controller=CampaignController(client,case/'probe-controller',turn_seconds=120,factions=factions)
            for season in range(3):
                await end_human_turn(client,human=human,turn=turn,expected_count=season+1,limit=3,receipt_path=case/'blocked-player-end.json')
                while True:
                    context=await asyncio.wait_for(client.ready.get(),180)
                    if context.get('human_turn'):turn=context['turn'];break
                    if not context.get('managed'):continue
                    event=next(e for e in reversed(client.events) if e['type']=='campaign_faction_start' and e['serial']==context['serial'] and e['faction']==context['faction'])
                    context={**event,**context}
                    await controller.settle_encounter(context);await controller.await_interactive_map(context)
                    actors=(await client.request(context,'characters'))['characters'];before=await client.request(context,'armies')
                    transport=await client.request(context,'transport_inventory')
                    fleets={f['identity']:f for f in transport['fleets'] if not f['cargo_identity']}
                    pairs=[(max(abs(a['x']-b['x']),abs(a['y']-b['y'])),a,b) for a in actors if a['kind'] in (4,5) and a['leading_units'] and a['movement']>0
                        for b in actors if b['kind']==3 and b['identity'] in fleets and max(abs(a['x']-b['x']),abs(a['y']-b['y']))<=8]
                    if pairs:
                        _,actor,admiral=min(pairs,key=lambda p:p[0]);army=next(a for a in before['armies'] if a['identity']==actor['army_identity'])
                        wanted={u['identity'] for u in army['units']};counts=census(before,transport)
                        await client.request(context,'select_character',character=actor['id']);await asyncio.sleep(.2)
                        digest=hashlib.sha256(struct.pack('<'+'I'*len(army['units']),*[u['identity'] for u in army['units']])).hexdigest()
                        if args.host_controller:
                            public,actions=await controller.catalog(context,[],'',set())
                            atomic_json(case/'transport-catalog-before.json',public)
                            action=next((a for a in actions.values() if a['kind']=='embark' and a['identity']==actor['identity'] and a['fleet_identity']==admiral['identity']),None)
                            if action is None:raise RuntimeError('The exact observed embarkation was not offered by the model host')
                            request=await controller.execute(context,action)
                        else:
                            request=await client.request(context,'embark_army',character=actor['id'],identity=actor['identity'],fleet_character=admiral['id'],fleet_identity=admiral['identity'],
                                army_identity=army['identity'],fleet_army_identity=admiral['army_identity'],roster_sha256=digest,require_ok=False)
                        result.update(context=context,actor=actor,admiral=admiral,embark=request,before=before,transport_before=transport)
                        atomic_json(case/'army-transport-probe.json',result)
                        if not request.get('ok'):
                            if request.get('invoked'):raise RuntimeError('Embarkation effect is uncertain; no replay')
                            result.setdefault('clean_refusals',[]).append(request)
                        else:
                            async with asyncio.timeout(90):
                                while True:
                                    current=await client.request(context,'transport_inventory')
                                    boarded=next((f for f in current['fleets'] if f['identity']==admiral['identity'] and {u['identity'] for u in f['cargo_units']}==wanted),None)
                                    if boarded:break
                                    await asyncio.sleep(.2)
                            after=await client.request(context,'armies')
                            if census(after,current)!=counts:raise RuntimeError('Boarding changed owned unit identities or soldier counts')
                            result.update(boarded=boarded,boarding_census_conserved=True,boarded_armies=after)
                            if after.get('transported_armies_included'):
                                observed=next((a for a in after['armies'] if a['identity']==boarded['cargo_identity']),None)
                                if not observed or observed.get('transport_fleet_identity')!=boarded['fleet_identity']:
                                    raise RuntimeError('Complete owned army observation did not bind the exact embarked cargo and fleet')
                            actors=(await client.request(context,'characters'))['characters'];admiral=next(a for a in actors if a['identity']==admiral['identity'])
                            shore=shore_fixture(record,context,admiral,actor)
                            if shore is None:raise RuntimeError('Boarding passed; no currently observed empty shore fixture is bound')
                            result['landing_fixture']=shore
                            await client.request(context,'select_character',character=admiral['id']);await asyncio.sleep(.2)
                            cargo=next(a for a in after['armies'] if a['identity']==boarded['cargo_identity'])
                            digest=hashlib.sha256(struct.pack('<'+'I'*len(cargo['units']),*[u['identity'] for u in cargo['units']])).hexdigest()
                            if args.host_controller:
                                public,actions=await controller.catalog(context,[],'',set())
                                atomic_json(case/'transport-catalog-boarded.json',public)
                                action=next((a for a in actions.values() if a['kind']=='disembark' and a['cargo_identity']==boarded['cargo_identity'] and (a['x'],a['y'])==(shore['x'],shore['y'])),None)
                                if action is None:raise RuntimeError('Exact independently observed landing was not offered by the model host')
                                result['landing']=await controller.execute(context,action)
                            else:
                                result['landing']=await client.request(context,'disembark_army',character=admiral['id'],identity=admiral['identity'],cargo_identity=boarded['cargo_identity'],
                                    fleet_army_identity=admiral['army_identity'],roster_sha256=digest,x=shore['x'],y=shore['y'],require_ok=False)
                            if not result['landing'].get('ok'):raise RuntimeError('Native landing refused; no replay')
                            async with asyncio.timeout(60):
                                while True:
                                    landed=await client.request(context,'transport_inventory');armies=await client.request(context,'armies')
                                    empty=next((f for f in landed['fleets'] if f['identity']==admiral['identity'] and not f['cargo_identity']),None)
                                    landed_army=next((a for a in armies['armies'] if {u['identity'] for u in a['units']}==wanted),None)
                                    if empty and landed_army:
                                        characters=(await client.request(context,'characters'))['characters']
                                        commander=next((a for a in characters if a['army_identity']==landed_army['identity'] and a['kind'] in (4,5)),None)
                                        if commander and (commander['x'],commander['y'])==(shore['x'],shore['y']):break
                                    if client.failure:raise client.failure
                                    await asyncio.sleep(.2)
                            if census(armies,landed)!=counts:raise RuntimeError('Landing changed the owned troop census')
                            with owned_memory(record,context) as (read,u,campaign):
                                fleet=admiral['army_identity'];cargo=boarded['cargo_identity']
                                if u(fleet+0xb4) or u(cargo+0xbc) or u(cargo+0x54)!=u(campaign+0x1bc+4*context['faction']):
                                    raise RuntimeError('Independent fleet/cargo detachment or ownership audit differs')
                            result.update(phase='native-army-transport-qualified',landing_census_conserved=True,
                                host_controller_qualified=args.host_controller,exact_requested_landing=True,
                                independent_detachment_verified=True,landed_commander=commander,landed_armies=armies);return result
                    atomic_json(case/'army-transport-probe.json',result)
                    await controller.execute(context,{'kind':'end_turn'})
            raise RuntimeError('No complete native boarding/landing pair within the three-season fixture budget')
    except BaseException as error:result.update(phase='failed',error=type(error).__name__+': '+str(error))
    finally:
        if auto:auto.cancel();await asyncio.gather(auto,return_exceptions=True)
        atomic_json(case/'army-transport-probe.json',result)
        result['cleanup_confirmed']=stop(expected_unit=record['unit'],expected_invocation=record['invocation'])['cleanup_confirmed']
        atomic_json(case/'army-transport-probe.json',result)
        print(json.dumps({k:result.get(k) for k in ('phase','error','cleanup_confirmed')}),flush=True)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--seed',type=Path,required=True);parser.add_argument('--dll',type=Path,required=True)
    parser.add_argument('--host-controller',action='store_true',help='Exercise exact offered actions through the real model host without calling a model')
    result=asyncio.run(run(parser.parse_args()));sys.exit(0 if result['phase']=='native-army-transport-qualified' and result['cleanup_confirmed'] else 1)
