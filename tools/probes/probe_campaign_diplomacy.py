#!/usr/bin/env python3
"""Open one stock private NPC negotiation; inspect it without changing terms."""
import argparse
import asyncio
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2] / 'src'))
from eb_ai.campaign.bootstrap import load_campaign
from eb_ai.campaign.client import CampaignClient
from eb_ai.campaign.controller import CampaignController
from eb_ai.campaign.diplomacy import DiplomacyGeneral,response_context
from eb_ai.transport.model_choice import CAMPAIGN_MODEL,CAMPAIGN_EFFORT,CAMPAIGN_LABEL
from eb_ai.campaign.validation import end_human_turn
from eb_ai.storage.receipt import atomic_json
from eb_ai.runtime.session import ROOT,start,stop


async def land_fixture(client,controller,context,result,recruited,*,agent='diplomat'):
    """Quarantined mechanics fixture: ordinary paid recruitment and scouting.

    The verified turn26 audit supplies Arpi6/Taras19 for diplomacy and
    Rome6/Bononia20 for sabotage. No model receives that privileged fixture
    choice; mission targets still require actual native visibility.
    """
    if context['faction']!=6:return recruited
    kind={'diplomat':2,'assassin':1}[agent]
    origin,destination,peer,tx,ty=('Arpi','Taras',19,114,119) if agent=='diplomat' else ('Rome','Bononia',20,90,143)
    if recruited is None:
        cities=(await client.request(context,'cities'))['cities']
        city=next(c for c in cities if c['name']==origin)
        characters=(await client.request(context,'characters'))['characters']
        quote=await controller.paid_catalog(context,city,'recruit')
        option=next((o for o in quote['options'] if o['enabled'] and o.get('unit')=='agent:'+agent),None)
        if option is None:raise RuntimeError(origin+' has no enabled native '+agent+' recruitment; fixture must be corrected without changing the catalog')
        reply=await client.request(context,'queue_recruitment',city=city['id'],option=option['id'],
            cost=option['cost'],unit=option['unit'],soldiers=option['soldiers'])
        recruited={'faction':6,'city':city,'quote':option,'reply':reply,'turn':context['turn'],
            'previous_diplomats':[a['named_record_identity'] for a in characters if a['kind']==kind]}
        result.update(recruitment=recruited,fixture_geometry={'source':'Verified private turn26 all-faction audit; mechanics only',
            'source_city':origin,'target_city':destination,'target_faction':peer,'target_x':tx,'target_y':ty})
        return recruited
    if context['turn']<=recruited['turn']:return recruited
    for step in range(12):
        targets=(await client.request(context,'nearby_targets'))['targets']
        if any(t['kind']=='city' and t.get('name')==destination and t['faction']==peer for t in targets):return recruited
        actors=(await client.request(context,'characters'))['characters']
        actor=next((a for a in actors if a['kind']==kind and a['named_record_identity'] not in recruited['previous_diplomats']),None)
        if actor is None:
            cities=(await client.request(context,'cities'))['cities']
            city=next(c for c in cities if c['name']==origin)
            if any(o.get('unit')=='agent:'+agent for o in (city.get('queues') or {}).get('recruitment',[])):
                result['recruitment_pending']=True;return recruited
            raise RuntimeError('Ordinarily recruited land-fixture diplomat is absent and no longer queued')
        if actor['movement']<=0:return recruited
        if agent=='assassin':
            # Let stock pathfinding cross the Tiber/roads. Greedy adjacent
            # steps can all point across an unbridged river. A private fixture
            # may know this geometry; the city still needs actual visibility.
            if actor.get('route_points',0) or actor.get('queued_route_segments',0):return recruited
            for point in ((tx,ty-1),(tx+1,ty-1),(tx-1,ty-1)):
                if point==(actor['x'],actor['y']):continue
                moved=await controller.execute(context,{'kind':'move','identity':actor['identity'],'name':actor['name'],
                    'from_x':actor['x'],'from_y':actor['y'],'x':point[0],'y':point[1],'movement':actor['movement']})
                result.setdefault('fixture_scout_steps',[]).append({'turn':context['turn'],'destination':point,'reply':moved})
                if moved.get('ok'):return recruited
                if moved.get('invoked'):raise RuntimeError('Fixture scout effect is uncertain; no further orders')
            raise RuntimeError('All distinct empty staging destinations refused by stock pathfinding')
        distance=lambda p:max(abs(p['x']-tx),abs(p['y']-ty))
        candidates=sorted((p for p in actor['move_candidates'] if distance(p)<distance(actor)),key=distance)
        if not candidates:raise RuntimeError('No ordinary empty-land scout step toward the fixture target')
        for target in candidates:
            moved=await controller.execute(context,{'kind':'move','identity':actor['identity'],'name':actor['name'],
                'from_x':actor['x'],'from_y':actor['y'],'x':target['x'],'y':target['y'],'movement':actor['movement']})
            result.setdefault('fixture_scout_steps',[]).append({'turn':context['turn'],'destination':target,'reply':moved})
            if not moved.get('ok'):
                if moved.get('invoked'):raise RuntimeError('Fixture scout effect is uncertain; no further orders')
                continue # A distinct offered tile after a clean native refusal.
            if not moved.get('reached_requested_destination'):return recruited
            break
        else:raise RuntimeError('All distinct forward fixture scout steps were cleanly refused; no replay')
    return recruited


async def run(args):
    record=start(ROOT/'runtime/battle-ai/images/live-v1/RomeTW-ALX.exe',args.dll,seconds=1800,
        control=False,port=7778,mode='sp',campaign_observe=True,campaign_factions='all-npc',
        autoresolve_all=True,test_human_turns=3,reject_player_family=True)
    case=Path(record['run']);binding=ROOT/'runtime/battle-ai/diplomacy-probe-start.json';atomic_json(binding,record)
    result={'phase':'running','unit':record['unit'],'invocation':record['invocation'],'model_calls':0,
        'terms_changed':False,'treaty_accepted':False,'rounds':[]};auto=None;recruited=None
    print({'case':str(case),'binding':str(binding)},flush=True)
    try:
        (case/'mutable/EB/saves/AI_diplomacy.sav').write_bytes(args.seed.read_bytes())
        async with asyncio.timeout(1680),CampaignClient(record,case/'campaign-transport') as client:
            auto=asyncio.create_task(client.autoresolve_unmanaged_battles())
            await load_campaign(client,binding,'AI_diplomacy.sav',ROOT/'battle-ai/tools/start_campaign.py')
            client.model_diplomacy_supported=False # This finite fixture explicitly owns the same dialogue phases.
            while not client.campaign_state:await asyncio.sleep(.1)
            human=client.campaign_state['faction'];turn=client.campaign_state['turn']
            controller=CampaignController(client,case/'probe-controller',turn_seconds=60)
            for round_number in range(3):
                await end_human_turn(client,human=human,turn=turn,expected_count=round_number+1,limit=3,
                    receipt_path=case/'blocked-player-end.json')
                while True:
                    context=await asyncio.wait_for(client.ready.get(),180)
                    if not context.get('managed'):
                        if context.get('human_turn'):
                            turn=context['turn'];result['rounds'].append(turn);break
                        continue
                    await controller.await_interactive_map(context)
                    if args.land_fixture:
                        recruited=await land_fixture(client,controller,context,result,recruited)
                        atomic_json(case/'diplomacy-probe.json',result)
                    actors=(await client.request(context,'characters'))['characters']
                    targets=(await client.request(context,'nearby_targets'))['targets']
                    cities=[t for t in targets if t['kind']=='city' and t['faction']!=20 and (not args.npc_only or t['faction']!=human)]
                    pairs=[(max(abs(a['x']-t['x']),abs(a['y']-t['y'])),a,t) for a in actors
                        if a['kind']==2 and a['movement']>64 for t in cities
                        if max(abs(a['x']-t['x']),abs(a['y']-t['y']))<=16]
                    if not pairs:
                        if not args.land_fixture and recruited is None and cities:
                            owned=(await client.request(context,'cities'))['cities']
                            owned.sort(key=lambda c:min(max(abs(c['x']-t['x']),abs(c['y']-t['y'])) for t in cities))
                            for city in owned:
                                if min(max(abs(city['x']-t['x']),abs(city['y']-t['y'])) for t in cities)>16:continue
                                quote=await controller.paid_catalog(context,city,'recruit')
                                option=next((o for o in quote['options'] if o['enabled'] and o.get('unit')=='agent:diplomat'),None)
                                if option is None:continue
                                reply=await client.request(context,'queue_recruitment',city=city['id'],option=option['id'],
                                    cost=option['cost'],unit=option['unit'],soldiers=option['soldiers'])
                                recruited={'faction':context['faction'],'city':city,'quote':option,'reply':reply}
                                result['recruitment']=recruited;atomic_json(case/'diplomacy-probe.json',result);break
                        await controller.execute(context,{'kind':'end_turn'});continue
                    distance,actor,target=min(pairs,key=lambda p:p[0]);result.update(context=context,actor=actor,target=target,distance=distance)
                    result['relations_before']=await client.request(context,'diplomacy')
                    await client.request(context,'select_character',character=actor['id']);await asyncio.sleep(.2)
                    result['request']=await client.request(context,'diplomacy_city',character=actor['id'],identity=actor['identity'],
                        target_faction=target['faction'],target=target['id'],target_identity=target['identity'],require_ok=False)
                    atomic_json(case/'diplomacy-probe.json',result)
                    if not result['request'].get('ok'):raise RuntimeError('Native diplomatic approach refused; no replay')
                    async with asyncio.timeout(90):
                        while True:
                            ui=await client.request(context,'ui_state');result['last_ui']=ui
                            atomic_json(case/'diplomacy-probe.json',result)
                            if any(r['name']=='diplomacy_scroll' for r in ui['roots']):break
                            await asyncio.sleep(.2)
                    if args.inspect_terms or args.edit_terms or args.offer_native or args.bound_reply or args.model_response:
                        result['negotiation']=await client.request(context,'diplomacy_state')
                        atomic_json(case/'diplomacy-probe.json',result)
                    if args.edit_terms or args.offer_native or args.bound_reply or args.model_response:
                        quote=result['negotiation']
                        term=next(t for kind in (3,1) for t in quote['terms'] if t['list']==0 and t['type']==kind and t['legal'] and not t['selected_raw'])
                        fields={'root_identity':quote['root_identity'],'mode':quote['mode'],'row_identity':term['row_identity'],
                            'list':term['list'],'term_type':term['type'],'selected':term['selected_raw']}
                        result['stale_root_refusal']=await client.request(context,'diplomacy_click_term',
                            **{**fields,'root_identity':fields['root_identity']^4},require_ok=False)
                        if result['stale_root_refusal'].get('invoked'):raise RuntimeError('Wrong negotiation identity invoked a term click')
                        result['add_term']=await client.request(context,'diplomacy_click_term',**fields)
                        await asyncio.sleep(.2)
                        result['proposal_after_add']=await client.request(context,'diplomacy_state')
                        quote=result['proposal_after_add']
                        selected=next(t for t in quote['terms'] if t['type']==term['type'] and t['side_raw']==term['side_raw'] and t['selected_raw'])
                        if not (args.offer_native or args.bound_reply or args.model_response):
                            result['remove_term']=await client.request(context,'diplomacy_click_term',root_identity=quote['root_identity'],
                                mode=quote['mode'],row_identity=selected['row_identity'],list=selected['list'],term_type=selected['type'],selected=selected['selected_raw'])
                            await asyncio.sleep(.2)
                            result['proposal_restored']=await client.request(context,'diplomacy_state')
                            if any(t['type']==term['type'] and t['selected_raw'] for t in result['proposal_restored']['terms']):raise RuntimeError('Unsent negotiation term was not removed')
                            result['native_term_roundtrip']=True
                        atomic_json(case/'diplomacy-probe.json',result)
                    if args.counterparty_report:
                        peer=target['faction']
                        if peer in (human,20):raise RuntimeError('Counterparty model report needs another managed NPC')
                        result['counterparty_mutation_refused']=await client.request(context,'select_character',
                            observe_faction=peer,character=0,require_ok=False)
                        if result['counterparty_mutation_refused'].get('invoked'):raise RuntimeError('Counterparty observation authorized a strategic mutation')
                        result['counterparty_report']={}
                        for action in ('cities','armies','characters','vision','structures','diplomacy','leader_traits','nearby_targets'):
                            result['counterparty_report'][action]=await client.request(context,action,observe_faction=peer)
                        from probe_campaign_observers import inspect_terrain
                        result['counterparty_terrain_parity']=inspect_terrain(record,context,
                            result['counterparty_report']['vision'],observer_faction=peer)
                        audit=case/'independent-counterparty-audit.json'
                        process=await asyncio.create_subprocess_exec('/usr/bin/python3',str(ROOT/'battle-ai/tools/read_campaign.py'),
                            '--session',str(binding),'--output',str(audit),'--details','--leader-traits',stdout=asyncio.subprocess.DEVNULL)
                        if await process.wait()!=0:raise RuntimeError('Independent counterparty audit failed')
                        independent=json.loads(audit.read_text());faction=next(f for f in independent['snapshot']['factions'] if f['id']==peer)
                        peer_armies=result['counterparty_report']['armies']['armies'];peer_cities=result['counterparty_report']['cities']
                        units=[u for a in peer_armies for u in a['units']]
                        if (len(units),sum(u['campaign_soldiers'] for u in units),len(peer_cities['cities']),peer_cities['money'])!=(faction['units'],faction['campaign_soldiers'],faction['settlements'],faction['money']):raise RuntimeError('Counterparty owned-state observation differs from the independent reader')
                        result['counterparty_owned_state_parity']=True
                        atomic_json(case/'diplomacy-probe.json',result)
                    if args.controller_dialogue or args.autonomous_dialogue or args.pending_dialogue_driver:
                        from eb_ai.campaign.diplomacy import negotiate
                        controller.factions={f['id']:f for f in independent['snapshot']['factions']}
                        if args.pending_dialogue_driver:
                            client.model_diplomacy_supported=True
                            try:result['pending_dialogue_readiness']=await controller.await_interactive_map(context)
                            finally:client.model_diplomacy_supported=False
                            from eb_ai.storage.session_store import glob_documents
                            operations=glob_documents(controller.directory,'negotiations/*/operation.json')
                            result['controller_dialogue']=operations[-1][1].get('public_outcome',{'reason':'Proposer left without sending terms'})
                        else:result['controller_dialogue']=await negotiate(controller,context,desired_terms=[1] if args.controller_dialogue else None)
                        result['relations_after_controller_dialogue']=await client.request(context,'diplomacy')
                        result['end_turn_after_controller_dialogue']=await controller.execute(context,{'kind':'end_turn'})
                        next_context=await asyncio.wait_for(client.ready.get(),120)
                        if next_context['serial']<=context['serial'] or next_context['faction']==context['faction']:raise RuntimeError('Controller dialogue did not reach the next faction')
                        result.update(phase='controller-npc-negotiation-qualified',next_faction_after_controller_dialogue=next_context)
                        return result
                    result['relations_after']=await client.request(context,'diplomacy')
                    if result['relations_before']['relations']!=result['relations_after']['relations']:raise RuntimeError('Opening the empty negotiation changed formal relations')
                    if args.bound_reply or args.model_response:
                        quote=await client.request(context,'diplomacy_state')
                        choice=args.bound_reply
                        if args.model_response:
                            peer=target['faction'];own=next(f for f in independent['snapshot']['factions'] if f['id']==peer)
                            proposer=next(f for f in independent['snapshot']['factions'] if f['id']==context['faction'])
                            model_context=response_context(faction=peer,code=own['name'],label=controller.labels.get(own['name'].upper(),own['name']),
                                proposer={'faction':context['faction'],'name':controller.labels.get(proposer['name'].upper(),proposer['name'])},
                                turn=context['turn'],year=context.get('year'),season=context.get('season'),terms=[{'type':t['type'],'label':t['label']} for t in quote['terms'] if t['selected_raw']],
                                packets=result['counterparty_report'],objective=controller.objectives[own['name']],
                                faction_reference=[{'id':f['id'],'engine_code':f['name'],'name':controller.labels.get(f['name'].upper(),f['name'])} for f in independent['snapshot']['factions']])
                            general=DiplomacyGeneral(model=CAMPAIGN_MODEL,effort=CAMPAIGN_EFFORT,directory=case/'counterparty-model')
                            try:answer=await controller.decide(general,model_context)
                            finally:await general.close()
                            result['counterparty_model_response']=answer.model_dump();result['model_calls']=1;choice=answer.choice
                        before_model=await client.request(context,'diplomacy_model_status')
                        result['submit_bound_reply']=await client.request(context,'submit_diplomacy_model_reply',root_identity=quote['root_identity'],
                            target_faction=target['faction'],term_mask=sum(1<<t for t in {t['type'] for t in quote['terms'] if t['selected_raw']}),
                            proposal_sha256=quote['proposal_sha256'],choice=choice)
                        async with asyncio.timeout(60):
                            while True:
                                status=await client.request(context,'diplomacy_model_status')
                                if status['sequence']>before_model['sequence']:
                                    result['bound_reply_status']=status
                                    if not status['binding_accepted'] or status['decision']!=(4 if choice=='accept' else 3):raise RuntimeError('Native receiver refused the exact frozen model proposal binding')
                                    break
                                await asyncio.sleep(.2)
                        await asyncio.sleep(.2)
                        result['relations_after_bound_reply']=await client.request(context,'diplomacy')
                        result['ui_after_bound_reply']=await client.request(context,'ui_state')
                        result['dialogue_after_bound_reply']=await client.request(context,'diplomacy_state',require_ok=False)
                        relation=next(r for r in result['relations_after_bound_reply']['relations'] if r['faction']==target['faction'])
                        if choice=='accept':
                            if any(t['type']==1 and t['selected_raw'] for t in quote['terms']) and relation['state']!='peace':raise RuntimeError('Native model-accepted ceasefire did not reach actual peace')
                            if any(t['type']==3 and t['selected_raw'] for t in quote['terms']) and not relation['trade_rights']:raise RuntimeError('Native model-accepted trade rights were not applied')
                        else:
                            previous=next(r for r in result['relations_before']['relations'] if r['faction']==target['faction'])
                            if any(relation[k]!=previous[k] for k in ('state','trade_rights','military_access','protectorate_of','our_protectorate')):raise RuntimeError('Model refusal changed treaty terms')
                        if args.check_return:
                            quote=result['dialogue_after_bound_reply']
                            result['close_bound_reply']=await client.request(context,'close_diplomacy',root_identity=quote['root_identity'],
                                mode=quote['mode'],target_faction=target['faction'])
                            async with asyncio.timeout(15):
                                while any(r['name']=='diplomacy_scroll' for r in (await client.request(context,'ui_state'))['roots']):await asyncio.sleep(.1)
                            result['relations_after_bound_close']=await client.request(context,'diplomacy')
                            if result['relations_after_bound_close']['relations']!=result['relations_after_bound_reply']['relations']:raise RuntimeError('Closing a completed negotiation changed treaty state')
                            result['end_turn_after_bound_reply']=await controller.execute(context,{'kind':'end_turn'})
                            next_context=await asyncio.wait_for(client.ready.get(),120)
                            if next_context['serial']<=context['serial'] or next_context['faction']==context['faction']:raise RuntimeError('Bound negotiation did not return to the next native faction')
                            result['next_faction_after_bound_reply']=next_context
                        result.update(phase='model-bound-treaty-qualified',bound_choice=choice,
                            response_origin=CAMPAIGN_LABEL+' counterparty decision' if args.model_response else 'Explicit mechanics-fixture choice')
                        return result
                    if args.offer_native:
                        if target['faction'] in (human,20):raise RuntimeError('Native policy observation may only involve two NPC factions')
                        quote=await client.request(context,'diplomacy_state')
                        before_policy=await client.request(context,'diplomacy_policy_status')
                        mask=sum(1<<t['type'] for t in quote['terms'] if t['selected_raw'])
                        result['send_native_proposal']=await client.request(context,'probe_offer_diplomacy',root_identity=quote['root_identity'],
                            target_faction=target['faction'],term_mask=mask)
                        async with asyncio.timeout(60):
                            while True:
                                status=await client.request(context,'diplomacy_policy_status')
                                if status['sequence']>before_policy['sequence']:
                                    if {status['source_faction'],status['target_faction']}!={context['faction'],target['faction']}:raise RuntimeError('Observed native diplomacy policy belongs to other participants')
                                    result['policy_observation']=status;break
                                await asyncio.sleep(.2)
                        result['relations_after_native_policy']=await client.request(context,'diplomacy')
                        result.update(phase='native-proposal-policy-observed',native_policy_replaced=False)
                        return result
                    if args.check_return:
                        quote=await client.request(context,'diplomacy_state')
                        result['close']=await client.request(context,'close_diplomacy',root_identity=quote['root_identity'],
                            mode=quote['mode'],target_faction=quote['participant_ids'][1])
                        async with asyncio.timeout(15):
                            while any(r['name']=='diplomacy_scroll' for r in (await client.request(context,'ui_state'))['roots']):await asyncio.sleep(.1)
                        result['relations_after_close']=await client.request(context,'diplomacy')
                        if result['relations_before']['relations']!=result['relations_after_close']['relations']:raise RuntimeError('Cancelling an unsent negotiation changed formal relations')
                        result['end_turn']=await controller.execute(context,{'kind':'end_turn'})
                        next_context=await asyncio.wait_for(client.ready.get(),120)
                        if next_context['serial']<=context['serial'] or next_context['faction']==context['faction']:raise RuntimeError('Negotiation did not return to the next native faction')
                        result['next_faction']=next_context
                    result['phase']='native-negotiation-open-qualified';return result
            raise RuntimeError('No nearby native diplomatic approach in the three-round ordinary-recruitment fixture')
    except BaseException as error:
        result.update(phase='failed',error=type(error).__name__+': '+str(error))
    finally:
        if auto:auto.cancel();await asyncio.gather(auto,return_exceptions=True)
        atomic_json(case/'diplomacy-probe.json',result)
        result['cleanup_confirmed']=stop(expected_unit=record['unit'],expected_invocation=record['invocation'])['cleanup_confirmed']
        atomic_json(case/'diplomacy-probe.json',result)
        print({k:result.get(k) for k in ('phase','error','cleanup_confirmed')},flush=True)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--seed',type=Path,required=True);parser.add_argument('--dll',type=Path,required=True);parser.add_argument('--inspect-terms',action='store_true');parser.add_argument('--edit-terms',action='store_true');parser.add_argument('--check-return',action='store_true');parser.add_argument('--npc-only',action='store_true');parser.add_argument('--counterparty-report',action='store_true');parser.add_argument('--offer-native',action='store_true');parser.add_argument('--land-fixture',action='store_true');parser.add_argument('--bound-reply',choices=('accept','reject'));parser.add_argument('--model-response',action='store_true');parser.add_argument('--controller-dialogue',action='store_true');parser.add_argument('--autonomous-dialogue',action='store_true');parser.add_argument('--pending-dialogue-driver',action='store_true')
    args=parser.parse_args()
    if (args.offer_native or args.bound_reply or args.model_response) and not args.npc_only:parser.error('Proposal delivery requires --npc-only')
    if args.model_response or args.controller_dialogue or args.autonomous_dialogue or args.pending_dialogue_driver:args.counterparty_report=True
    result=asyncio.run(run(args))
    sys.exit(0 if result['phase'] in ('native-negotiation-open-qualified','native-proposal-policy-observed','model-bound-treaty-qualified','controller-npc-negotiation-qualified') and result['cleanup_confirmed'] else 1)
