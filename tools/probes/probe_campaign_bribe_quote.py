#!/usr/bin/env python3
"""Qualify a visible agent quote and optionally bounded native bribery outcomes."""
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
from campaign_bribe_fixture import prepare
from campaign_probe_memory import owned_memory


async def run(args):
    seed=args.seed.read_bytes()
    record=start(ROOT/'runtime/battle-ai/images/live-v1/RomeTW-ALX.exe',args.dll,seconds=900,
        control=False,port=7778,mode='sp',campaign_observe=True,campaign_factions='all-npc',
        autoresolve_all=True,test_human_turns=10,reject_player_family=True)
    case=Path(record['run']);binding=ROOT/'runtime/battle-ai/bribe-quote-probe-start.json';atomic_json(binding,record)
    result={'phase':'running','unit':record['unit'],'invocation':record['invocation'],'model_calls':0,
        'bribes_executed':0,'attempts':[],'fixture_only':True,'natural_progress_claimed':False,
        'native_displayed_quote_parity':False,'native_debit_parity':False};auto=None
    atomic_json(case/'bribe-quote-probe.json',result)
    print(json.dumps({'case':str(case),'binding':str(binding)}),flush=True)
    try:
        (case/'mutable/EB/saves/AI_bribe_quote.sav').write_bytes(seed)
        async with asyncio.timeout(780),CampaignClient(record,case/'campaign-transport') as client:
            auto=asyncio.create_task(client.autoresolve_unmanaged_battles())
            await load_campaign(client,binding,'AI_bribe_quote.sav',ROOT/'battle-ai/tools/start_campaign.py')
            while not client.campaign_state:await asyncio.sleep(.1)
            initial=client.campaign_state
            ends=1;result['rendezvous']={};pending_context=None
            await end_human_turn(client,human=initial['faction'],turn=initial['turn'],expected_count=1,limit=10,
                receipt_path=case/'blocked-player-end.json')
            factions=json.loads((case/'campaign-start.json').read_text())['snapshot']['factions']
            controller=CampaignController(client,case/'probe-controller',turn_seconds=180,factions=factions)
            async def world(context):
                packets={}
                for action in ('cities','armies','characters','vision','structures','diplomacy','leader_traits','nearby_targets'):
                    value=await client.request(context,action)
                    packets[action]={k:v for k,v in value.items() if k not in ('type','request','ok')}
                return packets
            while True:
                if pending_context is not None:context=pending_context;pending_context=None
                else:context=await asyncio.wait_for(client.ready.get(),180)
                if context.get('human_turn'):
                    if ends>=10:
                        if result['attempts']:
                            result.update(phase='native-bribe-failure-qualified',native_debit_parity=True)
                            return result
                        raise RuntimeError('No perceived diplomat pair within the ten-season native rendezvous budget')
                    ends+=1
                    await end_human_turn(client,human=initial['faction'],turn=context['turn'],expected_count=ends,limit=10,
                        receipt_path=case/'blocked-player-end.json')
                    continue
                if not context.get('managed'):continue
                event=next(e for e in reversed(client.events) if e['type']=='campaign_faction_start' and e['serial']==context['serial'] and e['faction']==context['faction'])
                context={**event,**context}
                await controller.settle_encounter(context);await controller.await_interactive_map(context)
                await prepare(client,controller,context,result['rendezvous'])
                atomic_json(case/'bribe-quote-probe.json',result)
                if result['attempts'] and not args.same_turn_attempts and context['turn']<=result['attempts'][-1]['turn']:
                    await controller.execute(context,{'kind':'end_turn'});continue
                actors=(await client.request(context,'characters'))['characters']
                targets=(await client.request(context,'nearby_targets'))['targets']
                pairs=[(max(abs(a['x']-t['x']),abs(a['y']-t['y'])),a,t) for a in actors if context['faction']==6 and a['kind']==2 and not a['moving']
                    for t in targets if t['kind']=='agent' and t['faction']==11 and t.get('agent_kind',99)<=2 and
                    max(abs(a['x']-t['x']),abs(a['y']-t['y']))<=8]
                if pairs:
                    _,actor,target=min(pairs,key=lambda p:p[0])
                    if args.execute:
                        if max(abs(actor['x']-target['x']),abs(actor['y']-target['y']))>1:
                            point=next((p for p in actor['move_candidates'] if max(abs(p['x']-target['x']),abs(p['y']-target['y']))<=1),None)
                            if point:
                                moved=await controller.execute(context,{'kind':'move','identity':actor['identity'],'name':actor['name'],
                                    'from_x':actor['x'],'from_y':actor['y'],'movement':actor['movement'],'x':point['x'],'y':point['y']})
                                result.setdefault('approaches',[]).append(moved)
                                if moved.get('invoked') and not moved.get('ok'):raise RuntimeError('Bribe approach effect is uncertain')
                            await controller.execute(context,{'kind':'end_turn'});continue
                        if actor['movement']<32 or actor.get('route_points') or actor.get('queued_route_segments'):
                            await controller.execute(context,{'kind':'end_turn'});continue
                        if args.skilled_fixture and not result.get('private_fixture_training'):
                            training=await client.request(context,'probe_diplomat_skill_fixture',character=actor['id'],identity=actor['identity'],fixture='native-bribe-skilled-component-v2')
                            result.setdefault('private_fixture_training',[]).append(training)
                            actor=next(a for a in (await client.request(context,'characters'))['characters'] if a['identity']==actor['identity'])
                            with owned_memory(record,context) as (read,u,campaign):
                                named=actor['named_record_identity'];node=u(named+0x108);traits={};seen=set()
                                if u(actor['identity']+0x78)!=named or u(named+0x18c)!=u(campaign+0x1bc+4*context['faction']):raise RuntimeError('Fixture trait audit actor ownership changed')
                                while node:
                                    if node in seen or len(seen)>=1024:raise RuntimeError('Fixture trait chain is cyclic or oversized')
                                    seen.add(node);trait=u(node);name=read(u(u(trait)+4),96).split(b'\0',1)[0].decode('ascii')
                                    traits[name]={'level':u(u(trait+4)),'points':u(trait+8)};node=u(node+8)
                            if traits.get('GoodDiplomat',{}).get('level')!=5 or traits.get('NaturalDiplomatSkill',{}).get('level')!=3:
                                raise RuntimeError('Independent native trait audit did not match the exact skilled fixture')
                            result['private_fixture_trait_audit']=traits
                    before=await world(context)
                    arguments={'character':actor['id'],'identity':actor['identity'],'target_faction':target['faction'],
                        'target':target['id'],'target_identity':target['identity']}
                    invalid=await client.request(context,'bribe_agent_quote',**{**arguments,'target_identity':target['identity']^1},require_ok=False)
                    if invalid.get('ok') or invalid.get('invoked'):raise RuntimeError('Stale perceived bribe target was not refused')
                    first=await client.request(context,'bribe_agent_quote',**arguments)
                    second=await client.request(context,'bribe_agent_quote',**arguments)
                    after=await world(context)
                    result.update(context=context,actor=actor,target=target,invalid=invalid,first=first,second=second,
                        world_before=before,world_after=after)
                    if {k:v for k,v in first.items() if k!='request'}!={k:v for k,v in second.items() if k!='request'}:
                        raise RuntimeError('Repeated price quote changed without an intervening order')
                    if first.get('execution_admitted') is not False or before!=after:
                        raise RuntimeError('Read-only bribe quote changed observed world state or admitted execution')
                    if args.execute:
                        if not first.get('affordable'):raise RuntimeError('Rendezvous faction cannot afford the actual native bribe; no execution or subsidy')
                        selected=await client.request(context,'select_character',character=actor['id']);await asyncio.sleep(.2)
                        result['wrong_cap']=await client.request(context,'bribe_agent',**arguments,max_cost=first['cost']-1,require_ok=False)
                        if result['wrong_cap'].get('ok') or result['wrong_cap'].get('invoked'):raise RuntimeError('Wrong native payment cap was not refused before execution')
                        old=len(client.agent_results)
                        if args.host_controller:
                            public,actions=await controller.catalog(context,[],'',set())
                            atomic_json(case/('bribe-catalog-'+str(len(result['attempts'])+1)+'.json'),public)
                            action=next((a for a in actions.values() if a['kind']=='bribe' and a['identity']==actor['identity'] and a['target']['identity']==target['identity']),None)
                            if action is None:raise RuntimeError('The exact observed bribe was not offered by the model host')
                            result['mission']=await controller.execute(context,action)
                        else:
                            result['mission']=await client.request(context,'bribe_agent',**arguments,max_cost=first['cost'],require_ok=False)
                        atomic_json(case/'bribe-quote-probe.json',result)
                        if not result['mission'].get('ok'):raise RuntimeError('Native immediate bribe request refused; no replay')
                        async with asyncio.timeout(90):
                            while True:
                                event=next((e for e in client.agent_results[old:] if e['mission']=='bribe' and e['actor_record_identity']==actor['named_record_identity'] and e['owner']==context['faction']),None)
                                if event:break
                                if client.failure:raise client.failure
                                await asyncio.sleep(.1)
                        result['native_bribe_result']=event;result['post_mission_world']=await world(context)
                        if event.get('guard_refused'):raise RuntimeError('Native payment/identity guard cancelled the request; exact refusal retained')
                        if event['native_result'] and (not event.get('guard_checked') or not 0<event['guard_price']<=first['cost']):
                            raise RuntimeError('Successful transfer lacks the actual bound native payment guard')
                        expected=event['guard_price'] if event['native_result'] else 0
                        if event['observed_debit']!=expected:raise RuntimeError('Native recorded payment differs from the bound result')
                        own_records={c['named_record_identity'] for c in result['post_mission_world']['characters']['characters']}
                        if event['native_result'] and event['target_record_identity'] not in own_records:
                            raise RuntimeError('Native successful bribe did not transfer the exact target record')
                        result['attempts'].append({'turn':context['turn'],'actor':actor,'target':target,
                            'quote':first,'mission':result['mission'],'event':event,'post_mission_world':result['post_mission_world']})
                        result.update(bribes_executed=len(result['attempts']),native_debit_parity=True)
                        if event['native_result'] or len(result['attempts'])>=args.attempts:
                            result['phase']='native-bribe-transfer-qualified' if event['native_result'] else 'native-bribe-failure-qualified'
                            if args.host_controller:
                                await controller.settle_encounter(context)
                                await controller.execute(context,{'kind':'end_turn'})
                                next_context=await asyncio.wait_for(client.ready.get(),120)
                                if next_context['serial']<=context['serial'] or next_context['faction']==context['faction']:
                                    raise RuntimeError('Bribery host did not reach a distinct actual native faction boundary')
                                result.update(host_controller_qualified=True,next_faction=next_context)
                            return result
                        atomic_json(case/'bribe-quote-probe.json',result)
                        if args.same_turn_attempts:
                            # This is a fresh request only after a matched,
                            # completed native failure. It never resends an
                            # uncertain/pending mission or changes native RNG.
                            pending_context=context;continue
                        await controller.execute(context,{'kind':'end_turn'});continue
                    result.update(phase='native-agent-price-readonly-qualified',
                        observed_world_sha256=hashlib.sha256(json.dumps(before,sort_keys=True,separators=(',',':')).encode()).hexdigest())
                    return result
                await controller.execute(context,{'kind':'end_turn'})
    except BaseException as error:result.update(phase='failed',error=type(error).__name__+': '+str(error))
    finally:
        if auto:auto.cancel();await asyncio.gather(auto,return_exceptions=True)
        atomic_json(case/'bribe-quote-probe.json',result)
        result['cleanup_confirmed']=stop(expected_unit=record['unit'],expected_invocation=record['invocation'])['cleanup_confirmed']
        atomic_json(case/'bribe-quote-probe.json',result)
        print(json.dumps({k:result.get(k) for k in ('phase','error','cleanup_confirmed')}),flush=True)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seed',type=Path,required=True);parser.add_argument('--dll',type=Path,required=True)
    parser.add_argument('--execute',action='store_true',help='Also qualify one native payment-capped individual bribe; never a model/performance result')
    parser.add_argument('--attempts',type=int,choices=range(1,6),default=1,help='Fixed total of at most five fresh, completed-outcome qualification attempts within the unchanged ten-season fixture bound')
    parser.add_argument('--skilled-fixture',action='store_true',help='Quarantined stock GoodDiplomat5 plus NaturalDiplomatSkill3 inputs; never model/natural campaign progress')
    parser.add_argument('--same-turn-attempts',action='store_true',help='Private component only: after a known completed failure, reobserve all native prerequisites before a fresh bounded request')
    parser.add_argument('--host-controller',action='store_true',help='Exercise the offered action through the real model host and verify clean native turn handoff, with zero model calls')
    arguments=parser.parse_args()
    if (arguments.same_turn_attempts or arguments.skilled_fixture) and not arguments.execute:parser.error('Execution fixture modifiers require --execute')
    result=asyncio.run(run(arguments))
    sys.exit(0 if result['phase'] in ('native-agent-price-readonly-qualified','native-bribe-transfer-qualified','native-bribe-failure-qualified') and result['cleanup_confirmed'] else 1)
