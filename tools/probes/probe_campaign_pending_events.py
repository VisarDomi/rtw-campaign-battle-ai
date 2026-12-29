#!/usr/bin/env python3
"""Reproduce the save/End Season handoff with read-only pending-event evidence."""
import argparse
import asyncio
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2] / 'src'))
from eb_ai.campaign.bootstrap import load_campaign
from eb_ai.campaign.checkpoint import request_checkpoint,complete_save
from eb_ai.campaign.client import CampaignClient
from eb_ai.campaign.validation import end_human_turn
from eb_ai.storage.receipt import atomic_json
from eb_ai.runtime.session import ROOT,start,stop
from campaign_probe_memory import pending_events


async def run(args):
    seed=args.seed.read_bytes()
    record=start(ROOT/'runtime/battle-ai/images/live-v1/RomeTW-ALX.exe',args.dll,seconds=600,
        control=False,port=7778,mode='sp',campaign_observe=True,campaign_factions='all-npc',
        autoresolve_all=True,test_human_turns=1,reject_player_family=True)
    case=Path(record['run']);binding=ROOT/'runtime/battle-ai/pending-events-probe-start.json';atomic_json(binding,record)
    result={'phase':'running','unit':record['unit'],'invocation':record['invocation'],'model_calls':0};auto=None
    atomic_json(case/'pending-events-probe.json',result)
    print(json.dumps({'case':str(case),'binding':str(binding)}),flush=True)
    try:
        (case/'mutable/EB/saves/AI_pending.sav').write_bytes(seed)
        async with asyncio.timeout(480),CampaignClient(record,case/'campaign-transport') as client:
            await load_campaign(client,binding,'AI_pending.sav',ROOT/'battle-ai/tools/start_campaign.py')
            while not client.campaign_state:await asyncio.sleep(.1)
            context=client.campaign_state;human=context['faction'];turn=context['turn']
            result['loaded_events']=pending_events(record,context)
            result['loaded_ui']=await client.request(context,'ui_state')
            if result['loaded_ui'].get('pending_test_report'):
                refused=await client.request(context,'save_test_checkpoint',require_ok=False)
                result['pending_save_refusal']=refused
                if refused.get('ok') or refused.get('invoked') or refused.get('reason')!='mandatory private report remains pending; checkpoint not invoked':
                    raise RuntimeError('Native checkpoint did not protect the pending mandatory report')
            auto=asyncio.create_task(client.autoresolve_unmanaged_battles())
            reply=await request_checkpoint(client,context)
            result['save']=await complete_save(client,context,reply)
            result['saved_events']=pending_events(record,context)
            atomic_json(case/'pending-events-probe.json',result)
            try:
                result['advance']=await end_human_turn(client,human=human,turn=turn,expected_count=1,limit=1,
                    receipt_path=case/'blocked-player-end.json')
                result['phase']='save-end-handoff-qualified'
            finally:
                if client.campaign_state and (client.campaign_state['faction'],client.campaign_state['turn'])==(human,turn):
                    result['final_events']=pending_events(record,context)
                    result['final_ui']=await client.request(context,'ui_state')
    except BaseException as error:result.update(phase='failed',error=type(error).__name__+': '+str(error))
    finally:
        if auto:auto.cancel();await asyncio.gather(auto,return_exceptions=True)
        atomic_json(case/'pending-events-probe.json',result)
        result['cleanup_confirmed']=stop(expected_unit=record['unit'],expected_invocation=record['invocation'])['cleanup_confirmed']
        atomic_json(case/'pending-events-probe.json',result)
        print(json.dumps({k:result.get(k) for k in ('phase','error','cleanup_confirmed')}),flush=True)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seed',type=Path,required=True);parser.add_argument('--dll',type=Path,required=True)
    result=asyncio.run(run(parser.parse_args()))
    sys.exit(0 if result['phase']=='save-end-handoff-qualified' and result['cleanup_confirmed'] else 1)
