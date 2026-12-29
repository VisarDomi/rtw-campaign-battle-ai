#!/usr/bin/env python3
"""Qualify repeated private native saves and successful-result acknowledgments."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import sys
import time


async def run(args,record):
    from eb_ai.campaign.client import CampaignClient
    from eb_ai.campaign.checkpoint import complete_save
    from eb_ai.storage.receipt import atomic_json
    from eb_ai.runtime.session import properties,stop
    directory=Path(record['run']);receipt=directory/'checkpoint-probe.json'
    if receipt.exists():raise RuntimeError('Existing probe receipt; no replay')
    data=args.seed.read_bytes();(directory/'mutable/EB/saves/AI_save_probe.sav').write_bytes(data)
    result={'phase':'starting','model_calls':0,'turn_ends':0,'steps':[],'normal_saves_written':False,
            'seed_sha256':hashlib.sha256(data).hexdigest(),'created_at':time.time(),'replay_after_reboot':False}
    atomic_json(receipt,result);began=time.monotonic()
    try:
        async with asyncio.timeout(args.seconds),CampaignClient(record,directory/'checkpoint-transport') as client:
            p=await asyncio.create_subprocess_exec('/usr/bin/python3',str(Path(__file__).with_name('start_campaign.py')),
                '--session',str(args.session),'--save','AI_save_probe.sav','--seconds','180')
            if await p.wait()!=0:raise RuntimeError('Private checkpoint loading failed')
            while not client.campaign_state:await asyncio.sleep(.1)
            context=client.campaign_state
            for index in range(2):
                saves=directory/'mutable/EB/saves';before={p.name:p.stat().st_mtime_ns for p in saves.iterdir() if p.is_file()}
                reply=await client.request(context,'save_test_checkpoint')
                completion=await complete_save(client,context,reply)
                files=[p for p in saves.iterdir() if p.name.casefold()=='quicksave.sav' and p.stat().st_mtime_ns!=before.get(p.name)]
                if len(files)!=1:raise RuntimeError('Native successful result lacks a fresh private quicksave')
                ui=await client.request(context,'ui_state')
                if not ui['end_turn_ready'] or any(r['name']=='file_io_result_scroll' for r in ui['roots']):
                    raise RuntimeError('Save result still blocks the next game action')
                data=files[0].read_bytes()
                result['steps'].append({'sequence':reply['save_sequence'],'completion':completion,
                    'sha256':hashlib.sha256(data).hexdigest(),'bytes':len(data),'end_turn_ready':True})
                atomic_json(receipt,result)
            result['phase']='passed-scoped'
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
    p.add_argument('--seed',type=Path,required=True);p.add_argument('--seconds',type=int,required=True)
    args=p.parse_args();args.session=args.session.absolute()
    if not 240<=args.seconds<=540:p.error('Fixed240..540second bound required')
    record=json.loads(args.session.read_text())
    if record.get('scope')!='development' or not record.get('test_human_turns'):raise RuntimeError('Explicit private checkpoint scope required')
    sys.path.insert(0,str(Path(record['harness_source'])/'src') if (Path(record['harness_source'])/'src'/'eb_ai').is_dir() else record['harness_source']);asyncio.run(run(args,record))
