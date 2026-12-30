"""The battle objective: what the campaign wants from this battle.

The campaign model picks the objective (later; for now the test runner sets
it per side). The battle commander gets it in its instructions and, with
every report, an OBJECTIVE STATUS computed from the native state: the
progress the harness can measure, so the model does not have to work it out.
After the battle, evaluate() grades the side against the same objective.

Core objectives (the battle model matrix): decisive_win, kill_general,
harass_withdraw. The others are defined and graded, not yet tuned.
"""
from __future__ import annotations
import math
from typing import Literal

from pydantic import BaseModel,Field

Goal=Literal['decisive_win','kill_general','harass_withdraw','bleed_elites','hold','preserve_army']

BRIEF={
    'decisive_win':'Win the battle decisively: break or drive off the enemy army while keeping your own losses low.',
    'kill_general':'Kill the enemy general (destroy his bodyguard) or pressure him until the defender breaks their line to '
                   'protect him. Killing him causes mass routing; even threatening him forces a tactical dilemma — exploit '
                   'either the exposed general or the gap opened when they pull units off the line to save him.',
    'harass_withdraw':'Harass: hurt the enemy with your missile and fast units without being caught, then withdraw the army '
                      'from the field in good order. Do not fight a pitched melee.',
    'bleed_elites':'Destroy the enemy elite units listed as targets, even at a cost. Winning the battle is secondary.',
    'hold':'Hold your ground: do not let the enemy break your army or take your position; do not chase.',
    'preserve_army':'Preserve your army: avoid heavy losses; withdraw rather than be destroyed.',
}

# How to reach each objective with the orders that exist (the harness's
# tools); the screening showed models otherwise improvise with plain moves.
PLAYBOOK={
    'decisive_win':'Pin the enemy front with your infantry, then strike a flank or the rear with cavalry (task=attack, '
                   'attack_from=left/right/rear); keep a reserve with a reflex to counter-charge; finish routing units.',
    'kill_general':'Pin the enemy front with infantry so they cannot freely shift reserves, while threatening and hunting '
                   'the general with fast cavalry (task=attack, target_unit=<his id from OBJECTIVE STATUS>, attack_from=rear or '
                   'flank, run=true, on_target_lost=halt) and missile pressure. Force the defender to choose between risking the '
                   'general (causing mass rout) or breaking their main line to defend him — strike whichever side they leave '
                   'exposed, and run him down if he routs.',
    'harass_withdraw':'Missile and fast units: keep_range_m 60-90, fire_at_will=true, skirmish=true, no melee and no attack '
                      'orders for infantry. Plan the exit from the start: a reflex out_of_ammo -> order withdraw for each '
                      'missile group, and when enough damage is done give the whole army task=withdraw (only units the '
                      'report permits to withdraw). fall_back is not leaving the field.',
    'bleed_elites':'Concentrate on the target units: several groups with task=attack and target_unit on each target, from '
                   'the flank or rear; ignore other enemies unless they block you.',
    'hold':'Stay in a strong line (engage_within_m for local counter-attacks, reflexes for flank threats); do not chase.',
    'preserve_army':'Avoid melee you cannot win; keep_range_m for missile units; give task=withdraw before units break.',
}


class BattleObjective(BaseModel):
    goal:Goal
    targets:list[int]|None=Field(default=None,description='Enemy unit ids the objective is about (bleed_elites); default: the harness picks')
    max_losses_pct:float|None=Field(default=None,description='Losses the campaign accepts, percent of starting men')
    reason:str=Field(default='',description="The campaign's reason, in one sentence")
    time_limit_s:float|None=Field(default=None,description='Native battle time limit in game seconds (campaign battles); at the limit the defender wins')


# Campaign battles run without the native time limit (docs/campaign-battles.md).
# Whether the attack can still reach its objective is the attacking commander's
# judgement (the user, 2026-12-14: a fixed no-damage timer is a poor filter);
# the harness only measures progress and shows it with every report.
PROGRESS_SHARE=0.01 # enemy fighting men lost (share of their start) that counts as damage dealt


class AttackProgress:
    """Measures one attacking side: when it last hurt the enemy (fighting men or gate hit points
    going down) and its losses against the campaign's budget. lines() puts that and the duty to
    judge reachability into the OBJECTIVE STATUS; nothing here orders a retreat."""
    def __init__(self,objective:BattleObjective):
        self.budget=objective.max_losses_pct
        self.enemy_start=None;self.own_start=None;self.enemy=None;self.gates=None;self.gates_start=None
        self.last_damage_t=None;self.damaged=False;self.own_loss=0.0;self.enemy_loss=0.0;self.t=0.0
        self.plaza_hold_since=None;self.plaza_hold_s=0.0

    def update(self,t:float,own_men:int,enemy_fighting:int,enemy_men:int,gate_hp:int|None,*,plaza_held_uncontested:bool=False):
        if self.enemy_start is None:
            self.enemy_start=max(1,enemy_men);self.own_start=max(1,own_men);self.last_damage_t=t
            self.enemy=enemy_fighting;self.gates=self.gates_start=gate_hp
        self.t=t
        if enemy_fighting<=self.enemy-max(1,PROGRESS_SHARE*self.enemy_start) or (gate_hp is not None and self.gates is not None and gate_hp<self.gates):
            self.last_damage_t=t;self.damaged=True;self.enemy=enemy_fighting;self.gates=gate_hp
        elif enemy_fighting>self.enemy:self.enemy=enemy_fighting # rallied men count again
        if plaza_held_uncontested:
            if self.plaza_hold_since is None or t<self.plaza_hold_since:self.plaza_hold_since=t
            self.plaza_hold_s=max(0.0,t-self.plaza_hold_since)
        else:
            self.plaza_hold_since=None;self.plaza_hold_s=0.0
        self.own_loss=100*(1-own_men/self.own_start);self.enemy_loss=100*(1-enemy_men/self.enemy_start)

    def lines(self)->list[str]:
        if self.enemy_start is None:return []
        quiet=self.t-self.last_damage_t
        text=('  Progress: '+('no damage dealt yet' if not self.damaged else f'last damage dealt {quiet:.0f} s ago')
              +' (no time limit; withdraw the whole army if objective is unreachable)')
        if self.gates_start:text+=f'; gates {self.gates}/{self.gates_start} hp'
        if self.budget is not None and self.own_loss>self.budget:
            text+=f'; your losses {self.own_loss:.0f}% are over the {self.budget:.0f}% your campaign accepted'
        return [text+'.']


def instructions(objective:BattleObjective|None)->str:
    if objective is None:return ''
    text='\n\nBATTLE OBJECTIVE (from your campaign): '+BRIEF[objective.goal]+' How: '+PLAYBOOK[objective.goal]
    if objective.max_losses_pct is not None:text+=f' Accept at most about {objective.max_losses_pct:.0f}% losses.'
    if objective.reason:text+=' Why: '+objective.reason
    text+=(' Every report shows an OBJECTIVE STATUS with the progress the harness measured; every order should serve this objective. '
           'When there is no time limit, the battle lasts until one army breaks or withdraws: judge in every answer whether your '
           'objective can still be reached from this state (your forces and equipment against theirs and their position; '
           'walls and gates of any kind fall only to siege equipment - rams, ladders, siege towers - worked by infantry; '
           'elephants are for fighting units, not gates). If it cannot, withdraw the whole army (task=withdraw for every unit) and say why; '
           'a hopeless attack only adds losses. You are graded on this objective, not only on who wins.\n')
    return text


def _alive(unit):
    return unit.on_field and unit.soldiers>0 and unit.action not in ('dead','routing')


def _men(units):
    return sum(max(0,u.soldiers) for u in units)


def status(objective:BattleObjective|None,start_units:dict,state,alliance:int,start=None,progress:AttackProgress|None=None,*,plaza_hold_s:float=0.0)->str:
    """One OBJECTIVE STATUS block for the report. start_units maps id -> starting men."""
    if objective is None:return ''
    mine=[u for u in state.units if u.alliance==alliance];theirs=[u for u in state.units if u.alliance!=alliance]
    def losses(units,side):
        start=sum(n for uid,(n,a) in start_units.items() if (a==alliance)==side)
        return 100*(1-_men(units)/start) if start else 0.0
    own,enemy=losses(mine,True),losses(theirs,False)
    lines=[f'OBJECTIVE STATUS ({objective.goal}): your losses {own:.0f}%'+
           (f' of {objective.max_losses_pct:.0f}% accepted' if objective.max_losses_pct is not None else '')+
           f'; enemy losses {enemy:.0f}%; your units fighting {sum(map(_alive,mine))}/{len(mine)}, '
           f'enemy {sum(map(_alive,theirs))}/{len(theirs)}']
    contact=any(u.action=='melee' for u in mine)
    attacking=start is not None and getattr(start,'player_is_attacker',None) is False
    defending=start is not None and getattr(start,'player_is_attacker',None) is True
    settlement=bool(getattr(getattr(start,'map',None),'settlement',False))
    plaza=getattr(getattr(start,'map',None),'plaza',None) if settlement else None
    hold_s=max(plaza_hold_s,getattr(progress,'plaza_hold_s',0.0) if progress is not None else 0.0)
    if objective.time_limit_s:
        left=objective.time_limit_s-state.t
        lines.append(f'  time limit: {max(0,left):.0f} s of game time left; when it runs out the defender wins'+
                     (' - you attack, so you must win before then' if attacking else ' - you defend, so holding out is enough'))
    if progress is not None:lines.extend(progress.lines())
    own_alive=[u for u in mine if _alive(u)]
    standing=[u for u in theirs if _alive(u)]
    if attacking and settlement:
        tg=getattr(start,'town_graph',None)
        tg_names={n.building:n.id for n in tg.nodes.values() if getattr(n,'building',None) is not None and getattr(n,'level','ground')=='ground'} if tg is not None and hasattr(tg,'nodes') else {}
        def _blabel(b):return tg_names.get(b.id,b.label)
        buildings=list((getattr(start,'buildings',None) or {}).values())
        all_gates=[b for b in buildings if b.kind==4 and b.x is not None and b.y is not None]
        wall_ring=all_gates+[b for b in buildings if b.kind in (2,3) and b.x is not None and b.y is not None]
        open_entries=[b for b in all_gates if b.damage<=0 or b.open==1 or b.owner==alliance]+[
            b for b in buildings if b.kind==2 and b.damage<=0 and b.x is not None and b.y is not None]
        intact_gates=[b for b in all_gates if b.damage>0 and b.open!=1 and b.owner!=alliance]
        inside_units=[]
        if plaza and wall_ring and own_alive:
            px_w,py_w=plaza[0],plaza[1]
            inner_r=min(math.dist((px_w,py_w),(b.x,b.y)) for b in wall_ring)-20.0
            if inner_r>0:
                inside_units=[u for u in own_alive if math.dist((u.x,u.y),(px_w,py_w))<inner_r]
        if open_entries and own_alive:
            cx,cy=sum(u.x for u in own_alive)/len(own_alive),sum(u.y for u in own_alive)/len(own_alive)
            near_open=sorted(open_entries,key=lambda b:math.dist((cx,cy),(b.x,b.y)))[:3]
            desc=', '.join(f'{_blabel(b)} at ({b.x:.0f},{b.y:.0f}) '+('BROKEN' if b.damage<=0 else 'OPEN')+f' ({math.dist((cx,cy),(b.x,b.y)):.0f} m)' for b in near_open)
            sq=f' toward town square ({plaza[0]:.0f},{plaza[1]:.0f})' if plaza else ''
            lines.append('  OPEN ENTRY INTO TOWN: '+desc+'. Walls are already breached/open: march units through the breach'+sq+'; do NOT withdraw for lack of siege equipment.')
        elif intact_gates and inside_units:
            # Units that climbed ladders/towers are ALREADY inside the walls while all gates remain closed:
            # never emit "no way in: withdraw", and warn that RTW Withdraw cannot pathfind out through closed gates
            # (v30 f5-t71-2: 7 units inside at 88-107 m from plaza froze permanently on task=withdraw).
            icx=sum(u.x for u in inside_units)/len(inside_units);icy=sum(u.y for u in inside_units)/len(inside_units)
            near_gate=min(intact_gates,key=lambda b:math.dist((icx,icy),(b.x,b.y)))
            stuck_set=getattr(state,'stuck',None) or set()
            stuck_inside=[u for u in inside_units if u.id in stuck_set]
            ulabel=', '.join(f'#{u.id}' for u in (stuck_inside or inside_units)[:6])
            glabel=f'{_blabel(near_gate)} at ({near_gate.x:.0f},{near_gate.y:.0f})'
            sq=f'({plaza[0]:.0f},{plaza[1]:.0f})' if plaza else 'the town square'
            if stuck_inside:
                lines.append(f'  TRAPPED INSIDE CLOSED WALLS: your units {ulabel} are stuck INSIDE the town while all gates remain closed — '
                             f'Withdraw CANNOT exit through closed enemy gates! Either fight toward town square {sq}, or move an inside unit '
                             f'onto gatehouse {glabel} to capture and open it before withdrawing.')
            else:
                lines.append(f'  UNITS INSIDE WALLS: {ulabel} are ALREADY inside the town perimeter (gates remain closed behind them; '
                             f'do NOT order Withdraw while trapped inside closed walls). Fight toward town square {sq}, or move onto gatehouse '
                             f'{glabel} from inside to capture and open it.')
        elif intact_gates and own_alive and not contact and state.t>=150:
            cx,cy=sum(u.x for u in own_alive)/len(own_alive),sum(u.y for u in own_alive)/len(own_alive)
            near=sorted(intact_gates,key=lambda b:math.dist((cx,cy),(b.x,b.y)))[:3]
            lines.append('  the defenders are behind walls and none of your units is in melee: an attack order on a unit inside '
                         'cannot reach it. The way in is siege equipment worked by infantry: a ram at a gate (task attack_building, '
                         'target_building one of '+
                         ', '.join(f'{_blabel(b)} ({math.dist((cx,cy),(b.x,b.y)):.0f} m, {b.damage}/{b.max_hp} hp'+(', open' if b.open==1 else '')+')' for b in near)+
                         '), or ladders and towers against the walls; then send the army through. Without siege equipment '
                         'there is no way in: withdraw. Keep elephants on enemy units, away from gates and walls.')
    if plaza and own_alive:
        px,py=plaza[0],plaza[1]
        ours_on=[u for u in own_alive if math.dist((u.x,u.y),(px,py))<40]
        theirs_on=[u for u in standing if math.dist((u.x,u.y),(px,py))<60]
        enemy_start_men=sum(n for uid,(n,a) in start_units.items() if a!=alliance)
        if attacking:
            if ours_on and not theirs_on:
                lines.append(f'  town square ({px:.0f},{py:.0f}) CAPTURE HOLD (~{hold_s:.0f}/180 s) by '
                             +', '.join(f'#{u.id}' for u in ours_on[:3])+': keep a unit on it uncontested to win automatically.')
            elif not theirs_on and (state.t>=120 or (enemy_start_men and _men(standing)<=0.40*enemy_start_men)):
                foot=[u for u in own_alive if u.category in ('infantry','missile')]
                pick=min(foot or own_alive,key=lambda u:math.dist((u.x,u.y),(px,py)))
                lines.append(f'  town square ({px:.0f},{py:.0f}) is FREE: holding it uncontested for 180 s wins the battle automatically without chasing kiting riders; '
                             f'nearest unit #{pick.id} ({math.dist((pick.x,pick.y),(px,py)):.0f} m away) can move to ({px:.0f},{py:.0f}) and hold.')
        elif defending and theirs_on and not ours_on:
            timer=f' (~{hold_s:.0f}/180 s)' if hold_s>0 else ''
            lines.append(f'  URGENT: enemy holds town square ({px:.0f},{py:.0f}){timer} — contest ({px:.0f},{py:.0f}) NOW or lose automatically; evading outside loses on the capture timer.')
    if objective.goal=='decisive_win' and not contact and state.t>=120:
        lines.append(f'  no contact after {state.t:.0f} s: a decisive win needs you to close and engage now; standing '
                     'off only lets the enemy shoot and choose the moment. Commit your plan in this answer, not the next.')
    if attacking and not settlement and not contact and own_alive and standing and progress is not None:
        quiet=progress.t-(progress.last_damage_t if progress.last_damage_t is not None else 0.0)
        def _mounted(u):
            nm=str(getattr(u,'name','') or '').lower()
            return getattr(u,'category',None)=='cavalry' or 'cavalry' in nm or 'chariot' in nm or 'horse' in nm
        own_has_fast=any(_mounted(u) for u in own_alive)
        own_has_ammo=any(getattr(u,'ammo',None) is not None and u.ammo>0.0 for u in own_alive)
        all_enemy_mounted=all(_mounted(e) for e in standing)
        if quiet>=240.0 and not own_has_fast and not own_has_ammo and all_enemy_mounted:
            lines.append(f'  UNREACHABLE CHASE: your remaining foot units have no cavalry and no missile ammo left, '
                         f'while every remaining enemy is mounted on an open field with no enemy damage dealt for {quiet:.0f} s. '
                         'Foot infantry cannot catch mounted riders — withdraw your army now (task=withdraw) instead of chasing across the map.')
    if objective.goal=='kill_general':
        generals=[u for u in theirs if u.category=='general']
        if not generals:lines.append('  enemy general: not on the field (killed, fled or withdrawn)')
        cavalry=[u for u in mine if _alive(u) and u.category in ('cavalry','general')]
        for g in generals:
            near=min(cavalry,key=lambda c:math.dist((c.x,c.y),(g.x,g.y)),default=None)
            lines.append(f'  enemy general #{g.id}: {g.soldiers}/{g.max_soldiers} men, {g.action}, at ({g.x:.0f},{g.y:.0f})'+
                         (f'; your nearest cavalry #{near.id} is {math.dist((near.x,near.y),(g.x,g.y)):.0f} m away' if near else ''))
            if g.action=='routing':
                lines.append(f'  he is ROUTING: keep every fast unit near him on target_unit={g.id} (the executor runs '
                             'down a routing general) - a general who escapes off the map survives the battle')
    elif objective.goal=='bleed_elites':
        for uid in objective.targets or []:
            target=next((u for u in theirs if u.id==uid),None)
            lines.append(f'  target #{uid}: '+(f'{target.soldiers}/{target.max_soldiers} men, {target.action}' if target else 'gone from the field'))
    elif objective.goal=='harass_withdraw':
        shooters=[u for u in mine if u.ammo is not None and _alive(u)]
        if shooters:lines.append('  missile ammunition left: '+', '.join(f'#{u.id} {100*u.ammo:.0f}%' for u in shooters))
        engaged=[u.id for u in mine if u.action=='melee']
        if engaged:lines.append('  in melee (avoid): '+', '.join(f'#{i}' for i in engaged))
        off=[u.id for u in mine if not u.on_field]
        if off:lines.append(f'  withdrawn so far: {len(off)} units')
    dry=[u for u in own_alive if u.ammo is not None and u.ammo<=0.0 and u.action!='melee']
    if dry:
        lines.append('  out of ammo (task=attack charges in melee automatically — charge flanks or hold ground/square): '
                     +', '.join(f'#{u.id} {u.category}' for u in dry[:6]))
    stuck_ids=getattr(state,'stuck',None) or ()
    stuck_own=[u for u in own_alive if u.id in stuck_ids]
    if stuck_own:
        tg=getattr(start,'town_graph',None)
        bldgs=getattr(start,'buildings',None)
        parts=[]
        for u in stuck_own[:6]:
            item=f'#{u.id} at ({u.x:.0f},{u.y:.0f})'
            if tg is not None and getattr(tg,'nodes',None):
                from rome_ai import town_graph as _tg
                nid=_tg.nearest_node(tg,u.x,u.y,max_m=80.0,ground=True)
                if nid and nid in tg.nodes:
                    nd=tg.nodes[nid]
                    item+=f' -> node {nid} ({math.hypot(nd.x-u.x,nd.y-u.y):.0f}m)'
                    if 'P' in tg.nodes and nid!='P':
                        routes=_tg.two_routes(tg,bldgs,nid,'P')
                        if routes:item+=f', route to P: {routes[0][0]}'
            parts.append(item)
        lines.append('  STUCK units (reroute via listed street node/path or fresh waypoint): '+', '.join(parts))
    # Pure-geometry tactical glance alerts: offload coordinate scanning from the model.
    free_fast=[u for u in own_alive if u.category in ('cavalry','general') and u.action!='melee']
    if contact and standing:
        idle_reserves=[]
        for u in own_alive:
            if u.action!='idle' or u.category not in ('infantry','cavalry','general') or getattr(u,'game_ai',False):continue
            if plaza and math.dist((u.x,u.y),(plaza[0],plaza[1]))<40:continue
            near_e=min(standing,key=lambda e:math.dist((u.x,u.y),(e.x,e.y)))
            d=math.dist((u.x,u.y),(near_e.x,near_e.y))
            if d>80:idle_reserves.append((d,u,near_e))
        if idle_reserves:
            idle_reserves.sort(key=lambda item:item[0])
            lines.append('  IDLE reserves (>80 m from enemies while combat is underway; commit, flank, or hold intentionally): '
                         +', '.join(f'#{u.id} {u.category} ({d:.0f} m from #{e.id})' for d,u,e in idle_reserves[:5]))
    if free_fast:
        routing_gens=[u for u in theirs if u.on_field and u.soldiers>0 and u.action=='routing' and u.category=='general']
        if routing_gens:
            chase=[]
            for e in sorted(routing_gens,key=lambda u:-u.soldiers):
                near_f=min(free_fast,key=lambda c:math.dist((c.x,c.y),(e.x,e.y)))
                d=math.dist((near_f.x,near_f.y),(e.x,e.y))
                if d<=220:chase.append((e,near_f,d))
            if chase:
                lines.append('  ROUTING enemy general near your cavalry (chase with target_unit to prevent escape/rally): '
                             +', '.join(f'#{e.id} {e.category} {e.soldiers} men (your #{f.id} {d:.0f} m away)' for e,f,d in chase[:2]))
        escorts=[e for e in standing if e.category not in ('missile','siege')]
        exposed=[]
        for e in standing:
            if e.category not in ('missile','siege'):continue
            if e.category=='siege' and getattr(e,'engines',1)<=0:continue
            if any(math.dist((e.x,e.y),(s.x,s.y))<=75 for s in escorts):continue
            near_f=min(free_fast,key=lambda c:math.dist((c.x,c.y),(e.x,e.y)))
            d=math.dist((near_f.x,near_f.y),(e.x,e.y))
            if d<=260:exposed.append((d,e,near_f))
        if exposed:
            exposed.sort(key=lambda item:item[0])
            lines.append('  EXPOSED enemy missile/artillery (no escort within 75 m): '
                         +', '.join(f'#{e.id} {e.category} at ({e.x:.0f},{e.y:.0f}) (your #{f.id} {d:.0f} m away)' for d,e,f in exposed[:4]))
    # Mop-up: with no time limit a won battle ends only when the last enemy unit is destroyed or routed (2026-12-16,
    # cheap-natural-battles-x12: 2,063 men against 346 at 34 min of battle time, two enemy units of 2 and 9 men idle far
    # from the fighting and nobody sent after them).
    enemy_start=sum(n for uid,(n,a) in start_units.items() if a!=alliance)
    if standing and own_alive and enemy_start and _men(standing)<=0.25*enemy_start and state.t>=300:
        rows=[]
        for e in sorted(standing,key=lambda u:u.soldiers)[:6]:
            near=min(own_alive,key=lambda c:math.dist((c.x,c.y),(e.x,e.y)))
            rows.append(f'#{e.id} {e.category} {e.soldiers} men {e.action} at ({e.x:.0f},{e.y:.0f}), your nearest #{near.id} '
                        f'{math.dist((near.x,near.y),(e.x,e.y)):.0f} m away')
        how=(f'when you hold the town square ({plaza[0]:.0f},{plaza[1]:.0f}) uncontested for 180 s or when every enemy unit is destroyed or routed'
             if attacking and plaza else 'only when every enemy unit is destroyed or routed (no time limit)')
        lines.append('  the enemy is nearly beaten; the battle ends '+how+'. Still standing: '+'; '.join(rows)+
                     '. Send your nearest fast units at each one (task attack, target_unit), not the whole army at one.')
    return '\n'+'\n'.join(lines)+'\n'


def evaluate(objective:BattleObjective,side:int,start:list[dict],final:list[dict],winner:int|None)->dict:
    """Grade one side after the battle from first and final native unit states (stream dicts).
    Final units that left the map carry action 'left_map' (see tools/score_battle.py)."""
    def men(units,ours):return sum(max(0,u['soldiers']) for u in units if (u['alliance']==side)==ours)
    own_start,enemy_start=men(start,True),men(start,False)
    own_loss=100*(1-men(final,True)/own_start) if own_start else 0.0
    enemy_loss=100*(1-men(final,False)/enemy_start) if enemy_start else 0.0
    within=objective.max_losses_pct is None or own_loss<=objective.max_losses_pct
    detail={'own_losses_pct':round(own_loss,1),'enemy_losses_pct':round(enemy_loss,1),'within_loss_budget':within}
    if objective.goal=='decisive_win':
        gap=enemy_loss-own_loss
        score=0.0 if winner!=side else min(1.0,max(0.0,0.5+gap/60))
        detail.update(won=winner==side,loss_gap=round(gap,1))
    elif objective.goal=='kill_general':
        before=[u for u in start if u['alliance']!=side and u['category']=='general']
        after={u['id']:u for u in final}
        killed=[u['id'] for u in before if after.get(u['id'],{}).get('soldiers',0)<=0 or after.get(u['id'],{}).get('action')=='dead']
        before_men=sum(max(0,u['soldiers']) for u in before)
        after_men=sum(max(0,after.get(u['id'],{}).get('soldiers',0)) for u in before)
        gen_loss=round(100*(1-after_men/before_men),1) if before_men else 0.0
        score=1.0 if before and len(killed)==len(before) else 0.0
        detail.update(generals=[u['id'] for u in before],killed=killed,general_losses_pct=gen_loss,won=winner==side)
    elif objective.goal=='harass_withdraw':
        ratio=enemy_loss/max(own_loss,1.0)
        left=[u for u in final if u['alliance']==side and u['action']=='left_map']
        kept=100*sum(u['soldiers'] for u in left)/own_start if own_start else 0.0
        score=min(1.0,ratio/3)*0.6+min(1.0,kept/80)*0.4
        detail.update(exchange_ratio=round(ratio,2),withdrawn_men_pct=round(kept,1))
    elif objective.goal=='bleed_elites':
        ids=set(objective.targets or [])
        before=sum(u['soldiers'] for u in start if u['id'] in ids);after=sum(max(0,u['soldiers']) for u in final if u['id'] in ids)
        score=(1-after/before) if before else 0.0
        detail.update(target_men_killed_pct=round(100*score,1))
    elif objective.goal=='hold':
        # An even battle at the time bound is a hold: the attacker did not
        # break through (in a campaign the defender wins when time runs out).
        score=1.0 if winner==side else 0.6 if winner is None else 0.0
        detail.update(won=winner==side,held=winner in (side,None))
    else:
        score=max(0.0,1-own_loss/100)
        detail.update(kept_pct=round(100-own_loss,1))
    if not within:score*=0.5
    return {'goal':objective.goal,'score':round(score,2),'success':score>=0.6,**detail}
