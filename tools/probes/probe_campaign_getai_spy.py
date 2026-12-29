#!/usr/bin/env python3
"""Observe the fresh Getai Kallatis spy task, optionally after a legal siege."""
import argparse
import asyncio
import json
import subprocess
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2] / 'src'))
from eb_ai.campaign.bootstrap import load_campaign
from eb_ai.campaign.client import CampaignClient
from eb_ai.campaign.controller import CampaignController
from eb_ai.campaign.validation import end_human_turn
from eb_ai.storage.receipt import atomic_json
from eb_ai.runtime.session import ROOT,start,stop
from campaign_probe_memory import owned_memory


async def run(args):
    r=start(ROOT/'runtime/battle-ai/images/live-v1/RomeTW-ALX.exe',args.dll,seconds=900,control=False,port=7778,
        mode='sp',campaign_observe=True,campaign_factions='all-npc',autoresolve_all=True,test_human_turns=1,reject_player_family=True,prepared_runtime=args.prepared_runtime)
    case=Path(r['run']);binding=ROOT/'runtime/battle-ai/getai-spy-probe-start.json';atomic_json(binding,r)
    result={'phase':'running','model_calls':0,'fixture_only':True,'siege_first':args.siege_first,'snapshots':[]};auto=None
    atomic_json(case/'getai-spy-probe.json',result);print(json.dumps({'case':str(case)}),flush=True)
    try:
        (case/'mutable/EB/saves/AI_getai_spy.sav').write_bytes(args.seed.read_bytes())
        async with asyncio.timeout(780),CampaignClient(r,case/'campaign-transport') as client:
            auto=asyncio.create_task(client.autoresolve_unmanaged_battles())
            await load_campaign(client,binding,'AI_getai_spy.sav',ROOT/'battle-ai/tools/start_campaign.py')
            if args.prepared_runtime:
                pid=json.loads((case/'campaign-start.json').read_text())['native_pid']
                mounts=[]
                for line in Path('/proc',str(pid),'mountinfo').read_text().splitlines():
                    fields=line.split()
                    if fields[4] in ('/usr','/overrides',str(args.prepared_runtime.resolve().parent)):
                        mounts.append({'root':fields[3],'target':fields[4],'options':fields[5]})
                if not any(m['target']=='/usr' and 'ro' in m['options'].split(',') for m in mounts) or not any(m['target']==str(args.prepared_runtime.resolve().parent) and 'ro' in m['options'].split(',') for m in mounts):
                    raise RuntimeError('Actual prepared runtime and asset-pool read-only mounts were not observed')
                result['runtime_mounts']=mounts;atomic_json(case/'getai-spy-probe.json',result)
                result['runtime_resources']=dict(line.split('=',1) for line in subprocess.check_output(
                    ['systemctl','--user','show',r['unit'],'-p','MemoryMax','-p','MemorySwapMax','-p','TasksMax','-p','CPUQuotaPerSecUSec','-p','AllowedCPUs'],text=True,timeout=5).splitlines())
            while not client.campaign_state:await asyncio.sleep(.1)
            initial=client.campaign_state
            await end_human_turn(client,human=initial['faction'],turn=initial['turn'],expected_count=1,limit=1,receipt_path=case/'blocked-player-end.json')
            controller=CampaignController(client,case/'probe-controller',turn_seconds=180)
            while True:
                context=await asyncio.wait_for(client.ready.get(),120)
                if not context.get('managed'):continue
                await controller.settle_encounter(context);await controller.await_interactive_map(context)
                if context['faction']==args.faction:break
                await controller.execute(context,{'kind':'end_turn'})
            if args.quote_demolition:
                async def world():
                    values={}
                    for action in ('cities','armies','characters','vision','structures','diplomacy'):
                        packet=await client.request(context,action);values[action]={k:v for k,v in packet.items() if k not in ('type','request','ok')}
                    return values
                before=await world();city=before['cities']['cities'][0]
                first=await client.request(context,'demolition_options',city=city['id'])
                second=await client.request(context,'demolition_options',city=city['id']);after=await world()
                if before!=after or {k:v for k,v in first.items() if k!='request'}!={k:v for k,v in second.items() if k!='request'} or first.get('execution_admitted') is not client.demolition_supported:
                    raise RuntimeError('Read-only native demolition quotes changed world state or admitted execution')
                result.update(demolition_quotes=first,demolition_readonly_world_unchanged=True)
            if args.siege_first:
                actors=(await client.request(context,'characters'))['characters'];targets=(await client.request(context,'nearby_targets'))['targets']
                actor=next(a for a in actors if a['name'].split()[0]=='Oroles');target=next(t for t in targets if t.get('name')==args.target)
                result['siege']=await controller.execute(context,{'kind':'attack','identity':actor['identity'],'name':actor['name'],'target':target})
            actors=(await client.request(context,'characters'))['characters'];targets=(await client.request(context,'nearby_targets'))['targets']
            actor=next(a for a in actors if a['name'].split()[0]==args.actor);target=next(t for t in targets if t.get('name')==args.target)
            result.update(context=context,actor=actor,target=target);old=len(client.agent_results)
            if args.expect_stopped:
                result['host_outcome']=await controller.execute(context,{'kind':'spy','identity':actor['identity'],
                    'name':actor['name'],'actor_record_identity':actor['named_record_identity'],'target':target})
                outcome=result['host_outcome']
                if outcome.get('mission_status')!='not-started' or outcome.get('mission_pending') or outcome.get('native_result') is not None or not outcome.get('replan_required'):
                    raise RuntimeError('Host did not preserve the actual stopped-approach disposition')
                with owned_memory(r,context) as (read,u,campaign):
                    queue=u(0x2738348)+0x6c;count=u(queue+8)
                    if count>512:raise RuntimeError('Independent movement queue bound differs')
                    member=actor['identity'] in [u(u(queue)+4*i) for i in range(count)]
                    evidence={'owner_matches':u(actor['identity']+0x16c)==actor['identity'],
                        'task_top':u(actor['identity']+0x170),'task_size_flags':u(actor['identity']+0x174),'movement_queued':member,
                        'position':[u(actor['identity']+12),u(actor['identity']+16)]}
                if not evidence['owner_matches'] or evidence['task_top'] or evidence['task_size_flags'] or member or len(client.agent_results)!=old:
                    raise RuntimeError('Stopped approach has unresolved native task/queue/result evidence')
                result.update(phase='stopped-approach-qualified',independent_order_state=evidence);return result
            await client.request(context,'select_character',character=actor['id'],identity=actor['identity'],locate=args.locate_actor);await asyncio.sleep(.2)
            result['request']=await client.request(context,'spy_city',character=actor['id'],identity=actor['identity'],target_faction=target['faction'],target=target['id'],target_identity=target['identity'],require_ok=not args.expect_refusal)
            if args.expect_refusal:
                if result['request'].get('ok') or result['request'].get('invoked'):raise RuntimeError('Unadmitted siege spy was not refused before invocation')
                current=next(a for a in (await client.request(context,'characters'))['characters'] if a['identity']==actor['identity'])
                if any(current[k]!=actor[k] for k in ('x','y','movement','army_movement','named_record_identity')) or len(client.agent_results)!=old:
                    raise RuntimeError('Refused spy changed actor movement/identity or generated a mission result')
                result.update(phase='unadmitted-spy-refusal-qualified',actor_after_refusal=current);return result
            for index in range(30):
                await asyncio.sleep(1)
                characters=(await client.request(context,'characters'))['characters'];current=next((a for a in characters if a['identity']==actor['identity']),None)
                state={'second':index+1,'actor':current,'ui':await client.request(context,'ui_state'),
                    'intelligence':next((t for t in (await client.request(context,'nearby_targets'))['targets'] if t['identity']==target['identity']),None),
                    'results':client.agent_results[old:]}
                with owned_memory(r,context) as (read,u,campaign):
                    task=u(actor['identity']+0x170)
                    state['private_task']={'pointer_raw':task,'actor_task_flags_raw':u(actor['identity']+0x174),
                        'animation_128':u(actor['identity']+0x128),'animation_130':u(actor['identity']+0x130),
                        'animation_model':u(actor['identity']+0x10c),'native_city_sieges':read(target['identity']+0x84,1)[0]}
                    try:
                        state['private_task'].update(vtable_raw=u(task) if task else 0,phase_flags_raw=u(task+4) if task else 0,
                            actor_match_raw=bool(task and u(task+8)==actor['identity']))
                    except OSError as error:state['private_task']['unqualified_pointer_read']=str(error)
                result['snapshots'].append(state);atomic_json(case/'getai-spy-probe.json',result)
                if state['results']:break
            events=[e for e in client.agent_results[old:] if e['mission']=='spy' and e['owner']==context['faction'] and e['actor_record_identity']==actor['named_record_identity']]
            if args.require_result and not events:raise RuntimeError('The required original native spy result was not observed')
            result.update(phase='observed',exact_spy_results=events)
    except BaseException as error:result.update(phase='failed',error=type(error).__name__+': '+str(error))
    finally:
        if auto:auto.cancel();await asyncio.gather(auto,return_exceptions=True)
        result['cleanup_confirmed']=stop(expected_unit=r['unit'],expected_invocation=r['invocation'])['cleanup_confirmed']
        atomic_json(case/'getai-spy-probe.json',result);print(json.dumps({k:result.get(k) for k in ('phase','error','cleanup_confirmed')}),flush=True)
    return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--seed',type=Path,required=True);p.add_argument('--dll',type=Path,required=True);p.add_argument('--siege-first',action='store_true')
    p.add_argument('--locate-actor',action='store_true',help='Qualify the ordinary owned-character camera locate before the mission; no animation/risk override')
    p.add_argument('--expect-refusal',action='store_true',help='Require clean uninvoked refusal of the deliberately unadmitted siege target')
    p.add_argument('--quote-demolition',action='store_true',help='Also qualify repeated native own-building quotes with exact unchanged-world comparison; no demolition')
    p.add_argument('--faction',type=int,choices=range(1,20),default=14)
    p.add_argument('--actor',default='Diales')
    p.add_argument('--target',default='Kallatis')
    p.add_argument('--prepared-runtime',type=Path)
    p.add_argument('--expect-stopped',action='store_true',help='Require the exact host stopped-short result and independently empty native task/queue state')
    p.add_argument('--require-result',action='store_true',help='Qualify only an actual result for this exact owned spy; no-result observations remain failures')
    result=asyncio.run(run(p.parse_args()));sys.exit(0 if result['phase'] in ('observed','unadmitted-spy-refusal-qualified','stopped-approach-qualified') and result['cleanup_confirmed'] else 1)
