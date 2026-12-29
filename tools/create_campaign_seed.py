#!/usr/bin/env python3
"""Create and natively save a normal private faction start, with no turn ends."""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
import time


async def run(args,record):
    from eb_ai.campaign.client import CampaignClient
    from eb_ai.campaign.checkpoint import complete_save
    from eb_ai.storage.receipt import atomic_json
    from eb_ai.runtime.session import properties,stop,BASE
    from eb_ai.campaign.factions import FACTIONS,require_fresh_faction
    directory=Path(record['run']);receipt=directory/'fresh-campaign-fixture.json'
    if receipt.exists() or args.output.exists():raise RuntimeError('Existing fixture/case; no duplicate creation')
    if not args.output.is_relative_to(BASE/'campaign-fixtures') or args.output.resolve()!=args.output:
        raise RuntimeError('Fixture output must be inside the owned campaign-fixture directory')
    result={'phase':'starting','unit':record['unit'],'invocation':record['invocation'],
        'model_calls':0,'human_turn_ends':0,'normal_saves_written':False,'replay_after_reboot':False,
        'requested_faction':args.faction,'requested_code':FACTIONS[args.faction][0]}
    atomic_json(receipt,result);began=time.monotonic()
    try:
        async with asyncio.timeout(args.seconds),CampaignClient(record,directory/'fixture-transport') as client:
            helper=await asyncio.create_subprocess_exec('/usr/bin/python3',str(Path(__file__).with_name('start_new_campaign.py')),
                '--session',str(args.session),'--seconds','240','--faction',str(args.faction))
            if await helper.wait()!=0:raise RuntimeError('Private fresh-campaign creation failed')
            while not(client.campaign_state and client.campaign_state['faction']==args.faction and client.campaign_state['turn']==0):
                if client.failure:raise client.failure
                await asyncio.sleep(.1)
            state=client.campaign_state
            if state['test_human_ends']!=0:raise RuntimeError('Unexpected player turn end during fixture creation')
            audit=directory/'fresh-start-audit.json'
            p=await asyncio.create_subprocess_exec('/usr/bin/python3',str(Path(__file__).with_name('read_campaign.py')),
                '--session',str(args.session),'--output',str(audit),'--details','--script',stdout=asyncio.subprocess.DEVNULL)
            if await p.wait()!=0:raise RuntimeError('Fresh campaign audit failed')
            value=json.loads(audit.read_text());human=require_fresh_faction(value['snapshot'],args.faction)
            if value['background_script']['phase']!='active' or not human['units'] or not human['cities'] or not any(c['garrison_units'] for c in human['cities']):
                raise RuntimeError('Normal starting armies, garrisons and active script required')
            saves=directory/'mutable/EB/saves';before={p.name:p.stat().st_mtime_ns for p in saves.glob('*.sav')}
            result['native_save']=await client.request(state,'save_test_checkpoint')
            await asyncio.sleep(.5)
            result['save_ui_state']=await client.request(state,'ui_state',require_ok=False)
            atomic_json(receipt,result)
            async with asyncio.timeout(120):
                previous=None;stable=0
                while True:
                    files=[p for p in saves.iterdir() if p.name.casefold()=='quicksave.sav' and p.stat().st_mtime_ns!=before.get(p.name)]
                    if len(files)==1:
                        source=files[0];signature=(source.stat().st_size,source.stat().st_mtime_ns)
                        stable=stable+1 if signature==previous else 0;previous=signature
                        if stable>=3 and signature[0]>1024:break
                    await asyncio.sleep(.25)
            result['native_save_completion']=await complete_save(client,state,result['native_save'])
            data=source.read_bytes();args.output.mkdir(parents=True,exist_ok=False)
            target=args.output/('AI_arche_fresh.sav' if args.faction==0 else 'AI_'+FACTIONS[args.faction][0]+'_fresh.sav')
            with target.open('xb') as stream:stream.write(data);stream.flush();os.fsync(stream.fileno())
            target.chmod(0o444)
            fixture={'v':1,'path':str(target),'sha256':hashlib.sha256(data).hexdigest(),'bytes':len(data),
                'source_case':str(directory),'human_faction':args.faction,'faction_code':FACTIONS[args.faction][0],
                'faction_name':FACTIONS[args.faction][1],'turn':0,'year':value['snapshot']['year'],
                'source':'New campaign through the standard SP frontend; ordinary native quicksave before any turn end',
                'private_only':True,'genuine_saves_written':False,'load_requires_new_script_activation':True,
                'starting_armies':human['armies_including_garrisons'],'starting_units':human['units'],
                'starting_soldiers':human['campaign_soldiers'],'garrisoned_cities':sum(c['garrison_units']>0 for c in human['cities']),
                'audit':str(audit),'image_sha256':record['image_sha256'],'dll_sha256':record['dll_sha256']}
            atomic_json(args.output/'fixture.json',fixture)
            result.update(phase='passed-scoped',fixture=str(args.output/'fixture.json'),starting_units=human['units'],starting_soldiers=human['campaign_soldiers'])
    except BaseException as error:
        result.update(phase='failed',error=type(error).__name__+': '+str(error));raise
    finally:
        p=properties(record['unit'])
        if p.get('ActiveState')=='active' and p.get('InvocationID')==record['invocation']:
            result['cleanup_confirmed']=stop(expected_unit=record['unit'],expected_invocation=record['invocation'])['cleanup_confirmed']
        else:result['cleanup_confirmed']=p.get('MainPID')=='0' and not p.get('ControlGroup')
        result['seconds']=time.monotonic()-began;atomic_json(receipt,result)
        print(json.dumps(result),flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--session',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True);p.add_argument('--seconds',type=int,required=True)
    p.add_argument('--faction',type=int,choices=range(20),default=0)
    args=p.parse_args();args.session=args.session.absolute();args.output=args.output.absolute()
    if not 300<=args.seconds<=540:p.error('Fixed300..540second fixture bound required')
    record=json.loads(args.session.read_text())
    if record.get('scope')!='development' or record.get('roster_mode')!='sp' or not record.get('test_human_turns'):
        raise RuntimeError('Explicit private SP checkpoint authority required')
    sys.path.insert(0,str(Path(record['harness_source'])/'src') if (Path(record['harness_source'])/'src'/'eb_ai').is_dir() else record['harness_source']);asyncio.run(run(args,record))
