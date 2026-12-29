#!/usr/bin/env python3
"""Observe the exact fresh German named-general merge without model calls."""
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
    budget=2 if args.continue_season else 1
    r=start(ROOT/'runtime/battle-ai/images/live-v1/RomeTW-ALX.exe',args.dll,seconds=900,control=False,port=7778,
        mode='sp',campaign_observe=True,campaign_factions='all-npc',autoresolve_all=True,test_human_turns=budget,reject_player_family=True)
    case=Path(r['run']);binding=ROOT/'runtime/battle-ai/merge-probe-start.json';atomic_json(binding,r)
    result={'phase':'running','fixture_only':True,'model_calls':0,'snapshots':[]};auto=None
    atomic_json(case/'merge-probe.json',result);print(json.dumps({'case':str(case)}),flush=True)
    try:
        (case/'mutable/EB/saves/AI_merge.sav').write_bytes(args.seed.read_bytes())
        async with asyncio.timeout(780),CampaignClient(r,case/'campaign-transport') as client:
            auto=asyncio.create_task(client.autoresolve_unmanaged_battles())
            await load_campaign(client,binding,'AI_merge.sav',ROOT/'battle-ai/tools/start_campaign.py')
            while not client.campaign_state:await asyncio.sleep(.1)
            initial=client.campaign_state
            await end_human_turn(client,human=initial['faction'],turn=initial['turn'],expected_count=1,limit=budget,receipt_path=case/'blocked-player-end.json')
            controller=CampaignController(client,case/'probe-controller',turn_seconds=180)
            while True:
                context=await asyncio.wait_for(client.ready.get(),120)
                if not context.get('managed'):continue
                await controller.settle_encounter(context);await controller.await_interactive_map(context)
                if context['faction']==11:break
                await controller.execute(context,{'kind':'end_turn'})
            async def inspect(label):
                value={'label':label,'characters':await client.request(context,'characters'),
                    'armies':await client.request(context,'armies'),'ui':await client.request(context,'ui_state'),
                    'encounter':await client.request(context,'encounter')}
                result['snapshots'].append(value);atomic_json(case/'merge-probe.json',result);return value
            before=await inspect('before')
            actor=next(a for a in before['characters']['characters'] if a['name'].split()[0]=='Athawulfaz')
            target=next(a for a in before['characters']['characters'] if a['name'].split()[0]=='Ansuharjaz')
            result.update(context=context,actor=actor,target=target)
            groups=[a for a in before['armies']['armies'] if a['identity'] in (actor['army_identity'],target['army_identity'])]
            wanted={u['identity']:u['campaign_soldiers'] for a in groups for u in a['units']}
            if args.host_execute:
                result['request']=await controller.execute_join(context,{'kind':'join','identity':actor['identity'],'target_identity':target['identity'],
                    'army_identity':actor['army_identity'],'target_army_identity':target['army_identity']})
            else:
                await client.request(context,'select_character',character=actor['id']);await asyncio.sleep(.1)
                result['request']=await client.request(context,'join_army',character=actor['id'],identity=actor['identity'],target=target['id'],target_identity=target['identity'],require_ok=False)
            result['join_requests']=1
            for index in range(5 if args.host_execute else 40):await asyncio.sleep(1);await inspect('after-'+str(index+1))
            if args.continue_season:
                await controller.execute(context,{'kind':'end_turn'});ended_human_again=False
                while True:
                    context=await asyncio.wait_for(client.ready.get(),180)
                    if context.get('human_turn'):
                        if ended_human_again:raise RuntimeError('Second German observation missed the fixed season budget')
                        await end_human_turn(client,human=initial['faction'],turn=context['turn'],expected_count=2,limit=budget,receipt_path=case/'blocked-player-end.json')
                        ended_human_again=True;continue
                    if not context.get('managed'):continue
                    await controller.settle_encounter(context);await controller.await_interactive_map(context)
                    if context['faction']==11:
                        if not ended_human_again or context['turn']<=initial['turn']:raise RuntimeError('No actual next-season German boundary')
                        state=await inspect('next-season-without-reissue')
                        merged=next((a for a in state['armies']['armies'] if {u['identity'] for u in a['units']}==set(wanted)),None)
                        if merged:
                            if {u['identity']:u['campaign_soldiers'] for u in merged['units']}!=wanted:raise RuntimeError('Next-season merged troop census differs from the exact fixture')
                            result.update(native_continuation_exact_merge=True,continuation_phase='next-season-start');break
                        if args.explicit_continuation:
                            current=next(a for a in state['characters']['characters'] if a['identity']==actor['identity'])
                            other=next(a for a in state['characters']['characters'] if a['identity']==target['identity'])
                            if current.get('moving') or current.get('route_points') or current['movement']<=actor['movement']:
                                raise RuntimeError('Explicit continuation lacks a quiescent observed new-season movement budget')
                            result['explicit_new_season_request']=await controller.execute_join(context,{'kind':'join','identity':current['identity'],'target_identity':other['identity'],
                                'army_identity':current['army_identity'],'target_army_identity':other['army_identity']})
                            result['join_requests']+=1
                            if not result['explicit_new_season_request'].get('merge_completed'):raise RuntimeError('Fresh observed continuation did not complete the exact merge')
                            result.update(explicit_continuation_exact_merge=True,continuation_phase='fresh-observed-next-season-instruction');break
                        result['continuation_before_end']=state
                        await controller.execute(context,{'kind':'end_turn'})
                        following=await asyncio.wait_for(client.ready.get(),180)
                        if following['serial']<=context['serial']:raise RuntimeError('No actual boundary after the second native German End Season')
                        with owned_memory(r,following) as (read,u,campaign):
                            faction=u(campaign+0x1bc+4*11);count=u(faction+0x100)
                            if count>512:raise RuntimeError('German army roster bound differs')
                            groups=[]
                            for index in range(count):
                                army=u(u(faction+0xf8)+4*index);units=u(army+0x64)
                                if units>20 or u(army+0x54)!=faction:raise RuntimeError('German continuation ownership/roster differs')
                                groups.append({u(u(army+0x5c)+4*j):u(u(u(army+0x5c)+4*j)+0x280) for j in range(units)})
                        result.update(continuation_after_end_groups=[{str(k):v for k,v in group.items()} for group in groups],next_faction=following)
                        if wanted not in groups:raise RuntimeError('Native retained merge approach remains incomplete after next-season End; no request replayed')
                        result.update(native_continuation_exact_merge=True,continuation_phase='next-season-end');break
                    await controller.execute(context,{'kind':'end_turn'})
            result['phase']='observed'
    except BaseException as error:result.update(phase='failed',error=type(error).__name__+': '+str(error))
    finally:
        if auto:auto.cancel();await asyncio.gather(auto,return_exceptions=True)
        result['cleanup_confirmed']=stop(expected_unit=r['unit'],expected_invocation=r['invocation'])['cleanup_confirmed']
        atomic_json(case/'merge-probe.json',result);print(json.dumps({k:result.get(k) for k in ('phase','error','cleanup_confirmed')}),flush=True)
    return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--seed',type=Path,required=True);p.add_argument('--dll',type=Path,required=True)
    p.add_argument('--host-execute',action='store_true',help='Exercise the exact model-host merge observer')
    p.add_argument('--continue-season',action='store_true',help='Observe one additional bounded native season without reissuing the original merge')
    p.add_argument('--explicit-continuation',action='store_true',help='After observed nonprogress, test one fresh next-season instruction from the actual new position and movement budget')
    result=asyncio.run(run(p.parse_args()));sys.exit(0 if result['phase']=='observed' and result['cleanup_confirmed'] else 1)
