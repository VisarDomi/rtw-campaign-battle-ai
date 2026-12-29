"""Plan the next turn at the end of this one, while the other factions play.

A model campaign round was 16 minutes with Haiku medium (2026-12-13), almost
all of it model calls made one after another while the game waited; native
AI rounds take 10-15 s. A faction's state is final once its last orders have
run, so its plan for the next turn can be asked for then, in the background,
during the other 19 factions' turns. At its next turn the harness reads the
fresh catalog and runs that plan if it still fits: same offered actions
(matched by description, since action ids are per-turn hashes), offered march
targets, affordable, and nothing major happened in between (a lost or newly
besieged settlement, a lost field army, heavy losses, a new enemy army next
to its cities). Otherwise the model is asked as before. 86% of the actions
models chose at a turn's start were already offered at the end of the
previous turn (case 80c6b84a); in 56 of 80 faction turns all of them were.

The plan lives only in the driver process: after a reboot or a resumed case
the model is asked afresh (no replay of a plan made from another state).
"""
from __future__ import annotations

PLANNING_AHEAD=('You are planning your NEXT turn now, at the end of this one. Before it runs, your income arrives, '
    'constructions finish and the other factions move. At the start of that turn your orders run if they are still '
    'offered and affordable; orders no longer offered are dropped; if something important happens to you in between '
    '(a settlement lost or besieged, an army lost, enemies at your cities) you are asked again with the new state. '
    'Plan the whole next turn, ending with end_turn. If since_this_plan_was_asked is present, it lists what other '
    'factions have done to you since this state was read (sieges, attacks, armies arriving at your settlements): plan for it.')
PEEKING_AHEAD=('You are planning your NEXT turn now, before it begins, from your own view of the map while another '
    'faction plays. Before it runs, your income arrives, constructions finish and the factions before you move. At the '
    'start of your turn your orders run if they are still offered and affordable; orders no longer offered are dropped; '
    'if something important happens to you in between (a settlement lost or besieged, an army lost, enemies at your '
    'cities) you are asked again with the new state. Plan the whole turn, ending with end_turn.')
# Reads another model faction's own reports (its cities, armies, fog, detection, option lists) may use
# during the current faction's turn (bridge peek_faction); anything else, a panel above all, ends the peek.
PEEK_READS=frozenset({'cities','armies','characters','vision','structures','diplomacy','leader_traits','nearby_targets',
    'native_city_options','retraining_options','garrison_move_options','disband_options','demolition_options',
    'all_city_extras','all_disband_options',
    'transport_inventory','assassination_targets','sabotage_targets','infrastructure_options','siege_equipment'})


class PeekUnavailable(Exception):
    """This faction's report needs something a peek may not do (a settlement panel); it plans at its turn."""


MAX_DROPPED_SHARE=0.5 # live v2: at 0.25 most discards were plans that lost a few orders to the new turn
HEAVY_LOSS_SHARE=0.20 # share of soldiers lost since the plan was made that discards it (0.10 discarded 3 of 40 plans in speed-haiku-ahead-v1 rounds 2-3)
from eb_ai.campaign.digest import ADJACENT_TILES
MAX_REPLANS=2 # background replans of one plan when other factions' orders made it stale


def major_event(digest:dict|None)->str|None:
    """Why a plan made before these events must not run, or None."""
    if not digest or not digest.get('available'):return None
    if digest.get('settlements_lost'):return 'settlements lost: '+', '.join(digest['settlements_lost'])
    if digest.get('newly_besieged_own_settlements'):return 'newly besieged: '+', '.join(digest['newly_besieged_own_settlements'])
    # An army entering a city also lowers the field-army count, and new contacts within 8 tiles follow
    # almost every turn (first live run: 4 of 5 plans discarded for these); only an enemy army next to
    # a city counts (heavy losses are checked separately).
    near=[c for c in digest.get('new_enemy_armies_within_8_tiles_of_own_cities') or [] if (c.get('distance_tiles') or 99)<=ADJACENT_TILES
          and not c.get('already_next_to_it_last_turn')]
    if near:return 'enemy army next to '+', '.join(sorted({str(c.get('nearest_own_city')) for c in near}))
    return None


def stale_since_plan(plan_state:dict,plan_soldiers:int|None,cities:list[dict],soldiers:int,contacts:list[dict])->str|None:
    """What, in a faction's own current reports (peeked), would discard its plan at its turn: a settlement
    lost or newly besieged, an enemy army newly next to a settlement, or heavy losses since the plan's picture."""
    before={c.get('name'):c for c in plan_state.get('cities',[])};now={c.get('name'):c for c in cities}
    lost=sorted(set(before)-set(now))
    if lost:return 'settlements lost: '+', '.join(map(str,lost))
    besieged=sorted(n for n,c in now.items() if c.get('under_siege') and not (before.get(n) or {}).get('under_siege'))
    if besieged:return 'newly besieged: '+', '.join(map(str,besieged))
    def near(city,c):return max(abs(c['x']-city['x']),abs(c['y']-city['y']))<=ADJACENT_TILES
    old=[c for c in plan_state.get('visible_contacts',[]) if c.get('kind')=='army']
    for name,city in now.items():
        if type(city.get('x')) is not int:continue
        for c in contacts:
            if c.get('kind')=='army' and type(c.get('x')) is int and near(city,c) and \
               not any(o.get('faction')==c.get('faction') and type(o.get('x')) is int and near(city,o) for o in old):
                return 'enemy army next to '+str(name)
    if plan_soldiers and soldiers<(1-HEAVY_LOSS_SHARE)*plan_soldiers:return 'heavy losses since the plan was made'
    return None


def accepts_known(reason:str,digest:dict|None,entry:dict)->bool:
    """A plan replanned in the background after other factions' orders already knew this: every
    settlement the major event names was in its events, and heavy losses follow a known attack."""
    known=entry.get('known_cities') or set()
    if reason.startswith('heavy losses'):return bool(entry.get('attacked'))
    if not known or not digest:return False
    named=set(digest.get('settlements_lost') or [])|set(digest.get('newly_besieged_own_settlements') or [])
    named|={str(c.get('nearest_own_city')) for c in digest.get('new_enemy_armies_within_8_tiles_of_own_cities') or []
            if (c.get('distance_tiles') or 99)<=ADJACENT_TILES and not c.get('already_next_to_it_last_turn')}
    return bool(named) and named<=known


def stale_named(plan_state:dict,cities:list[dict],contacts:list[dict])->set[str]:
    """Every settlement a turn-start digest would name as a major event since the plan's picture: lost,
    newly besieged, or with an enemy army newly next to it (the set use_ahead's accepts_known compares with
    the plan's known events; stale_since_plan reports only the first)."""
    before={c.get('name'):c for c in plan_state.get('cities',[])};now={c.get('name'):c for c in cities}
    named=set(before)-set(now)
    named|={n for n,c in now.items() if c.get('under_siege') and not (before.get(n) or {}).get('under_siege')}
    def near(city,c):return max(abs(c['x']-city['x']),abs(c['y']-city['y']))<=ADJACENT_TILES
    old=[c for c in plan_state.get('visible_contacts',[]) if c.get('kind')=='army']
    for name,city in now.items():
        if type(city.get('x')) is not int:continue
        if any(c.get('kind')=='army' and type(c.get('x')) is int and near(city,c) and
               not any(o.get('faction')==c.get('faction') and type(o.get('x')) is int and near(city,o) for o in old) for c in contacts):
            named.add(name)
    return {str(n) for n in named}


def recheck_known(reason:str,entry:dict)->bool:
    """The recheck's reason (stale_since_plan) is already in a background replan's events: the plan was
    asked again after other factions' orders (disturb) and knows it, so keep it (2026-12-15: the recheck
    dropped such replans as 'settlements lost: Athenai' and asked a third time a faction or two before
    its turn, 24-36 s waits)."""
    if reason.startswith('heavy losses'):return bool(entry.get('attacked'))
    known=entry.get('known_cities') or set()
    for prefix in ('settlements lost: ','newly besieged: ','enemy army next to '):
        if reason.startswith(prefix):
            named={n.strip() for n in reason[len(prefix):].split(', ') if n.strip()}
            return bool(named) and named<=known
    return False


def heavy_losses(digest:dict|None,soldiers_now:int|None)->bool:
    change=(digest or {}).get('own_soldiers_change')
    if change is None or not soldiers_now:return False
    return change<0 and -change>HEAVY_LOSS_SHARE*(soldiers_now-change)


def translate(order_sequence:list[dict],old_actions:list[dict],state:dict,old_state:dict|None=None)->tuple[list[dict],list[str]]:
    """The plan's orders in this turn's catalog, and what had to be dropped.

    Action ids hash the native identities behind an order (unit, army, city), so the same id offered
    again is the same order; otherwise the description decides. Garrison and character marches are
    keyed by list position, which shifts when a city or character comes or goes: they are matched by
    city name with an unchanged roster size, and by character name and position."""
    old={a['id']:a.get('description') for a in old_actions}
    offered_now={a['id'] for a in state.get('actions',[])}
    # Identical descriptions (e.g. disbanding two units of one type from one army) map in order.
    by_description={}
    for action in state.get('actions',[]):by_description.setdefault(action.get('description'),[]).append(action['id'])
    old_state=old_state or {}
    old_garrison={c['city_id']:c for c in old_state.get('garrison_march_catalog',[])}
    old_travel={c['character_id']:c for c in old_state.get('character_march_catalog',[])}
    garrison_now=state.get('garrison_march_catalog',[]);travel_now=state.get('character_march_catalog',[])
    orders=[];dropped=[]
    def taken(i):return any(o.get('action_id')==i for o in orders)
    for order in order_sequence:
        kind=order.get('kind')
        if kind=='action':
            if order['action_id']=='end_turn':orders.append(order);continue
            if order['action_id'] in offered_now and not taken(order['action_id']):
                orders.append({'kind':'action','action_id':order['action_id']});continue
            description=old.get(order['action_id'])
            free=[i for i in by_description.get(description,[]) if not taken(i)]
            if not by_description.get(description):dropped.append('no longer offered: '+str(description))
            elif not free:dropped.append('more often in the plan than offered now: '+str(description))
            else:orders.append({'kind':'action','action_id':free[0]})
        elif kind=='garrison_march':
            before=old_garrison.get(order['city_id'])
            if before is not None:
                city=next((c for c in garrison_now if c['city']==before['city']),None)
                if city is not None and city['unit_count']!=before['unit_count']:city=None
            else:city=next((c for c in garrison_now if c['city_id']==order['city_id']),None) if not old_garrison else None
            target={'x':order['target_x'],'y':order['target_y']}
            if city is None or target not in city['targets'] or any(i not in city['movable_unit_indices'] for i in order['unit_indices']):
                dropped.append('garrison march from '+str((before or {}).get('city',order['city_id']))+' no longer offered as planned')
            else:orders.append({**order,'city_id':city['city_id']})
        elif kind=='character_march':
            before=old_travel.get(order['character_id'])
            if before is not None:
                same=[c for c in travel_now if c.get('name')==before.get('name')]
                actor=next((c for c in same if (c['x'],c['y'])==(before['x'],before['y'])),same[0] if len(same)==1 else None)
            else:actor=next((c for c in travel_now if c['character_id']==order['character_id']),None) if not old_travel else None
            if actor is None or not 1<=max(abs(order['target_x']-actor['x']),abs(order['target_y']-actor['y']))<=32:
                dropped.append('march of '+str((before or {}).get('name',order['character_id']))+' no longer possible as planned')
            else:orders.append({**order,'character_id':actor['character_id']})
        else:dropped.append('unknown order kind '+str(kind))
    return orders,dropped


def usable(orders:list[dict],dropped:list[str])->bool:
    total=len(orders)+len(dropped)
    return bool(orders) and (len(dropped)<=MAX_DROPPED_SHARE*total)
