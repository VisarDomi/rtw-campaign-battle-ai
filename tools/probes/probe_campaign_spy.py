#!/usr/bin/env python3
"""One bounded private stock spy mission, preserving native chance and result."""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[2] / 'src'))
from eb_ai.campaign.bootstrap import load_campaign
from eb_ai.campaign.client import CampaignClient
from eb_ai.campaign.controller import CampaignController
from eb_ai.campaign.validation import end_human_turn
from eb_ai.storage.receipt import atomic_json
from eb_ai.runtime.session import ROOT,start,stop,properties


def inspect_information_layout(record,target):
    """Diagnostic only: no raw layout/hidden memory is passed to a model."""
    before=properties(record['unit']);pids=[]
    if before.get('ActiveState')!='active' or before.get('InvocationID')!=record['invocation']:raise RuntimeError('Exact inspection invocation is not active')
    for line in subprocess.check_output(['wmctrl','-lp'],text=True).splitlines():
        fields=line.split(None,4)
        if len(fields)==5 and fields[4]=='Rome: Total War - Alexander' and before['ControlGroup'] in Path('/proc',fields[2],'cgroup').read_text():pids.append(int(fields[2]))
    if len(pids)!=1:raise RuntimeError('Exact owned inspection window is missing')
    pidfd=os.pidfd_open(pids[0]);memory=os.open('/proc/'+str(pids[0])+'/mem',os.O_RDONLY)
    def raw(address,count):return os.pread(memory,count,address)
    def u(address):return struct.unpack('<I',raw(address,4))[0]
    try:
        city=target['identity'];vtable=u(city);selector=u(0x2738480)
        result={'scope':'private source-layout diagnosis only','city_identity':city,'city_vtable':hex(vtable),
            'city_methods':{hex(off):hex(u(vtable+off)) for off in range(0xa8,0xd0,4)},
            'city_a8_180':raw(city+0xa8,0x180-0xa8).hex(),'card_count':u(selector+0x3c)}
        campaign=u(u(0x27381f0));viewer=u(u(campaign+0x22c)+0xa0);army=u(city+0x40);total=u(army+0x64) if army else 0
        if total>20:raise RuntimeError('Unqualified diagnostic garrison count')
        result['native_garrison_count']=total;result['native_unit_disclosures']=[]
        for i in range(total):
            unit=u(u(army+0x5c)+4*i);name=raw(u(u(unit+0x50)),192).split(b'\0')[0].decode('ascii')
            result['native_unit_disclosures'].append({'type':name,'campaign_soldiers':u(unit+0x280),
                'native_level':struct.unpack('<b',raw(unit+0x10+viewer,1))[0]})
        manager=u(0x2738488);count=u(manager+0x20);roots=[]
        if count>256:raise RuntimeError('Unqualified UI root count')
        for i in range(count):
            root=u(u(manager+0x18)+4*i)
            try:name=raw(u(root+0x1c),96).split(b'\0')[0].decode('ascii')
            except (OSError,UnicodeError):continue
            if name=='enemy_settlement_info_scroll':roots.append({'identity':root,'vtable':hex(u(root)),
                'city_handle':u(root+0x304),'data_2dc_3dc':raw(root+0x2dc,0x100).hex()})
        result['enemy_roots']=roots
        after=properties(record['unit'])
        if any(before.get(k)!=after.get(k) for k in ('ActiveState','InvocationID','MainPID')):raise RuntimeError('Inspection epoch changed')
        return result
    finally:os.close(memory);os.close(pidfd)


async def run(args):
    record=start(ROOT/'runtime/battle-ai/images/live-v1/RomeTW-ALX.exe',args.dll,seconds=600,
        control=False,port=7778,mode='sp',campaign_observe=True,campaign_factions='all-npc',
        autoresolve_all=True,test_human_turns=1,reject_player_family=True)
    case=Path(record['run']);binding=ROOT/'runtime/battle-ai/spy-probe-start.json';atomic_json(binding,record)
    result={'phase':'running','unit':record['unit'],'invocation':record['invocation'],'model_calls':0,
        'native_rng_modified':False,'exact_hidden_defence_odds_exposed':False};auto=None
    print(json.dumps({'case':str(case),'binding':str(binding)}),flush=True)
    try:
        data=args.seed.read_bytes();result['seed_sha256']=hashlib.sha256(data).hexdigest()
        (case/'mutable/EB/saves/AI_spy.sav').write_bytes(data)
        atomic_json(case/'spy-probe.json',result)
        async with asyncio.timeout(480),CampaignClient(record,case/'campaign-transport') as client:
            auto=asyncio.create_task(client.autoresolve_unmanaged_battles())
            await load_campaign(client,binding,'AI_spy.sav',ROOT/'battle-ai/tools/start_campaign.py')
            while not client.campaign_state:await asyncio.sleep(.1)
            state=client.campaign_state
            await end_human_turn(client,human=state['faction'],turn=state['turn'],expected_count=1,limit=1,
                receipt_path=case/'blocked-player-end.json')
            controller=CampaignController(client,case/'probe-controller',turn_seconds=60)
            while True:
                context=await asyncio.wait_for(client.ready.get(),120)
                if not context.get('managed'):
                    if context.get('human_turn'):raise RuntimeError('No eligible visible spy mission in this bounded season')
                    continue
                await controller.await_interactive_map(context)
                characters=(await client.request(context,'characters'))['characters']
                targets=(await client.request(context,'nearby_targets'))['targets']
                pairs=[(max(abs(a['x']-t['x']),abs(a['y']-t['y'])),a,t)
                    for a in characters if a['kind']==0 and a['movement']>64
                    for t in targets if t['kind']=='city' and max(abs(a['x']-t['x']),abs(a['y']-t['y']))<=16]
                if not pairs:
                    await controller.execute(context,{'kind':'end_turn'});continue
                distance,actor,target=min(pairs,key=lambda p:p[0]);result.update(context=context,actor=actor,target=target,distance=distance)
                if args.inspect_intel:result['information_layout_before']=inspect_information_layout(record,target)
                await client.request(context,'select_character',character=actor['id'])
                await asyncio.sleep(.2)
                before=len(client.agent_results)
                result['request']=await client.request(context,'spy_city',character=actor['id'],identity=actor['identity'],
                    target_faction=target['faction'],target=target['id'],target_identity=target['identity'],require_ok=False)
                atomic_json(case/'spy-probe.json',result)
                if not result['request'].get('ok'):raise RuntimeError('Spy mission refused; no replay')
                async with asyncio.timeout(120):
                    while True:
                        client.agent_changed.clear()
                        event=next((e for e in client.agent_results[before:] if e['owner']==context['faction'] and
                            e['actor_record_identity']==actor['named_record_identity']),None)
                        if event:break
                        try:await asyncio.wait_for(client.agent_changed.wait(),1)
                        except TimeoutError:
                            if client.failed.is_set():raise client.failure or RuntimeError('Owned game failed')
                            observed=(await client.request(context,'characters'))['characters']
                            current=next((c for c in observed if c['named_record_identity']==actor['named_record_identity']),None)
                            ui=await client.request(context,'ui_state')
                            result.setdefault('observations',[]).append({'actor':current,'ui':ui})
                            atomic_json(case/'spy-probe.json',result)
                result['native_result']=event
                result['characters_after']=(await client.request(context,'characters'))['characters']
                result['actor_survived']=any(c['named_record_identity']==actor['named_record_identity'] for c in result['characters_after'])
                result['ui_after']=await client.request(context,'ui_state')
                if args.inspect_intel:result['information_layout_after']=inspect_information_layout(record,target)
                result['contacts_after']=await client.request(context,'nearby_targets')
                if args.inspect_intel and event['native_result']>0:
                    from collections import Counter
                    perceived=next(t for t in result['contacts_after']['targets'] if t['kind']=='city' and t['identity']==target['identity'])
                    intel=perceived.get('military_intel')
                    if intel is not None:
                        source=result['information_layout_after'];known=[u for u in source['native_unit_disclosures'] if u['native_level']==3]
                        if Counter((u['type'],u['campaign_soldiers']) for u in known)!=Counter((u['type'],u['campaign_soldiers']) for u in intel['known_units']):raise RuntimeError('Disclosure policy exposed or omitted full-known unit details')
                        if intel['active_own_spy'] and intel['unit_slots']!=source['card_count']:raise RuntimeError('Perceived garrison count differs from native displayed cards')
                        result['native_intelligence_matched']=True
                if args.check_return:
                    if any(r['name']=='enemy_settlement_info_scroll' for r in result['ui_after']['roots']):
                        result['close_info']=await client.request(context,'close_enemy_panel')
                        await asyncio.sleep(.2)
                    result['end_npc']=await controller.execute(context,{'kind':'end_turn'})
                    result['next_boundary']=await asyncio.wait_for(client.ready.get(),60)
                    if result['next_boundary']['serial']<=context['serial']:raise RuntimeError('Spy episode did not leave its NPC boundary')
                result['phase']='native-spy-episode-qualified'
                break
    except BaseException as error:
        result.update(phase='failed',error=type(error).__name__+': '+str(error))
    finally:
        if auto:
            auto.cancel();await asyncio.gather(auto,return_exceptions=True)
        atomic_json(case/'spy-probe.json',result)
        result['cleanup_confirmed']=stop(expected_unit=record['unit'],expected_invocation=record['invocation'])['cleanup_confirmed']
        atomic_json(case/'spy-probe.json',result)
    print(json.dumps({k:result.get(k) for k in ('phase','error','cleanup_confirmed')}),flush=True)
    return 0 if result['phase']=='native-spy-episode-qualified' and result['cleanup_confirmed'] else 1


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seed',type=Path,required=True);parser.add_argument('--dll',type=Path,required=True)
    parser.add_argument('--inspect-intel',action='store_true',help='Private memory-layout diagnosis; never forwarded to a game model')
    parser.add_argument('--check-return',action='store_true',help='Also qualify closing the native report and ending this NPC turn')
    sys.exit(asyncio.run(run(parser.parse_args())))
