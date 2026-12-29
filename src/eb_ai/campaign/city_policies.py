"""City policies: rules a faction sets once and the harness applies at the end of every turn, after the plan's
own orders, so a large empire's settlements are not left idle while the model attends to its armies
(2026-12-15, cheap-budget-8r-v1: factions with 8+ settlements left 77% of their construction queues empty
with ~12k cash on median, and kept low taxes in 72 of 374 settlement-turns at 130%+ public order).

Only offered native actions run (the same build and tax actions the model could choose), in a fixed order:
tax first, then construction by priority. Settlements the plan itself built in or taxed this turn are left
alone, as are excluded ones. Settlements are matched by name: the shaped state carries no native identity
(2026-12-15, cheap-policies-6r-v1: matching by identity found nothing in 88 faction-turns with policies).
"""
from typing import Literal

from pydantic import BaseModel,Field,StrictInt

from eb_ai.campaign.advisor import TAX_ORDER,doctrine_score


class CityPolicies(BaseModel):
    """How the harness runs your settlements at the end of each turn until you change it."""
    tax:Literal['keep','highest_keeping_order']=Field(default='keep',
        description='keep: taxes stay as they are; highest_keeping_order: each settlement gets the highest tax level whose forecast public order stays at or above min_public_order')
    min_public_order:StrictInt=Field(default=100,ge=50,le=200,description='public order percent the tax rule keeps')
    build_priorities:list[str]=Field(default_factory=list,max_length=12,
        description='building types (as in build actions), most wanted first; each settlement with an empty construction queue gets the first one offered and affordable. Empty: no automatic building')
    build_budget_per_turn:StrictInt=Field(default=0,ge=0,description='most cash automatic construction/repair may spend in one turn')
    keep_reserve:StrictInt=Field(default=0,ge=0,description='automatic construction/repair never takes the treasury below this')
    exclude_city_ids:list[StrictInt]=Field(default_factory=list,max_length=60,description='settlements the policies leave alone')
    auto_repair:bool=Field(default=False,description='automatically repair damaged buildings within build_budget_per_turn and keep_reserve')
    auto_upgrade_core:bool=Field(default=False,description='automatically queue core_building settlement upgrades when offered and affordable before build_priorities')
    auto_heir:bool=Field(default=False,description='automatically appoint the best faction heir by doctrine (vigorous, sharp, charismatic) when no heir or a strictly better candidate exists')


def _tax_level(order,current,minimum):
    """Highest tax level whose forecast public order is at least minimum; the current level when none is."""
    best=None
    for level in range(len(TAX_ORDER)):
        if order+TAX_ORDER[level]-TAX_ORDER[current]>=minimum:best=level
    return current if best is None else best


def policy_orders(policy,state,offered,touched,money,*,heir_changed=False):
    """[(action_id, reason)] to run in order. offered: the turn's offered actions (id -> spec); touched: names of
    the settlements the plan's own orders built/repaired in or taxed this turn; money: the treasury now."""
    if not policy:return []
    policy=policy if isinstance(policy,CityPolicies) else CityPolicies(**policy)
    excluded=set(policy.exclude_city_ids)
    cities=[c for c in state.get('cities') or [] if isinstance(c,dict) and c.get('id') not in excluded]
    out=[]
    if policy.tax=='highest_keeping_order':
        for city in cities:
            order=(city.get('economy') or {}).get('public_order_percent');tax=city.get('tax') or {}
            current=tax.get('current_level')
            if city.get('name') in touched or city.get('tax_changed_this_turn') or type(order) is not int or type(current) is not int:continue
            level=_tax_level(order,current,policy.min_public_order)
            if level==current:continue
            key=next((k for k,a in offered.items() if a.get('kind')=='tax' and a.get('city_name')==city.get('name') and a.get('level')==level),None)
            if key:out.append((key,'tax policy: '+city['name']+' public order '+str(order)+'% -> about '
                               +str(order+TAX_ORDER[level]-TAX_ORDER[current])+'% at level '+str(level)))
    budget=min(policy.build_budget_per_turn,max(0,(money or 0)-policy.keep_reserve))
    built_cities=set()
    if policy.auto_repair and budget>0:
        idle_names={c.get('name') for c in cities if c.get('name') not in touched and not (c.get('queues') or {}).get('construction')}
        repairs=[(k,a,a.get('quote') or {}) for k,a in offered.items()
                 if a.get('kind')=='repair' and a.get('city_name') in idle_names and 0<(a.get('quote') or {}).get('cost',0)<=budget]
        repairs.sort(key=lambda item:(item[2].get('cost',0),item[1].get('city_name') or ''))
        for key,action,quote in repairs:
            cname=action.get('city_name')
            cost=quote.get('cost',0)
            if cname in built_cities or cost>budget:continue
            budget-=cost;built_cities.add(cname)
            out.append((key,'repair policy: '+str(quote.get('type') or 'building')+' in '+str(cname)+' for '+str(cost)))
    if (policy.auto_upgrade_core or policy.build_priorities) and budget>0:
        idle=[c for c in cities if c.get('name') not in touched and c.get('name') not in built_cities and not (c.get('queues') or {}).get('construction')]
        builds={}
        for key,action in offered.items():
            if action.get('kind')=='build':builds.setdefault(action.get('city_name'),[]).append((key,action.get('quote') or {}))
        wanted_list=(['core_building'] if policy.auto_upgrade_core else [])+[w for w in policy.build_priorities if not (policy.auto_upgrade_core and w=='core_building')]
        for city in idle:
            for wanted in wanted_list:
                choice=next(((k,q) for k,q in builds.get(city.get('name'),[]) if q.get('type')==wanted and 0<(q.get('cost') or 0)<=budget),None)
                if choice:
                    budget-=choice[1]['cost'];built_cities.add(city.get('name'))
                    out.append((choice[0],'build policy: '+wanted+' in '+city['name']+' for '+str(choice[1]['cost'])))
                    break
    if policy.auto_heir and not heir_changed:
        heir_offers={a.get('name'):k for k,a in offered.items() if a.get('kind')=='heir' and a.get('name')}
        people=[c for c in state.get('characters') or [] if isinstance(c,dict) and c.get('role')=='named_general' and c.get('rating')]
        current_heir=next((c for c in people if c.get('faction_heir')),None)
        candidates=[c for c in people if c.get('name') in heir_offers and not c.get('faction_heir')]
        if candidates:
            best=max(candidates,key=lambda c:(doctrine_score(c),-(c.get('id') if isinstance(c.get('id'),int) else 9999)))
            if current_heir is None or doctrine_score(best)[:3]>doctrine_score(current_heir)[:3]:
                out.append((heir_offers[best['name']],'heir policy: '+best['name']+' by doctrine (vigorous/sharp/charismatic)'))
    return out
