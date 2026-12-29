#!/usr/bin/env python3
"""Reproduce a besieger acquiring a city while its defender owns the turn."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[2] / 'src'))
from eb_ai.campaign.bootstrap import load_campaign
from eb_ai.campaign.client import CampaignClient
from eb_ai.campaign.controller import CampaignController
from eb_ai.campaign.policies import snapshot as policies,require_model_ownership
from eb_ai.campaign.validation import end_human_turn
from eb_ai.storage.receipt import atomic_json
from eb_ai.runtime.session import ROOT,start,stop
from campaign_probe_memory import owned_memory


def defaults(record,context):
    with owned_memory(record,context) as (read,u,campaign):
        values=[]
        for identifier in (0,4):
            faction=u(campaign+0x1bc+4*identifier);controller=u(faction+0xbc);manager=u(controller+0x34)
            if u(u(manager)+4)!=faction:raise RuntimeError('Native city manager owner binding differs')
            values.append({'faction':identifier,'player_flag':u(faction+0xb8),
                'recruit_default':read(manager+0x158,1)[0],'build_default':read(manager+0x159,1)[0]})
        return values


async def run(args):
    record=start(ROOT/'runtime/battle-ai/images/live-v1/RomeTW-ALX.exe',args.dll,seconds=900,
        control=False,port=7778,mode='sp',campaign_observe=True,campaign_factions='all-npc',
        autoresolve_all=True,test_human_turns=1,reject_player_family=True,prepared_runtime=args.prepared_runtime)
    case=Path(record['run']);binding=ROOT/'runtime/battle-ai/inactive-capture-probe-start.json';atomic_json(binding,record)
    result={'phase':'running','fixture_only':True,'natural_campaign_progress':False,'model_calls':0,
            'seed_sha256':hashlib.sha256(args.seed.read_bytes()).hexdigest()}
    receipt=case/'inactive-capture-probe.json';atomic_json(receipt,result)
    print(json.dumps({'case':str(case)}),flush=True);auto=None
    try:
        with (case/'mutable/EB/saves/AI_inactive_capture.sav').open('xb') as stream:stream.write(args.seed.read_bytes())
        async with asyncio.timeout(780),CampaignClient(record,case/'campaign-transport') as client:
            auto=asyncio.create_task(client.autoresolve_unmanaged_battles())
            await load_campaign(client,binding,'AI_inactive_capture.sav',ROOT/'battle-ai/tools/start_campaign.py')
            initial=client.campaign_state
            if initial['faction']!=0 or initial['turn']!=1:raise RuntimeError('Exact preserved Arche turn1 fixture required')
            result['initial_defaults']=defaults(record,initial)
            with owned_memory(record,initial) as (read,_,__):result['initial_policies']=policies(read)
            await end_human_turn(client,human=0,turn=1,expected_count=1,limit=1,receipt_path=case/'blocked-player-end.json')
            controller=CampaignController(client,case/'probe-controller',turn_seconds=120);completed=set();besieger=None;captured=False
            while True:
                context=await asyncio.wait_for(client.ready.get(),120)
                if context.get('human_turn'):
                    if context['turn']!=2 or not captured:raise RuntimeError('Native rotation returned before the inactive capture proof')
                    with owned_memory(record,context) as (read,_,__):final=policies(read)
                    require_model_ownership(final,0,completed)
                    original=next(f for f in result['initial_policies']['factions'] if f['faction']==0)
                    human=next(f for f in final['factions'] if f['faction']==0)
                    if human!=original or defaults(record,context)[0]!=result['initial_defaults'][0]:
                        raise RuntimeError('Model defaults correction changed original-human policy')
                    result.update(phase='passed-scoped',final_policies=final,human_policies_unchanged=True,completed_factions=sorted(completed));break
                if not context.get('managed'):raise RuntimeError('Expected one managed native faction boundary')
                await controller.settle_encounter(context,preserve_queued_siege=True);await controller.await_interactive_map(context)
                if context['faction']==4:
                    actors=(await client.request(context,'characters'))['characters'];targets=(await client.request(context,'nearby_targets'))['targets']
                    actor=next(a for a in actors if a['name'].startswith('Antigonos ') and a['leading_units'])
                    target=next(t for t in targets if t.get('kind')=='city' and t.get('name')=='Sparte')
                    result['siege']=await controller.execute(context,{'kind':'attack','identity':actor['identity'],'name':actor['name'],'target':target})
                    actors=(await client.request(context,'characters'))['characters'];besieger=next(a for a in actors if a['identity']==actor['identity'])
                    result['macedon_defaults_after_takeover']=defaults(record,context)[1]
                    if result['macedon_defaults_after_takeover']['recruit_default'] or result['macedon_defaults_after_takeover']['build_default']:
                        raise RuntimeError('Native model city defaults remain automated')
                if context['faction']==15:
                    if besieger is None:raise RuntimeError('The exact siege was not established')
                    actors=(await client.request(context,'characters'))['characters'];targets=(await client.request(context,'nearby_targets'))['targets']
                    actor=next(a for a in actors if a['name'].startswith('Areus ') and a['leading_units'])
                    target=next(t for t in targets if t['kind']=='army' and t['faction']==4 and (t['x'],t['y'])==(besieger['x'],besieger['y']))
                    result['sally']=await controller.execute(context,{'kind':'attack','identity':actor['identity'],'name':actor['name'],'target':target})
                    await controller.await_interactive_map(context)
                    with owned_memory(record,context) as (read,_,__):packet=policies(read)
                    macedon=next(f for f in packet['factions'] if f['faction']==4)
                    city=next((c for c in macedon['cities'] if c['name']=='Sparte'),None)
                    if not city:raise RuntimeError('The native battle did not reproduce the besieger acquisition; no outcome was forced')
                    if macedon['native_player_flag'] or city['auto_build_raw'] or city['auto_recruit_raw']:
                        raise RuntimeError('Inactive model owner acquired an automated city')
                    result.update(inactive_capture_policy=macedon,inactive_capture_defaults=defaults(record,context)[1]);captured=True
                    atomic_json(receipt,result)
                await controller.execute(context,{'kind':'end_turn'});completed.add(context['faction'])
    except BaseException as error:result.update(phase='failed',error=type(error).__name__+': '+str(error))
    finally:
        if auto:auto.cancel();await asyncio.gather(auto,return_exceptions=True)
        result['cleanup_confirmed']=stop(expected_unit=record['unit'],expected_invocation=record['invocation'])['cleanup_confirmed']
        atomic_json(receipt,result);print(json.dumps({k:result.get(k) for k in ('phase','error','cleanup_confirmed')}),flush=True)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--seed',type=Path,required=True)
    parser.add_argument('--dll',type=Path,required=True);parser.add_argument('--prepared-runtime',type=Path,required=True)
    result=asyncio.run(run(parser.parse_args()));sys.exit(0 if result['phase']=='passed-scoped' and result['cleanup_confirmed'] else 1)
