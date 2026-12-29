#!/usr/bin/env python3
"""One ordinary sabotage mission with independent, quarantined building audit."""
import argparse
import asyncio
import hashlib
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
from campaign_probe_memory import city_buildings
from probe_campaign_diplomacy import land_fixture


async def run(args):
    seed=args.seed.read_bytes()
    record=start(ROOT/'runtime/battle-ai/images/live-v1/RomeTW-ALX.exe',args.dll,seconds=1800,
        control=False,port=7778,mode='sp',campaign_observe=True,campaign_factions='all-npc',
        autoresolve_all=True,test_human_turns=5,reject_player_family=True)
    case=Path(record['run']);binding=ROOT/'runtime/battle-ai/sabotage-probe-start.json';atomic_json(binding,record)
    result={'phase':'running','unit':record['unit'],'invocation':record['invocation'],'model_calls':0,
        'rng_modified':False,'rounds':[],'seed_sha256':hashlib.sha256(seed).hexdigest(),
        'skilled_fixture_only':args.skilled_fixture,'model_or_natural_progress_claimed':False,
        'fixture_method':'Ordinary paid recruitment and scouting; privileged audits are never model input'}
    auto=None;recruited=None;issued=None;before_index=0
    atomic_json(case/'sabotage-probe.json',result)
    print(json.dumps({'case':str(case),'binding':str(binding)}),flush=True)
    try:
        (case/'mutable/EB/saves/AI_sabotage.sav').write_bytes(seed)
        async with asyncio.timeout(1680),CampaignClient(record,case/'campaign-transport') as client:
            auto=asyncio.create_task(client.autoresolve_unmanaged_battles())
            await load_campaign(client,binding,'AI_sabotage.sav',ROOT/'battle-ai/tools/start_campaign.py')
            client.model_diplomacy_supported=False
            while not client.campaign_state:await asyncio.sleep(.1)
            human=client.campaign_state['faction'];turn=client.campaign_state['turn']
            controller=CampaignController(client,case/'probe-controller',turn_seconds=60)
            for round_number in range(5):
                await end_human_turn(client,human=human,turn=turn,expected_count=round_number+1,limit=5,
                    receipt_path=case/'blocked-player-end.json')
                while True:
                    context=await asyncio.wait_for(client.ready.get(),180)
                    if not context.get('managed'):
                        if context.get('human_turn'):
                            turn=context['turn'];result['rounds'].append(turn);break
                        continue
                    await controller.settle_encounter(context)
                    await controller.await_interactive_map(context)
                    if context['faction']==6:
                        if issued is None:
                            previous_recruitment=recruited
                            recruited=await land_fixture(client,controller,context,result,recruited,agent='assassin')
                            if previous_recruitment is None and recruited is not None:result.setdefault('recruitments',[]).append(recruited)
                            actors=(await client.request(context,'characters'))['characters']
                            targets=(await client.request(context,'sabotage_targets'))['targets']
                            actor=next((a for a in actors if recruited and a['kind']==1 and a['movement']>32 and
                                a['named_record_identity'] not in recruited['previous_diplomats']),None)
                            target=next((t for t in targets if t['faction']==20 and t['name']=='Bononia'),None)
                            if actor and target:
                                training_key=str(actor['named_record_identity'])+':'+str(recruited['turn'])
                                if args.skilled_fixture and training_key not in result.get('trained_actor_keys',[]):
                                    training=await client.request(context,'probe_assassin_skill_fixture',character=actor['id'],identity=actor['identity'],fixture='native-sabotage-skilled-component-v1')
                                    result.setdefault('training',[]).append({'before':actor,'reply':training})
                                    result.setdefault('trained_records',[]).append(actor['named_record_identity'])
                                    result.setdefault('trained_actor_keys',[]).append(training_key)
                                    actor=next(a for a in (await client.request(context,'characters'))['characters'] if a['named_record_identity']==actor['named_record_identity'])
                                    if actor['attributes']['subterfuge']<5:raise RuntimeError('Native skilled fixture did not change the bound actor as declared')
                                result.update(context=context,actor=actor,target=target,
                                    buildings_before=city_buildings(record,context,target))
                                atomic_json(case/'sabotage-probe.json',result)
                                before_index=len(client.agent_results)
                                issued={'kind':'sabotage','identity':actor['identity'],
                                    'actor_record_identity':actor['named_record_identity'],'target':target}
                                result['request']=await controller.execute(context,issued)
                                if not result['request'].get('ok'):raise RuntimeError('Native sabotage refused; no replay')
                        if issued:
                            event=next((e for e in client.agent_results[before_index:] if e['mission']=='sabotage' and
                                e['owner']==6 and e['actor_record_identity']==issued['actor_record_identity']),None)
                            if event:
                                result['native_result']=event
                                result['buildings_after']=city_buildings(record,context,issued['target'])
                                before={b['identity']:b for b in result['buildings_before']}
                                after={b['identity']:b for b in result['buildings_after']}
                                changes=[{'before':b,'after':after.get(key)} for key,b in before.items() if after.get(key)!=b]
                                result['building_changes']=changes
                                if event['native_result']>0 and len(changes)!=1:raise RuntimeError('Successful sabotage did not change exactly one audited building')
                                if event['native_result']==0 and changes:raise RuntimeError('Failed sabotage changed the audited buildings')
                                if changes:
                                    change=changes[0];old=change['before'];new=change['after']
                                    damage={1:25,2:50,3:100}.get(event['native_result'])
                                    if damage is None or new is None or new['type']!=old['type'] or new['level']!=old['level'] or new['health_raw']!=max(0,old['health_raw']-damage):
                                        raise RuntimeError('Audited damage differs from the exact native sabotage grade')
                                result.setdefault('episodes',[]).append({k:result[k] for k in
                                    ('context','actor','target','request','native_result','buildings_before','buildings_after','building_changes')})
                                if event['native_result']>0:
                                    result['phase']='native-sabotage-damage-qualified';return result
                                result['failure_outcome_qualified']=True
                                surviving=(await client.request(context,'characters'))['characters']
                                if not any(a['named_record_identity']==issued['actor_record_identity'] for a in surviving):
                                    result['native_agent_deaths']=result.get('native_agent_deaths',0)+1
                                    recruited=None # Any replacement must be paid for and born in an ordinary later season.
                                # A completed failed mission can get a fresh
                                # attempt after native movement resets in a
                                # later season. Never repeat it in this turn.
                                issued=None
                    atomic_json(case/'sabotage-probe.json',result)
                    await controller.execute(context,{'kind':'end_turn'})
            raise RuntimeError('No verified successful sabotage damage within the five-round private fixture budget; completed failures remain retained')
    except BaseException as error:result.update(phase='failed',error=type(error).__name__+': '+str(error))
    finally:
        if auto:auto.cancel();await asyncio.gather(auto,return_exceptions=True)
        atomic_json(case/'sabotage-probe.json',result)
        result['cleanup_confirmed']=stop(expected_unit=record['unit'],expected_invocation=record['invocation'])['cleanup_confirmed']
        atomic_json(case/'sabotage-probe.json',result)
        print(json.dumps({k:result.get(k) for k in ('phase','error','cleanup_confirmed')}),flush=True)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seed',type=Path,required=True);parser.add_argument('--dll',type=Path,required=True)
    parser.add_argument('--skilled-fixture',action='store_true',help='Explicit stock GoodAssassin5 private test input; not a model/natural campaign result')
    result=asyncio.run(run(parser.parse_args()))
    sys.exit(0 if result['phase']=='native-sabotage-damage-qualified' and result['cleanup_confirmed'] else 1)
