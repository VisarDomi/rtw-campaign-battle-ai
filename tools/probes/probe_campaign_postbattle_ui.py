#!/usr/bin/env python3
"""Reproduce the fresh Saka post-autoresolve UI transition without model calls."""
import argparse
import asyncio
import json
import hashlib
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2] / 'src'))
from eb_ai.campaign.bootstrap import load_campaign
from eb_ai.campaign.client import CampaignClient
from eb_ai.campaign.controller import CampaignController
from eb_ai.campaign.validation import end_human_turn
from eb_ai.campaign.policies import snapshot as policy_snapshot,require_model_ownership
from eb_ai.storage.receipt import atomic_json
from eb_ai.runtime.session import ROOT,start,stop
from campaign_probe_memory import owned_memory


async def run(args):
    r=start(ROOT/'runtime/battle-ai/images/live-v1/RomeTW-ALX.exe',args.dll,seconds=600,control=False,port=7778,
        mode='sp',campaign_observe=True,campaign_factions='all-npc',autoresolve_all=True,test_human_turns=1,reject_player_family=True)
    case=Path(r['run']);binding=ROOT/'runtime/battle-ai/postbattle-ui-probe-start.json';atomic_json(binding,r)
    result={'phase':'running','fixture_only':True,'model_calls':0,'snapshots':[]};auto=None
    atomic_json(case/'postbattle-ui-probe.json',result);print(json.dumps({'case':str(case)}),flush=True)
    try:
        (case/'mutable/EB/saves/AI_postbattle.sav').write_bytes(args.seed.read_bytes())
        async with asyncio.timeout(480),CampaignClient(r,case/'campaign-transport') as client:
            auto=asyncio.create_task(client.autoresolve_unmanaged_battles())
            await load_campaign(client,binding,'AI_postbattle.sav',ROOT/'battle-ai/tools/start_campaign.py')
            while not client.campaign_state:await asyncio.sleep(.1)
            initial=client.campaign_state
            if args.verify_policies:
                with owned_memory(r,initial) as (read,_,__):result['initial_policies']=policy_snapshot(read)
            await end_human_turn(client,human=initial['faction'],turn=initial['turn'],expected_count=1,limit=1,receipt_path=case/'blocked-player-end.json')
            while True:
                context=await asyncio.wait_for(client.ready.get(),120)
                if context.get('managed'):break
            if context['faction']!=9:raise RuntimeError('Exact fresh Saka fixture was not the first managed faction')
            controller=CampaignController(client,case/'probe-controller',turn_seconds=180)
            await controller.settle_encounter(context);await controller.await_interactive_map(context)
            async def inspect(label):
                ui=await client.request(context,'ui_state')
                encounter=await client.request(context,'encounter')
                characters=(await client.request(context,'characters'))['characters']
                cities=await client.request(context,'cities')
                with owned_memory(r,context) as (read,u,campaign):
                    value={'label':label,'viewer':u(u(0x2738340)),'current':u(u(campaign+0x22c)+0xa0),
                        'cursor_mode':u(0x27421c4),'cursor_flags':u(0x27421e8),'ui':ui,'encounter':encounter,
                        'owned_cities':[c['name'] for c in cities['cities']],'treasury':cities['money']}
                    queue=u(0x2738348)+0x6c;queued=u(queue+8)
                    if queued>512:raise RuntimeError('Native movement queue bound differs')
                    identities=[u(u(queue)+4*i) for i in range(queued)]
                    value['movement_queue']=[{'identity':identity,'owned_character':next((a for a in characters if a['identity']==identity),None)} for identity in identities]
                    value['ui_interactive_raw']=read(u(0x2740ccc)+0x128,1)[0]
                    value['battle_count_raw']=u(u(0x2738338)+4)
                    manager=u(0x2738488);count=u(manager+0x20);array=u(manager+0x18)
                    if count>256:raise RuntimeError('Native UI registry bound differs')
                    value['named_controls']=[]
                    for index in range(count):
                        widget=u(array+4*index);name_ptr=u(widget+0x1c)
                        name=read(name_ptr,96).split(b'\0',1)[0].decode('ascii',errors='replace') if name_ptr else ''
                        if name not in ('end_turn','construction_button','recruitment_button'):continue
                        parents=[];parent=widget
                        while parent and len(parents)<32:
                            parents.append({'identity':parent,'vtable':u(parent),'flags':read(parent+0x28,1)[0],
                                'close_method':u(u(parent)+0x15c),'context_raw':u(parent+0x2dc)})
                            parent=u(parent+0x48)
                        value['named_controls'].append({'name':name,'identity':widget,'flags':read(widget+0x28,1)[0],
                            'default_action':u(u(widget)+0xcc),'parents':parents})
                result['snapshots'].append(value);atomic_json(case/'postbattle-ui-probe.json',result)
            await inspect('before-attacks')
            for name,town in [('Aryandes','Chach'),('Oxyboakes','Sulek')]:
                actors=(await client.request(context,'characters'))['characters'];targets=(await client.request(context,'nearby_targets'))['targets']
                actor=next(a for a in actors if a['name'].split()[0]==name and a['leading_units'])
                target=next(t for t in targets if t['kind']=='city' and t['name']==town)
                result.setdefault('orders',[]).append(await controller.execute(context,{'kind':'attack','identity':actor['identity'],'name':actor['name'],'target':target}))
                if args.verify_policies:
                    result.setdefault('policy_bindings',[]).append(await controller.await_interactive_map(context))
                    with owned_memory(r,context) as (read,_,__):policies=policy_snapshot(read)
                    current=next(f for f in policies['factions'] if f['faction']==context['faction'])
                    if any(c['auto_build_raw'] or c['auto_recruit_raw'] for c in current['cities']):raise RuntimeError('Captured model city retained native automation')
                    result.setdefault('policies_after_capture',[]).append(current)
                await inspect('after-'+town)
            for index in range(args.hold_seconds):await asyncio.sleep(1);await inspect('settle-'+str(index+1))
            if args.settle_late:
                result['late_encounters']=await controller.settle_encounter(context)
                for index in range(5):await asyncio.sleep(.5);await inspect('after-late-settle-'+str(index+1))
                result['owned_cities_after_late_settle']=(await client.request(context,'cities'))['cities']
            if args.refresh_view:
                result['refresh']=await client.request(context,'refresh_managed_campaign_view',require_ok=False)
                for index in range(5):await asyncio.sleep(.5);await inspect('after-refresh-'+str(index+1))
            if args.poll_hud:
                async def world():
                    packets={}
                    for action in ('cities','armies','characters','vision','structures','diplomacy'):
                        packet=await client.request(context,action);packets[action]={k:v for k,v in packet.items() if k not in ('type','request','ok')}
                    return packets
                before=await world()
                result['poll_hud']=await client.request(context,'poll_managed_postbattle_hud',require_ok=False)
                after=await world();result['hud_poll_observed_world_unchanged']=before==after
                result['hud_poll_world_sha256']=hashlib.sha256(json.dumps(before,sort_keys=True).encode()).hexdigest()
                if before!=after:raise RuntimeError('Native HUD condition poll changed the observed campaign world')
                for index in range(5):await asyncio.sleep(.5);await inspect('after-hud-poll-'+str(index+1))
                if result['snapshots'][-1]['ui']['end_turn_ready']:
                    city=(await client.request(context,'cities'))['cities'][0]
                    await controller.prepare_city(context,city)
                    result['poll_selected_city']=await client.request(context,'poll_managed_postbattle_hud',require_ok=False)
                    catalog=await controller.paid_catalog(context,city,'build',prepared=True)
                    result['construction_catalog_after_poll']={'city':city['name'],'options':len(catalog['options'])}
                    await controller.execute(context,{'kind':'end_turn'})
                    next_context=await asyncio.wait_for(client.ready.get(),120)
                    if next_context['serial']<=context['serial']:raise RuntimeError('HUD poll did not permit an actual next-faction handoff')
                    result['next_faction']=next_context
            if args.verify_handoff:
                result['interactive_return']=await controller.await_interactive_map(context)
                city=(await client.request(context,'cities'))['cities'][0]
                catalog=await controller.paid_catalog(context,city,'build')
                result['construction_catalog_after_complete_chain']={'city':city['name'],'options':len(catalog['options'])}
                await controller.execute(context,{'kind':'end_turn'})
                next_context=await asyncio.wait_for(client.ready.get(),120)
                if next_context['serial']<=context['serial']:raise RuntimeError('Complete encounter did not permit actual native turn handoff')
                result['next_faction']=next_context
            if args.verify_policies:
                if not args.verify_handoff:raise RuntimeError('Capture policy proof requires the actual next-faction handoff')
                completed={context['faction']};ready=next_context
                while not ready.get('human_turn'):
                    if ready.get('managed'):
                        if ready['faction'] in completed:raise RuntimeError('Duplicate faction in policy rotation')
                        await controller.await_interactive_map(ready)
                        await controller.execute(ready,{'kind':'end_turn'});completed.add(ready['faction'])
                    ready=await asyncio.wait_for(client.ready.get(),120)
                with owned_memory(r,ready) as (read,_,__):final=policy_snapshot(read)
                require_model_ownership(final,initial['faction'],completed)
                original=next(f for f in result['initial_policies']['factions'] if f['faction']==initial['faction'])
                human=next(f for f in final['factions'] if f['faction']==initial['faction'])
                if human!=original:raise RuntimeError('Model policy retention changed original-human settings')
                if len(completed)!=19 or ready['turn']!=initial['turn']+1:raise RuntimeError('Policy proof did not complete one exact19-faction season')
                result.update(final_policies=final,completed_factions=sorted(completed),human_policies_unchanged=True)
            result['phase']='observed'
    except BaseException as error:result.update(phase='failed',error=type(error).__name__+': '+str(error))
    finally:
        if auto:auto.cancel();await asyncio.gather(auto,return_exceptions=True)
        result['cleanup_confirmed']=stop(expected_unit=r['unit'],expected_invocation=r['invocation'])['cleanup_confirmed']
        atomic_json(case/'postbattle-ui-probe.json',result);print(json.dumps({k:result.get(k) for k in ('phase','error','cleanup_confirmed')}),flush=True)
    return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--seed',type=Path,required=True);p.add_argument('--dll',type=Path,required=True)
    p.add_argument('--refresh-view',action='store_true',help='One stock same-faction view-rebind candidate after observed postbattle results')
    p.add_argument('--hold-seconds',type=int,choices=(5,30,60,120),default=5,help='Finite owned postbattle observation window, inside the unchanged hard case bound')
    p.add_argument('--poll-hud',action='store_true',help='Test the exact stock end-turn condition recalculation after the observed postbattle transition')
    p.add_argument('--settle-late',action='store_true',help='Service the delayed real encounter after the observation window with existing exact native choices')
    p.add_argument('--verify-handoff',action='store_true',help='Require normal construction catalog and actual next faction after both complete battle chains')
    p.add_argument('--verify-policies',action='store_true',help='Require captured-city manual policies,19-faction rotation and unchanged original-human policies')
    result=asyncio.run(run(p.parse_args()));sys.exit(0 if result['phase']=='observed' and result['cleanup_confirmed'] else 1)
