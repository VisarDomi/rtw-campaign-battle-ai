#!/usr/bin/env python3
"""Bounded private native tax/governor component test; no model orders."""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[2] / 'src'))
from eb_ai.campaign.bootstrap import load_campaign
from eb_ai.campaign.client import CampaignClient
from eb_ai.campaign.controller import CampaignController
from eb_ai.campaign.validation import end_human_turn
from eb_ai.storage.receipt import atomic_json
from eb_ai.runtime.session import ROOT,start,stop,properties


def inspect(record):
    before=properties(record['unit']);candidates=[]
    if before.get('ActiveState')!='active' or before.get('InvocationID')!=record['invocation']:raise RuntimeError('Exact invocation is not active')
    for line in subprocess.check_output(['wmctrl','-lp'],text=True).splitlines():
        fields=line.split(None,4)
        if len(fields)==5 and fields[4]=='Rome: Total War - Alexander' and before['ControlGroup'] in Path('/proc',fields[2],'cgroup').read_text():candidates.append(int(fields[2]))
    if len(candidates)!=1:raise RuntimeError('Expected one owned game window')
    pidfd=os.pidfd_open(candidates[0]);memory=os.open('/proc/'+str(candidates[0])+'/mem',os.O_RDONLY)
    def u(address):return struct.unpack('<I',os.pread(memory,4,address))[0]
    try:
        campaign=u(u(0x27381f0));faction=u(campaign+0x22c);cities=[]
        count=u(faction+0x118)
        if count>256:raise RuntimeError('City count bound')
        for i in range(count):
            city=u(u(faction+0x110)+i*4);manager=city+0xdd8
            cities.append({'id':i,'identity':city,'tax_level_raw':u(city+0xac8),'governor_identity':u(city+0xa98),
                'stats_owner':u(manager),'stats_city':u(manager+4),'tax_income':u(manager+0x214+45*4),
                'public_order':u(manager+0x214+43*4)})
        after=properties(record['unit'])
        if any(before.get(k)!=after.get(k) for k in ('ActiveState','InvocationID','MainPID')):raise RuntimeError('Invocation changed during independent audit')
        return {'faction_identity':faction,'faction':u(faction+0xa0),'cities':cities}
    finally:os.close(memory);os.close(pidfd)


async def run(args):
    record=start(ROOT/'runtime/battle-ai/images/live-v1/RomeTW-ALX.exe',args.dll,seconds=600,
        control=False,port=7778,mode='sp',campaign_observe=True,campaign_factions='all-npc',
        autoresolve_all=True,test_human_turns=1,reject_player_family=True)
    case=Path(record['run']);binding=ROOT/'runtime/battle-ai/tax-probe-start.json';atomic_json(binding,record)
    result={'phase':'running','model_calls':0,'strategy_orders':'Only tax changes in private component test',
        'unit':record['unit'],'invocation':record['invocation'],'seed_sha256':None};auto=None
    print(json.dumps({'run':str(case),'binding':str(binding)}),flush=True)
    try:
        data=args.seed.read_bytes();result['seed_sha256']=hashlib.sha256(data).hexdigest()
        (case/'mutable/EB/saves/AI_tax_probe.sav').write_bytes(data)
        async with asyncio.timeout(480),CampaignClient(record,case/'campaign-transport') as client:
            auto=asyncio.create_task(client.autoresolve_unmanaged_battles())
            await load_campaign(client,binding,'AI_tax_probe.sav',ROOT/'battle-ai/tools/start_campaign.py')
            while not client.campaign_state:await asyncio.sleep(.1)
            state=client.campaign_state
            await end_human_turn(client,human=state['faction'],turn=state['turn'],expected_count=1,limit=1,
                receipt_path=case/'blocked-player-end.json')
            controller=CampaignController(client,case/'probe-controller',turn_seconds=60)
            while True:
                context=await asyncio.wait_for(client.ready.get(),120)
                if not context.get('managed'):continue
                await controller.await_interactive_map(context)
                if context['faction']!=5:
                    await controller.execute(context,{'kind':'end_turn'});continue
                result['before']=inspect(record)
                cities=(await client.request(context,'cities'))['cities'];result['cities']=cities
                characters=(await client.request(context,'characters'))['characters']
                for city in cities:
                    independent=next(c for c in result['before']['cities'] if c['identity']==city['identity'])
                    if independent['tax_level_raw']!=city['tax_level_raw']:raise RuntimeError('Independent tax mismatch')
                    if independent['governor_identity']:
                        governor=next((c for c in characters if c['identity']==independent['governor_identity']),None)
                        if not governor or city['governor']!={'character_id':governor['id']}:raise RuntimeError('Governor roster mismatch')
                    elif city.get('governor') is not None:raise RuntimeError('Invented governor')
                city=cities[0];tax=await controller.tax_catalog(context,city);result['tax_before']=tax
                if not all(o['enabled'] for o in tax['options']):raise RuntimeError('Tax control disabled; no bypass permitted')
                target=0 if tax['current_level'] else 3
                arguments={'city':city['id'],'identity':city['identity'],'from_level':tax['current_level'],'level':target}
                invalid=[{'identity':city['identity']^4},{'from_level':(tax['current_level']+1)%4},
                    {'level':4},{'level':1.5},{'level':4294967296}]
                result['guard_refusals']=[]
                for change in invalid:
                    reply=await client.request(context,'set_city_tax',require_ok=False,**(arguments|change))
                    result['guard_refusals'].append(reply)
                    if reply.get('ok') or reply.get('invoked'):raise RuntimeError('Invalid tax request invoked')
                result['changed']=await client.request(context,'set_city_tax',**arguments)
                result['after_change']=inspect(record)
                await controller.close_tax_panel(context)
                changed=await controller.tax_catalog(context,city);result['tax_after']=changed
                if changed['current_level']!=target:raise RuntimeError('Native UI did not reflect changed tax')
                result['restored']=await client.request(context,'set_city_tax',city=city['id'],identity=city['identity'],from_level=target,level=tax['current_level'])
                result['after_restore']=inspect(record)
                await controller.close_tax_panel(context)
                original=result['before']['cities'][0];updated=result['after_change']['cities'][0];restored=result['after_restore']['cities'][0]
                if updated['tax_level_raw']!=target or restored!=original:raise RuntimeError('Tax effect/restoration differs from independently observed original')
                if updated['tax_income']==original['tax_income'] or updated['public_order']==original['public_order']:raise RuntimeError('Stock tax setter did not recalculate native income/public order')
                result['phase']='passed-scoped';break
    except BaseException as error:
        result.update(phase='failed',error=type(error).__name__+': '+str(error))
    finally:
        if auto:
            auto.cancel();await asyncio.gather(auto,return_exceptions=True)
        atomic_json(case/'tax-probe.json',result)
        result['cleanup_confirmed']=stop(expected_unit=record['unit'],expected_invocation=record['invocation']).get('cleanup_confirmed') is True
        atomic_json(case/'tax-probe.json',result)
    print(json.dumps({k:result.get(k) for k in ('phase','error','cleanup_confirmed')}),flush=True)
    return 0 if result['phase']=='passed-scoped' and result['cleanup_confirmed'] else 1


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seed',type=Path,required=True)
    parser.add_argument('--dll',type=Path,required=True)
    sys.exit(asyncio.run(run(parser.parse_args())))
