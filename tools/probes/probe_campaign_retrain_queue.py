#!/usr/bin/env python3
"""Observe one real paid Carthaginian retraining queue and its complete city read."""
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
from campaign_probe_memory import owned_memory


async def run(args):
    r=start(ROOT/'runtime/battle-ai/images/live-v1/RomeTW-ALX.exe',args.dll,seconds=600,control=False,port=7778,
        mode='sp',campaign_observe=True,campaign_factions='all-npc',autoresolve_all=True,test_human_turns=1,reject_player_family=True)
    case=Path(r['run']);binding=ROOT/'runtime/battle-ai/retrain-queue-probe-start.json';atomic_json(binding,r)
    result={'phase':'running','model_calls':0,'fixture_only':True};auto=None
    atomic_json(case/'retrain-queue-probe.json',result);print(json.dumps({'case':str(case)}),flush=True)
    try:
        (case/'mutable/EB/saves/AI_retrain_queue.sav').write_bytes(args.seed.read_bytes())
        async with asyncio.timeout(480),CampaignClient(r,case/'campaign-transport') as client:
            auto=asyncio.create_task(client.autoresolve_unmanaged_battles())
            await load_campaign(client,binding,'AI_retrain_queue.sav',ROOT/'battle-ai/tools/start_campaign.py')
            while not client.campaign_state:await asyncio.sleep(.1)
            initial=client.campaign_state
            await end_human_turn(client,human=initial['faction'],turn=initial['turn'],expected_count=1,limit=1,receipt_path=case/'blocked-player-end.json')
            controller=CampaignController(client,case/'probe-controller',turn_seconds=120)
            while True:
                context=await asyncio.wait_for(client.ready.get(),120)
                if not context.get('managed'):continue
                await controller.settle_encounter(context);await controller.await_interactive_map(context)
                if context['faction']==5:break
                await controller.execute(context,{'kind':'end_turn'})
            cities=await client.request(context,'cities');city=next(c for c in cities['cities'] if c['name']=='Kart_Hadast')
            quote=await controller.paid_catalog(context,city,'retrain')
            option=next(o for o in quote['options'] if o['enabled'] and o['unit']=='carthaginian infantry mishteret izrahim feenikim' and o['cost']>0)
            result.update(context=context,city=city,quote=option)
            result['request']=await client.request(context,'queue_retraining',city=city['id'],option=option['id'],identity=option['identity'],
                unit=option['unit'],cost=option['cost'],soldiers=option['soldiers'])
            armies=await client.request(context,'armies');units={u['identity']:u for a in armies['armies'] for u in a['units']}
            with owned_memory(r,context) as (read,u,campaign):
                queue=city['identity']+0x1e0;count=u(queue+0x128);head=u(queue+0x120)
                if not 1<=count<=9 or head>=9:raise RuntimeError('Native retraining ring bounds differ')
                entries=[]
                for index in range(count):
                    data=read(queue+((head+index)%9)*32,32);entry=int.from_bytes(data[:4],'little')
                    entries.append({'kind':data[0xd],'entry':entry,'raw_hex':data.hex(),'owned_unit':units.get(entry)})
                result['independent_entries']=entries
            result['cities_after']=await client.request(context,'cities',require_ok=False)
            result['phase']='observed'
    except BaseException as error:result.update(phase='failed',error=type(error).__name__+': '+str(error))
    finally:
        if auto:auto.cancel();await asyncio.gather(auto,return_exceptions=True)
        result['cleanup_confirmed']=stop(expected_unit=r['unit'],expected_invocation=r['invocation'])['cleanup_confirmed']
        atomic_json(case/'retrain-queue-probe.json',result);print(json.dumps({k:result.get(k) for k in ('phase','error','cleanup_confirmed')}),flush=True)
    return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--seed',type=Path,required=True);p.add_argument('--dll',type=Path,required=True)
    result=asyncio.run(run(p.parse_args()));sys.exit(0 if result['phase']=='observed' and result['cleanup_confirmed'] else 1)
