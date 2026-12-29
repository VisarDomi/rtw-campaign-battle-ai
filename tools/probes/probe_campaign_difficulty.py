#!/usr/bin/env python3
"""Read every faction's difficulty slot from a private copy of a campaign save.

Read-only mechanics probe, never a model observation: the engine keeps one
difficulty per faction (settings *0x2738200 + 0xc0 + 4*id, the getter
0x455730). Autoresolve adds a per-faction table value to each combat roll
(0x611bd0: easy -4, medium 0, hard +2, very hard +4) and agent mission
prices and chances use the acting faction's slot. Model factions play with
their own slot while they hold the human's controls, so parity with the
human needs every playable faction on the human's value.

Usage: start a private campaign session first (the bridge loads a save only
in an all-faction session with a test budget; nothing ends a turn here:
eb_ai start --mode sp --campaign-observe --campaign-all-factions
--autoresolve-all --test-human-turns 1), then
  probe_campaign_difficulty.py --session START.json --save COPY.sav
The save is copied into the private prefix; genuine saves are only read.
The private game is stopped afterwards.
"""
import argparse
import asyncio
import json
from pathlib import Path
import shutil
import struct
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[2] / 'src'))
DIFFICULTY_ARRAY=0xc0
NAMES={0:'easy',1:'medium',2:'hard',3:'very_hard'}


async def run(args,record):
    from eb_ai.campaign.client import CampaignClient
    from eb_ai.campaign.bootstrap import load_campaign
    from eb_ai.storage.receipt import atomic_json
    from eb_ai.runtime.session import stop
    from campaign_probe_memory import owned_memory
    run=Path(record['run']);receipt=run/'difficulty-probe.json'
    if receipt.exists():raise RuntimeError('Existing probe receipt; no replay')
    name='AI_difficulty_probe.sav';shutil.copyfile(args.save,run/'mutable/EB/saves'/name)
    result={'phase':'loading','source_save':str(args.save),'genuine_saves_written':False,'created_at':time.time()}
    atomic_json(receipt,result)
    try:
        async with asyncio.timeout(args.seconds),CampaignClient(record,run/'probe-transport') as client:
            await load_campaign(client,args.session,name,Path(__file__).with_name('start_campaign.py'))
            while not client.campaign_state:await asyncio.sleep(.1)
            context=client.campaign_state
            with owned_memory(record,context) as (read,u,campaign):
                settings=u(0x2738200)
                slots=[struct.unpack('<i',read(settings+DIFFICULTY_ARRAY+4*k,4))[0] for k in range(21)]
                human=[k for k in range(21) if u(campaign+0x1bc+4*k) and u(u(campaign+0x1bc+4*k)+0xb8)==1]
            result.update(phase='observed',turn=context['turn'],human_factions=human,
                difficulty_slots={str(k):NAMES.get(v,v) for k,v in enumerate(slots)},
                parity=len({slots[k] for k in range(20)})==1)
    except BaseException as error:
        result.update(phase='failed',error=type(error).__name__+': '+str(error))
        raise
    finally:
        result['cleanup_confirmed']=stop(expected_unit=record['unit'],expected_invocation=record['invocation'])['cleanup_confirmed']
        atomic_json(receipt,result)
        print(json.dumps(result,indent=1))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--session',type=Path,required=True)
    parser.add_argument('--save',type=Path,required=True)
    parser.add_argument('--seconds',type=int,default=420)
    args=parser.parse_args()
    record=json.loads(args.session.read_text())
    if record.get('scope')!='development':raise SystemExit('Private development session required')
    asyncio.run(run(args,record))
