#!/usr/bin/env python3
"""Private probe: the stock family-tree heir order on a model-owned turn.

Loads the fresh Arche fixture in all-faction mode, hands Arche's turn 0 to the
harness, makes the best eligible family member (vigorous, then sharp, then
charismatic, then younger) the faction heir once, verifies it in the next
character inventory and stops the game without ending the turn. No model calls.
"""
import argparse
import asyncio
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2] / 'src'))
from eb_ai.campaign.advisor import doctrine_score
from eb_ai.campaign.bootstrap import load_campaign
from eb_ai.campaign.characters import quality
from eb_ai.campaign.client import CampaignClient
from eb_ai.campaign.controller import CampaignController
from eb_ai.storage.receipt import atomic_json
from eb_ai.runtime.session import ROOT,start,stop


async def run(args):
    record=start(ROOT/'runtime/battle-ai/images/live-v1/RomeTW-ALX.exe',args.dll,seconds=900,
        control=False,port=7778,mode='sp',campaign_observe=True,campaign_factions='all',
        autoresolve_all=True,test_human_turns=1,reject_player_family=True)
    case=Path(record['run']);binding=case/'heir-probe-session.json';atomic_json(binding,record)
    result={'phase':'running','unit':record['unit'],'invocation':record['invocation'],'model_calls':0,'turn_ends':0,'heir_requests':0}
    print(json.dumps({'case':str(case)}),flush=True)
    try:
        (case/'mutable/EB/saves/AI_heir.sav').write_bytes(args.seed.read_bytes())
        async with asyncio.timeout(780),CampaignClient(record,case/'campaign-transport') as client:
            await load_campaign(client,binding,'AI_heir.sav',ROOT/'battle-ai/tools/start_campaign.py')
            while not client.campaign_state:await asyncio.sleep(.1)
            state=dict(client.campaign_state)
            if not client.heir_supported:raise RuntimeError('Bridge build lacks the heir order')
            taken=await client.request(state,'take_human_turn',require_ok=False)
            if not taken.get('ok'):raise RuntimeError('Human turn was not handed to the harness: '+str(taken.get('reason')))
            context={'faction':state['faction'],'turn':state['turn'],'serial':state['serial']}
            controller=CampaignController(client,case/'probe-controller',turn_seconds=60)
            await controller.await_interactive_map(context)
            before=(await client.request(context,'characters'))['characters']
            rows=[{**c,**quality(c.get('traits') or {}),'faction_heir':c.get('faction_heir')} for c in before if c['kind']==5]
            result['before']=[{k:r.get(k) for k in ('id','name','faction_leader','faction_heir','heir_eligible','rating','age_estimate')} for r in rows]
            candidates=[r for r in rows if r.get('heir_eligible') and not r.get('faction_heir')]
            if not candidates:raise RuntimeError('No eligible heir candidate in the fixture')
            chosen=max(candidates,key=doctrine_score);result['chosen']=chosen['name'];result['heir_requests']=1
            result['order']=await controller.execute(context,{'kind':'heir','identity':chosen['identity'],
                'named_record_identity':chosen['named_record_identity'],'name':chosen['name']})
            after=(await client.request(context,'characters'))['characters']
            result['after']=[{k:c.get(k) for k in ('name','faction_leader','faction_heir','heir_eligible')} for c in after if c['kind']==5]
            heirs=[c['name'] for c in after if c.get('faction_heir')]
            if heirs!=[chosen['name']]:raise RuntimeError('Exactly the chosen heir was not observed: '+str(heirs))
            result['phase']='passed-scoped'
    except BaseException as error:
        result.update(phase='failed',error=type(error).__name__+': '+str(error))
    finally:
        atomic_json(case/'heir-probe.json',result)
        result['cleanup_confirmed']=stop(expected_unit=record['unit'],expected_invocation=record['invocation'])['cleanup_confirmed']
        atomic_json(case/'heir-probe.json',result)
        print(json.dumps({k:result.get(k) for k in ('phase','error','chosen','cleanup_confirmed')}),flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dll',type=Path,required=True)
    parser.add_argument('--seed',type=Path,required=True)
    asyncio.run(run(parser.parse_args()))


if __name__=='__main__':main()
