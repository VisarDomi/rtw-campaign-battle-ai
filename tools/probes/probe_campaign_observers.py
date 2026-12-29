#!/usr/bin/env python3
"""Compare owned leader traits and charted terrain with independent native memory."""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import select
import struct
import subprocess
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2] / 'src'))
from eb_ai.campaign.bootstrap import load_campaign
from eb_ai.campaign.client import CampaignClient
from eb_ai.campaign.controller import CampaignController
from eb_ai.campaign.validation import end_human_turn
from eb_ai.storage.receipt import atomic_json
from eb_ai.runtime.session import ROOT,start,stop,properties,boot_binding


def expand(runs,total):
    result=bytearray()
    for value,count in runs:
        if type(value)is not int or type(count)is not int or value not in (0,1,2) or not 1<=count<=total-len(result):
            raise RuntimeError('Unqualified observer RLE')
        result.extend(bytes([value])*count)
    if len(result)!=total:raise RuntimeError('Incomplete observer RLE')
    return bytes(result)


def inspect_terrain(record,context,vision,*,observer_faction=None):
    before=properties(record['unit'])
    if before.get('ActiveState')!='active' or before.get('InvocationID')!=record['invocation'] or record['boot']['id']!=boot_binding()['id']:
        raise RuntimeError('Exact observer game invocation/boot is not active')
    candidates=[]
    for line in subprocess.check_output(['wmctrl','-lp'],text=True).splitlines():
        parts=line.split(None,4)
        if len(parts)==5 and parts[4]=='Rome: Total War - Alexander' and before['ControlGroup'] in Path('/proc',parts[2],'cgroup').read_text():candidates.append(int(parts[2]))
    if len(candidates)!=1:raise RuntimeError('One exact owned native window required')
    pid=candidates[0];pidfd=os.pidfd_open(pid);fd=os.open(f'/proc/{pid}/mem',os.O_RDONLY)
    def raw(a,n):
        value=os.pread(fd,n,a)
        if len(value)!=n:raise RuntimeError('Short independent observer read')
        return value
    def u(a):return struct.unpack('<I',raw(a,4))[0]
    try:
        campaign=u(u(0x27381f0));faction=u(campaign+0x22c);turn=u(campaign+0x24c)
        if (u(faction+0xa0),turn)!=(context['faction'],context['turn']):raise RuntimeError('Observer context changed')
        observer=faction if observer_faction is None else u(campaign+0x1bc+4*observer_faction)
        if observer_faction is not None and (not 0<=observer_faction<21 or u(observer+0xa0)!=observer_faction):raise RuntimeError('Independent observer faction binding differs')
        view=u(observer+0x184);width=u(view+4);height=u(view+8);total=width*height
        game_map=u(0x2738314);tiles=u(game_map+0x48)
        if not 1<=total<=512*512 or (width,height)!=(vision['width'],vision['height']) or (u(game_map+0x2c),u(game_map+0x30))!=(width,height):raise RuntimeError('Observer map bounds differ')
        fog=raw(u(view),total);terrain=raw(tiles,total*0x34)
        expected_fog=bytes(min(v,2) for v in fog)
        expected_land=bytes(0 if not fog[i] else 2 if terrain[i*0x34+0xa] else 1 for i in range(total))
        if expand(vision['runs'],total)!=expected_fog or expand(vision['terrain_runs'],total)!=expected_land:raise RuntimeError('Native observer differs from independent exact fog/land bytes')
        if raw(u(view),total)!=fog or (u(campaign+0x22c),u(campaign+0x24c))!=(faction,turn):raise RuntimeError('Observer boundary or fog changed during inspection')
        after=properties(record['unit'])
        if select.select([pidfd],[],[],0)[0] or any(after.get(k)!=before.get(k) for k in ('InvocationID','ControlGroup','ActiveState','MainPID')):raise RuntimeError('Owned observer game changed during inspection')
        return {'cells':total,'fog_sha256':hashlib.sha256(expected_fog).hexdigest(),
            'charted_terrain_sha256':hashlib.sha256(expected_land).hexdigest(),'fog_matched':True,'terrain_matched':True,
            'unexplored_cells_with_terrain':sum(not expected_fog[i] and bool(expected_land[i]) for i in range(total))}
    finally:os.close(fd);os.close(pidfd)


async def run(args):
    record=start(ROOT/'runtime/battle-ai/images/live-v1/RomeTW-ALX.exe',args.dll,seconds=600,
        control=False,port=7778,mode='sp',campaign_observe=True,campaign_factions='all-npc',
        autoresolve_all=True,test_human_turns=1,reject_player_family=True)
    case=Path(record['run']);binding=ROOT/'runtime/battle-ai/observers-probe-start.json';atomic_json(binding,record)
    result={'phase':'running','unit':record['unit'],'invocation':record['invocation'],'model_calls':0};auto=None
    print(json.dumps({'case':str(case),'binding':str(binding)}),flush=True)
    try:
        (case/'mutable/EB/saves/AI_observers.sav').write_bytes(args.seed.read_bytes())
        async with asyncio.timeout(480),CampaignClient(record,case/'campaign-transport') as client:
            auto=asyncio.create_task(client.autoresolve_unmanaged_battles())
            await load_campaign(client,binding,'AI_observers.sav',ROOT/'battle-ai/tools/start_campaign.py')
            while not client.campaign_state:await asyncio.sleep(.1)
            state=client.campaign_state
            await end_human_turn(client,human=state['faction'],turn=state['turn'],expected_count=1,limit=1,
                receipt_path=case/'blocked-player-end.json')
            context=await asyncio.wait_for(client.ready.get(),120)
            while not context.get('managed'):context=await asyncio.wait_for(client.ready.get(),120)
            controller=CampaignController(client,case/'probe-controller',turn_seconds=60)
            await controller.await_interactive_map(context)
            result['context']=context;result['native_leader']=await client.request(context,'leader_traits')
            result['vision']=await client.request(context,'vision')
            audit=case/'independent-leaders.json'
            process=await asyncio.create_subprocess_exec('/usr/bin/python3',str(ROOT/'battle-ai/tools/read_campaign.py'),
                '--session',str(binding),'--output',str(audit),'--leader-traits',stdout=asyncio.subprocess.DEVNULL)
            if await process.wait()!=0:raise RuntimeError('Independent leader audit failed')
            expected=next(x for x in json.loads(audit.read_text())['leaders']['leaders'] if x['faction']==context['faction'])
            observed=result['native_leader']
            if (expected['phase'],expected['traits'])!=(observed['phase'],observed['traits']):raise RuntimeError('Owned leader traits differ from the independent source-qualified reader')
            result['terrain_inspection']=inspect_terrain(record,context,result['vision'])
            result.update(phase='owned-observers-qualified',leader_traits_matched=True)
    except BaseException as error:
        result.update(phase='failed',error=type(error).__name__+': '+str(error))
    finally:
        if auto:auto.cancel();await asyncio.gather(auto,return_exceptions=True)
        atomic_json(case/'observers-probe.json',result)
        result['cleanup_confirmed']=stop(expected_unit=record['unit'],expected_invocation=record['invocation'])['cleanup_confirmed']
        atomic_json(case/'observers-probe.json',result)
    print(json.dumps({k:result.get(k) for k in ('phase','error','cleanup_confirmed')}),flush=True)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--seed',type=Path,required=True);parser.add_argument('--dll',type=Path,required=True)
    result=asyncio.run(run(parser.parse_args()))
    sys.exit(0 if result['phase']=='owned-observers-qualified' and result['cleanup_confirmed'] else 1)
