"""Settlement money and public order, itemized from each settlement's own native stats record.

The bridge sends the raw rows of the settlement scroll (bridge.c append_city_economy): ``ledger_lines``
(record[44..60], this turn's projection), ``last_ledger_lines`` (the same rows of last turn's record) and
``order_lines`` (record[18..42], public order in 5% steps). Their order is the scroll's own
(RomeTW-ALX FUN_00c1f7d0 / FUN_00c1fb90 pip tables, FUN_00c218cc / FUN_00c22b18 row loops). The game's
own totals are not used: the harness sums the rows itself, so every figure the model reads has a named
source (the user's direction, 2026-12-15). economy_history puts the faction budget next to the cash actually
observed between turns.
"""

INCOME=('farms','taxes','mining','trade','tribute_in','demolition','looting','buildings','admin')
COSTS=('wages','upkeep','construction','recruitment','tribute_out','corruption','games_and_races','devastation')
LINES=INCOME+COSTS
# Paid or received once, at order time or on capture; never part of the next turn's recurring cash change.
ONE_OFF=frozenset({'demolition','looting','construction','recruitment'})
# The scroll's left column raises order, the right column lowers it (FUN_00c22b18: rows 0-9 / 10-24).
ORDER_RAISING=('garrison','law_buildings','entertainment_buildings','governor','low_taxes','triumph','wonder',
               'population_boom','games_and_races','health')
ORDER_LOWERING=('squalor','distance_to_capital','culture','no_governor','high_taxes','turmoil','underpopulation',
                'besieged','blockaded','recession','governor_unrest','faction_leader_unrest','other_22','other_23','other_24')


def _rows(values,names):
    if not isinstance(values,list) or len(values)!=len(names) or not all(type(v) is int for v in values):return None
    return dict(zip(names,values))


def city_ledger(city):
    """The settlement's money split into recurring income, recurring costs and one-off items, plus its
    public order split into what raises and what lowers it. None when the bridge sent no rows."""
    rows=_rows(city.get('ledger_lines'),LINES)
    if rows is None:return None
    income={k:rows[k] for k in INCOME if rows[k] and k not in ONE_OFF}
    costs={k:rows[k] for k in COSTS if rows[k] and k not in ONE_OFF}
    one_off={k:rows[k] if k in INCOME else -rows[k] for k in ONE_OFF if rows[k]}
    result={'income':income,'costs':costs,'recurring_net':sum(income.values())-sum(costs.values())}
    if one_off:result['one_off_this_turn']=one_off
    # The trade scroll's partner rows (bridge append_city_trade): land partners and sea partners; together they
    # make up the trade row (checked; trade_partner_rows_cover appears only when they do not).
    split={}
    for key,suffix in (('trade_partners',''),('sea_trade_partners',' (by sea)')):
        for p in city.get(key) or []:
            if isinstance(p,dict) and type(p.get('value')) is int and p['value']:
                name=(p.get('settlement') or 'region '+str(p.get('region'))).replace('_',' ')+suffix
                split[name]=split.get(name,0)+p['value']
    if split:
        result['trade_by_partner']=split
        if sum(split.values())!=rows['trade']:result['trade_partner_rows_cover']=sum(split.values())
    last=_rows(city.get('last_ledger_lines'),LINES)
    if last is not None:
        recurring=sum(last[k] for k in INCOME if k not in ONE_OFF)-sum(last[k] for k in COSTS if k not in ONE_OFF)
        if recurring!=result['recurring_net']:result['last_turn_recurring_net']=recurring
    order=_rows(city.get('order_lines'),ORDER_RAISING+ORDER_LOWERING)
    if order is not None:
        result['public_order']={'raising':{k:5*order[k] for k in ORDER_RAISING if order[k]},
                                'lowering':{k:5*order[k] for k in ORDER_LOWERING if order[k]}}
    return result


def faction_budget(cities):
    """Settlement rows summed by line, for the whole faction: what comes in, what recurring costs take,
    and the recurring surplus left for recruiting and building. None when no settlement sent rows.
    With the engine's AI grant withheld from model factions (bridge fair_ai_income), the rows' recurring
    net matched the observed cash change within tens of denarii (cheap-fairincome-3r-v1)."""
    totals=dict.fromkeys(LINES,0);counted=0
    for city in cities or []:
        rows=_rows(city.get('ledger_lines'),LINES)
        if rows is None:continue
        counted+=1
        for k,v in rows.items():totals[k]+=v
    if not counted:return None
    income={k:totals[k] for k in INCOME if totals[k] and k not in ONE_OFF}
    costs={k:totals[k] for k in COSTS if totals[k] and k not in ONE_OFF}
    result={'settlements':counted,'recurring_income':income,'recurring_costs':costs,
            'recurring_net':sum(income.values())-sum(costs.values())}
    spent={k:totals[k] for k in ('construction','recruitment') if totals[k]}
    if spent:result['spent_this_turn']=spent
    gained={k:totals[k] for k in ('demolition','looting') if totals[k]}
    if gained:result['one_off_income_this_turn']=gained
    return result


def closing_record(cities):
    """What memory keeps from the settlements at end_turn: the recurring net the next turn's cash change is
    measured against."""
    budget=faction_budget(cities)
    return None if budget is None else {'recurring_net':budget['recurring_net'],
        'recurring_income':budget['recurring_income'],'recurring_costs':budget['recurring_costs']}


def economy_history(opening_balance,turn,previous,current_balance,budget=None):
    """Cash this turn: the settlements' itemized budget (campaign_ledger), what cash actually did between
    the last two turns, and how much of that the settlement rows did not list (field-army costs outside
    settlements, scripts, events), measured against the rows read at last turn's end_turn."""
    closing=previous.get('closing_balance');prior_turn=previous.get('turn')
    consecutive=type(closing) is int and type(prior_turn) is int and turn==prior_turn+1
    observed=opening_balance-closing if consecutive else None
    result={'opening_cash':opening_balance,'current_cash_after_orders':current_balance,
            'observed_between_turn_cash_change':observed}
    if budget is not None:result['settlement_budget']=budget
    closing_rows=previous.get('closing_ledger') if consecutive else None
    unlisted=None
    if observed is not None and isinstance(closing_rows,dict) and type(closing_rows.get('recurring_net')) is int:
        unlisted=observed-closing_rows['recurring_net']
        result['last_turn']={'settlement_recurring_net_at_end_turn':closing_rows['recurring_net'],'observed_cash_change':observed,
                             'not_in_settlement_rows':unlisted}
    if budget is not None:
        if unlisted is not None:
            result['expected_cash_change_next_turn']=budget['recurring_net']+unlisted
            result['forecast_basis']=('settlement recurring net now plus last turn\'s amount not in settlement rows; '
                                      'orders that change upkeep or income this turn move it')
        else:
            # 2026-12-15, 260 faction-turns: cash rose more than the settlements' summed nets (median +806, +1727
            # at turn 0), and factions disbanded armies over deficits they did not have.
            result['expected_cash_change_next_turn']=budget['recurring_net']
            result['forecast_basis']=('the settlement rows\' recurring net; anything outside them is measured after this turn '
                                      '(do not disband for a deficit before checking how the orders change upkeep)')
    return result
