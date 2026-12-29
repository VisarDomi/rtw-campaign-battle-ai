#!/usr/bin/env python3
"""Replay the two retained Saka attacks in a bounded private game, no model."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import sys
import time


async def run(args,record):
    from eb_ai.campaign.client import CampaignClient
    from eb_ai.campaign.controller import CampaignController
    from eb_ai.storage.receipt import atomic_json
    from eb_ai.runtime.session import properties,stop
    directory=Path(record['run']);destination=directory/'autoresolve-chain.json'
    if destination.exists():raise RuntimeError('Existing component receipt; no replay')
    fixture=json.loads(args.fixture.read_text());seed=Path(fixture['path']);data=seed.read_bytes()
    if hashlib.sha256(data).hexdigest()!=fixture['sha256'] or fixture['human_faction']!=0 or fixture['turn']!=0:
        raise RuntimeError('Exact retained Arche turn0 seed required')
    (directory/'mutable/EB/saves/AI_arche_start.sav').write_bytes(data)
    result={'phase':'starting','model_calls':0,'steps':[],'genuine_saves_written':False,
            'source_failure':'runtime/battle-ai/sessions/26d53bb442344e9e9632d1f9c54409d2',
            'seed_sha256':fixture['sha256'],'unit':record['unit'],'invocation':record['invocation'],
            'created_at':time.time(),'replay_after_reboot':False}
    atomic_json(destination,result);began=time.monotonic()
    try:
        async with asyncio.timeout(args.seconds),CampaignClient(record,directory/'chain-transport') as client:
            helper=await asyncio.create_subprocess_exec('/usr/bin/python3',str(Path(__file__).with_name('start_campaign.py')),
                '--session',str(args.session),'--save','AI_arche_start.sav','--seconds','180')
            if await helper.wait()!=0:raise RuntimeError('Private seed loading failed')
            while not client.campaign_state:await asyncio.sleep(.1)
            human=client.campaign_state
            if human['faction']!=0 or human['turn']!=0:raise RuntimeError('Wrong initial human boundary')
            result['human_end']=await client.request(human,'test_end_turn')
            context=await client.wait_turn(60)
            if (context['faction'],context['turn'])!=(9,0):raise RuntimeError('Wrong Saka component boundary')
            controller=CampaignController(client,directory/'chain-controller',turn_seconds=120)
            for actor_name,city_name,expected_units in [('Aryandes saka_soab','Chach',8),('Oxyboakes saka_soab','Sulek',9)]:
                characters=await client.request(context,'characters')
                targets=await client.request(context,'nearby_targets')
                actor=next(c for c in characters['characters'] if c['name']==actor_name)
                target=next(t for t in targets['targets'] if t['kind']=='city' and t['name']==city_name and t['faction']==20)
                if actor['leading_units']!=expected_units:raise RuntimeError('Retained army composition changed')
                spec={'kind':'attack','identity':actor['identity'],'name':actor_name,'target':target}
                result['steps'].append({'actor':actor,'target':target,'phase':'requesting'})
                atomic_json(destination,result)
                outcome=await controller.execute(context,spec)
                if not outcome.get('ok'):raise RuntimeError('Retained attack refused: '+str(outcome))
                choices=[e['choice'] for e in outcome.get('encounters',[])]
                if choices.count('prebattle_auto_resolve_button')!=1 or choices.count('post_battle_confirm')!=1:
                    raise RuntimeError('Attack lacks one autoresolve and one actual result confirmation: '+str(choices))
                result['steps'][-1].update(phase='completed',outcome=outcome)
                atomic_json(destination,result);print('Completed',actor_name,'->',city_name,choices,flush=True)
            audit=await asyncio.create_subprocess_exec('/usr/bin/python3',str(Path(__file__).with_name('read_campaign.py')),
                '--session',str(args.session),'--output',str(directory/'chain-final-audit.json'),'--details','--script',stdout=asyncio.subprocess.DEVNULL)
            if await audit.wait()!=0:raise RuntimeError('Final independent script/campaign audit failed')
            value=json.loads((directory/'chain-final-audit.json').read_text())
            if value['background_script']['phase']!='active' or value['background_script']['scheduler_entries']!=1:
                raise RuntimeError('Script ownership was not retained through both battles')
            result.update(phase='passed-scoped',background_script=value['background_script'])
    except BaseException as error:
        result.update(phase='failed',error=type(error).__name__+': '+str(error));raise
    finally:
        p=properties(record['unit'])
        if p.get('ActiveState')=='active' and p.get('InvocationID')==record['invocation']:
            result['cleanup_confirmed']=stop(expected_unit=record['unit'],expected_invocation=record['invocation'])['cleanup_confirmed']
        else:result['cleanup_confirmed']=p.get('MainPID')=='0' and not p.get('ControlGroup')
        result['seconds']=time.monotonic()-began;atomic_json(destination,result)
        print(json.dumps({k:result.get(k) for k in ('phase','error','cleanup_confirmed','seconds')}),flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--session',type=Path,required=True)
    p.add_argument('--fixture',type=Path,required=True);p.add_argument('--seconds',type=int,required=True)
    args=p.parse_args();args.session=args.session.absolute()
    if not 240<=args.seconds<=540:p.error('Fixed240..540second component bound required')
    record=json.loads(args.session.read_text())
    if record.get('scope')!='development' or record.get('campaign_factions')!='all-npc' or record.get('test_human_turns')!=1:
        raise RuntimeError('One explicit private test End Season and all-NPC native boundary required')
    sys.path.insert(0,str(Path(record['harness_source'])/'src') if (Path(record['harness_source'])/'src'/'eb_ai').is_dir() else record['harness_source']);asyncio.run(run(args,record))
