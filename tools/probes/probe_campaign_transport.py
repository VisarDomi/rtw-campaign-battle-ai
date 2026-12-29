#!/usr/bin/env python3
"""Bounded real-game read-only RPC latency/parity sample; no player turn ends."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import statistics
import sys
import time
sys.path.insert(0,str(Path(__file__).resolve().parents[2] / 'src'))
from eb_ai.campaign.bootstrap import load_campaign
from eb_ai.campaign.client import CampaignClient
from eb_ai.campaign.controller import CampaignController
from eb_ai.storage.receipt import atomic_json
from eb_ai.runtime.session import ROOT,start,stop


def summary(values):
    ordered=sorted(values)
    return {'count':len(values),'mean':statistics.mean(values),'median':statistics.median(values),
        'p95':ordered[min(len(ordered)-1,int(.95*len(ordered)))],'min':ordered[0],'max':ordered[-1]}


async def run(args):
    record=start(ROOT/'runtime/battle-ai/images/live-v1/RomeTW-ALX.exe',args.dll,seconds=args.seconds,
        control=False,port=7778,mode='sp',campaign_observe=True,campaign_factions='all-npc',
        autoresolve_all=True,test_human_turns=1,reject_player_family=True)
    case=Path(record['run']);binding=ROOT/'runtime/battle-ai/transport-probe-start.json';atomic_json(binding,record)
    result={'phase':'running','unit':record['unit'],'invocation':record['invocation'],'model_calls':0,
        'automatic_human_turns':0,'strategic_orders':0,'samples':args.samples,'expected_wakeup':bool(args.expect_wakeup)};auto=None
    print(json.dumps({'case':str(case),'binding':str(binding)}),flush=True)
    try:
        (case/'mutable/EB/saves/AI_transport.sav').write_bytes(args.seed.read_bytes())
        async with asyncio.timeout(args.seconds-30),CampaignClient(record,case/'campaign-transport') as client:
            auto=asyncio.create_task(client.autoresolve_unmanaged_battles())
            await load_campaign(client,binding,'AI_transport.sav',ROOT/'battle-ai/tools/start_campaign.py')
            while not client.campaign_state:await asyncio.sleep(.1)
            context=dict(client.campaign_state)
            if context.get('managed') or not context.get('player_controlled'):raise RuntimeError('Transport sample must stay in the original private human turn')
            if client.ipc_wakeup_supported!=bool(args.expect_wakeup):raise RuntimeError('Native IPC wakeup admission differs from this sample')
            controller=CampaignController(client,case/'probe-controller',turn_seconds=60)
            await controller.await_interactive_map(context)
            async def audit(name):
                path=case/name
                process=await asyncio.create_subprocess_exec('/usr/bin/python3',str(ROOT/'battle-ai/tools/read_campaign.py'),
                    '--session',str(binding),'--output',str(path),'--details','--leader-traits',stdout=asyncio.subprocess.DEVNULL)
                if await process.wait()!=0:raise RuntimeError('Independent transport parity audit failed')
                return json.loads(path.read_text())['snapshot']
            before=await audit('transport-before.json')
            players=[f['id'] for f in before['factions'] if f['player_controlled']]
            if players!=[context['faction']] or before['current_faction']!=context['faction']:raise RuntimeError('One original private human faction must own the idle sample')
            durations=[];digest=None
            for index in range(args.samples+10):
                began=time.monotonic();reply=await client.request(context,'status');elapsed=time.monotonic()-began
                if reply['test_human_ends']!=0:raise RuntimeError('Read-only transport sample advanced the human turn')
                body={k:v for k,v in reply.items() if k not in ('request','thread')}
                value=hashlib.sha256(json.dumps(body,sort_keys=True,separators=(',',':')).encode()).hexdigest()
                if digest is not None and digest!=value:raise RuntimeError('Read-only native status response changed during the sample')
                digest=value
                if index>=10:durations.append(elapsed)
            after=await audit('transport-after.json')
            if before!=after:raise RuntimeError('Observed campaign state changed during read-only transport measurement')
            from eb_ai.storage.session_store import timing_records
            metrics=timing_records(case/'campaign-transport')
            native=[m['native_wait_seconds'] for m in metrics if m['action']=='status'][-args.samples:]
            result.update(phase='read-only-transport-qualified',wakeup_active=client.ipc_wakeup_supported,
                complete_request_seconds=summary(durations),native_wait_seconds=summary(native),response_sha256=digest,
                campaign_state_unchanged=True,turn=context['turn'])
    except BaseException as error:
        result.update(phase='failed',error=type(error).__name__+': '+str(error))
    finally:
        if auto:auto.cancel();await asyncio.gather(auto,return_exceptions=True)
        atomic_json(case/'transport-probe.json',result)
        result['cleanup_confirmed']=stop(expected_unit=record['unit'],expected_invocation=record['invocation'])['cleanup_confirmed']
        atomic_json(case/'transport-probe.json',result)
    print(json.dumps({k:result.get(k) for k in ('phase','error','cleanup_confirmed')}),flush=True)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--seed',type=Path,required=True);parser.add_argument('--dll',type=Path,required=True)
    parser.add_argument('--samples',type=int,required=True);parser.add_argument('--seconds',type=int,required=True);parser.add_argument('--expect-wakeup',type=int,choices=(0,1),required=True)
    args=parser.parse_args()
    if not 100<=args.samples<=1000 or not 300<=args.seconds<=3600:parser.error('Bounded100..1000 samples and300..3600 seconds required')
    result=asyncio.run(run(args))
    sys.exit(0 if result['phase']=='read-only-transport-qualified' and result['cleanup_confirmed'] else 1)
