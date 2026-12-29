#!/usr/bin/env python3
"""Reload one exact model-owned checkpoint and audit policies without turn ends."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[2] / 'src'))
from eb_ai.campaign.bootstrap import load_campaign
from eb_ai.campaign.checkpoint import saved_rounds
from eb_ai.campaign.client import CampaignClient
from eb_ai.campaign.policies import snapshot,require_model_ownership
from eb_ai.storage.receipt import atomic_json
from eb_ai.runtime.session import ROOT,start,stop
from campaign_probe_memory import owned_memory


async def run(args):
    origin=json.loads((args.source_run/'campaign-turn-qualification.json').read_text())
    if origin.get('cleanup_confirmed') is not True:raise RuntimeError('Source game cleanup must be known')
    rounds=saved_rounds(origin)
    if not rounds:raise RuntimeError('An exact committed source checkpoint is required')
    last=rounds[-1][1];checkpoint=last['checkpoint'];seed=Path(checkpoint['path']).read_bytes()
    if hashlib.sha256(seed).hexdigest()!=checkpoint['sha256']:raise RuntimeError('Source checkpoint hash differs')
    expected=last['audit']['controller_policies'];human=checkpoint['human_faction']
    require_model_ownership(expected,human,last['completed_factions'])
    record=start(ROOT/'runtime/battle-ai/images/live-v1/RomeTW-ALX.exe',args.dll,seconds=600,
        control=False,port=7778,mode='sp',campaign_observe=True,campaign_factions='all-npc',
        autoresolve_all=True,test_human_turns=1,reject_player_family=True)
    case=Path(record['run']);binding=ROOT/'runtime/battle-ai/policy-reload-probe-start.json';atomic_json(binding,record)
    result={'phase':'running','source_run':str(args.source_run),'checkpoint':checkpoint,'unit':record['unit'],
        'invocation':record['invocation'],'model_calls':0,'human_turn_ends':0,'expected':expected}
    atomic_json(case/'policy-reload-probe.json',result)
    print(json.dumps({'case':str(case),'binding':str(binding)}),flush=True)
    try:
        (case/'mutable/EB/saves/AI_policy_reload.sav').write_bytes(seed)
        async with asyncio.timeout(480),CampaignClient(record,case/'campaign-transport') as client:
            await load_campaign(client,binding,'AI_policy_reload.sav',ROOT/'battle-ai/tools/start_campaign.py')
            while not client.campaign_state:
                if client.failure:raise client.failure
                await asyncio.sleep(.1)
            context=client.campaign_state
            if (context['faction'],context['turn'],context['test_human_ends'])!=(human,checkpoint['turn'],0):
                raise RuntimeError('Reload changed the exact human/turn or consumed a player turn')
            with owned_memory(record,context) as (read,_,_):actual=snapshot(read)
            result['actual']=actual
            require_model_ownership(actual,human,last['completed_factions'])
            if actual!=expected:raise RuntimeError('Reload changed the exact observed controller/city policies')
            result.update(phase='policy-reload-qualified',exact_policy_parity=True)
    except BaseException as error:result.update(phase='failed',error=type(error).__name__+': '+str(error))
    finally:
        atomic_json(case/'policy-reload-probe.json',result)
        result['cleanup_confirmed']=stop(expected_unit=record['unit'],expected_invocation=record['invocation'])['cleanup_confirmed']
        atomic_json(case/'policy-reload-probe.json',result)
        print(json.dumps({k:result.get(k) for k in ('phase','error','cleanup_confirmed')}),flush=True)
    return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--source-run',type=Path,required=True)
    p.add_argument('--dll',type=Path,required=True)
    result=asyncio.run(run(p.parse_args()))
    sys.exit(0 if result['phase']=='policy-reload-qualified' and result['cleanup_confirmed'] else 1)
