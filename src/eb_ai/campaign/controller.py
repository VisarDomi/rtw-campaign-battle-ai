"""Model decisions over current legal native campaign orders, one faction at a time.

Composed from cohesive domain mixins:
- ``controller_helpers``: pure deterministic plan compilation, validation & land-link checks
- ``controller_catalog``: native city/army/agent catalog reads & UI settlement polling
- ``controller_exec``: order execution, batching, joins, disbands & real-time battle handoff
- ``controller_ahead``: speculative plan-ahead lifecycle & disturbance invalidation
"""
from __future__ import annotations
import asyncio
import collections
import hashlib
import json
from pathlib import Path
import re
import struct
import time

from eb_ai.campaign.anomaly import UnexplainedStop, stop_cause, foreign_beside, mover_evidence
from eb_ai.campaign.characters import character_rows, remember_start, quality
from eb_ai.campaign.general import CampaignGeneral, CampaignPlan, DEMOLITION_PER_CITY
from eb_ai.campaign.ledger import faction_budget, closing_record, economy_history
from eb_ai.campaign.map import river_set
from eb_ai.campaign.recruitment import adds
from eb_ai.campaign.terminal import CampaignTerminal, raise_if_terminal
from eb_ai.storage.receipt import atomic_json
from eb_ai.storage.session_store import read_document, store_for, LineSink
from eb_ai.transport.model_choice import CAMPAIGN_MODEL, CAMPAIGN_EFFORT
from eb_ai.campaign.controller_helpers import (
    BATTLE_GONE_READS,
    BATTLE_SECONDS,
    CLOSING_NOTIFICATION_SECONDS,
    CONCEDE_SECONDS,
    CONCURRENT_READS,
    DEMOLITION_REREAD_TURNS,
    FINAL_CHOICES,
    FRAME,
    GARRISON_IDLE_READS,
    MIN_DECISION_SECONDS,
    PANEL_FRAMES,
    QUIET_READS,
    SETTLE_FPS,
    TAX_LEVELS,
    TIME_LIMIT_END_SECONDS,
    RepeatedOrder,
    ancillary_plan_errors,
    bounded_gather,
    choose_ahead,
    compact_catalogs,
    compile_plan_orders,
    current_standing,
    drop_stale_transport_orders,
    garrison_march_available,
    identities_of,
    join_plan_errors,
    land_linked,
    manual_options,
    measured_phase,
    pending_agent_travel,
    quiet_encounter,
    refused_travel_targets,
    soldiers_of,
    speculative_reads_valid,
    stopped_spy_approach,
    travel_refusal,
    unit_reference,
)
from eb_ai.campaign.controller_ahead import CampaignAheadMixin
from eb_ai.campaign.controller_catalog import CampaignCatalogMixin
from eb_ai.campaign.controller_exec import CampaignExecutionMixin


class CampaignController(CampaignCatalogMixin, CampaignExecutionMixin, CampaignAheadMixin):
    def __init__(self, client, directory: Path, *, turn_seconds: int, max_decisions=12, factions=None):
        self.client=client;self.directory=directory;directory.mkdir(parents=True,exist_ok=True)
        self.turn_seconds=turn_seconds;self.max_decisions=max_decisions
        self.results=[]
        self.automatic_dialogue_outcomes=[]
        self.turn_start_movement={}
        self.taxed={}
        self.demolition_quotes={} # (faction, city identity) -> (buildings, turn read, native packet)
        self.plan_ahead=False # eb_ai/campaign_ahead.py: plan the next turn in the background at the end of this one
        self.native_options_supported=None;self.native_options_refusal=None;self.native_money=None
        self.close_errors=[] # model processes whose close failed (reported in the receipt)
        self.peek_refused={};self.dead=set() # factions a peek may not read; factions with nothing left
        self.recheck_counts={} # rechecks that replaced a faction's plan for its coming turn
        self.fast_joins=False # joins without selection at full animation speed (config fast_joins)
        self.last_characters=None # the current faction's characters at its last catalog, for failure receipts
        self.probe_siege_scroll=False;self.siege_probes=0 # siege scroll layout probes (config probe_siege_scroll)
        self.probe_queue_siege=False;self.queued_siege_probe=[] # live test of the native siege equipment order
        self.report_refusals=[] # mandatory reports refused without effect (receipt report-refusals.json)
        self.replay_plan=None # diagnostic: {'faction','turn','actions':[descriptions]} replayed instead of one model call (--replay-plan)
        self.unselected_orders=False # moves, attacks, sieges and garrisons without selecting the character first (config unselected_orders)
        self.speculative_catalog=False # catalog reads during the turn-start waits (config speculative_catalog)
        self.marched_this_turn={} # (faction, serial, identity) -> where the character's march of this turn stopped
        self.joined_this_turn={} # (faction, serial, identity) of a character merged into another army this turn -> that army's character
        self.catalog_timings=[] # recent catalogs: game-read and Python milliseconds
        self.closing_notifications={} # acknowledged popups still closing: key -> time of the close event
        self._closing_serial=None # serial that owns closing_notifications (cleared on turn advance to prevent pointer reuse)
        self.defer_turn_write=False # overlap turn.json durable fsync with the next faction's read-only startup (flushed before mutations/round-end)
        self._pending_writes=[]
        self._memory_cache={} # faction -> latest persisted memory dict, avoids blocking turn start on DocumentStore._lock
        self.batch_static_orders=False # consecutive native paid and tax orders in one dispatch (config batch_static_orders)
        self.army_leaders={} # faction -> identities of its characters leading armies (last catalog)
        self.verify_native_options=False # also read the panels and log differences (native-options-check.jsonl)
        self.campaign_battles=bool(client is not None and client.record.get('campaign_battles')) # docs/campaign-battles.md
        self.pending_battle=None;self.turn_timeout=None;self.battles_fought=0;self.identities={}
        self.ahead={} # faction -> pending plan for its next turn (this process only)
        self.diplomatic_records=[];self.private_diplomatic_history=[]
        from eb_ai.campaign.human_diplomacy import HumanDiplomacy
        self.human_diplomacy=HumanDiplomacy(self)
        self.labels={};self.descriptions={};self.objectives={};self.factions={f['id']:f for f in (factions or [])}
        self.unit_definitions={};self.building_reference=None;self.ancillary_reference=None;self.rulebook=None;self.recruitment=None;self.rivers=set()
        self.faction_unit_refs={};self.faction_building_refs={}
        if client is not None and client.record.get('model_data'):
            path=Path(client.record['model_data'])/'data/expanded_bi.txt'
            edu=path.parent/'export_descr_unit.txt'
            if edu.exists():
                from rome_ai.units_db import _parse
                self.unit_definitions=_parse(edu.read_text(encoding='latin-1'))
            if path.exists():
                data=path.read_bytes();text=data.decode('utf-16') if data.startswith((b'\xff\xfe',b'\xfe\xff')) else data.decode('utf-8')
                for key,value in re.findall(r'^\{([A-Z_]+)\}\s*([^\r\n]*)',text,re.M):
                    if key.endswith('_DESCR'):self.descriptions[key[:-6]]=value.replace('\\n','\n').strip()
                    else:self.labels[key]=value.strip()
            expected=client.record.get('campaign_objectives_sha256')
            if expected:
                data=(path.parent/'campaign-objectives.json').read_bytes()
                if hashlib.sha256(data).hexdigest()!=expected:raise RuntimeError('Frozen campaign objectives changed')
                self.objectives=json.loads(data)['by_faction']
            expected=client.record.get('campaign_buildings_sha256')
            if expected:
                data=(path.parent/'campaign-buildings.json').read_bytes()
                if hashlib.sha256(data).hexdigest()!=expected:raise RuntimeError('Frozen campaign building reference changed')
                self.building_reference=json.loads(data)
            expected=client.record.get('campaign_ancillaries_sha256')
            if expected:
                data=(path.parent/'campaign-ancillaries.json').read_bytes()
                if hashlib.sha256(data).hexdigest()!=expected:raise RuntimeError('Frozen campaign ancillary reference changed')
                self.ancillary_reference=json.loads(data)
            expected=client.record.get('campaign_rulebook_sha256')
            if expected:
                data=(path.parent/'campaign-rulebook.json').read_bytes()
                if hashlib.sha256(data).hexdigest()!=expected:raise RuntimeError('Frozen campaign rulebook changed')
                self.rulebook=json.loads(data)
            expected=client.record.get('campaign_recruitment_sha256')
            if expected:
                data=(path.parent/'campaign-recruitment.json').read_bytes()
                if hashlib.sha256(data).hexdigest()!=expected:raise RuntimeError('Frozen campaign recruitment table changed')
                self.recruitment=json.loads(data)
            expected=client.record.get('campaign_map_sha256')
            if expected:
                data=(path.parent/'campaign-map.json').read_bytes()
                if hashlib.sha256(data).hexdigest()!=expected:raise RuntimeError('Frozen campaign map changed')
                self.rivers=river_set(json.loads(data))


    def _general_cls(self, *args, **kwargs):
        return CampaignGeneral(*args, **kwargs)

    async def run_turn(self, context):
        human_allowed=getattr(self.client,'record',None) is not None and self.client.record.get('campaign_factions')=='all'
        if (context.get('human_turn') and not human_allowed) or context['faction']==20 or not context.get('managed'):
            raise RuntimeError('Only a ready model-managed turn may be planned')
        directory=self.directory/('faction-'+str(context['faction']))/('turn-'+str(context['turn'])+'-'+str(context['serial']))
        directory.mkdir(parents=True,exist_ok=False)
        memory=self.directory/('faction-'+str(context['faction']))/'memory.json'
        previous_memory=self._memory_cache.get(context['faction'])
        if previous_memory is None:previous_memory=read_document(memory,{})
        self.automatic_dialogue_outcomes=[]
        self.private_diplomatic_history=previous_memory.get('diplomatic_history',[])
        note=previous_memory.get('note','');opening_balance=None;closing_ledger=None
        self.refused_travel=[r for r in previous_memory.get('refused_travel',[]) if isinstance(r,dict) and context['turn']-r.get('turn',-99)<=REFUSED_TRAVEL_TURNS]
        # Standing orders for battles before this faction's next turn (docs/campaign-battles.md), "army:<character id>" / "settlement:<city id>".
        standing=dict(previous_memory.get('standing_orders',{}));objectives={}
        city_policy=previous_memory.get('city_policies')
        result={'phase':'running','context':context,'decisions':[],'outcomes':[]};began=time.monotonic();attempted=set();model_timeouts=0
        closing_soldiers=None
        executed_this_turn=[] # (action, outcome) for the background replans of other factions (disturb)
        digest=None;seen_owners={};last_observation=None
        from eb_ai.transport.model_choice import scheduled_campaign_model,TURN_BOUNDS
        model,effort,remaining=scheduled_campaign_model()
        result['model_schedule']={'model':model,'effort':effort,'five_hour_remaining':remaining}
        general=CampaignGeneral(model=model,effort=effort,directory=directory/'model')
        general.campaign_battles=self.campaign_battles
        if self.rulebook:
            from eb_ai.campaign.rulebook import shared_text,faction_brief
            general.rulebook_shared=shared_text(self.rulebook)
            general.faction_brief=faction_brief(self.rulebook,context['faction'])
        # The model's time budget for this faction turn. When it is used up the faction ends its
        # turn natively with the orders already executed, so one slow faction never stops the
        # round. The hard bound only adds room for that native end.
        turn_bound=min(self.turn_seconds,TURN_BOUNDS.get(model,self.turn_seconds))
        base_request_timeout=getattr(general,'timeout',None)
        def budget_left():return turn_bound-(time.monotonic()-began)
        store=store_for(directory)
        phases=LineSink(store,directory/'phase-spans.jsonl',buffered=self.defer_turn_write) if store is not None else (directory/'phase-spans.jsonl').open('x');unmodified_state=None
        pending_recheck=None
        try:
            async with asyncio.timeout(turn_bound+TIME_LIMIT_END_SECONDS) as self.turn_timeout:
                for decision in range(self.max_decisions):
                    deferred_peek=False
                    if unmodified_state is None:
                        # The catalog's read-only first stage goes out with the turn-start waits (encounter
                        # settle, map readiness, ~0.12 s a faction); it is used only if those waits handled
                        # nothing and every city is already manual (see speculative_reads_valid).
                        prefetch=asyncio.create_task(self.catalog_reads(context)) if decision==0 and self.speculative_catalog else None
                        # Read-only: if the turn stops before it is used, it just finishes unused.
                        if prefetch is not None:prefetch.add_done_callback(lambda t:t.cancelled() or t.exception())
                        async with measured_phase(phases,'settle_encounter',decision=decision):
                            settled=await self.settle_encounter(context,preserve_queued_siege=True)
                        # What the wait handled, so a slow one can be explained (2026-12-15: 63 of 280 turn
                        # starts took 0.3-0.7 s with nothing recorded).
                        if settled:result.setdefault('settled_before_decision',[]).append({'decision':decision,'handled':settled})
                        async with measured_phase(phases,'map_ready',decision=decision):
                            readiness=await self.await_interactive_map(context,already_ready=getattr(self,'last_encounter_ready',False),
                                prefetch_human_diplomacy=(decision==0 and getattr(self.client,'batch_options_supported',False)))
                            prefetched_diplo=readiness.pop('human_diplomacy_state',None)
                            if decision==0:result['native_map_ready']=readiness
                            else:result.setdefault('map_ready_after_orders',[]).append(readiness)
                        if decision==0:
                            # The human's requests to this faction are answered in its own turn (one turn delayed,
                            # campaign_human_diplomacy); the bridge's register is refreshed for the human's next turn.
                            async with measured_phase(phases,'human_diplomacy',decision=decision):
                                answered=await self.human_diplomacy.answer_requests(context,prefetched_state=prefetched_diplo)
                            if answered:result['human_diplomacy_answers']=answered
                        # Opening a turn-start report and acknowledging a notification change nothing the catalog
                        # reads (the event happened before the turn); a choice (a scroll button, an offer) or a
                        # dialogue may (2026-12-15: report 75 discarded 25 of 60 prefetches).
                        handled_in_wait=any('choice' in x for x in settled or []) or bool(self.automatic_dialogue_outcomes)
                        if self.automatic_dialogue_outcomes:
                            result['outcomes'].extend(self.automatic_dialogue_outcomes);self.automatic_dialogue_outcomes=[]
                        peeking=decision==0 and self.plan_ahead and getattr(self.client,'peek_supported',False)
                        # The recheck reads only other factions' threat summaries: it goes out with this
                        # faction's own catalog reads. The peeks that follow swap catalog fields, so they wait.
                        recheck=asyncio.create_task(self.recheck_ahead(context)) if peeking else None
                        pending_recheck=recheck
                        first=None
                        if prefetch is not None:
                            try:first=await prefetch
                            except Exception:first=None
                            if handled_in_wait or not speculative_reads_valid(first):first=None
                            result['catalog_prefetch']='used' if first is not None else 'discarded'
                        try:
                            async with measured_phase(phases,'catalog',decision=decision):
                                state,actions=await self.catalog(context,result['outcomes'],note,attempted,first=first)
                                cataloged_at=len(result['outcomes'])
                        except BaseException:
                            if recheck:recheck.cancel();await asyncio.gather(recheck,return_exceptions=True);pending_recheck=None
                            raise
                        # When this faction has no pre-made plan (e.g. turn 0 faction 0), defer peek_ahead until
                        # right after foreground decide() starts: foreground grabs concurrency slot #1 immediately
                        # and peek_ahead's read-only bridge reads run concurrently while the model thinks.
                        deferred_peek=peeking and context['faction'] not in self.ahead
                        if peeking and not deferred_peek:
                            async with measured_phase(phases,'peek',decision=decision):
                                rechecked=await recheck;pending_recheck=None
                                peeked=await self.peek_ahead(context)
                            if rechecked:result['plans_dropped_by_recheck']=rechecked
                            if peeked:result['peeked_ahead']=peeked
                        from eb_ai.campaign.digest import last_seen,since_last_turn
                        if digest is None:
                            seen_owners=last_seen(previous_memory,context['turn'])
                            digest=since_last_turn(previous_memory,state,self.faction_names());result['since_your_last_turn']=digest
                        if opening_balance is None:opening_balance=state['money']
                        shaped=time.perf_counter()
                        state,last_observation=self.shape_state(context,state,previous_memory,digest,seen_owners,opening_balance)
                        own=next((t for t in reversed(self.catalog_timings) if t['faction']==context['faction'] and not t['peek']),None)
                        if own:result.setdefault('catalog_timings',[]).append({**own,'shape_ms':round((time.perf_counter()-shaped)*1000,1),'shape_steps':getattr(self,'shape_marks',None)})
                    else:state,actions=unmodified_state;unmodified_state=None
                    standing=current_standing(standing,self.identities.get(context['faction'],{}))
                    state['standing_orders']=[{k:v for k,v in o.items() if k!='identity'} for o in standing.values()]
                    if city_policy:state['city_policies']=city_policy
                    state_path=directory/('state-'+str(decision)+'.json')
                    if self.defer_turn_write:
                        # Snapshot compact JSON in a worker thread so 80-350 KB state dumps never stall the event loop.
                        self._pending_writes.append(asyncio.create_task(asyncio.to_thread(atomic_json,state_path,dict(state))))
                    else:atomic_json(state_path,state)
                    # The last decision of the bound ends the turn natively, as the time limit does.
                    time_up=budget_left()<MIN_DECISION_SECONDS or decision==self.max_decisions-1
                    ahead_plan=None
                    if decision==0 and context['faction'] in self.ahead:
                        async with measured_phase(phases,'ahead_wait',decision=decision):
                            ahead_plan=await self.use_ahead(self.ahead.pop(context['faction']),context,state,digest,result,budget_left)
                    # 'wait_until_offered': the replay may run in any later turn of that faction, the first whose
                    # catalog offers all its orders (e.g. a recruited agent whose arrival turn depends on the queue).
                    patient=bool(self.replay_plan and self.replay_plan.get('wait_until_offered'))
                    replay=self.replay_plan if self.replay_plan and self.replay_plan.get('faction')==context['faction'] and \
                        (context['turn']==self.replay_plan.get('turn') or (patient and context['turn']>=self.replay_plan.get('turn',0))) \
                        and decision==self.replay_plan.get('decision',0) else None
                    try:
                        if replay is not None:
                            # Diagnostic replay (--replay-plan): the recorded orders of a crashed turn, matched to this
                            # catalog by description; no model call. Reproduction only, never in normal runs.
                            by_description={a.get('description'):a['id'] for a in state.get('actions',[])}
                            # A description with * matches the first offered one by wildcard (names not known ahead).
                            import fnmatch
                            for d in replay['actions']:
                                if '*' in d:
                                    found=next((k for k in by_description if k and fnmatch.fnmatchcase(k,d)),None)
                                    if found:by_description[d]=by_description[found]
                            missing=[d for d in replay['actions'] if d not in by_description]
                            if missing and patient:replay=None
                            elif missing:raise RuntimeError('Replay orders not offered: '+str(missing))
                        if replay is not None:
                            from eb_ai.campaign.general import CharacterMarch
                            plan=CampaignPlan(intent='Diagnostic replay of a recorded turn',note=replay.get('note',''),actions=[by_description[d] for d in replay['actions']],
                                              character_marches=[CharacterMarch(**m) for m in replay.get('character_marches',[])])
                            result.setdefault('replayed_plans',[]).append(replay)
                            # Diagnostic: the terms a replayed talk proposes (term codes, campaign_diplomacy.TERMS),
                            # instead of the envoy model's choice; the other side's model still answers.
                            forced=replay.get('diplomacy_terms') or ({'option':replay['diplomacy_option']} if replay.get('diplomacy_option') else None)
                            self.replay_diplomacy_terms=(replay['faction'],forced) if forced else None
                            # A replay may continue with the next decision's orders (then): a second catalog is read
                            # after the first orders, e.g. two generals joined, then an ancillary moved between them.
                            # 'later': further replays (each {faction, turn, actions, ...}) once this one is used up.
                            later=replay.get('later') or []
                            self.replay_plan={**replay['then'],'faction':replay['faction'],'turn':replay['turn'],'decision':decision+1,'later':later} if replay.get('then') \
                                else ({**later[0],'later':later[1:]} if later else None)
                        elif ahead_plan is not None:plan=ahead_plan
                        elif not time_up:
                            # A request never outlives the faction's remaining budget.
                            if base_request_timeout is not None:general.timeout=min(base_request_timeout,budget_left())
                            async with measured_phase(phases,'model',decision=decision):
                                if deferred_peek:
                                    decide_task=asyncio.create_task(self.decide(general,state))
                                    await asyncio.sleep(0)
                                    try:
                                        async with measured_phase(phases,'peek',decision=decision):
                                            rechecked=await pending_recheck;pending_recheck=None
                                            peeked=await self.peek_ahead(context)
                                        if rechecked:result['plans_dropped_by_recheck']=rechecked
                                        if peeked:result['peeked_ahead']=peeked
                                    except BaseException:
                                        if not decide_task.done():decide_task.cancel()
                                        await asyncio.gather(decide_task,return_exceptions=True)
                                        raise
                                    deferred_peek=False
                                    plan=await decide_task
                                else:
                                    plan=await self.decide(general,state)
                        if deferred_peek:
                            async with measured_phase(phases,'peek',decision=decision):
                                rechecked=await pending_recheck;pending_recheck=None
                                peeked=await self.peek_ahead(context)
                            if rechecked:result['plans_dropped_by_recheck']=rechecked
                            if peeked:result['peeked_ahead']=peeked
                            deferred_peek=False
                    except ValueError as error:
                        # A malformed/over-budget model plan has made no native
                        # request. Return the exact validation refusal to that
                        # same faction without repeating an unchanged catalog.
                        result['outcomes'].append({'kind':'plan_refused','result':{'ok':False,'invoked':False,'reason':str(error)}})
                        atomic_json(directory/'turn.json',result)
                        state={**state,'plan_validation_feedback':str(error)};unmodified_state=(state,actions)
                        continue
                    except TimeoutError:
                        if not getattr(general,'last_request_cleanup_confirmed',False):raise
                        if budget_left()<MIN_DECISION_SECONDS:time_up=True # cut by the turn budget
                        else:
                            if model_timeouts:raise
                            # The failed model call has emitted no native plan and
                            # its exact provider process was reaped. Re-observe and
                            # retry once within the existing turn/decision bounds.
                            model_timeouts+=1
                            result['outcomes'].append({'kind':'model_timeout','result':{'ok':False,'invoked':False,
                                'reason':'Provider request timed out before any plan execution; owned process cleanup confirmed; one fresh-state retry'}})
                            atomic_json(directory/'turn.json',result)
                            continue
                    if time_up:
                        # Budget used: no model call; end the turn natively with what is done.
                        if 'end_turn' not in actions:raise RuntimeError('Turn time limit reached but no end_turn is offered')
                        result['outcomes'].append({'kind':'time_limit','result':{'ok':True,'invoked':False,
                            'reason':'Turn budget of '+str(round(turn_bound))+' s used; the turn ends with the orders already executed'}})
                        atomic_json(directory/'turn.json',result)
                        plan=CampaignPlan(intent='Turn time limit reached: end the turn with the orders already executed.',note=note or '',actions=['end_turn'])
                    result['decisions'].append(plan.model_dump());atomic_json(directory/'turn.json',result)
                    repeated=[]
                    try:
                        orders=compile_plan_orders(plan,actions,attempted,repeated)
                        # Only repeats left: ask again as before. Otherwise a repeat is skipped with its earlier
                        # outcome and the rest runs (2026-12-15: one repeated travel order cost a 26 s call).
                        if repeated and not orders:raise repeated[0]
                    except ValueError as error:
                        feedback=str(error)
                        if isinstance(error,RepeatedOrder):
                            earlier=next((o for o in reversed(result['outcomes']) if o.get('action_id')==error.key),None)
                            if earlier:feedback+='. Its earlier outcome: '+str((earlier.get('result') or {}).get('reason'))[:300]
                        result['outcomes'].append({'kind':'plan_refused','result':{'ok':False,'invoked':False,'reason':feedback}})
                        atomic_json(directory/'turn.json',result)
                        state={**state,'plan_validation_feedback':feedback};unmodified_state=(state,actions)
                        continue
                    note=plan.note
                    for error in repeated:
                        earlier=next((o for o in reversed(result['outcomes']) if o.get('action_id')==error.key),None)
                        text=str(error)+'; skipped, the rest of the plan runs'+('. Its earlier outcome: '+str((earlier.get('result') or {}).get('reason'))[:300] if earlier else '')
                        result['outcomes'].append({'kind':'order_note','result':{'ok':False,'invoked':False,'reason':text}})
                    for text in getattr(plan,'dropped',[]) or []:
                        result['outcomes'].append({'kind':'order_note','result':{'ok':False,'invoked':False,'reason':text}})
                    orders,stale_transport=drop_stale_transport_orders(orders)
                    ancillary_skips=ancillary_plan_errors(state,orders,self.ancillary_reference or {})
                    join_skips=join_plan_errors(state,orders)
                    for key,action in stale_transport:
                        result['outcomes'].append({'action_id':key,'kind':'order_note','result':{'ok':False,'invoked':False,
                            'reason':'not run: fleet character '+str(action.get('fleet_character_id'))+' is moved earlier in this plan, so this '+str(action.get('kind'))+' offer used its old position; plan it next turn from the new position'}})
                    # Filter ancillary_skips and join_skips OUT of orders before the loop so start_static_batch
                    # never spawns bridge calls for already-skipped duplicate ancillaries (v22 f17/f19 t23).
                    filtered_orders=[]
                    for key,action in orders:
                        if key in ancillary_skips:
                            result['outcomes'].append({'action_id':key,'kind':'order_note','result':{'ok':False,'invoked':False,
                                'reason':'not run: '+ancillary_skips[key]+'; ignored'}})
                        elif key in join_skips:
                            result['outcomes'].append({'action_id':key,'kind':'order_note','result':{'ok':False,'invoked':False,
                                'reason':'not run: '+join_skips[key]+'; ignored'}})
                        else:
                            filtered_orders.append((key,action))
                    orders=filtered_orders
                    known=self.identities.get(context['faction'],{})
                    for order in getattr(plan,'standing_orders',[]) or []:
                        key=order['target']+':'+str(order['id'])
                        standing[key]={**order,'identity':known.get(key)}
                    objectives.update({o['action_id']:o for o in getattr(plan,'battle_objectives',[]) or []})
                    if getattr(plan,'city_policies',None) is not None:city_policy=plan.city_policies
                    waiting=set();batched={}
                    for position,(key,action) in enumerate(orders):
                        if key not in batched and self.batch_static_orders:
                            if self.batchable(action):
                                batched.update(await self.start_static_batch(context,orders[position:],waiting))
                            elif action['kind']=='disband' and getattr(self.client,'native_disband_supported',False):
                                batched.update(self.start_disband_batch(context,orders[position:],waiting))
                        if waiting&identities_of(action):
                            result['outcomes'].append({'action_id':key,'kind':'order_note','result':{'ok':False,'invoked':False,
                                'reason':'not run: its army or character is still on its way to join another army'}})
                            continue
                        attempted.add(key)
                        if key=='end_turn' and self.queued_siege_probe:
                            for faction,army_identity in [q for q in self.queued_siege_probe if q[0]==context['faction']]:
                                reply=await self.client.request(context,'siege_equipment',army_identity=army_identity,require_ok=False)
                                atomic_json(self.directory/'siege-probes'/('queue-f'+str(faction)+'-t'+str(context['turn'])+'-'+str(army_identity)+'.json'),reply)
                        if key=='end_turn' and getattr(self.client,'model_diplomacy_supported',False):
                            await self.continue_diplomatic_travel(context,attempted,executed_this_turn,result,phases,decision)
                        if key=='end_turn' and city_policy:
                            await self.run_city_policies(context,city_policy,state,actions,attempted,executed_this_turn,result,phases,decision)
                        closing_deferred=None;closing_encounter=None
                        if key=='end_turn':
                            # The settlements' rows as the turn ends are what next turn's cash change is measured
                            # against (campaign_ledger); the plan made ahead is judged against the army after this
                            # turn's own battles and disbands (2026-12-14: own attack casualties read as heavy
                            # losses and discarded plans). When closing_catalog runs, reuse its cities read instead
                            # of doing a redundant cities + armies round-trip right before it.
                            moved=self.plan_ahead and [o for o in result['outcomes'][cataloged_at:] if o.get('kind') not in STATIC_ORDERS and (o.get('result') or {}).get('invoked')]
                            if moved:
                                # Marches, garrison moves, joins and battles after the last catalog changed rosters
                                # and positions: the next plan starts from the map as this turn leaves it
                                # (2026-12-14: disbands planned "from army 1" for units that had marched out).
                                # When Stage-1 batching covers every read (speculative_reads_valid), only the 1-frame
                                # bridge reads (+ encounter) run before end_turn; Python assembly + shape_state overlap end_turn!
                                async with measured_phase(phases,'closing_catalog',decision=decision):
                                    if getattr(self.client,'batch_options_supported',False):
                                        if getattr(self.client,'encounter_roots_supported',False):
                                            closing_raw,closing_encounter=await asyncio.gather(self.catalog_reads(context),self.rpc(context,'encounter'))
                                        else:
                                            closing_raw=await self.catalog_reads(context)
                                        if speculative_reads_valid(closing_raw):
                                            closing_deferred=closing_raw
                                        else:
                                            closing,_=await self.catalog(context,result['outcomes'],note,attempted,first=closing_raw)
                                            closing_ledger=closing_record(closing.get('cities'))
                                            shaped=time.perf_counter()
                                            state,_=self.shape_state(context,closing,previous_memory,digest,seen_owners,opening_balance)
                                            result.setdefault('catalog_timings',[]).append({**self.catalog_timings[-1],'closing':True,
                                                'shape_ms':round((time.perf_counter()-shaped)*1000,1),'shape_steps':getattr(self,'shape_marks',None)})
                                            cataloged_at=len(result['outcomes']);closing_soldiers=soldiers_of(state)
                                    else:
                                        closing,_=await self.catalog(context,result['outcomes'],note,attempted)
                                        closing_ledger=closing_record(closing.get('cities'))
                                        shaped=time.perf_counter()
                                        state,_=self.shape_state(context,closing,previous_memory,digest,seen_owners,opening_balance)
                                        result.setdefault('catalog_timings',[]).append({**self.catalog_timings[-1],'closing':True,
                                            'shape_ms':round((time.perf_counter()-shaped)*1000,1),'shape_steps':getattr(self,'shape_marks',None)})
                                        cataloged_at=len(result['outcomes']);closing_soldiers=soldiers_of(state)
                            else:
                                reads=[self.rpc(context,'cities')]+([self.rpc(context,'armies')] if self.plan_ahead else [])
                                if getattr(self.client,'encounter_roots_supported',False):reads.append(self.rpc(context,'encounter'))
                                closing_reads=await asyncio.gather(*reads,return_exceptions=True)
                                closing_ledger=None if isinstance(closing_reads[0],BaseException) else closing_record(closing_reads[0].get('cities'))
                                if self.plan_ahead:
                                    closing_soldiers=None if isinstance(closing_reads[1],BaseException) else soldiers_of(closing_reads[1])
                                if getattr(self.client,'encounter_roots_supported',False):
                                    enc=closing_reads[-1]
                                    if not isinstance(enc,BaseException):closing_encounter=enc
                        async with measured_phase(phases,'execute',decision=decision,kind=action['kind']):
                            self.pending_battle=self.battle_sides(action,objectives.get(key)) if action['kind'] in ('attack','besiege') else None
                            try:
                                if closing_deferred is not None:
                                    exec_task=asyncio.create_task(self.execute(context,action,prefetched_encounter=closing_encounter))
                                    # Yield once so end_turn goes out over TCP immediately before synchronous Python catalog/shape runs.
                                    await asyncio.sleep(0)
                                    try:
                                        closing,_=await self.catalog(context,result['outcomes'],note,attempted,first=closing_deferred)
                                        closing_ledger=closing_record(closing.get('cities'))
                                        shaped=time.perf_counter()
                                        state,_=self.shape_state(context,closing,previous_memory,digest,seen_owners,opening_balance)
                                        result.setdefault('catalog_timings',[]).append({**self.catalog_timings[-1],'closing':True,
                                            'shape_ms':round((time.perf_counter()-shaped)*1000,1),'shape_steps':getattr(self,'shape_marks',None)})
                                        cataloged_at=len(result['outcomes']);closing_soldiers=soldiers_of(state)
                                    except BaseException:
                                        if not exec_task.done():exec_task.cancel()
                                        await asyncio.gather(exec_task,return_exceptions=True)
                                        raise
                                    outcome=await exec_task
                                elif key=='end_turn' and closing_encounter is not None:
                                    outcome=await self.execute(context,action,prefetched_encounter=closing_encounter)
                                else:
                                    outcome=await (batched.pop(key) if key in batched else self.execute(context,action))
                            finally:self.pending_battle=None
                        executed_this_turn.append((action,outcome))
                        if (refusal:=travel_refusal(action,outcome,context['turn'])):self.refused_travel.append(refusal)
                        entry={'action_id':key,'kind':action['kind'],'name':action.get('name'),'result':outcome}
                        if action.get('enter_city'):entry['enter_city']=action['enter_city']
                        if action['kind'] in ('attack','besiege'):
                            entry['battle_objective']=objectives.get(key) or {'goal':'decisive_win','default':True}
                        result['outcomes'].append(entry)
                        if key=='end_turn':
                            result.update(phase='orders-completed',seconds=time.monotonic()-began)
                            from eb_ai.campaign.diplomacy import own_diplomatic_history
                            if last_observation is not None:
                                result['memory_observation']=last_observation
                                result['last_seen_owners']={**seen_owners,**{n:{'owner':o,'turn':context['turn']} for n,o in last_observation['visible_owners'].items()}}
                            mem_payload={**previous_memory,'observation':result.get('memory_observation'),'last_seen_owners':result.get('last_seen_owners',seen_owners),
                                                'note':note,'standing_orders':standing,'turn':context['turn'],'unit':self.client.record['unit'],
                                                'invocation':self.client.record['invocation'],
                                                'turn_opening_balance':opening_balance,'closing_balance':outcome.get('actor_balance_after'),
                                                'closing_ledger':closing_ledger,'refused_travel':self.refused_travel[-40:],'city_policies':city_policy,
                                                'diplomatic_history':own_diplomatic_history(self.private_diplomatic_history,self.diplomatic_records,context['faction'])}
                            self._memory_cache[context['faction']]=mem_payload
                            if self.defer_turn_write:
                                self._pending_writes.append(asyncio.create_task(asyncio.to_thread(atomic_json,memory,mem_payload)))
                            else:
                                await asyncio.to_thread(atomic_json,memory,mem_payload)
                            if self.plan_ahead:
                                self.start_ahead(context,state,note,result,model,effort,directory,cataloged_at,closing_soldiers)
                                self.disturb(context,executed_this_turn)
                            self.results.append(result);return result
                        # A refusal with no native effect (an occupied march target, a vanished target) skips that
                        # order; the plan's other orders, end_turn included, still run (2026-12-13: a faction
                        # led every plan with one refused march and never reached end_turn in 12 decisions).
                        if outcome.get('replan_required'):break
                        if outcome.get('action_pending'):
                            # A verified pending approach (a join whose army needs more turns; census and
                            # rosters checked) completes natively. Orders of the armies and characters in it
                            # wait for it; the plan's other orders run once the map settles (2026-12-14: each
                            # pending join cost a fresh model call mid-turn).
                            waiting|=identities_of(action)
                            await self.settle_encounter(context,wait_for_map=True)
                        if not outcome.get('ok') and outcome.get('invoked') and not outcome.get('effect_known'):break
                raise RuntimeError('Model did not complete its turn within the decision bound')
        except CampaignTerminal as terminal:
            result.update(phase='terminal-observed',terminal=terminal.observation,seconds=time.monotonic()-began)
            raise
        except BaseException as error:
            result.update(phase='failed',error=type(error).__name__+': '+str(error),seconds=time.monotonic()-began)
            raise
        finally:
            if pending_recheck is not None:
                if not pending_recheck.done():pending_recheck.cancel()
                await asyncio.gather(pending_recheck,return_exceptions=True)
            try:await general.close()
            finally:
                if self.defer_turn_write and result.get('phase')=='orders-completed':
                    def _commit_turn():
                        phases.close()
                        atomic_json(directory/'turn.json',result)
                    self._pending_writes.append(asyncio.create_task(asyncio.to_thread(_commit_turn)))
                else:
                    phases.close()
                    await self.flush_writes()
                    await asyncio.to_thread(atomic_json,directory/'turn.json',result)
