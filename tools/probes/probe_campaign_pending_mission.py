#!/usr/bin/env python3
"""Issue the retained partial spy journey once and observe its native continuation."""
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
    case=Path(record['run']);binding=ROOT/'runtime/battle-ai/pending-mission-probe-start.json';atomic_json(binding,record)
    result={'phase':'running','unit':record['unit'],'invocation':record['invocation'],'model_calls':0,
        'mission_requests':0,'rounds':[],'agent_observations':[]};auto=None;issued=None
    print(json.dumps({'case':str(case),'binding':str(binding)}),flush=True)
    try:
        (case/'mutable/EB/saves/AI_pending_mission.sav').write_bytes(args.seed.read_bytes())
        async with asyncio.timeout(1680),CampaignClient(record,case/'campaign-transport') as client:
            auto=asyncio.create_task(client.autoresolve_unmanaged_battles())
            await load_campaign(client,binding,'AI_pending_mission.sav',ROOT/'battle-ai/tools/start_campaign.py')
            while not client.campaign_state:await asyncio.sleep(.1)
            human=client.campaign_state['faction'];turn=client.campaign_state['turn']
            controller=CampaignController(client,case/'probe-controller',turn_seconds=60)
            for round_number in range(3):
                await end_human_turn(client,human=human,turn=turn,expected_count=round_number+1,limit=3,
                    receipt_path=case/'blocked-player-end.json')
                while True:
                    if issued:
                        event=next((e for e in client.agent_results if e['mission']=='spy' and e['owner']==19 and
                            e['actor_record_identity']==issued['named_record_identity']),None)
                        if event:
                            result.update(phase='pending-native-mission-qualified',native_result=event,
                                no_mission_replay=result['mission_requests']==1);return result
                    context=await asyncio.wait_for(client.ready.get(),180)
                    if not context.get('managed'):
                        if context.get('human_turn'):
                            turn=context['turn'];result['rounds'].append(turn);break
                        continue
                    if issued:
                        event=next((e for e in client.agent_results if e['mission']=='spy' and e['owner']==19 and
                            e['actor_record_identity']==issued['named_record_identity']),None)
                        if event:
                            result.update(phase='pending-native-mission-qualified',native_result=event,
                                no_mission_replay=result['mission_requests']==1);return result
                    await controller.await_interactive_map(context)
                    if context['faction']==19:
                        characters=(await client.request(context,'characters'))['characters']
                        actor=next((a for a in characters if a['kind']==0 and a['name']=='Euthymidas Tripolitas'),None)
                        result['agent_observations'].append({'context':context,'actor':actor})
                        if not issued:
                            if actor is None:raise RuntimeError('Retained partial-route spy is absent')
                            targets=(await client.request(context,'nearby_targets'))['targets']
                            target=next(t for t in targets if t['kind']=='city' and t['name']=='Korinthos')
                            result['actor']=actor;result['target']=target;result['context']=context
                            result['mission_requests']+=1
                            result['issued']=await controller.execute(context,{'kind':'spy','identity':actor['identity'],
                                'actor_record_identity':actor['named_record_identity'],'target':target,'name':actor['name']})
                            if not result['issued'].get('mission_pending'):raise RuntimeError('This fixture did not reproduce a pending native journey')
                            issued=actor
                        result['last_end']=await controller.execute(context,{'kind':'end_turn'})
                    else:await controller.execute(context,{'kind':'end_turn'})
                    atomic_json(case/'pending-mission-probe.json',result)
            raise RuntimeError('Original pending mission produced no native result within the three-season test budget')
    except BaseException as error:
        result.update(phase='failed',error=type(error).__name__+': '+str(error))
    finally:
        if auto:auto.cancel();await asyncio.gather(auto,return_exceptions=True)
        atomic_json(case/'pending-mission-probe.json',result)
        result['cleanup_confirmed']=stop(expected_unit=record['unit'],expected_invocation=record['invocation'])['cleanup_confirmed']
        atomic_json(case/'pending-mission-probe.json',result)
        print(json.dumps({k:result.get(k) for k in ('phase','error','cleanup_confirmed')}),flush=True)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--seed',type=Path,required=True);parser.add_argument('--dll',type=Path,required=True)
    result=asyncio.run(run(parser.parse_args()))
    sys.exit(0 if result['phase']=='pending-native-mission-qualified' and result['cleanup_confirmed'] else 1)
