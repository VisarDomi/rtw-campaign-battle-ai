"""A campaign battle fought by two model commanders (docs/campaign-battles.md).

The campaign session has one bridge connection; during a fought battle its
battle messages go to an Arena in spectator mode (both alliances commanded,
the same executor, reports and logs as the battle series) and the orders go
back on the same connection. The attacker's commander gets the objective its
campaign model gave the attack order; the defender's gets its faction's
standing order for that army or settlement. The native battle ends the
battle (rout or withdrawal; campaign-battle sessions run without the native
time limit: the attacking commander judges when its objective is out of reach
and withdraws; a wall-clock bound in the controller is the last resort); the campaign then confirms the result as for autoresolve.
"""
from __future__ import annotations
import asyncio
import json
import math
from pathlib import Path
import time

from eb_ai.battle.arena import Arena
from eb_ai.battle.battle_objective import BattleObjective,AttackProgress
from rome_ai.server import DEPLOYMENT_STAGES
from eb_ai.storage.receipt import atomic_json

PLAN_INTERVAL=8.0
UNCONTROLLED_LIMIT=6 # states (0.5 s each) a unit may stay out of model control before the battle faults
DEFAULT_DEFENCE={'goal':'hold'}
DEFAULT_ATTACK={'goal':'decisive_win'}
FAST_SPEED_LEVEL=3 # native 6x speed during uncontested non-combat travel/withdrawals/square holds
FAST_OPEN_DIST_M=200.0 # ramp 2x -> 6x when opposing fighting units are at least this far apart with no combat
DROP_OPEN_DIST_M=160.0 # drop 6x -> 2x immediately once opposing fighting units close within this distance
FAST_WITHDRAW_DIST_M=90.0 # ramp 2x -> 6x during full-army withdrawal when separation is at least this far
DROP_WITHDRAW_DIST_M=65.0 # drop 6x -> 2x and wake withdrawing commander if enemy closes within this distance
FAST_QUIET_DIST_M=80.0 # ramp 2x -> 6x during dead-quiet town/gate bottlenecks with zero combat/losses for FAST_QUIET_S
DROP_QUIET_DIST_M=65.0 # drop 6x -> 2x immediately if units close within this distance or any combat/loss occurs
FAST_QUIET_S=15.0 # consecutive zero-combat/zero-loss game seconds before ramping a closer non-combat standoff to 6x
FAST_HOLD_S=3.0 # consecutive uncontested battle seconds required before ramping 2x -> 6x
LOADING_PRESS_TIMEOUT_LIMIT=4 # consecutive 10 s press timeouts (~52 s in stage 2) before diagnosing a loading hang
LOADING_PRESS_STALL_SECONDS=60.0 # minimum elapsed battle load time before press timeouts diagnose a hang (heavy town maps take 20-35 s)
LOADING_STAGE_UNCHANGED_PRESS_S=45.0 # minimum time spent unresponsive in the current loading stage


# The native campaign battle time limit, game seconds (result_raw 3: time limit, defender wins), for
# sessions started before 2026-12-14 that still have it; newer ones set NO_CAMPAIGN_BATTLE_TIME_LIMIT.
CAMPAIGN_TIME_LIMIT=2710.0
WITHDRAW_RESEND_S=20.0 # game seconds between repeated withdraw orders for a conceding side


def objective(value:dict|None,default:dict,reason:str,time_limit:float|None=None)->BattleObjective:
    data=dict(value or default)
    return BattleObjective(goal=data['goal'],max_losses_pct=data.get('max_losses_pct'),reason=data.get('reason') or reason,
                           time_limit_s=time_limit)


class ObjectiveArena(Arena):
    """Arena that gives each alliance its side's objective once the engine says who attacks."""
    def __init__(self,generals,attack:BattleObjective,defence:BattleObjective,*args,press=None,speed=1,**kwargs):
        super().__init__(generals,*args,**kwargs)
        self.speed=speed # native battle speed level once deployment ends: 1 = 1x, 2 = 2x, 3 = 6x
        self.attack=attack;self.defence=defence
        # press(action) -> native reply: the loading screen's continue and the deployment HUD's end button.
        self.press=press;self.pressing={};self.pressed=set();self.failed_presses=set();self.stage=None;self.stage_changed_at=time.time();self.last_units=None;self.uncontrolled_states=0
        self.progress={};self.conceded={} # side -> AttackProgress / game time of the last withdraw orders
        self.current_speed=speed;self.fast_since=None;self.quiet_since=None;self.fast_mode=None;self.last_speed_change_t=-1e9
        self.last_total_men=None;self.last_total_building_hp=None
        self.speed_task=None;self.quiet_withdraw_sides=set()

    def _press_until(self,action,limit=90.0):
        """Press a native battle button every 3 s until the bridge reports it invoked (custom_autostart.py did the same)."""
        import asyncio
        if not hasattr(self,'failed_presses'):self.failed_presses=set()
        if self.press is None or action in self.pressed or action in self.failed_presses or action in self.pressing:return
        async def loop():
            began=time.monotonic();timeouts=0;last_error=None
            try:
                await asyncio.sleep(2 if action=='end_deployment' else 0)
                while time.monotonic()-began<limit and action not in self.pressed:
                    # A field battle (battle_type 0) leaves the loading stage straight into combat (stage 5);
                    # there is no deployment HUD button to press. Do not fault a battle that is already running.
                    if action=='end_deployment' and self.stage is not None and self.stage>=5:
                        self.pressed.add(action)
                        self.receipt['end_deployment_auto']=True
                        if self.speed>1:
                            speed=await self.press('battle_speed',level=self.speed)
                            self.receipt['battle_speed']={'level':self.speed,'invoked':speed.get('invoked')}
                        return
                    # The loading screen's continue only matters while the battle waits on it (stage 2),
                    # and conditions_complete_scroll's End Battle only while paused at stage 6.
                    if action=='continue_delay' and self.stage!=2:return
                    if action=='end_battle_prompt' and self.stage!=6:return
                    try:reply=await self.press(action)
                    except TimeoutError:reply={'invoked':False,'timeout':True}
                    except Exception as error:reply={'invoked':False,'error':type(error).__name__+': '+str(error)}
                    if reply.get('timeout'):timeouts+=1
                    if reply.get('error'):last_error=reply['error']
                    self.receipt.setdefault('presses',[]).append({'action':action,'invoked':reply.get('invoked'),
                        'timeout':bool(reply.get('timeout')),**({'error':reply['error']} if reply.get('error') else {}),'at':time.time()})
                    if reply.get('invoked'):
                        self.pressed.add(action)
                        if action=='end_deployment' and self.speed>1:
                            speed=await self.press('battle_speed',level=self.speed)
                            self.receipt['battle_speed']={'level':self.speed,'invoked':speed.get('invoked')}
                        break
                    await asyncio.sleep(3)
                if action=='end_deployment' and action not in self.pressed:self.fault(action+' could not be pressed natively')
                elif action not in self.pressed:
                    # Do not rearm the same press on every incoming status message: a loading screen that
                    # never opens or a native call that keeps timing out must be diagnosed once, not spun.
                    self.failed_presses.add(action)
                    self.receipt.setdefault('press_failures',[]).append({'action':action,'timeouts':timeouts,
                        'error':last_error,'at':time.time()})
            finally:self.pressing.pop(action,None);self.save()
        self.pressing[action]=asyncio.create_task(loop())

    def loading_stalled(self):
        """Evidence when the native game is stuck on the battle loading screen and stops answering presses."""
        started=self.receipt.get('started_at') or time.time()
        elapsed=time.time()-started
        presses=[p for p in (self.receipt.get('presses') or []) if isinstance(p,dict)]
        unchanged=time.time()-getattr(self,'stage_changed_at',started)
        if self.stage==6 and not self.receipt.get('qualified_outcome') and unchanged>=90:
            return {'stage':self.stage,'elapsed_seconds':round(elapsed,1),'stage_unchanged_seconds':round(unchanged,1),
                    'reason':'battle paused at stage 6 (conditions_complete_scroll) with no resolution',
                    'presses':presses[-6:],'press_failures':self.receipt.get('press_failures') or [],
                    'last_engine_status':self.receipt.get('last_engine_status')}
        if self.receipt.get('battle_start') or self.stage is None or self.stage>2:return None
        recent=0
        for entry in reversed(presses):
            if entry.get('timeout'):recent+=1
            else:break
        if recent>=LOADING_PRESS_TIMEOUT_LIMIT and elapsed>=LOADING_PRESS_STALL_SECONDS and unchanged>=LOADING_STAGE_UNCHANGED_PRESS_S:
            return {'stage':self.stage,'elapsed_seconds':round(elapsed,1),'stage_unchanged_seconds':round(unchanged,1),
                    'consecutive_press_timeouts':recent,
                    'presses':presses[-6:],'press_failures':self.receipt.get('press_failures') or [],
                    'last_engine_status':self.receipt.get('last_engine_status')}
        if elapsed>=120 and unchanged>=90:
            return {'stage':self.stage,'elapsed_seconds':round(elapsed,1),'stage_unchanged_seconds':round(unchanged,1),
                    'reason':'no battle loading stage progress','presses':presses[-6:],
                    'press_failures':self.receipt.get('press_failures') or [],
                    'last_engine_status':self.receipt.get('last_engine_status')}
        return None

    def fault(self,reason):
        """A battle fault never ends the campaign. The non-local army goes back to the native battle AI;
        the local faction's army has none (it is the player side), so it withdraws from the field rather
        than stand idle until the time limit (it keeps its men and concedes the battle)."""
        if self.receipt['fault']:return
        from rome_ai.protocol import Control,Orders,Withdraw,dump
        self.receipt.update(phase='failed',fault=reason);self.save()
        human=(self.receipt.get('battle_start') or {}).get('human_alliance')
        for session in self.sessions:
            # Stop planning and execution immediately so a faulted battle never burns extra LLM calls.
            if hasattr(session,'pause'):session.pause()
            session.executor=None
            side=session.start.ai_alliance if getattr(session,'start',None) else None
            try:
                if side is not None and side==human:
                    units=[u['id'] for u in (self.last_units or []) if u.get('alliance')==side and u.get('soldiers',0)>0]
                    if units:session.writer.write(dump(Orders(orders=[Withdraw(unit=i) for i in units])))
                    self.receipt['fault_withdrawn_units']=units
                else:session.writer.write(dump(Control(take=False)))
            except Exception as error:self.receipt.setdefault('fault_cleanup_errors',[]).append(type(error).__name__+': '+str(error))
        self.save()

    def concede(self,side,reason):
        """Last resort (the controller's wall bound): the side's commander stops and every unit that may leave withdraws."""
        if side in self.conceded or side not in self.by_side:return
        session=self.by_side[side]
        session.pause();session.executor=None # no plans and no executor orders: the withdrawal stands
        self.conceded[side]=None
        t=(self.progress.get(side).t if side in self.progress else None)
        self.receipt.setdefault('retreats',[]).append({'side':side,'reason':reason,'battle_time':t,'at':time.time()})
        self.withdraw(side,t);self.save()

    def concede_attacker(self,reason):
        defenders=(self.receipt.get('battle_start') or {}).get('side_defenders') or []
        for side,defending in enumerate(defenders):
            if not defending:self.concede(side,reason)

    def withdraw(self,side,t):
        from rome_ai.protocol import Orders,Withdraw,dump
        units=[u['id'] for u in (self.last_units or []) if u.get('alliance')==side and u.get('soldiers',0)>0
               and u.get('on_field',True) and u.get('action')!='routing' and u.get('raw',{}).get('can_withdraw') is not False]
        if units:self.by_side[side].writer.write(dump(Orders(orders=[Withdraw(unit=i) for i in units])))
        self.conceded[side]=t

    def track_progress(self,msg):
        """Measure each attacking side's progress for its OBJECTIVE STATUS; keep a conceding side withdrawing."""
        units=msg.get('units') or [];t=msg.get('t') or 0.0
        max_plaza_hold=0.0
        for side,progress in self.progress.items():
            own=sum(max(0,u.get('soldiers',0)) for u in units if u.get('alliance')==side)
            enemy=[u for u in units if u.get('alliance')!=side]
            fighting=sum(max(0,u.get('soldiers',0)) for u in enemy if u.get('on_field',True) and u.get('action') not in ('routing','dead'))
            session=self.by_side.get(side)
            buildings=(session.start.buildings or {}).values() if session and session.start else []
            gates=[b.damage for b in buildings if b.kind==4]
            plaza_uncontested=False
            start_map=getattr(getattr(session,'start',None),'map',None)
            plaza=getattr(start_map,'plaza',None) if getattr(start_map,'settlement',False) else None
            if plaza:
                px,py=plaza[0],plaza[1]
                ours_on=any(math.dist((u.get('x',0),u.get('y',0)),(px,py))<40 for u in units
                            if u.get('alliance')==side and u.get('on_field',True) and u.get('soldiers',0)>0 and u.get('action') not in ('routing','dead'))
                theirs_on=any(math.dist((u.get('x',0),u.get('y',0)),(px,py))<60 for u in enemy
                              if u.get('on_field',True) and u.get('soldiers',0)>0 and u.get('action') not in ('routing','dead'))
                plaza_uncontested=ours_on and not theirs_on
            progress.update(t,own,fighting,sum(max(0,u.get('soldiers',0)) for u in enemy),sum(gates) if gates else None,
                            plaza_held_uncontested=plaza_uncontested)
            if progress.plaza_hold_s>max_plaza_hold:max_plaza_hold=progress.plaza_hold_s
        for general in self.generals:
            general.plaza_hold_s=max_plaza_hold
        for side,last in list(self.conceded.items()):
            if last is None or t-last>=WITHDRAW_RESEND_S:self.withdraw(side,t)

    def _side_in_full_withdrawal(self,side,units):
        """True when side has conceded or its active plan orders every alive permitted fighting unit to withdraw."""
        if side in self.conceded:return True
        session=self.by_side.get(side)
        plan=getattr(session,'plan',None) if session else None
        if plan is None or not getattr(plan,'groups',None):return False
        permitted={u['id'] for u in units if u.get('alliance')==side and u.get('on_field',True)
                   and u.get('soldiers',0)>0 and u.get('action') not in ('dead','routing')
                   and u.get('raw',{}).get('can_withdraw') is True}
        if not permitted:return False
        withdrawing=set()
        for group in plan.groups:
            ids=set(group.unit_ids)&permitted
            if not ids:continue
            if group.task!='withdraw':return False
            withdrawing|=ids
        return permitted<=withdrawing

    def _request_speed(self,level,t,reason):
        if self.press is None or (self.speed_task is not None and not self.speed_task.done()):return
        self.last_speed_change_t=t
        async def apply():
            try:reply=await self.press('battle_speed',level=level)
            except Exception as error:reply={'invoked':False,'error':type(error).__name__+': '+str(error)}
            if reply.get('invoked'):
                self.current_speed=level
                self.receipt['dynamic_speed_switches']=self.receipt.get('dynamic_speed_switches',0)+1
                self.receipt['last_dynamic_speed']={'level':level,'battle_time':round(t,1),'reason':reason}
        self.speed_task=asyncio.create_task(apply())

    def _update_dynamic_speed(self,msg):
        """Speed up uncontested non-combat travel/withdrawals/square holds to 6x and drop immediately to 2x on contact.
        Also quiets redundant LLM replans while a side executes an uncontested full-army withdrawal."""
        if self.stage!=5 or 'end_deployment' not in getattr(self,'pressed',set()):return
        units=msg.get('units') or [];t=msg.get('t') or 0.0
        fighting=[u for u in units if u.get('on_field',True) and u.get('soldiers',0)>0 and u.get('action') not in ('dead','routing')]
        active_combat=any(u.get('action') in ('melee','shooting') for u in fighting)
        s0=[u for u in fighting if u.get('alliance')==0];s1=[u for u in fighting if u.get('alliance')==1]
        min_dist=min((math.dist((a.get('x',0),a.get('y',0)),(b.get('x',0),b.get('y',0))) for a in s0 for b in s1),default=float('inf'))
        full_withdraw_by_side={side:(side in self.conceded or self._side_in_full_withdrawal(side,units)) for side in self.by_side}
        playable=None
        for session in self.by_side.values():
            p=getattr(getattr(getattr(session,'start',None),'map',None),'playable',None)
            if p and len(p)>=2:playable=(float(p[0]),float(p[1]));break
        is_settlement=any(bool(getattr(getattr(getattr(s,'start',None),'map',None),'settlement',False))
                          or bool(getattr(getattr(s,'start',None),'buildings',None)) for s in self.by_side.values())
        def _withdraw_noncombat_drop(u):
            # During an uncontested full-army withdrawal (no enemy unit shooting/in melee and
            # >= FAST_WITHDRAW_DIST_M separation):
            # - in settlement battles, passive wall towers shoot withdrawing units at 120-220 m
            #   even when all defenders are idle (v29 f4-t64-3 thrashed 61x);
            # - in open-field battles, ignore map-edge exit decrements (>=220 m or <=100 m from border).
            # Any pursuing unit shooting/engaging still sets active_combat=True or closes < DROP_WITHDRAW_DIST_M.
            side=u.get('alliance')
            if not full_withdraw_by_side.get(side) or active_combat or min_dist<FAST_WITHDRAW_DIST_M:return False
            if is_settlement or min_dist>=220.0:return True
            if playable is not None:
                return abs(float(u.get('x',0)))>=playable[0]-100.0 or abs(float(u.get('y',0)))>=playable[1]-100.0
            return False
        prev_unit_men=getattr(self,'last_fighting_unit_men',None)
        cur_unit_men={u.get('id'):(u.get('alliance'),max(0,u.get('soldiers',0)),_withdraw_noncombat_drop(u)) for u in fighting if u.get('id') is not None}
        side_dropped={0:False,1:False}
        if prev_unit_men is not None:
            for uid,(side,men,ignored_drop) in cur_unit_men.items():
                if side in side_dropped and uid in prev_unit_men and men<prev_unit_men[uid] and not ignored_drop:
                    side_dropped[side]=True
            for uid,prev_men in prev_unit_men.items():
                if uid not in cur_unit_men and prev_men>0:
                    prev_side=getattr(self,'last_fighting_unit_side',{}).get(uid)
                    prev_exit=getattr(self,'last_fighting_unit_exit',{}).get(uid,False)
                    if prev_side in side_dropped and not prev_exit and not (full_withdraw_by_side.get(prev_side) and not active_combat and (is_settlement and min_dist>=FAST_WITHDRAW_DIST_M or min_dist>=220.0)):
                        side_dropped[prev_side]=True
        self.last_fighting_unit_men={uid:men for uid,(_,men,_) in cur_unit_men.items()}
        self.last_fighting_unit_side={uid:side for uid,(side,_,_) in cur_unit_men.items()}
        self.last_fighting_unit_exit={uid:ex for uid,(_,_,ex) in cur_unit_men.items()}
        men_dropped=side_dropped[0] or side_dropped[1]
        total_hp=None
        for session in self.by_side.values():
            bldgs=getattr(getattr(session,'start',None),'buildings',None)
            if bldgs:
                total_hp=sum(max(0,b.damage) for b in bldgs.values())
                break
        bldg_dropped=total_hp is not None and self.last_total_building_hp is not None and total_hp<self.last_total_building_hp
        if total_hp is not None:self.last_total_building_hp=total_hp
        # Quiet redundant LLM replans during an uncontested full-army withdrawal:
        # 1) the withdrawing side itself (ignoring map-edge exit decrements and routing stragglers — v26 f12-t54-6 thrashed 22x);
        # 2) an opposing 'hold'/'preserve_army' defender who should not chase withdrawing units across the map.
        quiet_set=getattr(self,'quiet_withdraw_sides',None)
        if quiet_set is None:quiet_set=self.quiet_withdraw_sides=set()
        any_withdraw=any(full_withdraw_by_side.values())
        for side,session in self.by_side.items():
            if side in self.conceded:continue
            full_w=full_withdraw_by_side.get(side,False)
            opp_full_w=any(full_withdraw_by_side.get(other,False) for other in full_withdraw_by_side if other!=side)
            gen=getattr(session,'general',None)
            goal=getattr(getattr(gen,'objective',None),'goal',None)
            hold_waiting=opp_full_w and goal in ('hold','preserve_army') and not active_combat and not men_dropped
            side_combat=any(u.get('alliance')==side and u.get('action') in ('melee','shooting') for u in fighting)
            should_quiet=(full_w and not side_combat and not side_dropped[side] and min_dist>=FAST_WITHDRAW_DIST_M) or (hold_waiting and min_dist>=FAST_WITHDRAW_DIST_M)
            should_wake=(not full_w and not hold_waiting) or side_combat or side_dropped[side] or min_dist<DROP_WITHDRAW_DIST_M
            if should_quiet:
                if side not in quiet_set:
                    session.pause();quiet_set.add(side)
                    self.receipt['quiet_withdraw_pauses']=self.receipt.get('quiet_withdraw_pauses',0)+1
            elif side in quiet_set and should_wake:
                quiet_set.discard(side);session.resume()
        if self.press is None or self.speed!=2 or self.speed>=FAST_SPEED_LEVEL:return
        no_combat=not active_combat and not men_dropped and not bldg_dropped
        fast_dist=FAST_WITHDRAW_DIST_M if any_withdraw else FAST_OPEN_DIST_M
        drop_dist=DROP_WITHDRAW_DIST_M if any_withdraw else DROP_OPEN_DIST_M
        cur=getattr(self,'current_speed',self.speed)
        mode=getattr(self,'fast_mode',None)
        if cur>self.speed:
            self.fast_since=None
            eff_drop=DROP_QUIET_DIST_M if mode=='quiet' else drop_dist
            if not no_combat or min_dist<eff_drop:
                self.quiet_since=None;self.fast_mode=None
                self._request_speed(self.speed,t,'contact')
        else:
            if no_combat and min_dist>=fast_dist:
                if self.fast_since is None or t<self.fast_since:self.fast_since=t
                if t-self.fast_since>=FAST_HOLD_S and t-getattr(self,'last_speed_change_t',-1e9)>=FAST_HOLD_S:
                    self.fast_mode='withdraw' if any_withdraw else 'uncontested'
                    self._request_speed(FAST_SPEED_LEVEL,t,self.fast_mode)
            else:
                self.fast_since=None
            if no_combat and min_dist>=FAST_QUIET_DIST_M:
                q=getattr(self,'quiet_since',None)
                if q is None or t<q:self.quiet_since=t
                elif t-self.quiet_since>=FAST_QUIET_S and t-getattr(self,'last_speed_change_t',-1e9)>=FAST_HOLD_S and getattr(self,'current_speed',self.speed)==self.speed:
                    self.fast_mode='quiet'
                    self._request_speed(FAST_SPEED_LEVEL,t,'quiet')
            else:
                self.quiet_since=None

    async def message(self,msg):
        try:await self._message(msg)
        except Exception as error:self.fault(type(error).__name__+': '+str(error))

    def pick_elites(self,units):
        """bleed_elites from a campaign order names no units: take the enemy's three costliest units on the field."""
        from rome_ai import units_db
        db=units_db.database()
        def cost(u):
            try:return int(str(db.get(u.get('name',''),{}).get('stat_cost','')).split(',')[1])
            except (IndexError,ValueError):return 0
        for side,general in enumerate(self.generals):
            o=general.objective
            if o is None or o.goal!='bleed_elites' or o.targets:continue
            enemy=[u for u in units if u.get('alliance')!=side and u.get('soldiers',0)>0]
            ranked=sorted(enemy,key=lambda u:(cost(u),u.get('soldiers',0)),reverse=True)[:3]
            general.objective=o.model_copy(update={'targets':[u['id'] for u in ranked]})
            self.receipt.setdefault('elite_targets',{})[str(side)]=[{'id':u['id'],'name':u.get('name'),'cost':cost(u)} for u in ranked]

    async def _message(self,msg):
        if msg.get('type')=='state':
            if self.last_units is None and msg.get('units'):self.pick_elites(msg['units'])
            self.last_units=msg.get('units')
            # The engine can hand units back to its own control for a moment (an allied army in a
            # campaign battle went back at the end of deployment); the bridge retakes them every tick.
            # Only control lost for UNCONTROLLED_LIMIT states in a row is a lost battle authority.
            own=[u for u in msg.get('units',[]) if u.get('alliance') in self.by_side and u.get('soldiers',0)>0]
            lost=any(not u.get('raw',{}).get('model_controlled',u.get('raw',{}).get('controller')==2) for u in own)
            self.uncontrolled_states=self.uncontrolled_states+1 if lost else 0
            if self.had_control:self.held_control=True
            if lost and getattr(self,'held_control',False):
                if self.uncontrolled_states<UNCONTROLLED_LIMIT:
                    self.receipt['transient_control_gaps']=self.receipt.get('transient_control_gaps',0)+1
                    self.had_control=False
                else:self.had_control=True # persistent: the base arena faults on this state
        if msg.get('type')=='battle_status':
            if msg.get('stage')!=getattr(self,'stage',None):self.stage_changed_at=time.time()
            self.stage=msg.get('stage')
            if self.stage==2:self._press_until('continue_delay')
            elif self.stage==6 and not self.receipt.get('qualified_outcome'):self._press_until('end_battle_prompt')
        if msg.get('type')=='battle_start':
            self._press_until('end_deployment')
            defenders=msg.get('side_defenders') or [0,1]
            self.progress={};self.conceded={}
            self.current_speed=self.speed;self.fast_since=None;self.last_speed_change_t=-1e9
            self.last_total_men=None;self.last_total_building_hp=None;self.quiet_withdraw_sides=set()
            for side,general in enumerate(self.generals):
                general.objective=self.defence if defenders[side] else self.attack
                general.attack_progress=None if defenders[side] else AttackProgress(self.attack)
                general.plaza_hold_s=0.0
                if general.attack_progress:self.progress[side]=general.attack_progress
            self.receipt['objectives']={str(side):(self.defence if defenders[side] else self.attack).model_dump()
                                        for side in range(len(self.generals))}
        await super().message(msg)
        if msg.get('type')=='state' and getattr(self,'progress',None) and self.started and msg.get('stage') not in DEPLOYMENT_STAGES and not self.receipt['fault']:
            self.track_progress(msg)
            self._update_dynamic_speed(msg)
        if msg.get('type')=='resume':
            for side in set(getattr(self,'conceded',{}))|set(getattr(self,'quiet_withdraw_sides',set())):
                session=self.by_side.get(side)
                if session:
                    session.pause()
                    if side in self.conceded:session.executor=None


class CampaignBattle:
    def __init__(self,client,directory:Path,*,attack:dict|None,defence:dict|None,model:str,effort:str,game_data:str,press=None,speed=1,time_limit=None):
        import os
        from rome_ai import server as upstream
        from eb_ai.battle.codex_general import CodexGeneral
        os.environ.setdefault('ROME_DATA',game_data)
        from rome_ai import units_db
        # units_db read ROME_DATA at import; point it at this session's model data (as the commander's --game-data).
        if units_db.GAME_DATA!=Path(game_data):units_db.GAME_DATA=Path(game_data);units_db.database.cache_clear()
        self.client=client;self.directory=Path(directory);self.directory.mkdir(parents=True,exist_ok=False)
        upstream.LOG_DIR=self.directory
        generals=[CodexGeneral(model,effort,directory=self.directory/('side-'+str(side))/'commander') for side in (0,1)]
        self.wire=(self.directory/'wire.jsonl').open('a')
        self.arena=ObjectiveArena(generals,objective(attack,DEFAULT_ATTACK,'the attack order of this turn',time_limit),
            objective(defence,DEFAULT_DEFENCE,'your standing order',time_limit),PLAN_INTERVAL,client.writer,self.wire,self.directory,
            None,None,spectator=True,press=press,speed=speed)
        self.started_at=time.time()

    async def attach(self):
        """Route battle messages here, starting with the bridge's hello (capabilities, spectator authority)."""
        await self.arena.message(self.client.hello)
        self.client.battle_listener=self.arena.message

    def finished(self)->bool:
        return self.arena.receipt.get('phase') in ('finished','ended','failed')

    async def detach(self):
        self.client.battle_listener=None
        import asyncio
        tasks=list(self.arena.pressing.values())
        if getattr(self.arena,'speed_task',None) is not None:tasks.append(self.arena.speed_task)
        for task in tasks:task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)
        await self.arena.stop_sessions()
        self.arena.watch.close();self.wire.close()
        receipt=dict(self.arena.receipt);receipt['seconds']=round(time.time()-self.started_at,1)
        atomic_json(self.directory/'campaign-battle.json',receipt)
        return receipt
