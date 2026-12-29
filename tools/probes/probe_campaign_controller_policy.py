#!/usr/bin/env python3
"""Check controller/settlement automation across a complete native turn rotation."""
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


def inspect_policy(record,context,identifier):
    with owned_memory(record,context) as (read,u,campaign):
        faction=u(campaign+0x1bc+4*identifier);controller=u(faction+0xbc);method=u(u(controller)+0x20);code=read(method,6)
        kind=int.from_bytes(code[1:5],'little') if code[0]==0xb8 and code[5]==0xc3 else 0 if code[:3] in (b'\x31\xc0\xc3',b'\x33\xc0\xc3') else None
        count=u(faction+0x118)
        if count>256:raise RuntimeError('Policy audit city bound differs')
        cities=[]
        for i in range(count):
            city=u(u(faction+0x110)+4*i);flags=u(u(city+0xa74)+0x60)
            cities.append({'id':i,'name':read(u(city+0x188),96).split(b'\0',1)[0].decode('ascii'),
                'auto_recruit_raw':(flags>>8)&255,'auto_build_raw':(flags>>16)&255,
                'recruit_queue':u(city+0x1e0+0x128),'build_queue':u(city+0x318+0x1dc)})
        return {'faction':identifier,'controller_identity':controller,'controller_type':kind,'native_player_flag':u(faction+0xb8),'cities':cities}


async def run(args):
    seed=args.seed.read_bytes();r=start(ROOT/'runtime/battle-ai/images/live-v1/RomeTW-ALX.exe',args.dll,seconds=900,control=False,port=7778,
        mode='sp',campaign_observe=True,campaign_factions='all-npc',autoresolve_all=True,test_human_turns=1,reject_player_family=True)
    case=Path(r['run']);binding=ROOT/'runtime/battle-ai/controller-policy-probe-start.json';atomic_json(binding,r)
    result={'phase':'running','unit':r['unit'],'invocation':r['invocation'],'model_calls':0,'strategic_paid_orders':0};auto=None
    atomic_json(case/'controller-policy-probe.json',result);print(json.dumps({'case':str(case),'binding':str(binding)}),flush=True)
    try:
        (case/'mutable/EB/saves/AI_policy.sav').write_bytes(seed)
        async with asyncio.timeout(780),CampaignClient(r,case/'campaign-transport') as client:
            auto=asyncio.create_task(client.autoresolve_unmanaged_battles())
            await load_campaign(client,binding,'AI_policy.sav',ROOT/'battle-ai/tools/start_campaign.py')
            while not client.campaign_state:await asyncio.sleep(.1)
            initial=client.campaign_state;result['initial_roman']=inspect_policy(r,initial,6)
            await end_human_turn(client,human=initial['faction'],turn=initial['turn'],expected_count=1,limit=1,receipt_path=case/'blocked-player-end.json')
            controller=CampaignController(client,case/'probe-controller',turn_seconds=120)
            while True:
                context=await asyncio.wait_for(client.ready.get(),180)
                if context.get('human_turn'):
                    result['returned_roman']=inspect_policy(r,context,6);result['phase']='policy-observation-complete';break
                if not context.get('managed'):continue
                await controller.settle_encounter(context);await controller.await_interactive_map(context)
                if context['faction']==6:
                    result['before_disable']=await client.request(context,'controller_policy')
                    for city in (await client.request(context,'cities'))['cities']:
                        await client.request(context,'construction_automation',city=city['id'],enabled=False)
                        await client.request(context,'recruitment_automation',city=city['id'],enabled=False)
                    result['after_disable']=await client.request(context,'controller_policy')
                    if any(c['auto_recruit_raw'] or c['auto_build_raw'] for c in result['after_disable']['cities']):raise RuntimeError('Native automation setters did not clear the exact owned policies')
                atomic_json(case/'controller-policy-probe.json',result)
                await controller.execute(context,{'kind':'end_turn'})
    except BaseException as error:result.update(phase='failed',error=type(error).__name__+': '+str(error))
    finally:
        if auto:auto.cancel();await asyncio.gather(auto,return_exceptions=True)
        atomic_json(case/'controller-policy-probe.json',result);result['cleanup_confirmed']=stop(expected_unit=r['unit'],expected_invocation=r['invocation'])['cleanup_confirmed']
        atomic_json(case/'controller-policy-probe.json',result);print(json.dumps({k:result.get(k) for k in ('phase','error','cleanup_confirmed')}),flush=True)
    return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--seed',type=Path,required=True);p.add_argument('--dll',type=Path,required=True)
    result=asyncio.run(run(p.parse_args()));sys.exit(0 if result['phase']=='policy-observation-complete' and result['cleanup_confirmed'] else 1)
