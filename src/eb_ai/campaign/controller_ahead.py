"""Speculative plan-ahead background lifecycle, disturbance invalidation, and peek-ahead."""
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


class CampaignAheadMixin:
    def _turn_order_after(self,current_faction):
        """Playable factions ordered by how soon they act after current_faction."""
        order=[f for f in EB_TURN_ORDER if f in self.factions]
        order+=[f for f in sorted(self.factions) if f not in order]
        if current_faction in order:
            idx=order.index(current_faction)
            return order[idx+1:]+order[:idx+1]
        return order

    def start_ahead(self,context,state,note,result,model,effort,directory,cataloged_at=0,closing_soldiers=None):
        """Ask for this faction's next-turn plan now, in the background (eb_ai/campaign_ahead.py)."""
        from eb_ai.campaign.ahead import PLANNING_AHEAD
        # The last decision's catalog still offers what that decision then executed (queued builds, a tax
        # already set): leave those out and say in words what this turn did.
        described={a['id']:a.get('description') for a in state.get('actions',[])}
        executed={o['action_id'] for o in result['outcomes'] if o.get('action_id') and (o.get('result') or {}).get('ok')}
        done=[{'order':described.get(o['action_id']) or o.get('name') or o.get('kind'),'ok':(o.get('result') or {}).get('ok')}
              for o in result['outcomes'] if o.get('action_id') and o['action_id']!='end_turn']
        ahead_state={k:v for k,v in state.items() if k!='plan_validation_feedback'}
        ahead_state['actions']=[a for a in state.get('actions',[]) if a['id']=='end_turn' or a['id'] not in executed]
        if isinstance(ahead_state.get('advisor'),list) and executed:
            # Drop advisor findings whose recommended actions were already executed this turn, and
            # prune executed IDs from multi-action findings so raw un-offered action hashes never leak.
            kept_advisor=[]
            for item in ahead_state['advisor']:
                if not isinstance(item,dict) or not item.get('actions'):
                    kept_advisor.append(item);continue
                remaining=[aid for aid in item['actions'] if aid not in executed]
                if remaining:kept_advisor.append({**item,'actions':remaining})
            ahead_state['advisor']=kept_advisor
        ahead_state.update(planning_ahead=PLANNING_AHEAD,orders_this_turn=done[-24:],strategic_memory=note)
        # The loss baseline is the army after this turn's own orders: disbands executed after the last
        # catalog (2026-12-14: 38 of 78 discarded plans in ten rounds were the faction's own disbands).
        disbanded=sum((o.get('result') or {}).get('removed_soldiers') or 0 for o in result['outcomes'][cataloged_at:]
                      if (o.get('result') or {}).get('ok'))
        self.launch_ahead(context['faction'],context['turn']+1,ahead_state,model,effort,directory,
                          closing_soldiers if closing_soldiers is not None else soldiers_of(state)-disbanded,
                          priority=10+max(len(self.factions),20))
        self.recheck_counts.pop(context['faction'],None)

    def launch_ahead(self,faction,for_turn,ahead_state,model,effort,directory,soldiers,known_cities=(),priority=20):
        """The background plan of one faction for its turn for_turn, from ahead_state."""
        general=self._general_cls(model=model,effort=effort,directory=directory/'ahead')
        general.campaign_battles=self.campaign_battles
        general.request_priority=priority
        if self.rulebook:
            from eb_ai.campaign.rulebook import shared_text,faction_brief
            general.rulebook_shared=shared_text(self.rulebook)
            general.faction_brief=faction_brief(self.rulebook,faction)
        task=asyncio.create_task(choose_ahead(general,ahead_state))
        entry=self.ahead[faction]={'turn':for_turn-1,'for_turn':for_turn,'task':task,'general':general,'actions':ahead_state['actions'],
            'started':time.monotonic(),'soldiers':soldiers,'state':ahead_state,'model':model,'effort':effort,'directory':directory,
            'cities':[{'name':c.get('name'),'x':c.get('x'),'y':c.get('y')} for c in ahead_state.get('cities',[])],
            'events':[],'known_cities':set(known_cities),'attacked':False,'replans':0}
        return entry

    def disturb(self,context,executed):
        """After faction E's turn: replan in the background each faction whose plan E's orders made stale
        (its settlement attacked, besieged or taken, its army attacked, an E army moved next to its
        settlement), telling it only what it sees of that natively. At its turn the plan is then used
        if those events explain what changed (eb_ai/campaign_ahead.py accepts_known)."""
        from eb_ai.campaign.ahead import ADJACENT_TILES,MAX_REPLANS
        if not self.plan_ahead or not self.ahead:return
        me=context['faction'];name=self.labels.get(self.factions.get(me,{}).get('name','').upper()) or 'Another faction'
        leaders=self.army_leaders.get(me,set());events={}
        for action,outcome in executed:
            if not (outcome or {}).get('invoked') and not (outcome or {}).get('ok'):continue
            kind=action.get('kind')
            if kind in ('attack','besiege'):
                target=action.get('target') or {};victim=target.get('faction')
                if victim in self.ahead and victim!=me:
                    if target.get('kind')=='city':
                        verb='laid siege to' if kind=='besiege' else 'attacked'
                        events.setdefault(victim,[]).append((target.get('name'),name+' '+verb+' your settlement '+str(target.get('name'))))
                    else:events.setdefault(victim,[]).append((None,name+' attacked your army at '+str((target.get('x'),target.get('y')))))
            elif kind=='garrison_move' or (kind=='move' and action.get('identity') in leaders):
                # Where the army stopped this turn (a multi-turn march stops on its route), else the target.
                seen=(outcome or {}).get('observed_destination') or (outcome or {}).get('destination') or {}
                x,y=seen.get('x',action.get('x')),seen.get('y',action.get('y'))
                if type(x) is not int or type(y) is not int:continue
                for victim,entry in self.ahead.items():
                    if victim==me:continue
                    for city in entry['cities']:
                        if type(city.get('x')) is int and max(abs(city['x']-x),abs(city['y']-y))<=ADJACENT_TILES:
                            events.setdefault(victim,[]).append((city['name'],'an army of '+name+' moved next to your settlement '+str(city['name'])))
        turn_order=self._turn_order_after(me)
        for victim,happened in events.items():
            entry=self.ahead[victim]
            if entry['replans']>=MAX_REPLANS or not entry.get('state'):continue
            new=[text for _,text in happened if text not in entry['events']]
            if not new:continue
            entry['events']+=new;entry['known_cities']|={c for c,_ in happened if c}
            entry['attacked']=entry['attacked'] or any('attacked' in t or 'siege' in t for t in new)
            if not entry['task'].done():entry['task'].cancel()
            state={**entry['state'],'since_this_plan_was_asked':entry['events']}
            general=self._general_cls(model=entry['model'],effort=entry['effort'],directory=entry['directory']/('ahead-replan-'+str(entry['replans']+1)))
            general.campaign_battles=self.campaign_battles
            general.request_priority=10+(turn_order.index(victim) if victim in turn_order else len(turn_order))
            if self.rulebook:
                from eb_ai.campaign.rulebook import shared_text,faction_brief
                general.rulebook_shared=shared_text(self.rulebook)
                general.faction_brief=faction_brief(self.rulebook,victim)
            old=entry['general'];entry['general']=general;entry['task']=asyncio.create_task(choose_ahead(general,state));entry['replans']+=1
            asyncio.create_task(self._close_quietly(old))

    async def _close_quietly(self,general):
        # A replaced background plan's model process is closed off the turn's path; a failed close may leave a model
        # process behind, so it is reported, not swallowed.
        try:await general.close()
        except Exception as error:print('Closing a replaced background plan failed:',type(error).__name__,error,flush=True);self.close_errors.append(repr(error))

    async def drop_ahead(self,entry):
        if not entry['task'].done():entry['task'].cancel()
        await asyncio.gather(entry['task'],return_exceptions=True)
        try:await entry['general'].close()
        except Exception as error:print('Closing a background plan failed:',type(error).__name__,error,flush=True);self.close_errors.append(repr(error))

    async def close_ahead(self):
        for entry in list(self.ahead.values()):await self.drop_ahead(entry)
        self.ahead.clear()

    async def use_ahead(self,entry,context,state,digest,result,budget_left):
        """The plan made at the end of the previous turn, in this turn's catalog, or None (ask the model)."""
        from eb_ai.campaign.ahead import major_event,translate,usable,accepts_known,HEAVY_LOSS_SHARE
        note={'kind':'planned_ahead','result':{'ok':False,'invoked':False}}
        result['outcomes'].append(note)
        reason=None
        if entry.get('for_turn',entry['turn']+1)!=context['turn']:reason='planned for another turn'
        else:
            # Losses since the plan was made, not since the previous turn began: the faction's own disbands
            # before ending its turn are already in the plan's picture.
            before,now=entry.get('soldiers'),soldiers_of(state)
            lost=before is not None and before>0 and before-now>HEAVY_LOSS_SHARE*before
            reason=major_event(digest) or ('heavy losses since the plan was made' if lost else None)
            if reason and accepts_known(reason,digest,entry):
                note['result']['events_known_to_plan']=entry['events'];reason=None
        if reason:
            await self.drop_ahead(entry);note['result']['reason']='discarded: '+reason;return None
        waited=time.monotonic()
        try:
            plan=await asyncio.wait_for(asyncio.shield(entry['task']),max(1.0,budget_left()-MIN_DECISION_SECONDS))
        except BaseException as error:
            if isinstance(error,asyncio.CancelledError) and not entry['task'].cancelled():raise
            await self.drop_ahead(entry);note['result']['reason']='discarded: plan failed or late ('+type(error).__name__+')';return None
        note['result']['waited_seconds']=round(time.monotonic()-waited,1)
        orders,dropped=translate(plan.order_sequence or [],entry['actions'],state,entry.get('state'))
        note['result']['dropped']=dropped
        if not usable(orders,dropped):
            note['result']['reason']='discarded: too many orders no longer offered';return None
        mapping={}
        old={a['id']:a.get('description') for a in entry['actions']};now={}
        for a in state.get('actions',[]):now.setdefault(a.get('description'),a['id'])
        ids_now={a['id'] for a in state.get('actions',[])}
        for key,description in old.items():
            if key in ids_now:mapping[key]=key
            elif description in now:mapping[key]=now[description]
        from eb_ai.campaign.general import CampaignPlan,GarrisonMarch,CharacterMarch,validate_actions
        candidate=CampaignPlan(intent=plan.intent,note=plan.note,
            actions=[o['action_id'] for o in orders if o['kind']=='action'],
            garrison_marches=[GarrisonMarch(**{k:v for k,v in o.items() if k!='kind'}) for o in orders if o['kind']=='garrison_march'],
            character_marches=[CharacterMarch(**{k:v for k,v in o.items() if k!='kind'}) for o in orders if o['kind']=='character_march'],
            order_sequence=orders,
            battle_objectives=[{**o,'action_id':mapping[o['action_id']]} for o in getattr(plan,'battle_objectives',[]) or [] if o['action_id'] in mapping],
            standing_orders=list(getattr(plan,'standing_orders',[]) or []),
            city_policies=getattr(plan,'city_policies',None))
        # Income has not arrived in the plan's picture, but prices may have: drop the costliest paid
        # orders until the plan fits the treasury, rather than discarding it.
        from eb_ai.campaign.general import fit_to_treasury
        dropped+=[d.replace('over the treasury','over the treasury now',1) for d in fit_to_treasury(candidate,state)]
        try:validate_actions(candidate,state)
        except ValueError as error:
            note['result']['reason']='discarded: '+str(error);return None
        made='peeked during faction '+str(entry['peeked_at'])+"'s turn" if entry.get('peeked_at') is not None else 'made at the end of the previous turn'
        note['result'].update(ok=True,reason=made+'; '+str(len(orders))+' orders run, '+str(len(dropped))+' dropped')
        return candidate

    async def continue_diplomatic_travel(self,context,attempted,executed,result,phases,decision):
        """A diplomat still travelling to a foreign settlement finishes the journey in his own faction's turn.
        RTW runs queued moves when the turn ends: the diplomat arrived during the end of his faction's turn, the
        negotiation scroll opened as play passed to the next faction, and nothing could answer it (2026-12-15,
        cheap-diplotalk-2r-v3/v4). Reissued here, the travel uses his movement now and the talk runs in this turn."""
        if getattr(self,'last_characters',None) is not None and not any(c.get('kind')==2 for c in self.last_characters):
            return
        characters=(await self.char_read(context))['characters']
        travelling=[c for c in characters if c['kind']==2 and c.get('queued_route_destination') and c['movement']>0]
        if not travelling:return
        tgt_pkt,dip_pkt=await asyncio.gather(self.rpc(context,'nearby_targets'),self.rpc(context,'diplomacy'))
        targets=tgt_pkt['targets']
        relations={r['faction']:r for r in (dip_pkt or {}).get('relations',[])}
        human=(self.client.campaign_state or {}).get('human_faction')
        for c in travelling:
            goal=c['queued_route_destination']
            target=next((t for t in targets if t['kind']=='city' and (t['x'],t['y'])==(goal['x'],goal['y']) and t['faction'] not in (20,context['faction'])),None)
            relation=relations.get(target['faction']) if target else None
            if target is None or relation is None:continue
            action={'kind':'diplomacy','identity':c['identity'],'name':c['name'],'target':target,'desired_terms':None}
            async with measured_phase(phases,'execute',decision=decision,kind='diplomacy_continue'):
                outcome=await self.execute(context,action)
            executed.append((action,outcome))
            result['outcomes'].append({'kind':'diplomacy_continue','name':c['name'],'result':outcome})

    async def run_city_policies(self,context,policy,state,actions,attempted,executed,result,phases,decision):
        """The faction's city policies, after its own orders and before end_turn (campaign_city_policies)."""
        from eb_ai.campaign.city_policies import policy_orders
        touched={a.get('city_name') for a,o in executed if a.get('kind') in ('build','repair','tax') and (o or {}).get('invoked')}
        heir_changed=any(a.get('kind')=='heir' and (o or {}).get('invoked') for a,o in executed)
        money=next((o['actor_balance_after'] for _,o in reversed(executed) if isinstance(o,dict) and type(o.get('actor_balance_after')) is int),state.get('money'))
        try:planned=policy_orders(policy,state,actions,touched,money,heir_changed=heir_changed)
        except ValueError as error:
            result['outcomes'].append({'kind':'order_note','result':{'ok':False,'invoked':False,'reason':'city_policies not applied: '+str(error)}});return
        todo=[(key,reason) for key,reason in planned if key not in attempted]
        if not todo:return
        batched={}
        if self.batch_static_orders and len(todo)>=2:
            batched.update(await self.start_static_batch(context,[(k,actions[k]) for k,_ in todo]))
        for key,reason in todo:
            attempted.add(key)
            async with measured_phase(phases,'execute',decision=decision,kind='policy_'+actions[key]['kind']):
                outcome=await (batched.pop(key) if key in batched else self.execute(context,actions[key]))
            executed.append((actions[key],outcome))
            result['outcomes'].append({'action_id':key,'kind':'policy_'+actions[key]['kind'],'name':reason,'result':outcome})

    async def decide(self, general, state):
        model=asyncio.create_task(general.choose(state))
        failed=asyncio.create_task(self.client.failed.wait())
        try:
            done,_=await asyncio.wait((model,failed),return_when=asyncio.FIRST_COMPLETED)
            if failed in done:raise self.client.failure or RuntimeError('Game connection lost')
            return await model
        finally:
            for task in (model,failed):
                if not task.done():task.cancel()
            await asyncio.gather(model,failed,return_exceptions=True)

    def faction_names(self):
        return {i:self.labels.get(f.get('name','').upper(),f.get('name')) for i,f in self.factions.items()}

    def shape_state(self,context,state,previous_memory,digest,seen_owners,opening_balance):
        """The model's view of a catalog: what changed since the faction's last turn, last-seen owners,
        the economy, the advisor and nearest targets. Returns the view and the observation to remember."""
        from eb_ai.campaign.digest import observe,annotate_known_settlements
        from eb_ai.campaign.advisor import findings,targets,calendar
        marks=[time.perf_counter()]
        names=self.faction_names()
        annotate_known_settlements(state,seen_owners,names);state['since_your_last_turn']=digest;marks.append(time.perf_counter())
        observation=observe(state);marks.append(time.perf_counter())
        state['economy_history']=economy_history(opening_balance,context['turn'],previous_memory,state['money'],faction_budget(state.get('cities')))
        required=(state.get('long_term_victory') or {}).get('required_settlements') or ()
        state['nearest_targets']=targets(state,names,required,blocked=self.rivers);marks.append(time.perf_counter())
        # The tile-by-tile maps only feed the targets and waypoints above.
        fog=state.get('fog_of_war')
        if isinstance(fog,dict) and ('runs' in fog or 'terrain_runs' in fog):
            state['fog_of_war']={k:v for k,v in fog.items() if k not in ('runs','terrain_runs','encoding','terrain_encoding')}|{
                'tile_map':'omitted; nearest_targets and their march_toward tiles are computed from it'}
        state={'calendar':calendar(context['turn']),'advisor':findings(state,state.get('actions',[])),**state};marks.append(time.perf_counter())
        compact_catalogs(state);marks.append(time.perf_counter())
        self.shape_marks={k:round((b-a)*1000,1) for k,a,b in zip(('annotate','observe','targets','advisor','compact'),marks,marks[1:])}
        return state,observation

    async def recheck_ahead(self,context):
        """At each model turn's start: peek each waiting faction's own cities, armies and contacts; a plan
        that its turn would discard (a rebel siege, a lost settlement, an army at its walls) is dropped now
        and planned again from its view (peek_ahead) while other factions play, instead of at its turn.
        At most MAX_RECHECKS replacements per plan."""
        from eb_ai.campaign.ahead import stale_since_plan,recheck_known,PeekUnavailable
        if not (self.plan_ahead and getattr(self.client,'peek_supported',False)):return []
        dropped=[]
        waiting=[(f,e) for f,e in self.ahead.items() if f!=context['faction'] and e.get('state') and e.get('rechecks',0)<MAX_RECHECKS]
        async def check(faction,entry):
            peek={'faction':faction,'turn':context['turn'],'serial':context['serial'],'peek_via':context}
            # A refused read is not skipped: these three are peek reads (PeekUnavailable cannot happen), and a refusal
            # is a bridge state the harness does not know.
            cities,armies,targets=await asyncio.gather(self.rpc(peek,'cities'),self.rpc(peek,'armies'),self.rpc(peek,'nearby_targets'))
            soldiers=sum(u.get('campaign_soldiers',0) for a in armies.get('armies',[]) for u in a.get('units',[]))
            return stale_since_plan(entry['state'],entry.get('soldiers'),cities.get('cities',[]),soldiers,targets.get('targets',[]))
        if getattr(self.client,'peek_threats_supported',False) and waiting:
            # One request for every waiting faction (bridge peek_threats: its settlements, soldiers and the
            # enemy armies next to them that it sees), instead of three peeks each.
            mask=sum(1<<f for f,_ in waiting if f<20)
            try:summary={r['faction']:r for r in (await self.rpc(context,'peek_threats',mask=mask))['factions']}
            except RuntimeError:summary={}
            reasons=[stale_since_plan(e['state'],e.get('soldiers'),summary[f]['cities'],summary[f]['soldiers'],summary[f]['armies_near'])
                     if f in summary else None for f,e in waiting]
        else:reasons=await bounded_gather([lambda f=f,e=e:check(f,e) for f,e in waiting])
        for (faction,entry),reason in zip(waiting,reasons):
            if reason and self.ahead.get(faction) is entry and not recheck_known(reason,entry):
                await self.drop_ahead(entry);del self.ahead[faction];dropped.append({'faction':faction,'reason':reason})
                self.recheck_counts[faction]=entry.get('rechecks',0)+1
        return dropped

    async def boundary_recheck(self,ready):
        """At the round boundary (the original human's turn ready, before its own turn starts): the recheck
        and peeks of run_turn's decision 0, early. Read-only; the turn's own recheck then finds these done."""
        if not (self.plan_ahead and getattr(self.client,'peek_supported',False)):return None
        from eb_ai.campaign.ahead import stale_since_plan,stale_named
        context={k:ready[k] for k in ('faction','turn','serial')}
        dropped=await self.recheck_ahead(context)
        # The current faction's own plan (Arche at the boundary): the native Eleutheroi turn just before it is
        # what most often makes it stale; replanning it now from its own view (a read-only peek) starts the
        # model during the save instead of as a blocking call at its turn (2026-12-15).
        own=self.ahead.get(context['faction']);own_check={'present':own is not None,'turn':context['turn']}
        if own is not None and own.get('state') and own.get('for_turn',own['turn']+1)==context['turn']:
            try:row=next((r for r in (await self.rpc(context,'peek_threats',mask=1<<context['faction']))['factions'] if r['faction']==context['faction']),None)
            except RuntimeError as error:row=None;own_check['error']=str(error)[:200]
            reason=stale_since_plan(own['state'],own.get('soldiers'),row['cities'],row['soldiers'],row['armies_near']) if row else None
            # The same rule its turn applies (use_ahead/accepts_known): every settlement in a major event must be
            # among the plan's known events (cheap-owncheck-6r-v1: two plans kept here were discarded at the turn).
            named=stale_named(own['state'],row['cities'],row['armies_near']) if row else set()
            known=(reason.startswith('heavy losses') and bool(own.get('attacked'))) if reason else True
            if reason and not reason.startswith('heavy losses'):known=bool(named) and named<=(own.get('known_cities') or set())
            own_check.update(read=row is not None,reason=reason,named=sorted(named),known=known,besieged=[c.get('name') for c in (row or {}).get('cities',[]) if c.get('under_siege')])
            if reason and self.ahead.get(context['faction']) is own and not known:
                await self.drop_ahead(own);del self.ahead[context['faction']];dropped.append({'faction':context['faction'],'reason':reason,'own':True})
        elif own is not None:own_check['for_turn']=own.get('for_turn')
        peeked=await self.peek_ahead(context,include_current=True)
        return {'dropped':dropped,'peeked':peeked,'own_check':own_check}

    async def peek_ahead(self,context,only=None,include_current=False):
        """Start the next plan of every model faction that has none (the first round of an episode), from
        its own view read now through the bridge peek (bridge peek-v1), instead of asking each faction
        in turn when its turn comes. The plan is then judged like any plan made ahead (use_ahead)."""
        from eb_ai.campaign.ahead import PEEKING_AHEAD,PeekUnavailable,major_event
        from eb_ai.campaign.digest import last_seen,since_last_turn
        from eb_ai.transport.model_choice import scheduled_campaign_model
        if not (self.plan_ahead and getattr(self.client,'peek_supported',False)):return []
        human=(self.client.campaign_state or {}).get('human_faction')
        model_human=getattr(self.client,'record',{}).get('campaign_factions')=='all'
        # At the round boundary the current faction (include_current) has not played this turn yet.
        played={r['context']['faction'] for r in self.results if r.get('context',{}).get('turn')==context['turn']}|(set() if include_current else {context['faction']})
        started=[]
        for rank,faction in enumerate(self._turn_order_after(context['faction'])):
            if only is not None and faction not in only:continue
            if faction==20 or (faction==context['faction'] and not include_current) or faction in self.ahead or (faction==human and not model_human):continue
            if faction in self.peek_refused or faction in self.dead:continue
            for_turn=context['turn']+1 if faction in played else context['turn']
            peek={'faction':faction,'turn':context['turn'],'serial':context['serial'],'name':self.factions[faction].get('name'),'peek_via':context}
            memory=self.directory/('faction-'+str(faction))/'memory.json'
            previous_memory=self._memory_cache.get(faction)
            if previous_memory is None:previous_memory=read_document(memory,{})
            saved=(self.private_diplomatic_history,self.native_money)
            self.private_diplomatic_history=previous_memory.get('diplomatic_history',[])
            began=time.monotonic()
            try:
                state,_=await self.catalog(peek,[],previous_memory.get('note',''),set())
            except PeekUnavailable as refused:
                # This faction then plans only at its own turn for the rest of the session (slower): say so, with the
                # reason, in the log and the run receipt instead of dropping it silently.
                self.peek_refused[faction]=str(refused);print('Plan-ahead refused for faction',faction,'for this session:',refused,flush=True);continue
            finally:self.private_diplomatic_history,self.native_money=saved
            if not state.get('cities') and not state.get('armies'):self.dead.add(faction);continue
            names=self.faction_names();seen=last_seen(previous_memory,for_turn)
            digest=since_last_turn(previous_memory,state,names)
            state,_=self.shape_state({**peek,'turn':for_turn},state,previous_memory,digest,seen,state['money'])
            # Events before the peek are in the plan's picture; at its turn they do not discard it.
            known=set(digest.get('settlements_lost') or [])|set(digest.get('newly_besieged_own_settlements') or []) if major_event(digest) else set()
            if major_event(digest):
                known|={str(c.get('nearest_own_city')) for c in digest.get('new_enemy_armies_within_8_tiles_of_own_cities') or []}
            model,effort,_=scheduled_campaign_model()
            directory=self.directory/('faction-'+str(faction))/('peek-'+str(context['turn'])+'-'+str(context['serial']))
            directory.mkdir(parents=True,exist_ok=True)
            atomic_json(directory/'state.json',state)
            entry=self.launch_ahead(faction,for_turn,{**state,'planning_ahead':PEEKING_AHEAD},model,effort,directory,soldiers_of(state),known,priority=10+rank)
            entry['peeked_at']=context['faction'];entry['rechecks']=self.recheck_counts.pop(faction,0)
            started.append({'faction':faction,'for_turn':for_turn,'catalog_seconds':round(time.monotonic()-began,2)})
        return started

