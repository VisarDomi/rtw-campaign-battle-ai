#!/usr/bin/env python3
"""Recruit through the native queue, then qualify one ordinary assassin attempt."""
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
    record=start(ROOT/'runtime/battle-ai/images/live-v1/RomeTW-ALX.exe',args.dll,seconds=1800,
        control=False,port=7778,mode='sp',campaign_observe=True,campaign_factions='all-npc',
        autoresolve_all=True,test_human_turns=3,reject_player_family=True)
    case=Path(record['run']);binding=ROOT/'runtime/battle-ai/assassination-probe-start.json';atomic_json(binding,record)
    result={'phase':'running','unit':record['unit'],'invocation':record['invocation'],'model_calls':0,
        'fixture_method':'Ordinary native recruitment and movement only','rng_modified':False,'rounds':[]};auto=None;recruited=None
    print(json.dumps({'case':str(case),'binding':str(binding)}),flush=True)
    try:
        (case/'mutable/EB/saves/AI_assassin.sav').write_bytes(args.seed.read_bytes())
        async with asyncio.timeout(1680),CampaignClient(record,case/'campaign-transport') as client:
            auto=asyncio.create_task(client.autoresolve_unmanaged_battles())
            await load_campaign(client,binding,'AI_assassin.sav',ROOT/'battle-ai/tools/start_campaign.py')
            while not client.campaign_state:await asyncio.sleep(.1)
            human=client.campaign_state['faction'];turn=client.campaign_state['turn']
            controller=CampaignController(client,case/'probe-controller',turn_seconds=60)
            for round_number in range(3):
                await end_human_turn(client,human=human,turn=turn,expected_count=round_number+1,limit=3,
                    receipt_path=case/'blocked-player-end.json')
                while True:
                    context=await asyncio.wait_for(client.ready.get(),180)
                    if not context.get('managed'):
                        if context.get('human_turn'):
                            turn=context['turn'];result['rounds'].append(turn);break
                        continue
                    await controller.await_interactive_map(context)
                    actors=(await client.request(context,'characters'))['characters']
                    targets=(await client.request(context,'assassination_targets'))['targets']
                    result.setdefault('inventories',[]).append({'faction':context['faction'],'turn':context['turn'],
                        'assassins':[a for a in actors if a['kind']==1],'perceived_named_targets':targets})
                    atomic_json(case/'assassination-probe.json',result)
                    pairs=[(max(abs(a['x']-t['x']),abs(a['y']-t['y'])),a,t)
                        for a in actors if a['kind']==1 and a['movement']>32
                        for t in targets if max(abs(a['x']-t['x']),abs(a['y']-t['y']))<=16]
                    if pairs:
                        distance,actor,target=min(pairs,key=lambda p:p[0]);result.update(context=context,actor=actor,target=target,distance=distance)
                        await client.request(context,'select_character',character=actor['id']);await asyncio.sleep(.2)
                        before=len(client.agent_results)
                        result['request']=await client.request(context,'assassinate_character',character=actor['id'],
                            identity=actor['identity'],target_faction=target['faction'],target=target['id'],
                            target_identity=target['identity'],require_ok=False)
                        atomic_json(case/'assassination-probe.json',result)
                        if not result['request'].get('ok'):raise RuntimeError('Native assassination action refused; no replay')
                        async with asyncio.timeout(180):
                            while True:
                                client.agent_changed.clear()
                                event=next((e for e in client.agent_results[before:] if e['mission']=='assassinate' and
                                    e['owner']==context['faction'] and e['actor_record_identity']==actor['named_record_identity']),None)
                                if event:break
                                try:await asyncio.wait_for(client.agent_changed.wait(),1)
                                except TimeoutError:
                                    if client.failed.is_set():raise client.failure or RuntimeError('Owned game failed')
                                    result['last_ui']=await client.request(context,'ui_state')
                                    result['last_characters']=await client.request(context,'characters')
                                    atomic_json(case/'assassination-probe.json',result)
                        result['native_result']=event;result['characters_after']=await client.request(context,'characters')
                        result['ui_after']=await client.request(context,'ui_state');result['phase']='native-assassination-episode-qualified'
                        return result
                    if recruited is None and context['faction'] in (5,16):
                        cities=(await client.request(context,'cities'))['cities']
                        # Prefer a city near a currently perceived named target.
                        cities.sort(key=lambda c:min((max(abs(c['x']-t['x']),abs(c['y']-t['y'])) for t in targets),default=10000))
                        for city in cities:
                            quote=await controller.paid_catalog(context,city,'recruit')
                            option=next((o for o in quote['options'] if o['enabled'] and o.get('unit')=='agent:assassin'),None)
                            if option is None:continue
                            reply=await client.request(context,'queue_recruitment',city=city['id'],option=option['id'],
                                cost=option['cost'],unit=option['unit'],soldiers=option['soldiers'])
                            recruited={'faction':context['faction'],'city':city,'quote':option,'reply':reply}
                            result['recruitment']=recruited;atomic_json(case/'assassination-probe.json',result);break
                    await controller.execute(context,{'kind':'end_turn'})
            raise RuntimeError('No reachable native assassin target within the three-round private fixture budget')
    except BaseException as error:
        result.update(phase='failed',error=type(error).__name__+': '+str(error))
    finally:
        if auto:
            auto.cancel();await asyncio.gather(auto,return_exceptions=True)
        atomic_json(case/'assassination-probe.json',result)
        result['cleanup_confirmed']=stop(expected_unit=record['unit'],expected_invocation=record['invocation'])['cleanup_confirmed']
        atomic_json(case/'assassination-probe.json',result)
        print(json.dumps({k:result.get(k) for k in ('phase','error','cleanup_confirmed')}),flush=True)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seed',type=Path,required=True);parser.add_argument('--dll',type=Path,required=True)
    result=asyncio.run(run(parser.parse_args()))
    sys.exit(0 if result['phase']=='native-assassination-episode-qualified' and result['cleanup_confirmed'] else 1)
