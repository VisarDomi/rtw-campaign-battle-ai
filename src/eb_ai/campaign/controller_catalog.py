"""Native campaign catalog reading, UI settlement polling, and tax/city option discovery."""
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
from eb_ai.campaign.controller_helpers import *  # noqa: F401,F403


class CampaignCatalogMixin:
    async def rpc(self, context, action, **arguments):
        if context.get('peek_via'):
            # Another faction's own report, read during the current faction's turn (peek_ahead).
            from eb_ai.campaign.ahead import PEEK_READS,PeekUnavailable
            if action not in PEEK_READS:raise PeekUnavailable(action)
            if context['faction']==context['peek_via'].get('faction'):
                # The current faction's own report (boundary_recheck): the same read-only reads, as its own.
                reply=await self.client.request(context['peek_via'],action,**arguments)
            else:reply=await self.client.request(context['peek_via'],action,peek_faction=context['faction'],**arguments)
        else:reply=await self.client.request(context,action,**arguments)
        raise_if_terminal(reply)
        return reply

    def char_read(self, context):
        """Read owned characters, skipping the 8-tile neighbor scan when vision+batch are active."""
        if getattr(self.client,'vision_supported',False) and getattr(self.client,'batch_options_supported',False):
            return self.rpc(context,'characters',include_moves=0)
        return self.rpc(context,'characters')

    def moved_this_turn(self,context,actor):
        """Whether the character has used movement this turn (its movement is below the first seen in the turn)."""
        start=self.turn_start_movement.get((context.get('faction'),context.get('turn')),{}).get(actor.get('identity'))
        return start is not None and isinstance(actor.get('movement'),(int,float)) and actor['movement']<start-0.01

    def take_forced_terms(self,context):
        """Diagnostic replay only: the terms a replayed talk of that faction proposes, used once (also by a talk
        that opens on the envoy's arrival a turn later)."""
        forced=getattr(self,'replay_diplomacy_terms',None)
        if not forced or forced[0]!=context.get('faction'):return None
        self.replay_diplomacy_terms=None;return forced[1]

    async def close_enemy_panel(self,context):
        """Close enemy_settlement_info_scroll. If refused with invoked=False, re-read ui_state:
        if the panel is already gone, accept that verified closed state; if still open, raise UnexplainedStop
        with full bridge refusal and root evidence."""
        reply=await self.client.request(context,'close_enemy_panel',require_ok=False)
        if reply.get('ok'):
            await self.frame_pace(context)
            return True
        if not reply.get('invoked'):
            ui=await self.rpc(context,'ui_state')
            still=[r for r in (ui.get('roots') or []) if r.get('name')=='enemy_settlement_info_scroll']
            if not still:
                return False
            raise UnexplainedStop('Foreign settlement panel remained open after close_enemy_panel refusal',
                {'reply':reply,'roots':still})
        raise RuntimeError('Native close_enemy_panel refused after invocation: '+str(reply.get('reason')))

    async def await_interactive_map(self,context,*,already_ready=False,prefetch_human_diplomacy=False):
        """Faction-start return precedes some asynchronous map/UI handoffs.

        Do not issue a selection during that transition: its ACK can precede
        the engine clearing it. The surrounding owner-provided turn deadline
        remains in force, and no selection or strategy order is retried here.
        """
        began=time.monotonic();observations=0;stable=1 if already_ready else 0;state=None;closed_info=set()
        try:
            while True:
                state=await self.rpc(context,'ui_state');observations+=1
                if getattr(self.client,'model_diplomacy_supported',False) and any(r['name']=='diplomacy_scroll' for r in state.get('roots',[])):
                    from eb_ai.campaign.diplomacy import negotiate
                    outcome=await negotiate(self,context,desired_terms=self.take_forced_terms(context))
                    self.automatic_dialogue_outcomes.append({'kind':'diplomacy','result':outcome})
                    stable=0;continue
                # A march that meets an enemy opens the stock battle panels
                # before the next order: resolve them as for any encounter.
                if any('battle' in r['name'] or 'siege' in r['name'] for r in state.get('roots',[])):
                    outcome=await self.settle_encounter(context,preserve_queued_siege=True)
                    self.automatic_dialogue_outcomes.append({'kind':'encounter_during_map_wait','result':{'ok':True,'invoked':bool(outcome),'encounters':outcome}})
                    stable=0;await self.frame_pace(context);continue
                panels=[r for r in state.get('roots',[]) if r['name']=='enemy_settlement_info_scroll']
                if panels:
                    key=panels[0].get('identity',0)
                    if key not in closed_info:
                        await self.close_enemy_panel(context);closed_info.add(key)
                    stable=0;await self.frame_pace(context);continue
                stable=stable+1 if state.get('end_turn_ready') else 0
                if stable>=2:
                    policy=None;human_diplo=None
                    need_policy=bool(getattr(self.client,'model_city_policy_supported',False))
                    need_diplo=bool(prefetch_human_diplomacy and getattr(self.client,'model_diplomacy_supported',False)
                                    and (getattr(self.client,'campaign_state',None) or {}).get('human_faction') is not None
                                    and context.get('faction')!=20)
                    if need_policy and need_diplo:
                        policy,human_diplo=await asyncio.gather(
                            self.rpc(context,'retain_model_city_policies'),
                            self.client.request(context,'human_diplomacy_requests',require_ok=False))
                    elif need_policy:
                        policy=await self.rpc(context,'retain_model_city_policies')
                    elif need_diplo:
                        human_diplo=await self.client.request(context,'human_diplomacy_requests',require_ok=False)
                    out={'seconds':time.monotonic()-began,'observations':observations,'ready':state,'city_policy':policy}
                    if human_diplo is not None:out['human_diplomacy_state']=human_diplo
                    return out
                # Orders no longer select first (unselected_orders): two consecutive ready reads a frame apart rule out
                # a transient flip (2026-12-15: the former 3-frame gap cost ~22 ms at every faction start).
                if getattr(self,'unselected_orders',False):await self.frame_pace(context)
                else:await self.settle(context,.1)
        except BaseException:
            atomic_json(self.directory/('blocked-map-f'+str(context['faction'])+'-t'+str(context['turn'])+'.json'),
                        {'context':context,'observations':observations,'last_ui':state,'orders_issued':0})
            raise

    async def prepare_city(self,context,city):
        # Native selection is synchronous (all1475 selections in case 1288c
        # reported the city immediately); a not-yet-ready panel opening is an
        # explicitly uninvoked refusal that paid_catalog already retries.
        await self.rpc(context,'select_city',city=city['id'])
        if city.get('auto_construction') is not False:
            await self.rpc(context,'construction_automation',city=city['id'],enabled=False)
        if city.get('auto_recruitment') is not False:
            await self.rpc(context,'recruitment_automation',city=city['id'],enabled=False)

    async def paid_catalog(self, context, city, kind,*,prepared=False):
        cid=city['id']
        if not prepared:await self.prepare_city(context,city)
        if kind in ('build','repair'):
            action='construction_options'
            opening='open_repair' if kind=='repair' else 'open_construction'
        elif kind=='retrain':
            return await self.rpc(context,'retraining_options',city=cid)
        else:
            action='recruitment_options';opening='open_recruitment'
        deadline=time.monotonic()+5;refusals=[]
        while True:
            opened=await self.client.request(context,opening,require_ok=False)
            if opened.get('ok'):break
            if opened.get('invoked'):raise RuntimeError('Panel changed without a confirmed operation')
            if kind=='repair':return {'money':None,'options':[],'unavailable':opened.get('reason')}
            # Selection and tab-opening are asynchronous UI transitions. Only
            # retry an explicitly uninvoked opening; never repeat a selection,
            # paid action or any operation with an uncertain effect.
            ui=await self.rpc(context,'ui_state');refusals.append({'reply':opened,'ui':ui})
            if time.monotonic()>=deadline:
                evidence={'context':context,'city':city,'opening':opening,'refusals':refusals}
                atomic_json(self.directory/('blocked-panel-f'+str(context['faction'])+'-t'+str(context['turn'])+'-c'+str(cid)+'-'+opening+'.json'),evidence)
                raise RuntimeError('Native '+opening+' remains unavailable after selection: '+str(opened.get('reason'))+'; UI='+json.dumps(ui))
            await self.settle(context,.1)
        # The bridge reads the panel's card list and refuses cards that belong to another
        # settlement (the list before the refresh); an empty list may also be a list not yet
        # filled. Read at once and wait a frame only for those, up to PANEL_FRAMES frames.
        for waited in range(PANEL_FRAMES+1):
            reply=await self.client.request(context,action,city=cid,require_ok=False)
            raise_if_terminal(reply)
            if reply.get('ok') and (reply.get('options') or waited==PANEL_FRAMES):return reply
            if not reply.get('ok') and reply.get('invoked'):raise RuntimeError('Native '+action+' changed state: '+str(reply))
            if waited<PANEL_FRAMES:await self.frames(context,1)
        raise RuntimeError('Native '+action+' refused: '+str(reply.get('reason')))

    async def native_city_options(self,context):
        """{city identity: native build/recruit options} from one bridge request, or None (older bridge or refusal)."""
        if context.get('peek_via'):
            from eb_ai.campaign.ahead import PeekUnavailable
            if self.native_options_supported is False or not getattr(self.client,'native_city_options_supported',False):raise PeekUnavailable('native_city_options')
            reply=await self.rpc(context,'native_city_options',require_ok=False,timeout=30)
            if not reply.get('ok') or not isinstance(reply.get('cities'),list):raise PeekUnavailable('native_city_options: '+str(reply.get('reason')))
            self.native_money=reply['money']
            return {c['identity']:c for c in reply['cities']}
        if self.native_options_supported is False or not getattr(self.client,'native_city_options_supported',False):return None
        reply=await self.client.request(context,'native_city_options',require_ok=False,timeout=30)
        if not isinstance(reply,dict) or (reply.get('ok') and not isinstance(reply.get('cities'),list)):
            self.native_options_supported=False;return None
        raise_if_terminal(reply)
        if not reply.get('ok'):
            if reply.get('invoked'):raise RuntimeError('Native option read changed state: '+str(reply))
            self.native_options_supported=False;self.native_options_refusal=reply.get('reason');return None
        self.native_options_supported=True;self.native_money=reply['money']
        return {c['identity']:c for c in reply['cities']}

    async def verify_native_city(self,context,city,own):
        """Read the panels too and log any difference from the native lists (verification runs only)."""
        await self.prepare_city(context,city)
        row={'faction':context['faction'],'turn':context['turn'],'city':city['name']}
        for kind in ('build','recruit'):
            panel=await self.paid_catalog(context,city,kind,prepared=True)
            fields=('type','operation_raw','level','cost','turns','enabled') if kind=='build' else ('unit','kind','cost','soldiers','turns','enabled')
            a=sorted(tuple(o.get(f) for f in fields) for o in panel['options'])
            b=sorted(tuple(o.get(f) for f in fields) for o in own[kind])
            row[kind]={'panel':len(a),'native':len(b),'same':a==b,'only_panel':[x for x in a if x not in b][:8],'only_native':[x for x in b if x not in a][:8]}
        with (self.directory/'native-options-check.jsonl').open('a') as stream:stream.write(json.dumps(row)+'\n')

    async def demolition_options(self,context,city):
        """The native demolition quotes (128 ms per city, every decision) are
        read again only when the city's buildings change or after
        DEMOLITION_REREAD_TURNS turns (the refund follows building age).
        Execution re-reads the quote and refuses a changed one."""
        key=(context['faction'],city['identity'])
        buildings=json.dumps(city.get('buildings'),sort_keys=True)
        cached=self.demolition_quotes.get(key)
        if cached and cached[0]==buildings and 0<=context['turn']-cached[1]<DEMOLITION_REREAD_TURNS:return cached[2]
        packet=await self.rpc(context,'demolition_options',city=city['id'])
        self.demolition_quotes[key]=(buildings,context['turn'],packet)
        return packet

    async def settle(self,context,seconds):
        """Let the game advance as far as `seconds` did at 60 fps, the rate these waits were tuned at:
        that many frames (one bridge round trip each), so a 240 fps campaign waits a quarter of the time.
        Only the bridge client (CampaignClient.frame_waits) answers per frame; other clients sleep."""
        if not getattr(self.client,'frame_waits',False):return await asyncio.sleep(seconds)
        count=max(1,round(seconds*SETTLE_FPS))
        for done in range(count):
            # While a turn hands over (after end_turn) the bridge refuses this faction's reads:
            # wait the rest in wall time, as before frame waits.
            reply=await self.client.request(context,'ui_state',require_ok=False)
            raise_if_terminal(reply)
            if not reply.get('ok'):return await asyncio.sleep(seconds*(count-done)/count)

    async def frame_pace(self,context):
        """Pace a polling loop by one game frame. When the bridge answers once per frame (frame_waits),
        the loop's next RPC already advances a game frame, so an extra dummy ui_state wastes a frame."""
        if not getattr(self.client,'frame_waits',False):await asyncio.sleep(FRAME)

    async def await_transition(self,context,frames=15,*,actor_before=None):
        """After an invoked order, until the engine visibly starts it: a movement queued, a battle, a
        scroll, the map no longer ready, or (with instant moves) the actor already moved/merged.
        At most `frames` frames (the former fixed wait, 0.25 s at 60 fps)."""
        if not getattr(self.client,'frame_waits',False):return await asyncio.sleep(frames/SETTLE_FPS)
        check_actor=actor_before is not None and getattr(self.client,'batch_options_supported',False)
        for _ in range(frames):
            if check_actor:
                char_kw={'include_moves':0} if getattr(self.client,'vision_supported',False) else {}
                state,people=await asyncio.gather(
                    self.client.request(context,'encounter',require_ok=False),
                    self.client.request(context,'characters',require_ok=False,**char_kw))
            else:
                state=await self.client.request(context,'encounter',require_ok=False);people=None
            raise_if_terminal(state)
            if not state.get('ok'):return
            if state.get('pending') or state.get('choices') or state.get('movement_queue_count') or state.get('map_ready') is False:return
            if check_actor and people and people.get('ok'):
                aid,ax,ay,amp=actor_before
                cur=next((c for c in people.get('characters',[]) if c.get('identity')==aid),None)
                if cur is None or (cur.get('x'),cur.get('y'))!=(ax,ay) or cur.get('movement')!=amp:return

    async def frames(self,context,count=PANEL_FRAMES):
        """Let the game draw a few frames (a panel fills its option list in a
        later frame). Each bridge round trip is answered from the game's
        message pump, once per frame, so this waits frames, not wall time: the
        former fixed 100 ms was 6 frames at 60 fps but only ~2.4 frames with
        the monitor off, and 0.5 s per city in every state read."""
        for _ in range(count):await self.rpc(context,'ui_state')

    async def tax_catalog(self,context,city):
        # Opening is an ordinary deferred stock UI request. Once invoked, wait
        # for its result instead of issuing it a second time.
        await self.rpc(context,'select_city',city=city['id'])
        await self.rpc(context,'open_city_details',city=city['id'])
        deadline=time.monotonic()+5
        while True:
            ui=await self.rpc(context,'ui_state')
            if any(r['name']=='own_settlement_info_scroll' for r in ui['roots']):break
            if time.monotonic()>=deadline:raise RuntimeError('Owned tax panel did not become ready; opening is not replayed')
        return await self.rpc(context,'tax_options',city=city['id'])

    async def close_tax_panel(self,context):
        await self.rpc(context,'close_city_panel')
        deadline=time.monotonic()+5
        while True:
            ui=await self.rpc(context,'ui_state')
            if not any(r['name']=='own_settlement_info_scroll' for r in ui['roots']):return
            if time.monotonic()>=deadline:raise RuntimeError('Owned tax panel did not close; close event is not replayed')

    async def catalog_reads(self,context):
        """The catalog's first stage: faction-wide reads that change nothing and need no panel. The bridge
        answers up to 16 queued requests in one dispatch, so they go out together instead of one per frame;
        the native option lists depend on nothing read here and go out in the same dispatch (2026-12-14: each
        dependent stage cost a game frame, 40-60 ms)."""
        async def nothing():return None
        def maybe(flag,action,**kw):return self.rpc(context,action,**kw) if getattr(self.client,flag,False) else nothing()
        vision_on=getattr(self.client,'vision_supported',False)
        batch_on=getattr(self.client,'batch_options_supported',False)
        native_task=asyncio.create_task(self.native_city_options(context))
        try:
            reads=await asyncio.gather(
                self.rpc(context,'cities'),self.rpc(context,'armies'),
                self.rpc(context,'characters',**({'include_moves':0} if vision_on and batch_on else {})),
                self.rpc(context,'nearby_targets'),
                maybe('vision_supported','vision'),self.rpc(context,'structures') if vision_on else nothing(),
                maybe('diplomacy_supported','diplomacy'),maybe('assassination_supported','assassination_targets'),
                maybe('sabotage_supported','sabotage_targets'),maybe('leader_traits_supported','leader_traits'),
                self.rpc(context,'all_city_extras',require_ok=False,timeout=30) if batch_on else nothing(),
                self.rpc(context,'all_disband_options',require_ok=False,timeout=30) if (batch_on and getattr(self.client,'disband_supported',False)) else nothing(),
                maybe('army_transport_supported','transport_inventory') if batch_on else nothing())
            return (*reads,await native_task)
        except BaseException:
            native_task.cancel();await asyncio.gather(native_task,return_exceptions=True);raise

    async def catalog(self, context, outcomes, note, attempted, first=None):
        began=time.perf_counter()
        if first is None:first=await self.catalog_reads(context)
        if len(first)==14:
            (cities,armies,characters,targets,vision,structures,diplomacy,assassination,sabotage,leader,
             batched_extras,batched_disbands,batched_transport,native)=first
        else:
            (cities,armies,characters,targets,vision,structures,diplomacy,assassination,sabotage,leader,native)=first
            batched_extras=batched_disbands=batched_transport=None
        assassination_targets=assassination['targets'] if assassination else []
        sabotage_targets=sabotage['targets'] if sabotage else []
        transported={a['identity']:a['transport_fleet_identity'] for a in armies['armies'] if a.get('transport_fleet_identity')}
        self.army_leaders[context['faction']]={c['identity'] for c in characters['characters'] if c.get('leading_units') and c.get('kind')!=3}
        if not context.get('peek_via'):
            self.last_characters=characters['characters']
            key=(context.get('faction'),context.get('serial'),context.get('turn'))
            self._static_cities=(key,cities['cities'])
            self._static_characters=(key,characters['characters'])
        actions={};public=[];city_summaries=[];march_catalog=[]
        def offer(kind, description, spec, **facts):
            key=kind+'-'+hashlib.sha256(json.dumps(spec,sort_keys=True).encode()).hexdigest()[:16]
            if key in attempted:return
            actions[key]={'kind':kind,**spec}
            public.append({'id':key,'description':description,**facts})
        money=cities['money']
        # Disband quotes need only the armies read: use Stage-1 batch when available, else per-army reads.
        disband_task=None;disband_by_army=None
        if getattr(self.client,'disband_supported',False):
            eligible=[army for army in armies['armies'] if not (army['identity'] in transported or army['identity'] in transported.values())
                      and (army.get('garrison_city_identity') or army.get('commander_identity'))]
            if isinstance(batched_disbands,dict) and batched_disbands.get('ok') and isinstance(batched_disbands.get('armies'),list):
                disband_by_army={entry['army_identity']:entry for entry in batched_disbands['armies']}
                missing=[a for a in eligible if a['identity'] not in disband_by_army]
                if missing:
                    disband_task=asyncio.create_task(bounded_gather([lambda a=a:self.rpc(context,'disband_options',army_identity=a['identity']) for a in missing]))
                    disband_task.add_done_callback(lambda t:t.cancelled() or t.exception())
            else:
                disband_task=asyncio.create_task(bounded_gather([lambda a=a:self.rpc(context,'disband_options',army_identity=a['identity']) for a in eligible]))
                # Read-only quotes: if the catalog stops early (a peek that needs a panel) they just finish unused.
                disband_task.add_done_callback(lambda t:t.cancelled() or t.exception())
        # Each besieging army's siege (bridge siege_equipment): use Stage-1 batch when available, else per-army reads.
        batched_sieges=({s['army_identity']:s for s in batched_extras['sieges']}
                        if isinstance(batched_extras,dict) and batched_extras.get('ok') and isinstance(batched_extras.get('sieges'),list) else None)
        siege_armies=[a for a in armies['armies'] if a.get('siege_target')] if getattr(self.client,'siege_equipment_supported',False) else []
        missing_sieges=[a for a in siege_armies if batched_sieges is None or a['identity'] not in batched_sieges]
        siege_task=asyncio.create_task(bounded_gather([lambda a=a:self.rpc(context,'siege_equipment',army_identity=a['identity'],require_ok=False) for a in missing_sieges])) if missing_sieges else None
        if siege_task:siege_task.add_done_callback(lambda t:t.cancelled() or t.exception())
        # Per-general infrastructure quotes and the transport inventory: use Stage-1 batch when available.
        batched_infra=({e['character_identity']:e for e in batched_extras['infrastructure']}
                       if isinstance(batched_extras,dict) and batched_extras.get('ok') and isinstance(batched_extras.get('infrastructure'),list) else None)
        extra_keys=[];extra_calls=[]
        if getattr(self.client,'infrastructure_supported',False):
            for c in characters['characters']:
                if c['kind']==5 and c['leading_units'] and (batched_infra is None or c['identity'] not in batched_infra):
                    extra_keys.append(('infrastructure',c['identity']));extra_calls.append(lambda c=c:self.rpc(context,'infrastructure_options',character=c['id']))
        if getattr(self.client,'army_transport_supported',False) and batched_transport is None:
            extra_keys.append(('transport',None));extra_calls.append(lambda:self.rpc(context,'transport_inventory'))
        extra_task=asyncio.create_task(bounded_gather(extra_calls)) if extra_calls else None
        if extra_task:extra_task.add_done_callback(lambda t:t.cancelled() or t.exception())
        prefetched={}
        extras_by_city=({entry['identity']:entry for entry in batched_extras['cities']}
                        if isinstance(batched_extras,dict) and batched_extras.get('ok') and isinstance(batched_extras.get('cities'),list) else None)
        if native is not None:
            # Panel-free per-city reads: use Stage-1 batched extras when available, else individual RPCs.
            calls=[];keys=[]
            for city in cities['cities']:
                cid_ident=city['identity']
                batched_city=(extras_by_city or {}).get(cid_ident)
                if batched_city is not None:
                    prefetched[('retrain',cid_ident)]=batched_city['retrain']
                    if getattr(self.client,'garrison_supported',False) and city['garrison_units']>1:
                        if batched_city.get('garrison') is not None:
                            prefetched[('garrison',cid_ident)]=batched_city['garrison']
                        else:
                            keys.append(('garrison',cid_ident));calls.append(lambda c=city:self.rpc(context,'garrison_move_options',city=c['id']))
                    if getattr(self.client,'demolition_supported',False):
                        if isinstance(batched_city.get('demolition'),dict):
                            prefetched[('demolition',cid_ident)]=batched_city['demolition']
                            dkey=(context['faction'],cid_ident)
                            self.demolition_quotes[dkey]=(json.dumps(city.get('buildings'),sort_keys=True),context['turn'],batched_city['demolition'])
                        else:
                            keys.append(('demolition',cid_ident));calls.append(lambda c=city:self.demolition_options(context,c))
                else:
                    keys.append(('retrain',cid_ident));calls.append(lambda c=city:self.rpc(context,'retraining_options',city=c['id']))
                    if getattr(self.client,'garrison_supported',False) and city['garrison_units']>1:
                        keys.append(('garrison',cid_ident));calls.append(lambda c=city:self.rpc(context,'garrison_move_options',city=c['id']))
                    if getattr(self.client,'demolition_supported',False):
                        keys.append(('demolition',cid_ident));calls.append(lambda c=city:self.demolition_options(context,c))
            if calls:prefetched.update(zip(keys,await bounded_gather(calls)))
        extra=dict(zip(extra_keys,await extra_task)) if extra_task else {}
        if batched_infra is not None:
            for cid,entry in batched_infra.items():extra.setdefault(('infrastructure',cid),entry)
        if batched_transport is not None:extra[('transport',None)]=batched_transport
        reads_done=time.perf_counter()
        unit_types=set()
        for city in cities['cities']:
            summary={k:v for k,v in city.items() if k!='identity'}
            own=(native or {}).get(city['identity'])
            # The engine's own option lists (one request for every city) replace the build and recruit
            # panels; a city still under automation is prepared (automation off) and read from its panels.
            use_native=own is not None and not own['build_automatic'] and not own['recruit_automatic'] and \
                city.get('auto_construction') is False and city.get('auto_recruitment') is False
            if own is not None and not use_native and context.get('peek_via'):
                # A peek never opens the panel that turns automation off; at its turn the faction's city is
                # prepared first, so the options are judged as they will be then (the bridge's rule without automation).
                own=manual_options(own,self.native_money);use_native=True
            if not use_native:await self.prepare_city(context,city)
            elif self.verify_native_options:await self.verify_native_city(context,city,own)
            damaged=any(type(b.get('health_raw')) is int and b['health_raw']<100 for b in city.get('buildings') or [])
            for kind in ('build','recruit','retrain','repair'):
                if use_native and kind in ('build','recruit'):
                    options={'money':self.native_money,'queue_count':own[kind+'_queue'],'options':own[kind]}
                elif use_native and kind=='repair':
                    # Repairs are the native list's operation 2 entries (the panel's repair tab; 2026-12-14
                    # verification: the build tab equals the native list without them in 274/274 reads).
                    repairs=[o for o in own['build'] if o['operation_raw']==2]
                    options={'money':self.native_money,'queue_count':own['build_queue'],'options':repairs}
                    if not repairs:options['unavailable']='no damaged building' if not damaged else 'no native repair option'
                elif use_native and ('retrain',city['identity']) in prefetched:
                    options=prefetched[('retrain',city['identity'])]
                else:
                    options=await self.paid_catalog(context,city,kind,prepared=True)
                if options.get('money') is not None:money=options['money']
                summary[kind+'_queue']=options.get('queue_count')
                summary[kind+'_catalog']=[{k:v for k,v in option.items() if k not in ('id','identity','quote')} for option in options['options']]
                if options.get('unavailable'):summary[kind+'_unavailable']=options['unavailable']
                for option in options['options']:
                    if option.get('unit') and option['unit'] in self.unit_definitions:unit_types.add(option['unit'])
                    if not option['enabled']:continue
                    if kind=='build' and option['operation_raw']>1:continue
                    if kind=='repair' and option['operation_raw']!=2:continue
                    if kind=='retrain' and option['cost']==0:continue
                    label=option.get('type',option.get('unit'))
                    offer(kind,kind+' '+str(label)+' in '+city['name'],
                        {'city_identity':city['identity'],'city_name':city['name'],'quote':option,'queue_count':options.get('queue_count')},
                        city=city['name'],cost=option['cost'],soldiers=option.get('soldiers'),turns=option.get('turns'))
            if self.recruitment:
                # Units each offered construction would add here, from EB's recruit
                # lines and the region's hidden resources, minus what the city has.
                current={o.get('unit') for o in summary.get('recruit_catalog') or []}
                for entry in public:
                    if entry.get('city')==city['name'] and entry['id'].startswith('build-'):
                        quote=actions[entry['id']]['quote']
                        new=adds(self.recruitment,context.get('name'),city['name'],quote['type'],quote['level'],current)
                        if new:entry['adds_units']=new;unit_types.update(n for n in new if n in self.unit_definitions)
            if getattr(self.client,'tax_supported',False):
                # The cities read carries the current level. Tax was settable in all 928 owned-city
                # catalogs of the 2026-12-14 ten-round run, so the catalog offers the other levels without
                # opening the settlement panel (six round trips per city); execution opens it and checks
                # the native choice before setting anything.
                level=city.get('tax_level_raw')
                if type(level) is int and 0<=level<=3:
                    tax={'city_identity':city['identity'],'current_level':level,'options':[{'level':i,'name':n,'enabled':True}
                         for i,n in enumerate(TAX_LEVELS)]}
                else:tax=await self.tax_catalog(context,city)
                summary['tax']={k:v for k,v in tax.items() if k not in ('type','request','ok','city_identity')}
                # One tax change per settlement per turn: flipping it back and forth is noise.
                changed=city['identity'] in self.taxed.get((context['faction'],context['turn']),set())
                if changed:summary['tax_changed_this_turn']=True
                for option in tax['options']:
                    if option['enabled'] and option['level']!=tax['current_level'] and not changed:
                        offer('tax','Set '+city['name']+' tax to '+option['name'],
                            {'city_identity':city['identity'],'city_name':city['name'],
                             'from_level':tax['current_level'],'level':option['level']},
                            policy='tax',city_id=city['id'],city=city['name'])
                if not (type(level) is int and 0<=level<=3):await self.close_tax_panel(context)
            if getattr(self.client,'demolition_supported',False):
                from eb_ai.campaign.demolition import offer_actions
                offer_actions(city,prefetched.get(('demolition',city['identity'])) or await self.demolition_options(context,city),offer)
            city_summaries.append(summary)
            if getattr(self.client,'garrison_supported',False) and city['garrison_units']>1 and garrison_march_available(city):
                army=next((a for a in armies['armies'] if a.get('garrison_city_identity')==city['identity']),None)
                if army:
                    quote=prefetched.get(('garrison',city['identity'])) or await self.rpc(context,'garrison_move_options',city=city['id'])
                    identities=[u['identity'] for u in army['units']]
                    digest=hashlib.sha256(struct.pack('<'+'I'*len(identities),*identities)).hexdigest()
                    if quote['army_identity']!=army['identity'] or quote['roster_sha256']!=digest:raise RuntimeError('Owned garrison roster changed during catalog observation')
                    # A general's bodyguard stays out of garrison group moves: in the one traced case the group
                    # move lost the general and his unit (2026-12-14, Gergovia); he marches as a character instead.
                    movable=[i for i,u in enumerate(army['units']) if u.get('movement_points') is not None and u['movement_points']>0
                             and u.get('category')!='general']
                    # River tiles pass the bridge's land test, but a group move
                    # onto one deletes the general who leads it (campaign_map.py).
                    open_tiles=[t for t in quote['targets'] if (t['x'],t['y']) not in self.rivers]
                    if open_tiles and movable:
                        march_catalog.append({'city_id':city['id'],'city':city['name'],'army_id':army['id'],
                            'unit_count':len(identities),'movable_unit_indices':movable,'targets':open_tiles,
                            'scope':'Visible empty-land candidates; the stock engine validates actual path and movement costs at execution.'})
                        actions['march-city-'+str(city['id'])]={'kind':'garrison_move','city_identity':city['identity'],
                            'city_name':city['name'],'army_identity':army['identity'],'unit_identities':identities,'roster_sha256':digest}
        sieges={a['identity']:batched_sieges[a['identity']] for a in siege_armies if batched_sieges and a['identity'] in batched_sieges}
        if siege_task is not None:
            for army,reply in zip(missing_sieges,await siege_task):
                if reply.get('ok'):sieges[army['identity']]=reply
        target_names={t['identity']:t.get('name') for t in targets['targets'] if t.get('kind')=='city'}
        target_walls={t['identity']:t.get('walls') for t in targets['targets'] if t.get('kind')=='city'}
        leader_by_army={c['army_identity']:c for c in characters['characters'] if c.get('army_identity')}
        for army_identity,siege in sieges.items():
            leader=leader_by_army.get(army_identity);city_name=target_names.get(siege['target'],'the besieged settlement')
            if not leader or siege.get('queue_count',7)>=7:continue
            points=max(1,siege.get('build_points') or 0)
            ram_only=target_walls.get(siege['target']) in RAM_ONLY_WALLS
            for option in siege['options']:
                if not option.get('available'):continue
                if ram_only and option['type']!=0:continue
                name=SIEGE_EQUIPMENT[option['type']]
                offer('siege_equipment','Build '+name+' for the siege of '+str(city_name)+' with '+leader['name'],
                    {'army_identity':army_identity,'equipment':option['type'],'target':siege['target'],'name':leader['name']},
                    cost=0,build_cost=option['cost'],army_build_points_per_turn=siege.get('build_points'),
                    turns_estimate=-(-option['cost']//points))
        if disband_by_army is not None or disband_task is not None:
            if disband_by_army is not None:
                if disband_task is not None:
                    missing=[a for a in eligible if a['identity'] not in disband_by_army]
                    for a,q in zip(missing,await disband_task):disband_by_army[a['identity']]=q
                quotes=[disband_by_army[a['identity']] for a in eligible]
            else:
                quotes=await disband_task
            for army,quoted in zip(eligible,quotes):
                # Offer at most one disband per (army, unit_type) per decision (the smallest/most-damaged unit
                # first); avoids repeating 10 identical garrison units in large empires while keeping every choice.
                best_by_unit={}
                for option in quoted['options']:
                    if not option['enabled']:continue
                    prev=best_by_unit.get(option['unit'])
                    if prev is None or (option.get('soldiers') or 0)<(prev.get('soldiers') or 0):
                        best_by_unit[option['unit']]=option
                for option in best_by_unit.values():
                    offer('disband','Disband '+option['unit']+' ('+str(option['soldiers'])+' soldiers) from army '+str(army['id']),
                        {'army_identity':army['identity'],'unit_identity':option['identity'],'unit_type':option['unit'],
                         'garrison_city_identity':army.get('garrison_city_identity'),'commander_identity':army.get('commander_identity')},
                        cost=0,army=army['id'],unit=option['unit'],soldiers=option['soldiers'],
                        base_upkeep=(unit_reference(self.unit_definitions.get(option['unit'],{})).get('base_costs') or {}).get('upkeep'),
                        upkeep_scope='Base EDU upkeep field, not an exact current charge or guaranteed disband saving; native settlement costs and cash history take priority.')
        terrain_cells=None;terrain_width=None;terrain_height=None;land_reach_cache={}
        if vision:
            from eb_ai.campaign.advisor import terrain
            terrain_cells=terrain(vision);terrain_width=vision.get('width');terrain_height=vision.get('height')
            if not context.get('peek_via'):
                self._last_terrain=(context.get('faction'),context.get('turn'),terrain_cells,terrain_width,terrain_height,land_reach_cache)
        def can_reach_land(character,point):
            return land_linked(terrain_cells,terrain_width,terrain_height,(character['x'],character['y']),
                               (int(point[0]),int(point[1])),land_reach_cache)
        army_men_by_id={a['identity']:sum(int(u.get('campaign_soldiers') or 0) for u in a.get('units') or []) for a in armies['armies']}
        faction_code=self.factions.get(context['faction'],{}).get('name')
        objs=getattr(self,'objectives',None) or {}
        by_f=objs.get('by_faction',objs) if isinstance(objs,dict) else {}
        destroy_targets=set((by_f.get(faction_code) or {}).get('destroy_or_outlast') or ())
        from eb_ai.campaign.diplomacy import own_diplomatic_history
        prior_talks=own_diplomatic_history(getattr(self,'private_diplomatic_history',[]),getattr(self,'diplomatic_records',[]),context['faction'])
        last_talk_by_faction={}
        for rec in prior_talks:
            peer=rec.get('target_faction') if rec.get('proposer')==context['faction'] else rec.get('proposer')
            if peer is None:peer=rec.get('peer_faction') or rec.get('counterparty')
            if isinstance(peer,int):last_talk_by_faction[peer]=rec
        best_diplo_by_faction={}
        for character in characters['characters']:
            if character.get('army_identity') in transported:continue
            if getattr(self.client,'model_diplomacy_supported',False) and character['kind']==2 and character['movement']>32 and not (character.get('route_points',0) or character.get('queued_route_segments',0)):
                for target in targets['targets']:
                    if target['kind']!='city' or target['faction']==20:continue
                    dist=max(abs(target['x']-character['x']),abs(target['y']-character['y']))
                    if dist>8 or not can_reach_land(character,(target['x'],target['y'])):continue
                    relation=next((r for r in (diplomacy or {}).get('relations',[]) if r['faction']==target['faction']),None)
                    if relation is None:continue
                    if any(o['kind']=='diplomacy' and o['result'].get('target_faction')==target['faction'] for o in outcomes):continue
                    prev=best_diplo_by_faction.get(target['faction'])
                    if prev is None or dist<prev[0]:
                        best_diplo_by_faction[target['faction']]=(dist,character,target,relation)
            if getattr(self.client,'spy_supported',False) and character['kind']==0 and character['movement']>32 and not (character.get('route_points',0) or character.get('queued_route_segments',0)):
                for target in targets['targets']:
                    if target['kind'] not in ('city','army') or max(abs(target['x']-character['x']),abs(target['y']-character['y']))>8:continue
                    if target['kind']=='city' and target.get('under_siege'):continue
                    if (target['x'],target['y'])==(character['x'],character['y']):continue
                    offer('spy','Spy on '+target.get('name',target['kind'])+' with '+character['name'],
                        {'identity':character['identity'],'name':character['name'],'actor_record_identity':character['named_record_identity'],
                         'movement':character['movement'],'from_x':character['x'],'from_y':character['y'],'target':target},
                        cost=0,risk='Native mission outcome; exact hidden defence and odds remain unknown.')
            if character['kind']==1 and character['movement']>32 and not (character.get('route_points',0) or character.get('queued_route_segments',0)):
                for target in sabotage_targets:
                    if max(abs(target['x']-character['x']),abs(target['y']-character['y']))>8:continue
                    offer('sabotage','Attempt native sabotage in '+target['name']+' with '+character['name'],
                        {'identity':character['identity'],'name':character['name'],'actor_record_identity':character['named_record_identity'],
                         'movement':character['movement'],'from_x':character['x'],'from_y':character['y'],'target':target},
                        cost=0,risk='One eligible building is chosen by the stock game. Failure may kill the assassin; this does not capture a settlement. Exact hidden defences and native risk remain unknown.')
                for target in assassination_targets:
                    if max(abs(target['x']-character['x']),abs(target['y']-character['y']))>8:continue
                    seen=target.get('disclosed')
                    known=(' (spied: command '+str(seen['command'])+', influence '+str(seen['influence'])+')') if seen else ''
                    offer('assassinate','Attempt to assassinate '+target['name']+known+' with '+character['name'],
                        {'identity':character['identity'],'name':character['name'],'actor_record_identity':character['named_record_identity'],
                         'movement':character['movement'],'from_x':character['x'],'from_y':character['y'],'target':target},
                        cost=0,risk='Native mission risk; failure may kill the assassin and expose the attempt.')
            if getattr(self.client,'join_supported',False) and character['kind'] in (4,5) and character['leading_units'] and character['movement']>0 and not (character.get('moving') or character.get('route_points')):
                for target in characters['characters']:
                    if target['kind'] not in (4,5) or not target['leading_units'] or target['army_identity'] in transported or target['army_identity']==character['army_identity']:continue
                    if character['leading_units']+target['leading_units']>20 or max(abs(target['x']-character['x']),abs(target['y']-character['y']))>8:continue
                    offer('join',('Continue the stored approach and merge ' if character.get('queued_route_segments') else 'Merge ')+character['name']+' army with '+target['name']+' army',
                        {'identity':character['identity'],'name':character['name'],'army_identity':character['army_identity'],
                         'target_identity':target['identity'],'target_name':target['name'],'target_army_identity':target['army_identity'],
                         'from_x':character['x'],'from_y':character['y'],
                         'queued_route_segments':character.get('queued_route_segments') or 0,
                         'queued_route_destination':character.get('queued_route_destination'),
                         'target_x':target['x'],'target_y':target['y']},
                        combined_units=character['leading_units']+target['leading_units'],
                        replaces_existing_stored_route=bool(character.get('queued_route_segments')),
                        scope='Native approach and merge. Travel can remain pending into a later season and require a fresh instruction after movement refresh; only an observed combined roster is a completed merge.')
            if getattr(self.client,'infrastructure_supported',False) and character['kind']==5 and character['leading_units']:
                quote=extra.get(('infrastructure',character['identity'])) or await self.rpc(context,'infrastructure_options',character=character['id'])
                for option in quote['options']:
                    # Forts are not offered: the user's doctrine, from long play, is that they are useless (2026-12-15).
                    if option['enabled'] and option['kind']!='fort':
                        offer('infrastructure','Build '+option['kind']+' with '+character['name']+' at '+str((quote['x'],quote['y'])),
                            {'identity':character['identity'],'name':character['name'],'army_identity':quote['army_identity'],
                             'x':quote['x'],'y':quote['y'],'infrastructure_kind':option['kind'],'cost':option['cost']},cost=option['cost'])
            if character['movement']<=0 or (character['kind']==3 and not getattr(self.client,'naval_movement_supported',False)):continue
            ident=character['identity']
            # When vision is available, character_march_catalog covers every 1..32-tile destination (including
            # adjacent tiles), so single-tile move offers are redundant (~200 lines on large empires).
            if vision is None:
                for target in character['move_candidates']:
                    offer('move','Move '+character['name']+' to '+str((target['x'],target['y'])),
                        {'identity':ident,'name':character['name'],'x':target['x'],'y':target['y'],
                         'from_x':character['x'],'from_y':character['y'],'movement':character['movement']},
                        territory_owner=target['owner'])
            if character['leading_units'] and character['kind']!=3:
                for city in cities['cities']:
                    if max(abs(city['x']-character['x']),abs(city['y']-character['y']))>8:continue
                    if not can_reach_land(character,(city['x'],city['y'])):continue
                    if character['leading_units']+city['garrison_units']>20:continue
                    if city['garrison_units']==0 and city.get('garrison_army') is False:
                        # The stock enter action needs a garrison army (82 of 83 refusals were empty settlements,
                        # 2026-12-15); a march onto the settlement's tile enters it, as a player's move does. A garrison
                        # army with no units left still takes the stock enter (2026-12-16, cheap-natural-20r-v1-x6:
                        # the march was sent to the next tile four times because the tile held that army).
                        offer('move','Enter empty '+city['name']+' with '+character['name'],
                            {'identity':ident,'name':character['name'],'x':city['x'],'y':city['y'],
                             'from_x':character['x'],'from_y':character['y'],'movement':character['movement'],'enter_city':city['name']})
                        continue
                    offer('garrison','Enter '+city['name']+' with '+character['name'],
                        {'identity':ident,'name':character['name'],'city_identity':city['identity'],'city_name':city['name']})
                for target in targets['targets']:
                    if target['kind'] not in ('army','city') or (target['kind']=='army' and target.get('agent_kind')==3):continue
                    if max(abs(target['x']-character['x']),abs(target['y']-character['y']))>8:continue
                    if not can_reach_land(character,(target['x'],target['y'])):continue
                    label=target.get('name',target['kind']+' at '+str((target['x'],target['y'])))
                    own_men=army_men_by_id.get(character.get('army_identity'))
                    facts=dict(target_faction=target['faction'],target_units=target.get('military_intel',{}).get('unit_slots',target['units']),
                        target_faction_name=self.labels.get(self.factions.get(target['faction'],{}).get('name','').upper()),
                        own_units=character['leading_units'])
                    if own_men is not None:facts['own_men']=own_men
                    known_enemy=target.get('military_intel',{}).get('known_units') or []
                    if known_enemy and len(known_enemy)==facts['target_units']:
                        t_men=sum(int(u.get('soldiers') or u.get('campaign_soldiers') or 0) for u in known_enemy if isinstance(u,dict))
                        if t_men>0:
                            facts['target_men']=t_men
                            if own_men is not None:facts['force_ratio']=round(own_men/t_men,2)
                    walled=target['kind']=='city' and target.get('walls') not in (None,'none')
                    if target['kind']=='city' and 'walls' in target:facts['walls']=target['walls']
                    # Walls of any kind fall only to siege equipment worked by infantry (the user, 2026-12-14):
                    # a walled settlement is assaulted only by the army that besieges it with equipment built.
                    siege=sieges.get(character.get('army_identity'))
                    ram_only=target.get('walls') in RAM_ONLY_WALLS
                    built_arr=(siege.get('built') or []) if siege else []
                    usable=(built_arr[0]>0 if built_arr else False) if ram_only else (sum(built_arr)>0)
                    equipped=bool(siege and siege.get('target')==target.get('identity') and usable)
                    if walled and equipped:
                        facts['siege_equipment_built']={SIEGE_EQUIPMENT[i]:n for i,n in enumerate(siege['built']) if n and (not ram_only or i==0)}
                    if not walled or equipped:
                        offer('attack',('Attack '+label+' with '+character['name']+': assault as soon as the engine allows, otherwise lay siege') if target['kind']=='city' else
                            'Attack '+label+' with '+character['name'],{'identity':ident,'name':character['name'],'target':target},**facts)
                    if target['kind']=='city':
                        # Stock siege without assault: the same native order,
                        # then only the qualified maintain-siege choice.
                        offer('besiege','Besiege '+label+' with '+character['name']+' and wait without assaulting',
                            {'identity':ident,'name':character['name'],'target':target},**facts,
                            consequence='Walled settlements: the army stays and supplies inside run down; an unwalled town, a sally or a relieving army can still force a battle.')
        human=(getattr(self.client,'campaign_state',None) or {}).get('human_faction')
        for tfid,(_,character,target,relation) in sorted(best_diplo_by_faction.items()):
            tcode=self.factions.get(tfid,{}).get('name')
            tlabel=self.labels.get((tcode or '').upper(),tcode or str(tfid))
            extra_tags=[]
            if relation['state']!='war':extra_tags.append('trade active' if relation.get('trade_rights') else 'no trade')
            if tcode in destroy_targets:extra_tags.append('victory target: destroy/outlast')
            last_talk=last_talk_by_faction.get(tfid)
            if last_talk:
                extra_tags.append('last talk T'+str(last_talk.get('turn'))+' '+str(last_talk.get('outcome') or last_talk.get('choice') or 'held'))
            note_tail=(' ['+'; '.join(extra_tags)+']') if extra_tags else ''
            offer('diplomacy','Open talks with '+target['name']+' ('+tlabel+') using '+character['name']+' ('+relation['state']+(', human ruler: one turn delayed' if tfid==human else '')+')'+note_tail,
                {'identity':character['identity'],'name':character['name'],'target':target,'desired_terms':None},
                cost=0,target_faction=tfid,
                scope='Native travel, then a short talk: your envoy proposes terms (whatever the game allows between you: ceasefire, '
                'trade rights, maps, payments, tribute, buying a settlement, alliance, protectorate) with a message, their ruler accepts, '
                'rejects or counters once, and the engine applies what is agreed. Each model decides only for its own faction.')
        actions['end_turn']={'kind':'end_turn'};public.append({'id':'end_turn','description':'Complete this faction turn'})
        if getattr(self.client,'army_transport_supported',False):
            from eb_ai.campaign.transport import offer_actions
            offer_actions(extra.get(('transport',None)) or await self.rpc(context,'transport_inventory'),armies['armies'],characters['characters'],offer)
        if getattr(self.client,'bribery_supported',False):
            from eb_ai.campaign.bribery import offer_actions
            await offer_actions(self,context,characters['characters'],targets['targets'],offer)
        city_by_identity={c['identity']:c for c in cities['cities']}
        # Standing orders name armies and settlements by this turn's list index; the native identity is what
        # an attacker's target carries later, after indices may have shifted (docs/campaign-battles.md).
        self.identities[context['faction']]={**{'army:'+str(c['id']):c['identity'] for c in characters['characters']},
                                             **{'settlement:'+str(c['id']):c['identity'] for c in cities['cities']}}
        commander_by_army={c['army_identity']:c for c in characters['characters'] if c.get('army_identity')}
        character_by_identity={c['identity']:c for c in characters['characters']}
        army_reports=[]
        for army in armies['armies']:
            report={k:v for k,v in army.items() if k not in ('identity','commander_identity','garrison_city_identity','transport_fleet_identity','units')}
            report['units']=[]
            for unit_index,unit in enumerate(army['units']):
                # The campaign soldier count is qualified. The battle-only
                # capacity slot can be uninitialized outside a battle.
                public_unit={k:v for k,v in unit.items() if k not in ('identity','general_record_identity','battle_capacity_raw')}
                # Retail unit+278 points to the live character, not its+78
                # named record. Keep the legacy wire key out of model data.
                character=character_by_identity.get(unit.get('general_record_identity'))
                if character:public_unit['bodyguard_for']={'character':character['id'],'name':character['name']}
                report['units'].append({'index':unit_index,**public_unit})
            unit_types.update(unit['type'] for unit in army['units'])
            city=city_by_identity.get(army.get('garrison_city_identity'));commander=commander_by_army.get(army['identity'])
            if army['identity'] in transported:
                carrier=commander_by_army.get(transported[army['identity']])
                fleet=next((a for a in armies['armies'] if a['identity']==transported[army['identity']]),None)
                if not carrier or carrier['kind']!=3 or not fleet:raise RuntimeError('Owned transported army lacks its exact fleet/admiral observation')
                report['location']={'kind':'embarked','fleet_army_id':fleet['id'],'admiral_character_id':carrier['id'],
                    'x':carrier['x'],'y':carrier['y']}
            elif city:report['location']={'kind':'city_garrison','city_id':city['id'],'city':city['name'],'x':city['x'],'y':city['y']}
            elif army.get('fort_garrison'):report['location']={'kind':'fort_garrison','x':army['fort_x'],'y':army['fort_y']}
            elif commander:report['location']={'kind':'fleet' if commander['kind']==3 else 'field','x':commander['x'],'y':commander['y']}
            else:report['location']={'kind':'unresolved'}
            if commander:report['commander']={k:commander[k] for k in ('id','name','kind')}
            report.pop('siege_target',None)
            siege=sieges.get(army['identity'])
            if siege:
                report['siege']={'settlement':target_names.get(siege['target']),'turns_besieged':siege.get('turns_besieged'),
                    'build_points_per_turn':siege.get('build_points'),
                    'built':{SIEGE_EQUIPMENT[i]:n for i,n in enumerate(siege.get('built') or [])},
                    'queue':[{'equipment':SIEGE_EQUIPMENT.get(item[0],str(item[0])),'build_points_left':item[3]} for item in siege.get('queue') or []],
                    'equipment_costs':{SIEGE_EQUIPMENT[o['type']]:o['cost'] for o in siege['options']}}
            army_reports.append(report)
        unit_types.update(unit['type'] for target in targets['targets']
            for unit in target.get('military_intel',{}).get('known_units',[]))
        # Monotonic append-only per-faction unit reference: never drop or re-sort earlier units mid-campaign
        # so the faction's cached system reference prefix stays byte-identical when new units appear.
        fid=context['faction']
        seen_units=self.faction_unit_refs.setdefault(fid,{})
        for name in sorted(unit_types):seen_units.setdefault(name,None)
        state={'mode':'full-turn','faction':fid,'turn':context['turn'],'money':money,
            'treasury_raw':{'slot':cities.get('treasury_slot'),'table':cities.get('treasury'),
                            'word2':cities.get('treasury_word2')} if cities.get('treasury') else None,
            'faction_name':self.labels.get(context.get('name','').upper(),context.get('name')),
            'faction_description':self.descriptions.get(context.get('name','').upper()),'cities':city_summaries,
            'armies':army_reports,'garrison_march_catalog':march_catalog,
            'characters':character_rows(characters['characters'],remember_start({} if context.get('peek_via') else self.turn_start_movement,(fid,context['turn']),characters['characters']),
                ('spy','assassin','diplomat','admiral','general_or_captain','named_general')),
            'visible_contacts':[{**{k:v for k,v in t.items() if k!='identity'},'faction_name':self.labels.get(self.factions.get(t['faction'],{}).get('name','').upper())} for t in targets['targets']],
            'unit_type_reference':{name:unit_reference(self.unit_definitions.get(name,{})) for name in seen_units},
            'reference_scope':'Base EDU reference, not live upgrades or exact current upkeep; native paid quotes and live soldier counts take priority.',
            'observation_coverage':{'city_garrisons_explicitly_included':armies.get('city_garrisons_included',False),
                'army_groups':len(army_reports),'units':sum(len(a['units']) for a in army_reports),'characters':len(characters['characters']),
                'fog_of_war_available':vision is not None},
            'observation_scope':targets['observation'],'previous_outcomes':[
                {k:v for k,v in outcome.items() if k!='result'}|{
                    'result':{k:v for k,v in outcome['result'].items() if k in
                        ('ok','invoked','reason','actor_balance','actor_balance_after','encounters','mission_status','mission_pending','mission_succeeded','actor_survived','pending_native_route','destination','observed_destination','reached_requested_destination','movement_points_after','target_faction','proposed_terms','proposed_term_types','treaty_accepted','nominal_building_damage_points','damage_scope','native_price_paid','transport_endpoint_verified','owned_troop_census_conserved','action_pending','movement_status','merge_completed','merged_units','troop_census_conserved','moved_merged_army')},
                    'characters_after':[{k:v for k,v in c.items() if k in ('name','x','y','movement','leading_units')}
                        for c in outcome['result'].get('after_characters',[])]} for outcome in outcomes[-16:]],
            'strategic_memory':note,'actions':public}
        if self.ancillary_reference is not None:
            from eb_ai.campaign.ancillaries import describe
            for row in state['characters']:
                if isinstance(row.get('ancillaries'),list):row['ancillaries']=[describe(a,self.ancillary_reference) for a in row['ancillaries']]
        if self.building_reference:
            from eb_ai.campaign.buildings import relevant
            cur_ref=relevant(self.building_reference,city_summaries)
            if isinstance(cur_ref,dict) and isinstance(cur_ref.get('levels'),list):
                kept=self.faction_building_refs.setdefault(fid,{})
                def _bkey(lvl):
                    if isinstance(lvl,dict):return (str(lvl.get('type')),int(lvl.get('level')) if isinstance(lvl.get('level'),int) else 0,str(lvl.get('name')))
                    return (str(lvl),0,'')
                # Sort only newly discovered levels and append them at the end so the cached prefix never shifts.
                for lvl in sorted(cur_ref['levels'],key=_bkey):
                    kept.setdefault(_bkey(lvl),lvl)
                cur_ref={**cur_ref,'levels':list(kept.values())}
            state['building_effect_reference']=cur_ref
        if vision:
            state['fog_of_war']=vision
            state['character_march_bounds']={'width':vision['width'],'height':vision['height']}
            state['character_march_catalog']=[{'character_id':c['id'],'name':c['name'],'x':c['x'],'y':c['y'],
                'movement':c['movement'],'leading_units':c['leading_units'],
                **({'refused_targets_from_here':refused} if (refused:=refused_travel_targets(getattr(self,'refused_travel',[]),c)) else {})}
                for c in characters['characters'] if c.get('army_identity') not in transported and c['movement']>0 and (c['kind']!=3 or getattr(self.client,'naval_movement_supported',False))]
            for c in characters['characters']:
                if c.get('army_identity') not in transported and c['movement']>0 and (c['kind']!=3 or getattr(self.client,'naval_movement_supported',False)):
                    actions['march-character-'+str(c['id'])]={'kind':'move','identity':c['identity'],'name':c['name'],
                        'from_x':c['x'],'from_y':c['y'],'movement':c['movement']}
        if self.ancillary_reference is not None:
            # The stock drag of an ancillary onto another general of the same stack (campaign_ancillaries).
            from eb_ai.campaign.ancillaries import transfers,describe
            for giver,receiver,name in transfers(characters['characters'],self.ancillary_reference):
                offer('ancillary','Give '+describe(name,self.ancillary_reference)+' from '+giver['name']+' to '+receiver['name'],
                      {'from':giver['id'],'from_identity':giver['identity'],'to':receiver['id'],'to_identity':receiver['identity'],'ancillary':name},cost=0)
        if getattr(self.client,'heir_supported',False):
            # The family tree's stock heir order, for each eligible family member.
            for c in characters['characters']:
                if c.get('heir_eligible') and not c.get('faction_heir') and c['kind']==5:
                    summary=quality(c.get('traits') or {})
                    offer('heir','Make '+c['name']+' the faction heir',{'identity':c['identity'],'named_record_identity':c['named_record_identity'],'name':c['name']},
                        character_id=c['id'],rating=summary.get('rating'),age_estimate=summary.get('age_estimate'))
        if structures:state['owned_forts_and_watchtowers']=structures
        if diplomacy is not None:
            state['diplomacy']={'scope':'Current faction formal relations only; other factions\' private negotiations remain unknown.',
                'relations':[{**row,'faction_name':self.labels.get(self.factions.get(row['faction'],{}).get('name','').upper())}
                             for row in diplomacy['relations']]}
        from eb_ai.campaign.diplomacy import own_diplomatic_history
        state['private_diplomatic_history']=own_diplomatic_history(self.private_diplomatic_history,self.diplomatic_records,context['faction'])
        state['recent_agent_results']=[{k:v for k,v in e.items() if not k.endswith('identity') and k!='serial' and not k.startswith('private_')}|
            {'actor_name':e.get('actor_name') or 'Actor name was not retained in this older mission receipt'}
            for e in getattr(self.client,'agent_results',[]) if e['owner']==context['faction']][-12:]
        if self.objectives:
            objective=self.objectives.get(context.get('name'))
            if not objective:raise RuntimeError('No grounded victory objective for this faction')
            owned={c['name'] for c in cities['cities']}
            state['long_term_victory']={**objective,'owned_required_settlements':sorted(owned&set(objective['required_settlements'])),
                'runtime_leader_trait_observed':bool(leader and leader.get('phase')=='observed' and (leader.get('traits') or {}).get(objective['trait'],{}).get('level',0)>0),'victory_achieved':None,
                'engine_faction_labels':{f['name']:self.labels.get(f['name'].upper(),f['name']) for f in self.factions.values()}}
            if leader:state['long_term_victory']['current_leader_traits']={k:v for k,v in leader.items() if k not in ('type','request','record_identity')}
        # Where a catalog's time goes: game reads (frames) versus Python building offers and state
        # (2026-12-15: a ~100 ms quiet gap after the last read of closing catalogs).
        ended=time.perf_counter()
        self.catalog_timings.append({'faction':context.get('faction'),'serial':context.get('serial'),'peek':bool(context.get('peek_via')),
            'reads_ms':round((reads_done-began)*1000,1),'python_ms':round((ended-reads_done)*1000,1)})
        del self.catalog_timings[:-400]
        return state,actions

    async def flush_writes(self):
        """Wait for any deferred background document writes (turn.json / state-N.json) to commit durably."""
        if not self._pending_writes:return
        pending=list(self._pending_writes);self._pending_writes.clear()
        await asyncio.gather(*pending)

    def _reset_closing_notifications(self,context):
        serial=context.get('serial')
        if serial is not None and self._closing_serial is not None and serial!=self._closing_serial:
            self.closing_notifications.clear()
        if serial is not None:self._closing_serial=serial

