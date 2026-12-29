#!/usr/bin/env python3
"""Qualify stock fleet pathfinding and exact owned unit conservation privately."""
import argparse
import asyncio
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2] / 'src'))
from eb_ai.campaign.bootstrap import load_campaign
from eb_ai.campaign.client import CampaignClient
from eb_ai.campaign.controller import CampaignController
from eb_ai.campaign.validation import end_human_turn
from eb_ai.storage.receipt import atomic_json
from eb_ai.runtime.session import ROOT,start,stop


async def run(args):
    record=start(ROOT/'runtime/battle-ai/images/live-v1/RomeTW-ALX.exe',args.dll,seconds=600,
        control=False,port=7778,mode='sp',campaign_observe=True,campaign_factions='all-npc',
        autoresolve_all=True,test_human_turns=1,reject_player_family=True)
    case=Path(record['run']);binding=ROOT/'runtime/battle-ai/naval-probe-start.json';atomic_json(binding,record)
    result={'phase':'running','unit':record['unit'],'invocation':record['invocation'],'model_calls':0};auto=None
    print(json.dumps({'case':str(case),'binding':str(binding)}),flush=True)
    try:
        (case/'mutable/EB/saves/AI_naval.sav').write_bytes(args.seed.read_bytes())
        async with asyncio.timeout(480),CampaignClient(record,case/'campaign-transport') as client:
            auto=asyncio.create_task(client.autoresolve_unmanaged_battles())
            await load_campaign(client,binding,'AI_naval.sav',ROOT/'battle-ai/tools/start_campaign.py')
            while not client.campaign_state:await asyncio.sleep(.1)
            state=client.campaign_state
            await end_human_turn(client,human=state['faction'],turn=state['turn'],expected_count=1,limit=1,
                receipt_path=case/'blocked-player-end.json')
            controller=CampaignController(client,case/'probe-controller',turn_seconds=60)
            while True:
                context=await asyncio.wait_for(client.ready.get(),120)
                if not context.get('managed'):
                    if context.get('human_turn'):raise RuntimeError('No mobile fleet with a sea candidate in this fixture season')
                    continue
                await controller.await_interactive_map(context)
                actors=(await client.request(context,'characters'))['characters']
                actor=next((a for a in actors if a['kind']==3 and a['leading_units'] and a['movement']>32 and a['move_candidates']),None)
                if actor is None:
                    await controller.execute(context,{'kind':'end_turn'});continue
                target=actor['move_candidates'][0];result.update(context=context,actor=actor,target=target)
                before=(await client.request(context,'armies'))['armies']
                census=lambda armies:{u['identity']:u['campaign_soldiers'] for a in armies for u in a['units']}
                result['wrong_identity']=await client.request(context,'move_character',character=actor['id'],
                    identity=actor['identity']^4,x=target['x'],y=target['y'],require_ok=False)
                if result['wrong_identity'].get('invoked'):raise RuntimeError('Wrong fleet identity invoked movement')
                result['move']=await controller.execute(context,{'kind':'move','identity':actor['identity'],'name':actor['name'],
                    'from_x':actor['x'],'from_y':actor['y'],'x':target['x'],'y':target['y'],'movement':actor['movement']})
                after=(await client.request(context,'armies'))['armies']
                moved=next(a for a in result['move']['after_characters'] if a['identity']==actor['identity'])
                if not result['move'].get('ok') or not result['move'].get('reached_requested_destination'):
                    raise RuntimeError('Fleet did not reach the exact requested sea tile; no replay')
                if not moved['movement']<actor['movement']:raise RuntimeError('Native fleet movement points did not decrease')
                if census(before)!=census(after):raise RuntimeError('Owned unit identities/soldiers changed during empty sea travel')
                result.update(phase='native-fleet-path-qualified',unit_census_conserved=True,
                    units=len(census(after)),movement_after=moved['movement']);break
    except BaseException as error:
        result.update(phase='failed',error=type(error).__name__+': '+str(error))
    finally:
        if auto:auto.cancel();await asyncio.gather(auto,return_exceptions=True)
        atomic_json(case/'naval-probe.json',result)
        result['cleanup_confirmed']=stop(expected_unit=record['unit'],expected_invocation=record['invocation'])['cleanup_confirmed']
        atomic_json(case/'naval-probe.json',result)
    print(json.dumps({k:result.get(k) for k in ('phase','error','cleanup_confirmed')}),flush=True)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--seed',type=Path,required=True);parser.add_argument('--dll',type=Path,required=True)
    result=asyncio.run(run(parser.parse_args()))
    sys.exit(0 if result['phase']=='native-fleet-path-qualified' and result['cleanup_confirmed'] else 1)
