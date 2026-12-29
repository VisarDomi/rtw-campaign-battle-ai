"""Campaign order execution, batch dispatch, disband/join workflows, and real-time battle handoff."""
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
from eb_ai.runtime.config import game_data_dir


class CampaignExecutionMixin:
    async def settle_encounter(self, context,*,allow_turn_advance=False,wait_for_map=False,preserve_queued_siege=False):
        self._reset_closing_notifications(context)
        self.last_encounter_ready=False
        results=[];response=None;deadline=time.monotonic()+60;waiting=None;owned_transition=wait_for_map;refused=0;refused_choice=None;quiet=0;chose=False;gone=0
        # Popups are bounded per popup, not in total: a turn-start series is one open and one close per message,
        # and the original human's turn start carries the round's messages (2026-12-15, cheap-regionidx-2r-v1: six
        # messages, twelve actions, hit the old total bound of 12 once city policies completed more buildings).
        # The same popup handled a third time is a loop; 120 actions is a ceiling, not a series length.
        handled=collections.Counter();exchange_checked=time.monotonic()
        def bounded(key,what):
            handled[key]+=1
            if handled[key]>2:raise RuntimeError(what+' reappeared after being handled twice: '+str(key))
            if len(results)>=120:raise RuntimeError(what+' bound exhausted (120 popup actions in one settle)')
        while time.monotonic()<deadline:
            if allow_turn_advance:
                current=getattr(self.client,'context',None)
                if current and current.get('serial')!=context.get('serial'):return results
                if hasattr(self.client,'request_or_advance'):
                    response=await self.client.request_or_advance(context,'encounter',require_ok=False)
                    if response is None:return results
                else:response=await self.client.request(context,'encounter',require_ok=False)
                if not response.get('ok'):
                    advanced=any(response.get(k)!=context[v] for k,v in (('faction_before','faction'),('turn_before','turn'),('serial','serial')) if k in response)
                    if not response.get('invoked') and advanced:return results
                    raise RuntimeError('Late encounter read was refused without an observed turn advance: '+str(response))
            else:response=await self.rpc(context,'encounter')
            raise_if_terminal(response)
            choices=response['choices']
            notification=response.get('test_notification');closing_now=False
            if notification:
                # An acknowledged popup reads present for ~0.27 s while it closes (2026-12-15 trace). It is never
                # acknowledged again (its close event is issued; a second one is refused: cheap-quiet-14r-v1) and
                # does not hold up choices or the end of the wait; the next report or queued icon still waits
                # until it is gone, so popups open one at a time (cheap-popup-14r-v1 round 2).
                closing=self.closing_notifications.get(('notification',notification['identity'],notification['event_type']))
                if closing is not None and time.monotonic()-closing<CLOSING_NOTIFICATION_SECONDS:notification=None;closing_now=True
            report=response.get('pending_test_report')
            # A passive notification still queued in the message bar is opened as a player clicks it (bridge
            # peek-v19); the popup is then acknowledged below. Drains the turn-start series at once.
            queued=response.get('queued_notification')
            if not (report and report.get('can_open')) and queued and queued.get('can_open') and not choices and not notification:report=queued
            if report and report.get('can_open') and not choices and not notification and closing_now:
                await self.frame_pace(context);continue
            if report and report.get('can_open') and not choices and not notification:
                key=('report',report['identity'],report['event_type'])
                if waiting==key:await self.frame_pace(context);continue
                bounded(key,'Mandatory report')
                reply=await self.client.request(context,'open_test_report',identity=report['identity'],event_type=report['event_type'],require_ok=False)
                raise_if_terminal(reply)
                if not reply.get('ok'):
                    # The icon can stop being openable between the read and the click (2026-12-15: a man-of-the-hour
                    # report refused 10 ms after it read as openable). A refusal with no effect is read again.
                    if reply.get('invoked'):raise RuntimeError('Native open_test_report refused after invocation: '+str(reply.get('reason')))
                    refused=refused+1 if refused_choice==key else 1;refused_choice=key
                    if refused>20:raise RuntimeError('Native open_test_report refused: '+str(reply.get('reason')))
                    self.report_refusals.append({'faction':context['faction'],'turn':context['turn'],'report':report,'reason':reply.get('reason')})
                    atomic_json(self.directory/'report-refusals.json',self.report_refusals[-200:])
                    await self.settle(context,.05);continue
                refused=0;refused_choice=None
                results.append({'opened_report':report,'reply':reply});waiting=key
                await self.frame_pace(context);continue
            if notification:
                key=('notification',notification['identity'],notification['event_type'])
                if waiting==key:
                    await self.frame_pace(context);continue
                bounded(key,'Passive notification')
                reply=await self.client.request(context,'acknowledge_test_notification',**notification)
                results.append({'notification':notification,'reply':reply});waiting=key
                if reply.get('ok') and reply.get('invoked'):self.closing_notifications[key]=time.monotonic()
                await self.frame_pace(context);continue
            # An ACK proves invocation, not dialog completion. A closing
            # scroll can advertise the same button for several more frames.
            # Never send it again; wait for the expected next native phase.
            # The engine can end an assault without a result scroll (2026-12-15, cheap-waves-14r-v1: an assault
            # ordered right after queueing siege equipment; after autoresolve the map read ready with no battle,
            # nothing pending and no scroll for 60 s). A map that stays like that for BATTLE_GONE_READS reads
            # (well past the one-frame gap between result and loot scrolls) means the battle is over.
            if waiting in ('siege_assault_button','prebattle_auto_resolve_button') and not choices and not response.get('pending') \
                    and response.get('map_ready') and not response.get('battle_count'):
                gone+=1
                if gone>=BATTLE_GONE_READS:
                    results.append({'battle_ended_without_result_scroll':waiting});waiting=None;chose=True;gone=0
                    await self.frame_pace(context);continue
            else:gone=0
            if waiting=='siege_assault_button' and not any(c in choices for c in ('prebattle_auto_resolve_button','post_battle_confirm')):
                await self.frame_pace(context);continue
            if waiting=='prebattle_auto_resolve_button' and 'post_battle_confirm' not in choices:
                await self.frame_pace(context);continue
            if waiting and waiting in choices:
                await self.frame_pace(context);continue
            if not choices:
                if response.get('capture_pending') and not allow_turn_advance:
                    # A capture's "settlement taken" choice is still to come: wait for it here, in the capturer's turn
                    # (2026-12-16: left unanswered, the queued panel opened in a later turn with no settlement and crashed).
                    quiet=0;await self.frame_pace(context);continue
                if response.get('pending') or (owned_transition and response.get('map_ready') is False):
                    quiet=0
                    if getattr(self.client,'close_exchange_supported',False) and time.monotonic()-exchange_checked>.5:
                        # The player's unit exchange panel holds the map with no encounter choice (2026-12-15,
                        # cheap-diplotalk-2r-v8: a general entering his own settlement). Close it natively, as for
                        # joins (stock Escape path, no units move), and keep waiting for the map.
                        exchange_checked=time.monotonic()
                        roots=response['roots'] if 'roots' in response else (await self.rpc(context,'ui_state')).get('roots',[])
                        if any(r.get('name')=='exchange_scroll' for r in roots):
                            bounded(('exchange_scroll',),'Unit exchange panel')
                            reply=await self.client.request(context,'close_exchange_panel',require_ok=False)
                            results.append({'closed_exchange_panel':True,'reply':reply})
                    await self.frame_pace(context);continue
                # Waits are one frame each; the guards above keep a closing scroll's button from being pressed
                # twice. After a choice, the map must read ready QUIET_READS times in a row: it can read ready
                # for a frame between the result scroll and the loot scroll (2026-12-15 trace). The former
                # fixed 15-frame wait after every choice cost ~0.2 s per scroll.
                if chose and quiet<QUIET_READS:
                    quiet+=1;await self.frame_pace(context);continue
                roots=response.get('roots')
                self.last_encounter_ready=bool(response.get('end_turn_ready') and isinstance(roots,list) and not any(
                    r.get('name') in ('diplomacy_scroll','enemy_settlement_info_scroll') or 'battle' in r.get('name','') or 'siege' in r.get('name','')
                    for r in roots))
                return results
            quiet=0
            # This phase has an explicit ordinary-autoresolve policy. Occupy
            # preserves the captured settlement; no battle-map model is called.
            # An inherited route can open a siege at faction startup or during
            # End completion. Keep that siege until the model observes it and
            # chooses a fresh order. The inherited-assault callback did not
            # enter prebattle in the retained case. Actual prebattle fights
            # still use the same original autoresolve path.
            siege_order=('siege_maintain_button',) if allow_turn_advance or preserve_queued_siege else ('siege_assault_button','siege_maintain_button')
            # The original human's family offers (suitor, adoption, man of the
            # hour) follow the unattended-test policy: reject; no accept path yet.
            if 'prebattle_fight_button' in choices and waiting!='prebattle_fight_button' and self.campaign_battles:
                # A march into an enemy army (no attack order) fights with the default objectives.
                if not self.pending_battle:self.pending_battle={'attack':None,'defence':None,'defender_faction':None,'target':None,'source':'march'}
                fought=await self.fight(context,allow_turn_advance=allow_turn_advance)
                results.append({'choice':'prebattle_fight_button','battle':fought})
                deadline=time.monotonic()+60
                if isinstance(fought.get('return'),dict) and fought['return'].get('turn_advanced_after_s') is not None:
                    return results
                if fought.get('entered'):
                    waiting='prebattle_fight_button';owned_transition=True;continue
            if self.probe_siege_scroll and any(c.startswith('siege_') for c in choices):
                # Layout probe for the siege-equipment work (config probe_siege_scroll): read-only, once per scroll.
                probe=await self.client.request(context,'siege_scroll_probe',require_ok=False)
                words=probe.get('root_words') or []
                if len(words)>0x320//4:
                    army_identity=words[0x320//4]
                    probe['siege_equipment']=await self.client.request(context,'siege_equipment',army_identity=army_identity,require_ok=False)
                    if self.probe_queue_siege and self.siege_probes<3:
                        # Live test of the native order (config probe_queue_siege): one ladder, then re-read.
                        probe['queue_order']=await self.client.request(context,'queue_siege_equipment',army_identity=army_identity,equipment=1,require_ok=False)
                        await self.frames(context,3)
                        probe['siege_equipment_after']=await self.client.request(context,'siege_equipment',army_identity=army_identity,require_ok=False)
                        self.queued_siege_probe.append((context['faction'],army_identity))
                self.siege_probes+=1
                atomic_json(self.directory/'siege-probes'/('f'+str(context['faction'])+'-t'+str(context['turn'])+'-'+str(self.siege_probes)+'.json'),probe)
            choice=next((c for c in ('prebattle_auto_resolve_button','post_battle_confirm','loot_settlement_occupy_button',*siege_order,'player_family_reject') if c in choices),None)
            if choice is None:raise RuntimeError('Unrecognized native campaign encounter choices: '+str(choices))
            if len(results)>=12:raise RuntimeError('Encounter action bound exhausted; no repeat or further orders')
            result=await self.client.request(context,'encounter_choice',choice=choice,timeout=60,require_ok=False)
            raise_if_terminal(result)
            if not result.get('ok'):
                # A scroll lists its buttons a few frames before they accept input: a refusal with no effect
                # is read again (2026-12-15: an assault button pressed 10 ms after the scroll opened).
                if result.get('invoked'):raise RuntimeError('Native encounter_choice refused after invocation: '+str(result.get('reason')))
                refused=refused+1 if refused_choice==choice else 1;refused_choice=choice
                if refused>20:raise RuntimeError('Native encounter_choice refused: '+str(result.get('reason')))
                await self.settle(context,.05);continue
            refused=0;refused_choice=None
            results.append({'choice':choice,'reply':result})
            # Maintaining a siege or occupying a settlement ends the scroll sequence: no result or loot scroll can
            # follow, so the quiet window after a choice is not needed (2026-12-15: ~0.1 s after every siege).
            waiting=choice;owned_transition=True;chose=choice not in FINAL_CHOICES
            await self.frame_pace(context)
        # The evidence goes with the error: what the last read said and which native UI roots were open.
        try:roots=[r.get('name') for r in (await self.rpc(context,'ui_state')).get('roots',[])]
        except Exception as error:roots='ui_state unavailable: '+str(error)
        last={k:v for k,v in (response if isinstance(response,dict) else {}).items() if k not in ('type','request','thread')}
        raise RuntimeError('Encounter transition did not complete within60seconds; no replay or further orders: '+str(waiting)+
                           '; last encounter '+json.dumps(last,default=str)[:900]+'; ui roots '+str(roots))

    def battle_sides(self,action,attack):
        """Objectives for a battle this attack may start. Model factions defend with their standing
        order; Eleutheroi (20) defend with hold (their campaign stays native, their battles are ours)."""
        target=action.get('target') or {}
        faction=target.get('faction')
        if type(faction) is not int or not 0<=faction<=20:return None
        memory=self.directory/('faction-'+str(faction))/'memory.json'
        standing=read_document(memory,{}).get('standing_orders',{})
        key=('settlement' if target.get('kind')=='city' else 'army')+':'+str(target.get('id'))
        # Match the defender's order by the native identity first (list indices shift between turns).
        defence=next((o for o in standing.values() if o.get('identity') and o.get('identity')==target.get('identity')),None)
        if defence is None and not any(o.get('identity') for o in standing.values() if o.get('target')==key.split(':')[0]):defence=standing.get(key)
        return {'attack':attack,'defence':defence,'defender_faction':faction,'target':{k:target.get(k) for k in ('kind','id','x','y')}}

    async def fight(self,context,*,allow_turn_advance=False):
        """Fight the offered battle with two model commanders (eb_ai/campaign_battle.py), or report why not."""
        from eb_ai.campaign.battle import CampaignBattle,CAMPAIGN_TIME_LIMIT
        from eb_ai.transport.model_choice import battle_choice
        battle_model,battle_effort=battle_choice()
        sides=self.pending_battle;self.pending_battle=None;self.battles_fought+=1
        directory=self.directory/'battles'/('f'+str(context['faction'])+'-t'+str(context['turn'])+'-'+str(self.battles_fought))
        async def press(action,**fields):
            return await self.client.request(context,action,require_ok=False,timeout=10,**fields)
        battle=CampaignBattle(self.client,directory,attack=sides['attack'],defence=sides['defence'],model=battle_model,effort=battle_effort,
            game_data=self.client.record.get('model_data') or str(game_data_dir()),press=press,
            speed=int(self.client.record.get('battle_speed') or 1),
            time_limit=CAMPAIGN_TIME_LIMIT if self.client.record.get('battle_time_limit',True) else None)
        loop=asyncio.get_running_loop()
        if self.turn_timeout is not None:self.turn_timeout.reschedule(loop.time()+BATTLE_SECONDS+CONCEDE_SECONDS+600+TIME_LIMIT_END_SECONDS)
        await battle.attach()
        summary={'directory':str(directory),'sides':sides,'entered':False}
        try:
            reply=await self.client.request(context,'encounter_choice',choice='prebattle_fight_button',timeout=60,require_ok=False)
            summary['reply']=reply
            if not reply.get('ok'):return summary
            summary['entered']=True
            began=time.monotonic()
            conceded=False
            while not battle.finished():
                if getattr(self.client,'failure',None):raise self.client.failure
                stalled=battle.arena.loading_stalled()
                if stalled:raise UnexplainedStop('Campaign battle did not start: native game unresponsive in battle loading',{
                    'battle':str(directory),'sides':sides,**stalled})
                if time.monotonic()-began>BATTLE_SECONDS and not conceded:
                    battle.arena.concede_attacker('campaign battle exceeded '+str(BATTLE_SECONDS)+' s wall time');conceded=True
                if time.monotonic()-began>BATTLE_SECONDS+CONCEDE_SECONDS:
                    battle.arena.fault('campaign battle still running '+str(CONCEDE_SECONDS)+' s after the attacker withdrew; native battle AI finishes it')
                    break
                await asyncio.sleep(.5)
            while battle.arena.receipt.get('phase')=='failed' and not battle.arena.receipt.get('engine_end') and time.monotonic()-began<BATTLE_SECONDS+CONCEDE_SECONDS+600:
                await asyncio.sleep(.5)
            # The battle map's results scroll: its stock Return, then wait for the campaign map
            # (campaign requests read the campaign UI and must not run on the battle map).
            summary['return']=await self.return_from_battle(context,press,allow_turn_advance=allow_turn_advance)
        finally:
            receipt=await battle.detach()
            summary.update(phase=receipt.get('phase'),outcome=receipt.get('qualified_outcome'),fault=receipt.get('fault'),seconds=receipt.get('seconds'),
                           objectives=receipt.get('objectives'),retreats=receipt.get('retreats'))
            # The rest of the plan's orders and the native end still run after the battle.
            if self.turn_timeout is not None:self.turn_timeout.reschedule(loop.time()+TIME_LIMIT_END_SECONDS+300)
        return summary

    async def return_from_battle(self,context,press,*,allow_turn_advance=False):
        began=time.monotonic();pressed=None
        while time.monotonic()-began<120 and pressed is None:
            try:reply=await press('post_battle_return')
            except TimeoutError:reply={}
            if reply.get('invoked'):pressed=time.monotonic()-began
            else:await asyncio.sleep(2)
        if pressed is None:raise RuntimeError('The fought battle\'s results screen could not be returned from natively')
        pressed=round(pressed,2)
        def _turn_advanced(reply):
            if not allow_turn_advance:return None
            cur=getattr(self.client,'context',None)
            if isinstance(cur,dict) and any(cur.get(k)!=context[k] for k in ('faction','turn','serial') if k in cur and k in context):
                return {'pressed_after_s':pressed,'turn_advanced_after_s':round(time.monotonic()-began,1),'faction_after':cur.get('faction')}
            if isinstance(reply,dict) and not reply.get('ok') and not reply.get('invoked'):
                if any(reply.get(k)!=context[v] for k,v in (('faction_before','faction'),('turn_before','turn'),('serial','serial')) if k in reply and v in context):
                    return {'pressed_after_s':pressed,'turn_advanced_after_s':round(time.monotonic()-began,1),'faction_after':reply.get('faction_before')}
            return None
        while time.monotonic()-began<300:
            await asyncio.sleep(1)
            if (adv:=_turn_advanced(None)) is not None:return adv
            # After a won town assault the engine opens the settlement-taken / loot panel under unnamed
            # UI wrapper roots (ui_state shows no top-level strat_ui); encounter's choices (or map_ready)
            # reveal that the campaign is interactive again, and settle_encounter handles the loot scroll.
            try:enc=await self.client.request(context,'encounter',require_ok=False,timeout=10)
            except (TimeoutError,RuntimeError):enc={}
            if (adv:=_turn_advanced(enc)) is not None:return adv
            if enc.get('ok') and ((enc.get('choices') and any(c!='post_battle_confirm' for c in enc['choices'])) or enc.get('map_ready')):
                return {'pressed_after_s':pressed,'campaign_or_encounter_after_s':round(time.monotonic()-began,1),
                        'choices':enc.get('choices'),'capture_pending':enc.get('capture_pending')}
            try:ui=await self.client.request(context,'ui_state',require_ok=False,timeout=10)
            except (TimeoutError,RuntimeError):continue
            if (adv:=_turn_advanced(ui)) is not None:return adv
            if ui.get('ok') and any(r.get('name')=='strat_ui' for r in ui.get('roots',[])):
                return {'pressed_after_s':pressed,'campaign_map_after_s':round(time.monotonic()-began,1)}
        raise RuntimeError('The campaign map did not return after the fought battle')

    async def execute_disband(self,context,action):
        # The quote needs only the army identity the order carries: it goes out with the armies read (one game
        # frame instead of two; 2026-12-15: ~11 disbands a round at ~51 ms). If an earlier order in the same
        # plan (join, garrison move, merge) moved the exact unit to another army, rebase the disband to the
        # army that now owns that unit identity and re-quote there (2026-12-18 v15e: 14 refusals all followed
        # a same-plan join/garrison move).
        armies,quote=await asyncio.gather(self.rpc(context,'armies'),self.rpc(context,'disband_options',army_identity=action['army_identity']),
                                          return_exceptions=True)
        if isinstance(armies,BaseException):raise armies
        armies=armies['armies']
        army=next((a for a in armies if a['identity']==action['army_identity']),None)
        unit=next((u for u in army['units'] if u['identity']==action['unit_identity'] and u['type']==action['unit_type']),None) if army else None
        rebased=False
        if unit is None:
            for candidate in armies:
                if candidate is army:continue
                unit=next((u for u in candidate.get('units',[]) if u['identity']==action['unit_identity'] and u['type']==action['unit_type']),None)
                if unit is not None:army=candidate;rebased=True;break
        if unit is None:return {'ok':False,'invoked':False,'reason':'Disband unit identity/type is no longer in an owned army; replan'}
        if rebased:
            quote=await self.rpc(context,'disband_options',army_identity=army['identity'])
        if isinstance(quote,BaseException):raise quote
        if not any(o['identity']==unit['identity'] and o['enabled'] for o in quote['options']):return {'ok':False,'invoked':False,'reason':'Stock disband eligibility changed; replan'}
        native=getattr(self.client,'native_disband_supported',False)
        cities=[] if native else (await self.rpc(context,'cities'))['cities']
        city=next((c for c in cities if c['identity']==army.get('garrison_city_identity')),None)
        if native:pass # the stock disband calls without the unit card (bridge disband_unit_native)
        elif city:
            await self.rpc(context,'select_city',city=city['id']);await self.settle(context,.1)
            await self.await_interactive_map(context)
            await self.rpc(context,'open_garrison',city=city['id'],identity=city['identity'])
        else:
            characters=(await self.char_read(context))['characters']
            actor=next((c for c in characters if c.get('army_identity')==army['identity']),None)
            if actor is None:return {'ok':False,'invoked':False,'reason':'Fort/transport unit-card binding needs qualification; replan'}
            await self.rpc(context,'select_character',character=actor['id']);await self.settle(context,.1)
        if not native:await self.settle(context,.2)
        census={u['identity']:u['campaign_soldiers'] for a in armies for u in a['units']}
        result=await self.client.request(context,'disband_unit_native' if native else 'disband_unit',army_identity=army['identity'],identity=unit['identity'],
            roster_sha256=quote['roster_sha256'],require_ok=False)
        if not result.get('ok'):
            if result.get('invoked'):raise RuntimeError('Disband effect needs reconciliation; no replay')
            return result
        after=(await self.rpc(context,'armies'))['armies'];expected=dict(census);expected.pop(unit['identity'])
        if expected!={u['identity']:u['campaign_soldiers'] for a in after for u in a['units']}:raise RuntimeError('Disband changed more than the exact owned unit; reconcile before further orders')
        return {**result,'removed_unit':action['unit_type'],'removed_soldiers':unit['campaign_soldiers'],
                **({'rebased_army_identity':army['identity']} if rebased and army['identity']!=action['army_identity'] else {})}

    async def execute_disband_batch(self,context,run):
        """Run consecutive native disbands in waves of distinct armies:
        one armies read + concurrent disband_options -> concurrent disband_unit_native -> one census check per wave,
        reusing the verified post-wave armies snapshot for the next wave (exact rebase and census preserved)."""
        if self._pending_writes:await self.flush_writes()
        armies=(await self.rpc(context,'armies'))['armies']
        pending=list(run);results={}
        while pending:
            wave=[];seen_armies=set();next_pending=[]
            for key,action in pending:
                army=next((a for a in armies if a['identity']==action['army_identity']),None)
                unit=next((u for u in army['units'] if u['identity']==action['unit_identity'] and u['type']==action['unit_type']),None) if army else None
                rebased=False
                if unit is None:
                    for candidate in armies:
                        if candidate is army:continue
                        unit=next((u for u in candidate.get('units',[]) if u['identity']==action['unit_identity'] and u['type']==action['unit_type']),None)
                        if unit is not None:army=candidate;rebased=True;break
                if unit is None:
                    results[key]={'ok':False,'invoked':False,'reason':'Disband unit identity/type is no longer in an owned army; replan'}
                    continue
                if army['identity'] in seen_armies:
                    next_pending.append((key,action));continue
                seen_armies.add(army['identity'])
                wave.append((key,action,army,unit,rebased))
            pending=next_pending
            if not wave:break
            quotes=await asyncio.gather(*(self.rpc(context,'disband_options',army_identity=army['identity']) for _,_,army,_,_ in wave))
            eligible=[]
            for (key,action,army,unit,rebased),quote in zip(wave,quotes):
                if not any(o['identity']==unit['identity'] and o['enabled'] for o in quote['options']):
                    results[key]={'ok':False,'invoked':False,'reason':'Stock disband eligibility changed; replan'}
                    continue
                eligible.append((key,action,army,unit,rebased,quote))
            if not eligible:continue
            census={u['identity']:u['campaign_soldiers'] for a in armies for u in a['units']}
            replies=await asyncio.gather(*(self.client.request(context,'disband_unit_native',
                army_identity=army['identity'],identity=unit['identity'],roster_sha256=quote['roster_sha256'],require_ok=False)
                for _,_,army,unit,_,quote in eligible))
            removed=[]
            for (key,action,army,unit,rebased,_),reply in zip(eligible,replies):
                if not reply.get('ok'):
                    if reply.get('invoked'):raise RuntimeError('Disband effect needs reconciliation; no replay')
                    results[key]=reply
                else:
                    removed.append((key,action,army,unit,rebased,reply))
            if removed:
                after=(await self.rpc(context,'armies'))['armies']
                expected=dict(census)
                for _,_,_,unit,_,_ in removed:expected.pop(unit['identity'])
                if expected!={u['identity']:u['campaign_soldiers'] for a in after for u in a['units']}:
                    raise RuntimeError('Disband changed more than the exact owned unit; reconcile before further orders')
                armies=after
                for key,action,army,unit,rebased,reply in removed:
                    results[key]={**reply,'removed_unit':action['unit_type'],'removed_soldiers':unit['campaign_soldiers'],
                        **({'rebased_army_identity':army['identity']} if rebased and army['identity']!=action['army_identity'] else {})}
        return results

    def start_disband_batch(self,context,orders,waiting=frozenset()):
        """Batch consecutive native disband orders across distinct armies into parallel waves."""
        run=[]
        for key,action in orders:
            if action.get('kind')!='disband' or waiting&identities_of(action):break
            run.append((key,action))
        if len(run)<2:return {}
        task=asyncio.create_task(self.execute_disband_batch(context,run))
        class _Slot:
            __slots__=('_task','_key')
            def __init__(self,t,k):self._task=t;self._key=k
            def __await__(self):
                res=yield from self._task.__await__()
                return res[self._key]
        return {k:_Slot(task,k) for k,_ in run}

    async def execute_join(self,context,action):
        # At full animation speed the joining army arrives while still selected and the engine opens the
        # player's exchange panel; the merge keeps the engine's own speed (2026-12-14, cheap-speedup-10r-v1).
        # fast_joins (config/campaign-ai.json): no selection and full speed; an exchange panel that opens anyway
        # is closed and the turn replans. Otherwise the merge keeps the engine's own speed.
        toggle=not self.fast_joins and getattr(self.client,'animation_speed_up_toggle_supported',False)
        if toggle:await self.client.request(context,'animation_speed_up',enabled=False,require_ok=False)
        try:return await self._execute_join(context,action)
        finally:
            if toggle and not self.client.failure:await self.client.request(context,'animation_speed_up',enabled=True,require_ok=False)

    async def _execute_join(self,context,action):
        char_pkt,before_pkt=await asyncio.gather(self.char_read(context),self.rpc(context,'armies'))
        characters=char_pkt['characters']
        actor=next((c for c in characters if c['identity']==action['identity']),None)
        target=next((c for c in characters if c['identity']==action['target_identity']),None)
        if actor is None or target is None:
            return {'ok':False,'invoked':False,'reason':'Friendly army commandership changed; replan'}
        actor_army,target_army=actor.get('army_identity'),target.get('army_identity')
        if actor_army is None or target_army is None:
            return {'ok':False,'invoked':False,'reason':'Friendly army ownership/commander changed; replan'}
        before=before_pkt['armies'];by_identity={a['identity']:a for a in before}
        if actor_army==target_army:
            # An earlier join in this same plan already merged these two armies: a later stale join between
            # them is a no-op success, not a refused order (v15l turn32: 10 of 12 joins in one plan failed
            # after the first two merges because the model picks several offered pairs at once).
            group=by_identity.get(actor_army)
            return {'ok':True,'invoked':False,'merge_completed':True,'already_merged':True,'troop_census_conserved':True,
                    'merged_units':len(group.get('units',[])) if isinstance(group,dict) else None,
                    'reason':'Friendly armies were already merged earlier in this plan; no further join needed'}
        # The join offer was taken from the catalog before earlier orders in this plan ran. If one of those
        # orders moved the joining army, changed its stored route, or moved the target, the offer is stale
        # (v15q turn98 faction6: Enter Ariminum + Besiege Mediolanum with Cnaevs then a planned-ahead join
        # from the old route was invoked; the engine accepted it but the committed army never merged and
        # the run hung 60 s then failed). Refuse without invoking native join so the plan's rest runs.
        if action.get('from_x') is not None and action.get('from_y') is not None:
            stale=None
            if actor.get('moving') or target.get('moving'):stale='an army is moving'
            elif (actor.get('x'),actor.get('y'))!=(action['from_x'],action['from_y']):stale='the joining army moved from ('+str(action['from_x'])+','+str(action['from_y'])+') to ('+str(actor.get('x'))+','+str(actor.get('y'))+')'
            elif (target.get('x'),target.get('y'))!=(action.get('target_x'),action.get('target_y')):stale='the target army moved'
            elif int(actor.get('queued_route_segments') or 0)!=int(action.get('queued_route_segments') or 0) or (actor.get('queued_route_destination') or None)!=action.get('queued_route_destination'):
                stale='the joining army route changed (planned '+str(action.get('queued_route_segments') or 0)+' segments to '+str(action.get('queued_route_destination'))+', now '+str(actor.get('queued_route_segments') or 0)+' to '+str(actor.get('queued_route_destination'))+')'
            if stale:return {'ok':False,'invoked':False,
                'reason':'Friendly join offer is stale after earlier orders: '+stale+'; replan the join from the current position'}
        # Rebase the join to the live armies of the two named commanders (same-plan join chains). When a
        # commander merged into another army earlier, use that army's current leader for the native army
        # pointer; the join still merges the whole current army behind the named character.
        def leader_of(character,army_id):
            if character.get('leading_units') is None or (character.get('leading_units') or 0)>0:return character
            return next((c for c in characters if c.get('army_identity')==army_id and (c.get('leading_units') or 0)>0
                         and c.get('kind',5)>=4),None) or character
        actor_live=leader_of(actor,actor_army);target_live=leader_of(target,target_army)
        groups=[by_identity.get(actor_army),by_identity.get(target_army)]
        if any(g is None for g in groups) or sum(len(g['units']) for g in groups)>20:
            return {'ok':False,'invoked':False,'reason':'Current friendly merge exceeds capacity or has changed; replan'}
        rebased={'actor_character_id':actor['id'],'actor_leader_id':actor_live['id'],
                 'target_character_id':target['id'],'target_leader_id':target_live['id'],
                 'armies':[actor_army,target_army],'planned_armies':[action.get('army_identity'),action.get('target_army_identity')]}
        changed=(actor_army,target_army)!=(action.get('army_identity'),action.get('target_army_identity')) or actor_live is not actor or target_live is not target
        actor,target=actor_live,target_live
        wanted={u['identity'] for a in groups for u in a['units']};census={u['identity']:u['campaign_soldiers'] for a in before for u in a['units']}
        if not self.fast_joins:await self.rpc(context,'select_character',character=actor['id']);await self.settle(context,.1)
        result=await self.client.request(context,'join_army',character=actor['id'],identity=actor['identity'],moved=int(self.moved_this_turn(context,actor)),
            target=target['id'],target_identity=target['identity'],require_ok=False)
        if not result.get('ok'):
            if result.get('invoked'):raise RuntimeError('Friendly merge effect needs reconciliation; no replay')
            return result
        deadline=time.monotonic()+60
        while time.monotonic()<deadline:
            after_pkt,actors_pkt,ui=await asyncio.gather(self.rpc(context,'armies'),self.char_read(context),self.rpc(context,'ui_state'))
            after=after_pkt['armies']
            if any({u['identity'] for u in a['units']}==wanted for a in after):
                if census!={u['identity']:u['campaign_soldiers'] for a in after for u in a['units']}:raise RuntimeError('Friendly merge changed the owned troop census; reconcile')
                await self.settle_encounter(context,wait_for_map=True)
                return {**result,'merge_completed':True,'merged_units':len(wanted),'troop_census_conserved':True,
                        **({'rebased_join':rebased} if changed else {})}
            actors=actors_pkt['characters']
            current=next((c for c in actors if c['identity']==actor['identity']),None)
            standing=next((c for c in actors if c['identity']==target['identity']),None)
            if any(r['name']=='exchange_scroll' for r in ui.get('roots',[])) and getattr(self.client,'close_exchange_supported',False):
                # The player's exchange panel asks which units go where: close it (no units move) and replan.
                await self.client.request(context,'close_exchange_panel',require_ok=False);await self.settle(context,.1)
                now=(await self.rpc(context,'armies'))['armies']
                if census!={u['identity']:u['campaign_soldiers'] for a in now for u in a['units']}:raise RuntimeError('Exchange panel close changed the owned troop census; reconcile')
                return {**result,'ok':False,'invoked':True,'replan_required':True,'merge_completed':False,
                    'movement_status':'native-merge-exchange-panel','troop_census_conserved':True,
                    'reason':'The armies met but the engine asked for a unit exchange; closed with no units moved. Replan.'}
            if not ui.get('end_turn_ready'):
                # An encounter on the way (an ambush or interception opens the pre-battle scroll) is settled
                # like any other order's; a battle ends the approach and the turn replans (casualties are expected).
                handled=await self.settle_encounter(context,wait_for_map=True)
                if handled:
                    return {**result,'ok':False,'invoked':True,'replan_required':True,'merge_completed':False,
                        'movement_status':'native-merge-approach-interrupted','encounters':handled,
                        'reason':'A battle interrupted the approach; no merge. Replan from the new situation.'}
                continue
            if standing and stopped_spy_approach(current,standing,ui):
                # The approach stopped short with no route left: no merge, nothing pending. A normal outcome only with
                # a known cause (cheap-natural-x15 turn 255: beside Damaskos, a foreign city, with 39 movement left);
                # any other stop ends the run with its evidence. The rosters and census are verified; the turn replans
                # from where it stands (2026-12-14: one such stop waited 60 s and ended the run).
                seen=(await self.rpc(context,'nearby_targets'))['targets']
                cause=stop_cause(current,seen,context['faction'])
                if cause is None:
                    raise UnexplainedStop('A merge approach stopped short with no route left',
                        {'order':action.get('description') or action.get('id'),'army':mover_evidence(current,(actor['x'],actor['y'],actor.get('movement'))),
                         'target_army':{k:standing.get(k) for k in ('name','x','y')},'reply':result.get('reason'),
                         'contacts_within_4':foreign_beside(seen,current['x'],current['y'],context['faction'],reach=4)})
                if census!={u['identity']:u['campaign_soldiers'] for a in after for u in a['units']}:raise RuntimeError('Stopped friendly approach changed the owned troop census; reconcile')
                for group in groups:
                    live=next((a for a in after if a['identity']==group['identity']),None)
                    if not live or {u['identity'] for u in live['units']}!={u['identity'] for u in group['units']}:
                        raise RuntimeError('Stopped friendly approach changed an unmerged army roster; reconcile')
                return {**result,'ok':False,'invoked':True,'replan_required':True,'merge_completed':False,
                    'movement_status':'native-merge-approach-stopped','troop_census_conserved':True,
                    'observed_destination':{'x':current['x'],'y':current['y']},'movement_points_after':current.get('movement'),'stop_cause':cause,
                    'reason':'The approach stopped short of the target army '+('beside another faction (movement stops next to one)' if cause['cause']=='zone-of-control' else 'with its movement spent')+
                        '; no merge. Replan with the army where it stands.'}
            if pending_agent_travel(actor,current,ui):
                if census!={u['identity']:u['campaign_soldiers'] for a in after for u in a['units']}:raise RuntimeError('Pending friendly approach changed the owned troop census; reconcile')
                for group in groups:
                    live=next((a for a in after if a['identity']==group['identity']),None)
                    if not live or {u['identity'] for u in live['units']}!={u['identity'] for u in group['units']}:
                        raise RuntimeError('Pending friendly approach changed an unmerged army roster; reconcile')
                return {**result,'action_pending':True,'merge_completed':False,'movement_status':'native-merge-approach-pending',
                    'troop_census_conserved':True,'pending_native_route':{k:current.get(k) for k in
                        ('x','y','movement','route_points','queued_route_segments','queued_route_destination','native_order_type')},
                    'observed_destination':{'x':current['x'],'y':current['y']},'movement_points_after':current['movement']}
            await self.frame_pace(context)
        raise RuntimeError('Friendly merge did not produce the exact intended unit set; no replay; wanted '+str(sorted(wanted))+
            '; actor='+str(current)+'; target='+str(standing)+'; current_armies='+str([{'identity':a.get('identity'),'units':[u.get('identity') for u in a.get('units',[])]} for a in after])[:800])

    async def complete_pending_turn(self,context):
        """Retain the owner after End ACK until an actual native boundary.
        Fought encounters and diplomatic talks run with their own bounds and reset the 120 s handover-idle
        deadline so a live battle started during end-turn resolution is never killed at 120 s."""
        handled=[];closed_info=False;last=None
        deadline=time.monotonic()+120
        while True:
            if time.monotonic()>deadline:raise TimeoutError('Pending-turn handover did not advance within 120 s')
            if self.client.failure:raise self.client.failure
            current=self.client.context
            if current and current.get('serial')!=context['serial']:return {'actual_advance':current,'handled':handled}
            # A read sent during the handover is answered only once the next faction is ready (~70 ms after
            # its start); the faction start already proves the advance (2026-12-15 end-turn traces).
            if hasattr(self.client,'request_or_advance'):
                encounter=await self.client.request_or_advance(context,'encounter',require_ok=False)
                if encounter is None:return {'actual_advance':self.client.context,'handled':handled}
            else:encounter=await self.client.request(context,'encounter',require_ok=False)
            raise_if_terminal(encounter)
            if not encounter.get('ok'):
                if not encounter.get('invoked') and any(encounter.get(k)!=context[v] for k,v in (('faction_before','faction'),('turn_before','turn'),('serial','serial')) if k in encounter):return {'actual_advance':encounter,'handled':handled}
                raise RuntimeError('Pending-turn encounter read refused without advancement')
            if encounter.get('choices') or encounter.get('pending') or encounter.get('test_notification'):
                handled.extend(await self.settle_encounter(context,allow_turn_advance=True))
                deadline=time.monotonic()+120
                continue
            if 'roots' in encounter:
                last=encounter
            else:
                if hasattr(self.client,'request_or_advance'):
                    last=await self.client.request_or_advance(context,'ui_state',require_ok=False)
                    if last is None:return {'actual_advance':self.client.context,'handled':handled}
                else:last=await self.client.request(context,'ui_state',require_ok=False)
                raise_if_terminal(last)
                if not last.get('ok'):
                    if not last.get('invoked') and any(last.get(k)!=context[v] for k,v in (('faction_before','faction'),('turn_before','turn'),('serial','serial')) if k in last):return {'actual_advance':last,'handled':handled}
                    raise RuntimeError('Pending-turn UI read refused without advancement')
            if any(r['name']=='enemy_settlement_info_scroll' for r in last['roots']):
                if not closed_info:await self.close_enemy_panel(context);closed_info=True
            elif getattr(self.client,'model_diplomacy_supported',False) and any(r['name']=='diplomacy_scroll' for r in last['roots']):
                from eb_ai.campaign.diplomacy import negotiate
                handled.append({'dialogue':await negotiate(self,context,allow_turn_advance=True,desired_terms=self.take_forced_terms(context))})
                deadline=time.monotonic()+120
            await self.frame_pace(context)

    async def start_static_batch(self,context,orders,waiting=frozenset()):
        """Consecutive native paid and tax orders go out together: the bridge runs them in order in one
        dispatch and checks each (money, exact city, quote or level), as one after another would (2026-12-15:
        about 60 a round at one game frame each). Returns key -> task for the run (none for a single order)."""
        run=[]
        for key,action in orders:
            if not self.batchable(action) or waiting&identities_of(action):break
            run.append((key,action))
        if len(run)<2:return {}
        need_cities=any(a['kind'] in ('build','repair','recruit') for _,a in run)
        need_chars=any(a['kind']=='ancillary' for _,a in run)
        manual=set()
        if need_cities and need_chars:
            cities,_=await asyncio.gather(self.static_cities(context),self.static_characters(context))
            manual={c['identity'] for c in cities if c.get('auto_construction') is False and c.get('auto_recruitment') is False}
        elif need_cities:
            cities=await self.static_cities(context)
            manual={c['identity'] for c in cities if c.get('auto_construction') is False and c.get('auto_recruitment') is False}
        elif need_chars:
            await self.static_characters(context)
        run=[(k,a) for k,a in run if a['kind'] in ('tax','ancillary') or a.get('city_identity') in manual]
        return {k:asyncio.create_task(self.execute(context,a)) for k,a in run}

    def batchable(self,action):
        """A native paid, tax or ancillary order: one bridge call, checked natively, nothing to wait for."""
        kind=action.get('kind')
        if kind in ('build','repair','recruit'):return bool(getattr(self.client,'native_city_options_supported',False))
        if kind=='tax':return bool(getattr(self.client,'native_tax_supported',False))
        if kind=='ancillary':return True
        return False

    async def static_cities(self,context):
        """The owned cities for a run of paid and tax orders: one read, reused until an order that can change
        settlements (anything else) runs. Only ids and identities are taken from it, and the bridge re-checks
        the exact owned city identity on each order (2026-12-15: a fresh read per build, recruit and tax
        cost a game frame each, about 60 a round)."""
        key=(context.get('faction'),context.get('serial'),context.get('turn'))
        cached=getattr(self,'_static_cities',None)
        if cached and cached[0]==key:return cached[1]
        cities=(await self.rpc(context,'cities'))['cities'];self._static_cities=(key,cities)
        return cities

    async def static_characters(self,context):
        """The owned characters for a run of ancillary transfers: seeded from catalog() and refreshed once after
        any order that can add, remove or reorder characters (joins, attacks, disbands, moves), so transfer_ancillary
        always sends current native character indices alongside identities (v19/v21: stale indices after a same-turn
        join or battle refused all remaining transfers)."""
        key=(context.get('faction'),context.get('serial'),context.get('turn'))
        cached=getattr(self,'_static_characters',None)
        if cached and cached[0]==key:return cached[1]
        characters=(await self.char_read(context))['characters'];self._static_characters=(key,characters)
        return characters

    async def execute(self, context, action, *, prefetched_encounter=None):
        if self._pending_writes:await self.flush_writes()
        result=await self._execute(context,action,prefetched_encounter=prefetched_encounter)
        # The unit exchange panel is closed when it holds the map (stock Escape path, no units move), but its cause is
        # still open: six cases, all after a settlement entry or merge whose prepared native action had no path and no
        # cost (path_count 0, order_field 0, in native.log), four of them merges issued unselected. Until the cause is
        # known it ends the run with the order and the bridge's prepared action as evidence.
        panel=(isinstance(result,dict) and (result.get('movement_status')=='native-merge-exchange-panel' or
               any(isinstance(e,dict) and e.get('closed_exchange_panel') for e in result.get('encounters') or [])))
        if panel:
            prepared=result.get('prepared_action') if isinstance(result.get('prepared_action'),dict) else {}
            if prepared and prepared.get('path_count')==0 and prepared.get('order_field')==0:
                # The native action prepared no path and no cost (v15m turn52: an army across the sea was
                # offered Enter Gader; the engine opened the exchange panel, closed with no units moved).
                # Cross-water military offers are now filtered with land_linked; a stale no-route order is
                # a known replan outcome, never an unexplained stop.
                return {**result,'ok':False,'replan_required':True,'exchange_panel_closed':True,
                    'reason':'The native order prepared no path or cost (path_count 0, order_field 0); the engine opened the unit exchange panel, closed with no units moved. Replan from the current state.'}
            if action.get('kind') in ('garrison','join') and prepared.get('in_enemy_zoc') is True:
                # Native RTW engine behavior (RomeTW-ALX.exe 0x59c627 -> 0x585968 -> 0x6f8018 -> 0x597b84,
                # v25 Round 49 f6 t48 Lvcivs -> Arretium from adjacent to enemy Bononia): when an army
                # starting in enemy ZOC (character+0xa2=1) executes a compound walk + enter/join order,
                # on_movement_finished (0x59c4ac) skips the ZOC refresh at 0x59c95e while the enter/join
                # action remains queued (0x5821ec != 0). On arrival at the approach tile, 0x597b84 reads
                # stale +0xa2=1 and opens exchange_scroll instead of auto-merging. Closing exchange_scroll
                # empties the queue, refreshes +0xa2 at the new tile, and leaves the army ready to replan.
                return {**result,'ok':False,'replan_required':True,'exchange_panel_closed':True,
                    'reason':'The army started in an enemy zone of control (native character+0xa2=1); the engine marched it out to the approach tile and opened the unit exchange panel instead of auto-merging because queued actions skip the ZOC refresh until the panel closes. Closed with no units moved; replan from the new tile.'}
            raise UnexplainedStop('The unit exchange panel opened after an order',
                {'order':{k:action.get(k) for k in ('kind','id','description','identity','name','city_identity','target_identity','x','y')},
                 'reply':{k:result.get(k) for k in ('reason','prepared_action','movement_status','encounters')}})
        return result

    async def _execute(self, context, action, *, prefetched_encounter=None):
        kind=action['kind']
        if kind not in ('build','repair','recruit','retrain','tax','ancillary','heir','disband'):self._static_cities=None
        if kind not in ('build','repair','recruit','retrain','tax','ancillary','heir'):self._static_characters=None
        if kind=='siege_equipment':
            before=await self.client.request(context,'siege_equipment',army_identity=action['army_identity'],require_ok=False)
            if not before.get('ok') or before.get('target')!=action['target']:
                return {'ok':False,'invoked':False,'reason':'The army no longer besieges that settlement; replan'}
            result=await self.client.request(context,'queue_siege_equipment',army_identity=action['army_identity'],equipment=action['equipment'],require_ok=False)
            if not result.get('ok'):
                if result.get('invoked'):raise RuntimeError('Siege equipment order effect needs reconciliation; no replay')
                return result
            # The order goes through the game's command queue: it shows in the siege queue a few frames later.
            for _ in range(10):
                await self.frames(context,1)
                after=await self.client.request(context,'siege_equipment',army_identity=action['army_identity'],require_ok=False)
                if after.get('ok') and after.get('queue_count',0)>before.get('queue_count',0):
                    return {**result,'queued':SIEGE_EQUIPMENT[action['equipment']],'queue_count':after['queue_count']}
            return {**result,'ok':False,'replan_required':True,'reason':'The siege equipment order did not reach the queue; not repeated. Re-read and replan.'}
        if kind in ('embark','disembark'):
            from eb_ai.campaign.transport import execute
            return await execute(self,context,action)
        if kind=='bribe':
            from eb_ai.campaign.bribery import execute
            return await execute(self,context,action)
        if kind=='diplomacy':
            from eb_ai.campaign.diplomacy import negotiate
            char_pkt,tgt_pkt=await asyncio.gather(self.char_read(context),self.rpc(context,'nearby_targets'))
            characters=char_pkt['characters']
            actor=next((c for c in characters if c['identity']==action['identity'] and c['kind']==2),None)
            targets=tgt_pkt['targets']
            target=next((t for t in targets if t['identity']==action['target']['identity'] and t['faction']==action['target']['faction']),None)
            if actor is None or target is None:return {'ok':False,'invoked':False,'reason':'Diplomat ownership or perceived foreign target changed; replan'}
            if not getattr(self,'unselected_orders',False):
                await self.rpc(context,'select_character',character=actor['id']);await self.settle(context,.1)
            result=await self.client.request(context,'diplomacy_city',character=actor['id'],identity=actor['identity'],
                target_faction=target['faction'],target=target['id'],target_identity=target['identity'],require_ok=False)
            if not result.get('ok'):
                if result.get('invoked'):raise RuntimeError('Diplomatic approach requires effect reconciliation; no replay')
                return result
            stamp=None;stable=0;unchanged=0
            async with asyncio.timeout(90):
                while True:
                    ui,char_pkt=await asyncio.gather(self.rpc(context,'ui_state'),self.char_read(context))
                    if any(r['name']=='diplomacy_scroll' for r in ui['roots']):break
                    current=char_pkt['characters'];traveller=next((c for c in current if c['identity']==actor['identity']),None)
                    state=tuple(traveller.get(k) for k in ('x','y','movement','route_points','queued_route_segments')) if traveller else None
                    # Accepted but never carried out: no scroll, no travel, nothing changes (2026-12-16,
                    # cheap-natural-20r-v1-x3 turn 61: 90 s waited). After ~4 s on a ready map: pending, not resent.
                    unchanged=unchanged+1 if traveller and state==stamp and not traveller.get('moving') and ui.get('end_turn_ready') else 0
                    if unchanged>=16:
                        # Stopped short with nothing queued. The known cause (2026-12-16, turn 61): movement stops beside
                        # another faction's army or settlement. Any other stop ends the run with its evidence.
                        seen=(await self.rpc(context,'nearby_targets'))['targets']
                        cause=stop_cause(traveller,seen,context['faction'],exclude={(target['faction'],target['id'])})
                        if cause is None:
                            raise UnexplainedStop('A diplomat\'s approach stopped short with no queued route and no negotiation',
                                {'order':action.get('description') or action.get('id'),'target':{k:target.get(k) for k in ('faction','id','name','x','y')},
                                 'diplomat':mover_evidence(traveller,(actor['x'],actor['y'],actor.get('movement'))),'reply':result.get('reason'),
                                 'contacts_within_4':foreign_beside(seen,traveller['x'],traveller['y'],context['faction'],reach=4)})
                        return {**result,'mission_status':'approach-stopped','mission_pending':False,'target_faction':target['faction'],
                            'stopped_at':{'x':traveller['x'],'y':traveller['y'],'movement':traveller.get('movement')},'stop_cause':cause,
                            'proposed_term_types':action['desired_terms'],
                            'reason':'The diplomat stopped short of '+str(target.get('name'))+' at '+str((traveller['x'],traveller['y']))+
                                (' beside '+', '.join(str(b['name'] or 'an army')+' ('+str(b['faction'])+')' for b in cause['beside'])+' (movement stops next to another faction)'
                                 if cause['cause']=='zone-of-control' else ' with its movement spent')+'; no negotiation opened. Approach another way or next turn.'}
                    stable=stable+1 if pending_agent_travel(actor,traveller,ui) and state==stamp else 1 if pending_agent_travel(actor,traveller,ui) else 0;stamp=state
                    if stable>=2:return {**result,'mission_status':'travel-pending','mission_pending':True,'target_faction':target['faction'],
                        'proposed_term_types':action['desired_terms'],'reason':'Diplomatic travel is queued; no treaty proposal or reply has occurred'}
                    await self.settle(context,.25)
            forced=self.take_forced_terms(context)
            outcome=await negotiate(self,context,desired_terms=forced or action['desired_terms'],envoy=action.get('identity'))
            return {**result,**outcome,'invoked':True}
        if kind in ('spy','assassinate','sabotage'):
            tgt_action='nearby_targets' if kind=='spy' else 'assassination_targets' if kind=='assassinate' else 'sabotage_targets'
            char_pkt,tgt_pkt=await asyncio.gather(self.char_read(context),self.rpc(context,tgt_action))
            characters=char_pkt['characters']
            actor=next((c for c in characters if c['identity']==action['identity']),None)
            targets=tgt_pkt['targets']
            target=next((t for t in targets if t['identity']==action['target']['identity'] and t['kind']==action['target']['kind']),None)
            if actor is None or target is None:return {'ok':False,'invoked':False,'reason':'Agent ownership or perceived target changed; replan'}
            if kind=='spy' and target['kind']=='city' and target.get('under_siege'):
                return {'ok':False,'invoked':False,'reason':'Spy entry into a besieged city is not yet admitted; no new mission invoked. Replan using qualified actions.'}
            if not getattr(self,'unselected_orders',False):await self.rpc(context,'select_character',character=actor['id']);await self.settle(context,.2)
            before=len(self.client.agent_results)
            command=('spy_city' if target['kind']=='city' else 'spy_character') if kind=='spy' else 'assassinate_character' if kind=='assassinate' else 'sabotage_city'
            result=await self.client.request(context,command,
                character=actor['id'],identity=actor['identity'],target_faction=target['faction'],target=target['id'],
                target_identity=target['identity'],require_ok=False)
            if not result.get('ok'):
                if result.get('invoked'):raise RuntimeError('Agent mission effect needs reconciliation; no replay')
                return result
            stable_pending=0;pending_stamp=None;stable_stopped=0;stopped_stamp=None;unchanged=0;unchanged_stamp=None
            async with asyncio.timeout(90):
                while True:
                    self.client.agent_changed.clear()
                    event=next((e for e in self.client.agent_results[before:] if e['mission']==kind and e['owner']==context['faction'] and
                        e['actor_record_identity']==action['actor_record_identity']),None)
                    if event:break
                    if self.client.failed.is_set():raise self.client.failure or RuntimeError('Owned game ended during agent mission')
                    try:await asyncio.wait_for(self.client.agent_changed.wait(),.05)
                    except TimeoutError:
                        char_pkt,ui=await asyncio.gather(self.char_read(context),self.rpc(context,'ui_state'))
                        current=char_pkt['characters']
                        travelling=next((c for c in current if c['identity']==actor['identity']),None)
                        if any(e['mission']==kind and e['owner']==context['faction'] and e['actor_record_identity']==action['actor_record_identity'] for e in self.client.agent_results[before:]):continue
                        if kind=='spy' and stopped_spy_approach(travelling,target,ui):
                            position=(travelling['x'],travelling['y'],travelling['movement'])
                            stable_stopped=stable_stopped+1 if position==stopped_stamp else 1;stopped_stamp=position
                            if stable_stopped>=2:
                                # The spy moved and stopped short with nothing queued and no mission. A normal outcome only
                                # with a known cause (beside another faction, movement spent): the plan's other orders still
                                # run (2026-12-15: replanning here cost a 51 s mid-turn model call). Any other stop (the
                                # fixture's Gatalos four tiles from Pantikapaion with 94 movement left, nine times) ends the run.
                                seen=(await self.rpc(context,'nearby_targets'))['targets']
                                cause=stop_cause(travelling,seen,context['faction'],exclude={(target['faction'],target['id'])})
                                if cause is None:
                                    raise UnexplainedStop('A '+kind+' approach stopped short with an empty task stack, no route and no mission result',
                                        {'order':action.get('description') or action.get('id'),'target':{k:target.get(k) for k in ('faction','id','name','kind','x','y')},
                                         'agent':mover_evidence(travelling,(actor['x'],actor['y'],actor.get('movement'))),'reply':result.get('reason'),
                                         'contacts_within_4':foreign_beside(seen,travelling['x'],travelling['y'],context['faction'],reach=4)})
                                return {**result,'mission_status':'not-started','mission_pending':False,
                                    'mission_succeeded':None,'native_result':None,'effect_known':True,'stop_cause':cause,
                                    'after_character':travelling,
                                    'reason':'The agent stopped short of its target '+('beside another faction (movement stops next to one)' if cause['cause']=='zone-of-control' else 'with its movement spent')+
                                        '; no mission result. The plan\'s other orders ran. Choose a fresh order for this agent next turn.'}
                        else:stable_stopped=0;stopped_stamp=None
                        stamp=tuple(travelling.get(k) for k in ('x','y','movement','route_points','queued_route_segments')) if travelling else None
                        if pending_agent_travel(actor,travelling,ui):stable_pending=stable_pending+1 if stamp==pending_stamp else 1
                        else:stable_pending=0
                        pending_stamp=stamp
                        # The order is accepted but the engine never carries it out: the agent does not move, has no
                        # route and no result comes (2026-12-16, cheap-natural-20r-v1-x1-c: a spy on an Eleutheroi
                        # character adjacent to it, native order 25 kept, 90 s waited). After ~4 s unchanged on a ready
                        # map the mission is recorded as pending; it is never resent, and a late result is still kept.
                        unchanged=unchanged+1 if travelling and stamp==unchanged_stamp and not travelling.get('moving') and ui.get('end_turn_ready') else 0
                        unchanged_stamp=stamp
                        if unchanged>=60:
                            # Accepted, unmoved, no route and no result. Its only known cause was the bridge withholding the
                            # human seat's results (fixed in peek-v81: nine "order-pending" spies, all of that seat), so an
                            # unexecuted mission is now an unknown state and ends the run with its evidence.
                            seen=(await self.rpc(context,'nearby_targets'))['targets']
                            raise UnexplainedStop('A '+kind+' order was accepted but not carried out (agent unmoved, no route, no result)',
                                {'order':action.get('description') or action.get('id'),'target':{k:target.get(k) for k in ('faction','id','name','kind','x','y')},
                                 'agent':mover_evidence(travelling,(actor['x'],actor['y'],actor.get('movement'))),'reply':result.get('reason'),
                                 'results_since_order':self.client.agent_results[before:],
                                 'contacts_within_4':foreign_beside(seen,travelling['x'],travelling['y'],context['faction'],reach=4) if travelling else None})
                        if stable_pending>=2:
                            return {**result,'mission_status':'travel-pending','mission_pending':True,
                                'reason':'Native mission travel is stopped with a remaining route; no result observed and no order replayed',
                                'actor_survived':True,'after_characters':current,
                                'pending_native_route':{k:travelling.get(k) for k in ('name','x','y','movement','route_points','route_destination','queued_route_segments','queued_route_destination','native_order_type')}}
            after_pkt,intelligence,ui=await asyncio.gather(self.char_read(context),self.rpc(context,tgt_action),self.rpc(context,'ui_state'))
            after=after_pkt['characters']
            if any(r['name']=='enemy_settlement_info_scroll' for r in ui['roots']):
                await self.close_enemy_panel(context) # the map wait after each order follows
            return {**result,'native_result':event,'mission_status':'resolved','mission_pending':False,'mission_succeeded':event['native_result']>0,
                    **({'nominal_building_damage_points':{0:0,1:25,2:50,3:100}.get(event['native_result']),
                        'damage_scope':'One stock-selected building, clamped by remaining health; current hidden building health is not disclosed.'} if kind=='sabotage' else {}),
                    'perceived_target_after':next((t for t in intelligence['targets'] if t['identity']==target['identity']),None),
                    'actor_survived':any(c['named_record_identity']==action['actor_record_identity'] for c in after)}
        if kind=='disband':return await self.execute_disband(context,action)
        if kind=='join':
            result=await self.execute_join(context,action)
            if result.get('merge_completed'):self.joined_this_turn[(context.get('faction'),context.get('serial'),action.get('identity'))]=action.get('target_identity')
            return result
        # A move to a river is moved by the bridge to the nearest usable tile (peek-v31); a garrison sortie is not.
        if kind=='garrison_move' and (action.get('x'),action.get('y')) in self.rivers:
            return {'ok':False,'invoked':False,'reason':'Target tile is a river (impassable except at crossings); choose a land tile from the catalog'}
        if kind=='garrison_move':
            if getattr(self.client,'batch_options_supported',False):
                cities_pkt,before_pkt=await asyncio.gather(self.rpc(context,'cities'),self.rpc(context,'armies'))
                cities=cities_pkt['cities'];before=before_pkt['armies']
            else:
                cities=(await self.rpc(context,'cities'))['cities']
                before=(await self.rpc(context,'armies'))['armies']
            city=next((c for c in cities if c['identity']==action['city_identity']),None)
            army=next((a for a in before if a['identity']==action['army_identity'] and a.get('garrison_city_identity')==action['city_identity']),None)
            if city is None or army is None or [u['identity'] for u in army['units']]!=action['unit_identities']:
                return {'ok':False,'invoked':False,'reason':'Garrison ownership/roster changed; replan'}
            if not garrison_march_available(city):
                return {'ok':False,'invoked':False,'reason':'The settlement is under siege; a garrison group move cannot leave it. Use an offered attack or keep the garrison.'}
            native=getattr(self.client,'native_garrison_move_supported',False)
            if not native:
                await self.rpc(context,'select_city',city=city['id']);await self.settle(context,.1)
                await self.await_interactive_map(context)
                opened=await self.client.request(context,'open_garrison',city=city['id'],identity=city['identity'],require_ok=False)
                if not opened.get('ok'):
                    if opened.get('invoked'):raise RuntimeError('Unconfirmed garrison view effect; no replay')
                    return opened
                deadline=time.monotonic()+5
                while True:
                    ready=await self.client.request(context,'garrison_selection',city=city['id'],require_ok=False)
                    if ready.get('ok'):break
                    if time.monotonic()>=deadline:
                        return {'ok':False,'invoked':False,'reason':'Owned garrison card view unavailable; no troop movement was issued. Replan using other legal orders.'}
                    await self.settle(context,.1)
            # Native: the same stock group move from the garrison roster, no settlement selection or card view.
            result=await self.client.request(context,'move_garrison_native' if native else 'move_garrison',city=city['id'],identity=city['identity'],
                army_identity=army['identity'],unit_count=len(army['units']),unit_mask=action['unit_mask'],
                roster_sha256=action['roster_sha256'],x=action['x'],y=action['y'],
                allow_empty_city=action['allow_empty_city'],require_ok=False)
            if not result.get('ok'):
                if result.get('invoked'):raise RuntimeError('Garrison movement effect requires reconciliation; no replay')
                return result
            wanted={u for i,u in enumerate(action['unit_identities']) if action['unit_mask']&(1<<i)}
            census={u['identity']:u['campaign_soldiers'] for a in before for u in a['units']};deadline=time.monotonic()+60
            last=None;idle=0;encounters=[]
            while time.monotonic()<deadline:
                # While the new army steps out, the army and character layouts
                # are briefly unreadable: a read-only refusal is retried here.
                char_kw={'include_moves':0} if getattr(self.client,'vision_supported',False) else {}
                if getattr(self.client,'batch_options_supported',False):
                    armies,people,state=await asyncio.gather(
                        self.client.request(context,'armies',require_ok=False),
                        self.client.request(context,'characters',require_ok=False,**char_kw),
                        self.client.request(context,'encounter',require_ok=False))
                else:
                    armies=await self.client.request(context,'armies',require_ok=False)
                    people=await self.client.request(context,'characters',require_ok=False,**char_kw) if armies.get('ok') else armies
                    state=None
                if not (armies.get('ok') and people.get('ok')):
                    raise_if_terminal(people)
                    if armies.get('invoked') or people.get('invoked'):raise RuntimeError('Read-only inventory reported an effect; reconcile')
                    await self.settle(context,.2);continue
                after=armies['armies'];characters=people['characters'];last=(after,characters)
                if state is None:state=await self.client.request(context,'encounter',require_ok=False)
                # A garrison sortie can meet an enemy and open a prebattle/result/loot scroll. Settle it with the
                # same policy as any other move/attack before checking the endpoint (2026-12-17 ds-none-2r-v8:
                # the second sortie opened a prebattle scroll; this loop returned success and left the scroll open,
                # later the map stayed on an unnamed scroll root and the turn failed after 60 s).
                if state and state.get('ok') and (state.get('choices') or state.get('battle_count') or state.get('pending')):
                    encounters.extend(await self.settle_encounter(context,wait_for_map=True))
                    continue
                matched=next((a for a in after if {u['identity'] for u in a['units']}==wanted),None)
                actor=next((c for c in characters if matched and c.get('army_identity')==matched['identity'] and
                            (c['x'],c['y'])==(action['x'],action['y'])),None)
                if actor:
                    if not encounters and census!={u['identity']:u['campaign_soldiers'] for a in after for u in a['units']}:raise RuntimeError('Owned troop census changed during garrison movement; reconcile before further orders')
                    retained=set(action['unit_identities'])-wanted
                    kept=next((a for a in after if a.get('garrison_city_identity')==city['identity']),None)
                    if (set(u['identity'] for u in kept['units']) if kept else set())!=retained:raise RuntimeError('Garrison partition changed; reconcile before further orders')
                    return {**result,'confirmed_units':len(wanted),'destination':{'x':actor['x'],'y':actor['y']},
                            'troop_census_conserved':True,'after_characters':characters,**({'encounters':encounters} if encounters else {})}
                # Nothing moving and the map ready, without the ordered army at the target: the move is over.
                idle=idle+1 if state.get('ok') and state.get('map_ready') and not state.get('movement_queue_count') and not state.get('choices') else 0
                if idle>=GARRISON_IDLE_READS:break
                await self.frame_pace(context)
            if last:
                # A clean no-op: every unit still in the same garrison and the full census
                # unchanged means the stock move made no army and no route. Return it to
                # the model (not repeated) instead of treating it as an uncertain mutation.
                after,_=last;kept=next((a for a in after if a.get('garrison_city_identity')==city['identity']),None)
                if kept and [u['identity'] for u in kept['units']]==action['unit_identities'] and census=={u['identity']:u['campaign_soldiers'] for a in after for u in a['units']}:
                    return {**result,'ok':False,'reason':'Native group movement had no effect: the units are still in the garrison. Not repeated; choose another target or order.',
                        'movement_status':'no-effect','troop_census_conserved':True}
            seen={}
            if last:
                after,characters=last;now={u['identity']:u['campaign_soldiers'] for a in after for u in a['units']}
                seen={'target':[action['x'],action['y']],'wanted_units':len(wanted),'wanted_present':len(wanted&set(now)),
                    'census_before':sum(census.values()),'census_after':sum(now.values()),
                    'armies_with_wanted':[{'units':len(a['units']),'wanted':len(wanted&{u['identity'] for u in a['units']}),
                        'garrison':bool(a.get('garrison_city_identity')),'commander_identity':a.get('commander_identity')} for a in after if wanted&{u['identity'] for u in a['units']}],
                    'characters_near':[{k:c.get(k) for k in ('name','kind','x','y','leading_units','moving','route_points','army_identity')}
                        for c in characters if abs(c['x']-action['x'])<=3 and abs(c['y']-action['y'])<=3],'characters':len(characters),
                    'missing_units':[{k:u.get(k) for k in ('identity','type','category','class','campaign_soldiers','movement_points')}
                        for a in before for u in a['units'] if u['identity'] in wanted and u['identity'] not in now],
                    'characters_before_at_city':[{k:c.get(k) for k in ('identity','name','kind','x','y','leading_units','army_identity')}
                        for c in (self.last_characters or []) if (c.get('x'),c.get('y'))==(city.get('x'),city.get('y'))],
                    'characters_after_named':[c.get('name') for c in characters],
                    'river_tiles_near_target':sorted([x,y] for x,y in self.rivers if abs(x-action['x'])<=2 and abs(y-action['y'])<=2)}
            atomic_json(self.directory/('garrison-move-failure-f'+str(context['faction'])+'-t'+str(context['turn'])+'.json'),
                        {'action':{k:v for k,v in action.items() if k!='quote'},'observed':seen})
            # Seen three times (2026-12-11..14): five units ordered out, four still in the garrison, one unit gone.
            # The move is never repeated; the turn re-reads the game and replans (the game state is authoritative).
            return {**result,'ok':False,'invoked':True,'replan_required':True,'movement_status':'unconfirmed',
                    'reason':'The group move did not arrive as ordered (units still in the garrison or lost); not repeated. Re-read and replan.',
                    'observed':seen}
        if kind=='heir':
            current=(await self.char_read(context))['characters']
            actor=next((c for c in current if c['identity']==action['identity'] and c['named_record_identity']==action['named_record_identity']),None)
            if actor is None or not actor.get('heir_eligible') or actor.get('faction_heir'):
                return {'ok':False,'invoked':False,'reason':'Heir candidate changed; replan'}
            result=await self.client.request(context,'set_heir',character=actor['id'],identity=actor['identity'],
                named_record_identity=actor['named_record_identity'],require_ok=False)
            if result.get('invoked') and not result.get('ok'):raise RuntimeError('Heir change needs reconciliation; no replay')
            if not result.get('ok'):return result
            after=(await self.char_read(context))['characters']
            if not any(c['identity']==actor['identity'] and c.get('faction_heir') for c in after):raise RuntimeError('Native heir change was not observed; no replay')
            return {**result,'new_heir':actor['name']}
        if kind=='demolish':
            from eb_ai.campaign.demolition import execute
            return await execute(self,context,action)
        if kind=='tax':
            cities=await self.static_cities(context)
            city=next((c for c in cities if c['identity']==action['city_identity']),None)
            if city is None:return {'ok':False,'invoked':False,'reason':'Tax settlement ownership changed; replan'}
            if getattr(self.client,'native_tax_supported',False):
                # The stock setter without the panel (bridge set_city_tax_native), as the native AI sets tax.
                result=await self.client.request(context,'set_city_tax_native',city=city['id'],identity=city['identity'],
                    from_level=action['from_level'],level=action['level'],require_ok=False)
                raise_if_terminal(result)
                if not result.get('ok') and result.get('invoked'):raise RuntimeError('Tax effect needs reconciliation; no retry: '+str(result))
                if result.get('ok'):self.taxed.setdefault((context.get('faction'),context.get('turn')),set()).add(action['city_identity'])
                return result
            tax=await self.tax_catalog(context,city)
            option=next((o for o in tax['options'] if o['level']==action['level'] and o['enabled']),None)
            if tax['city_identity']!=action['city_identity'] or tax['current_level']!=action['from_level'] or not option:
                await self.close_tax_panel(context)
                return {'ok':False,'invoked':False,'reason':'Native tax choice/current level changed; replan'}
            result=await self.client.request(context,'set_city_tax',city=city['id'],identity=city['identity'],
                from_level=action['from_level'],level=option['level'],require_ok=False)
            if not result.get('ok') and result.get('invoked'):raise RuntimeError('Tax effect needs reconciliation; no retry: '+str(result))
            if result.get('ok'):self.taxed.setdefault((context.get('faction'),context.get('turn')),set()).add(action['city_identity'])
            await self.close_tax_panel(context)
            return result
        if kind=='ancillary':
            characters=await self.static_characters(context)
            giver=next((c for c in characters if c['identity']==action['from_identity']),None)
            taker=next((c for c in characters if c['identity']==action['to_identity']),None)
            if giver is None or taker is None or giver['identity']==taker['identity']:
                return {'ok':False,'invoked':False,'reason':'Ancillary character identity changed; replan'}
            return await self.client.request(context,'transfer_ancillary',require_ok=False,
                **{'from':giver['id'],'from_identity':giver['identity'],'to':taker['id'],'to_identity':taker['identity'],'ancillary':action['ancillary']})
        if kind=='infrastructure':
            actors=(await self.char_read(context))['characters']
            actor=next((c for c in actors if c['identity']==action['identity']),None)
            if actor is None:return {'ok':False,'invoked':False,'reason':'Infrastructure general identity changed; replan'}
            quote=await self.rpc(context,'infrastructure_options',character=actor['id'])
            if (quote['army_identity'],quote['x'],quote['y'])!=(action['army_identity'],action['x'],action['y']):
                return {'ok':False,'invoked':False,'reason':'Infrastructure army/position changed; replan'}
            option=next((o for o in quote['options'] if o['kind']==action['infrastructure_kind'] and o['cost']==action['cost'] and o['enabled']),None)
            if not option:return {'ok':False,'invoked':False,'reason':'Native infrastructure quote/legality changed; replan'}
            result=await self.client.request(context,'build_infrastructure',character=actor['id'],identity=actor['identity'],
                army_identity=quote['army_identity'],x=quote['x'],y=quote['y'],kind=option['kind'],cost=option['cost'],require_ok=False)
            if not result.get('ok') and result.get('invoked'):raise RuntimeError('Infrastructure effect needs reconciliation; no retry: '+str(result))
            if result.get('ok'):result['structures_after']=await self.rpc(context,'structures')
            return result
        if kind=='end_turn':
            deadline=time.monotonic()+45;first=True;blocked=0
            while time.monotonic()<deadline:
                if first:
                    # The encounter and UI reads share a frame (or one encounter read when roots are inline);
                    # the full settle runs only if something is pending.
                    first=False
                    if prefetched_encounter is not None:
                        encounter=prefetched_encounter;prefetched_encounter=None
                        state=encounter if ('roots' in encounter and 'end_turn_ready' in encounter) else await self.rpc(context,'ui_state')
                    elif getattr(self.client,'encounter_roots_supported',False):
                        encounter=await self.rpc(context,'encounter')
                        state=encounter if ('roots' in encounter and 'end_turn_ready' in encounter) else await self.rpc(context,'ui_state')
                    else:
                        encounter,state=await asyncio.gather(self.rpc(context,'encounter'),self.rpc(context,'ui_state'))
                    raise_if_terminal(encounter)
                    if quiet_encounter(encounter,self.closing_notifications):pass
                    else:
                        await self.settle_encounter(context,preserve_queued_siege=True)
                        state=await self.rpc(context,'ui_state')
                else:
                    await self.settle_encounter(context,preserve_queued_siege=True)
                    state=await self.rpc(context,'ui_state')
                if getattr(self.client,'model_diplomacy_supported',False) and any(root['name']=='diplomacy_scroll' for root in state['roots']):
                    from eb_ai.campaign.diplomacy import negotiate
                    await negotiate(self,context,desired_terms=self.take_forced_terms(context));await self.settle(context,.1);continue
                if any(root['name']=='own_settlement_info_scroll' for root in state['roots']):
                    await self.rpc(context,'close_city_panel')
                    await self.settle(context,.1)
                    continue
                if any(root['name']=='enemy_settlement_info_scroll' for root in state['roots']):
                    await self.close_enemy_panel(context);await self.settle(context,.1)
                    continue
                if state['end_turn_ready']:
                    result=await self.client.request(context,'end_turn',require_ok=False)
                    if result.get('ok') and not result.get('end_turn_blocked',False):
                        if getattr(self.client,'native_ready_supported',False):result['turn_completion']=await self.complete_pending_turn(context)
                        return result
                    if result.get('ok') and result.get('end_turn_blocked'):
                        # The engine's pending-event gate refused End Season and queued nothing. Try again only after
                        # answering something that was pending (2026-12-16: a model faction's family offer, now
                        # rejected by the bridge); a block with nothing to answer is an unknown state.
                        blocked+=1
                        handled=await self.settle_encounter(context,preserve_queued_siege=True)
                        if not handled or blocked>3:
                            raise UnexplainedStop('End Season was blocked by the engine\'s pending-event gate'+(' again' if handled else ' with nothing pending to answer'),
                                {'reply':result.get('reason'),'attempts':blocked,'answered':handled,'ui':await self.rpc(context,'ui_state'),
                                 'encounter':await self.client.request(context,'encounter',require_ok=False)})
                        continue
                    if result.get('invoked'):raise RuntimeError('Turn completion has an uncertain effect')
                await self.settle(context,.25)
            raise RuntimeError('Native turn remains blocked after waiting for movement/encounters: '+json.dumps(state))
        if kind in ('build','repair','recruit','retrain','garrison'):
            cities=await self.static_cities(context) if kind!='garrison' else (await self.rpc(context,'cities'))['cities']
            city=next((c for c in cities if c['identity']==action['city_identity']),None)
            if city is None:return {'ok':False,'invoked':False,'reason':'Settlement ownership changed; replan'}
        if kind in ('build','repair','recruit') and getattr(self.client,'native_city_options_supported',False) and \
                city.get('auto_construction') is False and city.get('auto_recruitment') is False:
            # The engine's own option list and queue call (as the native AI queues): no selection, no panel.
            quote=action['quote']
            if kind in ('build','repair'):
                command='queue_construction_native'
                arguments={'building':quote['type'],'level':quote['level'],'cost':quote['cost'],'operation_raw':quote['operation_raw']}
            else:
                command='queue_recruitment_native'
                arguments={'unit':quote['unit'],'kind':quote['kind'],'cost':quote['cost'],'soldiers':quote['soldiers']}
            result=await self.client.request(context,command,require_ok=False,city=city['id'],identity=city['identity'],**arguments)
            raise_if_terminal(result)
            if not result.get('ok') and result.get('invoked'):raise RuntimeError('Paid mutation needs exact effect reconciliation: '+str(result))
            if not result.get('ok') and not result.get('invoked') and 'quote changed:' in str(result.get('reason') or ''):
                # An earlier same-turn order (e.g. transfer_ancillary changing a governor's training/build bonus)
                # can shift the native cost without invalidating the order; re-read the live native quote and
                # retry once if the exact same unit/building+soldiers is still enabled and fits the treasury.
                refreshed=await self.native_city_options(context)
                own=(refreshed or {}).get(city['identity'])
                pool=(own.get('build') if kind in ('build','repair') else own.get('recruit')) if isinstance(own,dict) else None
                fields=('type','level','operation_raw') if kind in ('build','repair') else ('unit','kind','soldiers')
                match=next((o for o in (pool or []) if o.get('enabled') and all(o.get(f)==quote.get(f) for f in fields)),None)
                balance=self.native_money if self.native_money is not None else result.get('actor_balance',-1)
                if match is not None and match.get('cost')!=quote.get('cost') and isinstance(match.get('cost'),int) and 0<=match['cost']<=balance:
                    retry_args={**arguments,'cost':match['cost']}
                    retry=await self.client.request(context,command,require_ok=False,city=city['id'],identity=city['identity'],**retry_args)
                    raise_if_terminal(retry)
                    if not retry.get('ok') and retry.get('invoked'):raise RuntimeError('Paid mutation needs exact effect reconciliation: '+str(retry))
                    if retry.get('ok'):return {**retry,'quote_refreshed':{'from':quote.get('cost'),'to':match['cost']}}
                    return retry
            return result
        if kind in ('build','repair','recruit','retrain'):
            quote=action['quote'];catalog=await self.paid_catalog(context,city,kind)
            fields=('type','operation_raw','level','cost') if kind in ('build','repair') else ('unit','kind','cost','soldiers')
            if kind=='retrain':fields=('identity','unit','cost','soldiers')
            match=next((o for o in catalog['options'] if o['enabled'] and all(o.get(f)==quote.get(f) for f in fields)),None)
            if match is None:return {'ok':False,'invoked':False,'reason':'Current native quote changed; replan'}
            arguments={'city':city['id'],'option':match['id'],'cost':match['cost']}
            if kind in ('build','repair'):
                arguments.update(building=match['type'],level=match['level']);command='queue_construction'
            else:
                arguments.update(unit=match['unit'],soldiers=match['soldiers']);command='queue_recruitment'
                if kind=='retrain':arguments['identity']=match['identity'];command='queue_retraining'
            result=await self.client.request(context,command,require_ok=False,**arguments)
            if not result.get('ok') and result.get('invoked'):raise RuntimeError('Paid mutation needs exact effect reconciliation: '+str(result))
            return result
        if kind=='move' and getattr(self.client,'batch_options_supported',False):
            char_pkt,armies_pkt=await asyncio.gather(self.char_read(context),self.rpc(context,'armies'),return_exceptions=True)
            if isinstance(char_pkt,BaseException):raise char_pkt
            characters=char_pkt['characters'];move_armies=None if isinstance(armies_pkt,BaseException) else armies_pkt['armies']
        else:
            characters=(await self.char_read(context))['characters'];move_armies=None
        actor=next((c for c in characters if c['identity']==action['identity']),None)
        merged_from=None
        if actor is None:
            # A captain who joined another army this turn is no longer a character of his own: "join, then besiege"
            # (or enter, attack, move) is the merged army's order, under its leader (cheap-natural-x15: 7 of 7
            # 'Character identity changed' refusals were such follow-up orders).
            joined=self.joined_this_turn.get((context.get('faction'),context.get('serial'),action['identity']))
            actor=next((c for c in characters if joined is not None and c['identity']==joined and (c.get('leading_units') or 0)>0),None)
            if actor is None:return {'ok':False,'invoked':False,'reason':'Character identity changed (died, or no longer leads an army); replan'}
            merged_from=action.get('name') or action['identity']
        if kind=='move' and merged_from is None and (actor['x'],actor['y'])!=(action['from_x'],action['from_y']):
            # A second march of a character that already marched this turn continues from where it stopped, as a
            # player orders the next leg (2026-12-15: 3 of 85 marches refused as 'starting position changed').
            key=(context.get('faction'),context.get('serial'),actor['identity'])
            marched=self.marched_this_turn.get(key)
            if marched!=(actor['x'],actor['y']):
                # A character merged into another army this turn: "join, then march" moves the merged army,
                # which marches under its leader (2026-12-15: 5 of 5 remaining 'starting position changed').
                leader=next((c for c in characters if key in self.joined_this_turn and c.get('army_identity')
                             and c.get('army_identity')==actor.get('army_identity') and (c.get('leading_units') or 0)>0),None)
                if leader is None:return {'ok':False,'invoked':False,'reason':'Character starting position changed; replan'}
                merged_from=actor['name'] if 'name' in actor else actor['identity'];actor=leader
        if kind=='garrison' and actor['leading_units']+city['garrison_units']>20:
            return {'ok':False,'invoked':False,'reason':'Current whole-army entry would exceed20 units; replan'}
        if kind=='move' and actor.get('kind')!=3:
            lt=getattr(self,'_last_terrain',None)
            if lt and lt[0]==context.get('faction') and lt[1]==context.get('turn') and lt[2] is not None:
                t_cells,t_w,t_h,t_cache=lt[2],lt[3],lt[4],lt[5]
                tx,ty=int(action['x']),int(action['y'])
                orig=(actor['x'],actor['y'])
                if 0<=tx<t_w and 0<=ty<t_h:
                    if not land_linked(t_cells,t_w,t_h,orig,(tx,ty),t_cache,radius=36) and not any(
                        land_linked(t_cells,t_w,t_h,orig,(tx+dx,ty+dy),t_cache,radius=36)
                        for dy in range(-2,3) for dx in range(-2,3)
                        if (dx or dy) and 0<=tx+dx<t_w and 0<=ty+dy<t_h and t_cells[(ty+dy)*t_w+(tx+dx)] in (0,2)
                    ):
                        return {'ok':False,'invoked':False,
                            'reason':'Charted terrain shows no land path to the destination or any tile within two tiles (water, another landmass, or blocked): use a fleet or another route'}
        if not self.unselected_orders:
            await self.rpc(context,'select_character',character=actor['id'])
            await self.settle(context,.1)
        arguments={'character':actor['id'],'identity':actor['identity']}
        if kind=='move':arguments.update(x=action['x'],y=action['y']);command='move_character'
        elif kind=='garrison':arguments.update(city=city['id'],target_identity=city['identity'],moved=int(self.moved_this_turn(context,actor)));command='garrison_city'
        elif kind in ('attack','besiege'):
            target=action['target'];command='attack_city' if target['kind']=='city' else 'attack_character'
            if kind=='besiege' and target['kind']!='city':raise ValueError('Only a settlement can be besieged')
            arguments.update(target_faction=target['faction'],target=target['id'],target_identity=target['identity'])
        else:raise ValueError('Unsupported offered action kind')
        # The marching army's units, to account for them if its leader is gone afterwards (a captain's army merged
        # into a general's stack at the destination: cheap-natural-20r-v1-x5 turn 106).
        marching=None
        if kind=='move' and actor.get('army_identity'):
            marching=next(({u['identity'] for u in a['units']} for a in (move_armies if move_armies is not None else (await self.rpc(context,'armies'))['armies']) if a['identity']==actor['army_identity']),None)
        result=await self.client.request(context,command,require_ok=False,**arguments)
        if kind=='move' and not result.get('ok') and not result.get('invoked') and not action.get('enter_city') \
                and 'destination is occupied' in str(result.get('reason') or '') \
                and 'no nearby tile has a native path either' not in str(result.get('reason') or '') \
                and max(abs(action['x']-actor['x']),abs(action['y']-actor['y']))>8:
            # Long-distance march targeted the exact tile of a distant settlement/army (>8 tiles, where no
            # contextual order is offered): snap once to the nearest free adjacent tile toward the mover.
            occupied={(c['x'],c['y']) for c in characters}
            adj=[(action['x']+dx,action['y']+dy) for dx in (-1,0,1) for dy in (-1,0,1)
                 if (dx or dy) and (action['x']+dx,action['y']+dy) not in occupied and (action['x']+dx,action['y']+dy) not in self.rivers]
            adj.sort(key=lambda p:(p[0]-actor['x'])**2+(p[1]-actor['y'])**2)
            for sx,sy in adj[:3]:
                snapped=await self.client.request(context,command,require_ok=False,**{**arguments,'x':sx,'y':sy})
                if snapped.get('ok') or snapped.get('invoked'):
                    result={**snapped,'snapped_occupied_target':[action['x'],action['y']],'snapped_to':[sx,sy]}
                    break
        if merged_from is not None:result['moved_merged_army']={'joined':merged_from,'leader':actor.get('name')}
        if not result.get('invoked') and not result.get('ok'):
            # Refused before any engine order (no path, target gone): nothing to wait for (2026-12-14: a refused
            # move still waited 21 frames and an encounter settle).
            return result
        actor_before=(actor['identity'],actor['x'],actor['y'],actor['movement']) if kind in ('move','garrison') else None
        await self.await_transition(context,actor_before=actor_before)
        result['encounters']=await self.settle_encounter(context,wait_for_map=bool(result.get('invoked')),preserve_queued_siege=kind=='besiege')
        if kind in ('attack','besiege') and any('battle_ended_without_result_scroll' in e for e in result['encounters']):
            # Evidence for the open question (docs/campaign-harness-issues.md): what became of the target and
            # whether the city changed hands when an assault ended without a result scroll.
            target=action.get('target') or {}
            seen=(await self.rpc(context,'nearby_targets'))['targets']
            owned=(await self.rpc(context,'cities'))['cities']
            result['vanished_battle_evidence']={'target_after':next((t for t in seen if t.get('identity')==target.get('identity')),None),
                'target_now_owned':any(c.get('identity')==target.get('identity') or c.get('name')==target.get('name') for c in owned)}
        result['after_characters']=(await self.char_read(context))['characters']
        if kind=='move' and result.get('invoked'):
            deadline=time.monotonic()+30
            while True:
                after=next((c for c in result['after_characters'] if c['identity']==actor['identity']),None)
                if after is None:
                    if marching:
                        armies=(await self.rpc(context,'armies'))['armies']
                        holders=[a for a in armies if marching&{u['identity'] for u in a['units']}]
                        if holders and marching<=set().union(*({u['identity'] for u in a['units']} for a in holders)):
                            # Every unit is still the faction's, in another army or a garrison: the stack merged.
                            result.update(movement_status='merged-on-arrival',merged_into=[a['identity'] for a in holders],
                                reached_requested_destination=None,troop_units_accounted=len(marching),
                                reason=str(result.get('reason'))+'; the army joined another own army or garrison on arrival (its leader is gone)')
                            return result
                    raise RuntimeError('Travel actor disappeared; reconcile the issued order before further commands')
                if not after.get('moving',False):break
                if time.monotonic()>=deadline:raise RuntimeError('Travel is still moving at its observation bound; no replay')
                await self.frame_pace(context)
                result['after_characters']=(await self.char_read(context))['characters']
            result['observed_destination']={'x':after['x'],'y':after['y']}
            self.marched_this_turn[(context.get('faction'),context.get('serial'),actor['identity'])]=(after['x'],after['y'])
            result['reached_requested_destination']=(after['x'],after['y'])==(action['x'],action['y'])
            result['remaining_route_points']=after.get('route_points')
            result['movement_points_after']=after['movement']
        return result

