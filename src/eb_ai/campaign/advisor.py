"""Computed player-level summary of the model's own observation.

A human player sees at a glance which settlements lack a government, which
upgrades are waiting, which towns are close to rioting, which generals sit
idle and which enemy or rebel settlements are near. The model gets the same
glance as a short list built only from its own packet; nothing is revealed.
"""
import math
from eb_ai.campaign.ledger import city_ledger

SEASONS=('spring','summer','autumn','winter')
FIRST_YEAR=-272


def calendar(turn):
    """EB runs four turns a year from spring 272 BC."""
    year=FIRST_YEAR+turn//4
    return {'season':SEASONS[turn%4],'year':year,'label':SEASONS[turn%4]+' '+str(-year)+' BC' if year<0 else SEASONS[turn%4]+' '+str(year)+' AD'}


def distance(a,b):
    return max(abs(a[0]-b[0]),abs(a[1]-b[1]))


_TERRAIN_CACHE={};_REACH_CACHE={}


def terrain_digest(vision):
    """Identity of a charted map (its runs): the same map decodes and searches once."""
    runs=vision.get('terrain_runs') if vision else None
    return None if not runs else (vision['width'],vision['height'],tuple(tuple(r) for r in runs))


def terrain(vision):
    """Row-major terrain types: 0 unexplored, 1 water, 2 land, 3 land an army cannot stop on (impassable or river, bridge peek-v34).
    Decoded once per charted map (opening and closing catalogs of a faction usually see the same one)."""
    if not vision or 'terrain_runs' not in vision:return None
    key=terrain_digest(vision)
    if key in _TERRAIN_CACHE:return _TERRAIN_CACHE[key]
    cells=bytearray()
    for kind,length in vision['terrain_runs']:cells.extend(bytes([kind])*length)
    cells=cells if len(cells)==vision['width']*vision['height'] else None
    if len(_TERRAIN_CACHE)>=64:_TERRAIN_CACHE.clear()
    _TERRAIN_CACHE[key]=cells
    return cells


class Reach:
    """Tiles reached over land, as a window of booleans; `index in reach` takes a tile index y*width+x."""
    def __init__(self,reached,width,left,top):self.reached,self.width,self.left,self.top=reached,width,left,top
    def __contains__(self,index):
        y,x=divmod(index,self.width);y-=self.top;x-=self.left
        return 0<=y<self.reached.shape[0] and 0<=x<self.reached.shape[1] and bool(self.reached[y,x])


def land_reach(cells,width,height,start,radius=40):
    """Tiles an army at start can reach over land within `radius` tiles, as far as the faction knows:
    charted stoppable land (2) and unexplored tiles (0) count as passable; water (1) and impassable land or
    rivers (3, crossings are land) do not. A set of tile indices y*width+x (2026-12-15: 19 of 85 marches
    went to targets on another landmass, the same armies again each turn). Grown by 8-neighbour dilation
    inside the radius window with numpy (a Python search took 6-12 ms per army in every closing catalog)."""
    import numpy
    x0,y0=start;left,right=max(0,x0-radius),min(width-1,x0+radius);top,bottom=max(0,y0-radius),min(height-1,y0+radius)
    grid=numpy.frombuffer(memoryview(cells),dtype=numpy.uint8).reshape(height,width)[top:bottom+1,left:right+1]
    passable=(grid==2)|(grid==0)
    reached=numpy.zeros_like(passable);reached[y0-top,x0-left]=True
    while True:
        grown=reached.copy()
        grown[1:,:]|=reached[:-1,:];grown[:-1,:]|=reached[1:,:]
        grown[:,1:]|=grown[:,:-1].copy();grown[:,:-1]|=grown[:,1:].copy()
        grown&=passable;grown[y0-top,x0-left]=True
        if (grown==reached).all():break
        reached=grown
    return Reach(reached,width,left,top)


def open_line(cells,width,start,goal):
    """The straight line from start to goal crosses only charted stoppable land or unexplored tiles
    (the end tiles excepted): a land route plainly exists, no search needed."""
    span=distance(start,goal)
    for step in range(1,span):
        x=round(start[0]+(goal[0]-start[0])*step/span);y=round(start[1]+(goal[1]-start[1])*step/span)
        if cells[y*width+x] not in (0,2):return False
    return True


def waypoint(start,goal,vision,cells,reach=30,blocked=frozenset(),reachable=None):
    """A free charted land tile (never a river, settlement or army) at most `reach`
    tiles from start, toward goal; next to the goal when the goal is in reach. With `reachable`
    (land_reach), only tiles the army can reach over land."""
    span=distance(start,goal)
    width=vision['width'];height=vision['height']
    def usable(x,y):
        return (x,y) not in blocked and (cells is None or cells[y*width+x]==2) and (reachable is None or y*width+x in reachable)
    if span<=reach:
        near=[(goal[0]+dx,goal[1]+dy) for dx in (-1,0,1) for dy in (-1,0,1) if dx or dy]
        near=[t for t in near if 0<=t[0]<width and 0<=t[1]<height and distance(start,t)<=reach and usable(*t)]
        if not near:return None
        tile=min(near,key=lambda t:distance(start,t));return {'x':tile[0],'y':tile[1]}
    for step in range(reach,max(reach-12,1),-1):
        fraction=step/span;x=round(start[0]+(goal[0]-start[0])*fraction);y=round(start[1]+(goal[1]-start[1])*fraction)
        for radius in range(0,3):
            for dy in range(-radius,radius+1):
                for dx in range(-radius,radius+1):
                    tx,ty=x+dx,y+dy
                    if 0<=tx<width and 0<=ty<height and distance(start,(tx,ty))<=reach and usable(tx,ty):
                        return {'x':tx,'y':ty}
    return None


LAND_REACH=40


SETTLEMENT_LEVELS=('village','town','large_town','city','large_city','huge_city')


def own_net_by_level(cities):
    """Median yield of the faction's own settlements per settlement level (campaign_ledger rows): recurring
    income minus corruption and games, without the wages and upkeep of the troops inside, which exist with or
    without the settlement. What a conquered settlement of that size would roughly add, from the faction's
    own books (2026-12-15: recurring net made the Seleucids' garrisoned large towns look like -124)."""
    import statistics
    nets={}
    for city in cities or []:
        ledger=city_ledger(city);level=city.get('settlement_level')
        if ledger and type(level) is int:
            costs=ledger['costs']
            nets.setdefault(level,[]).append(sum(ledger['income'].values())-costs.get('corruption',0)-costs.get('games_and_races',0))
    return {level:{'median':int(statistics.median(values)),'of':len(values)} for level,values in nets.items()}


def targets(state,labels,required=(),limit=8,blocked=frozenset()):
    """Nearest settlements the faction does not own, from its own knowledge."""
    own={c['name'] for c in state.get('cities',[])}
    worth=own_net_by_level(state.get('cities'))
    bases=[(c['x'],c['y'],c['name']) for c in state.get('cities',[])]
    movers=[c for c in state.get('characters',[]) if c.get('role') in ('named_general','general_or_captain') and (c.get('leading_units') or 0)>0]
    contacts={(t.get('x'),t.get('y')):t for t in state.get('visible_contacts',[]) if t.get('kind')=='city'}
    vision=state.get('fog_of_war');cells=terrain(vision);digest=terrain_digest(vision);faction=state.get('faction');rows=[];reaches={}
    # Character marches need an empty tile: skip settlements, visible armies and own characters.
    blocked=set(blocked)|{(k['x'],k['y']) for k in (vision or {}).get('known_settlements',[])}|{(t.get('x'),t.get('y')) for t in state.get('visible_contacts',[])}|{
        (c['x'],c['y']) for c in state.get('characters',[])}
    for known in (vision or {}).get('known_settlements',[]):
        if known['name'] in own:continue
        point=(known['x'],known['y'])
        if known.get('currently_visible') and known.get('current_owner') is not None:owner,seen=known['current_owner'],state.get('turn')
        elif known.get('last_seen_owner') is not None:owner,seen=known['last_seen_owner'],known.get('last_seen_turn')
        else:owner,seen=None,None
        if owner==faction:continue
        base=min(bases,key=lambda b:distance(point,b[:2]),default=None)
        if base is None:continue
        row={'name':known['name'],'x':point[0],'y':point[1],'owner':'unknown' if owner is None else labels.get(owner,owner),
             'rebels':owner==20,'owner_seen_turn':seen,'tiles_from_nearest_own_settlement':distance(point,base[:2]),'nearest_own_settlement':base[2],
             'required_for_victory':known['name'] in required}
        contact=contacts.get(point)
        if contact:
            row['garrison_units']=contact.get('units');row['under_siege']=contact.get('under_siege')
            if contact.get('walls') not in (None,'none'):row['walls']=contact['walls']
            level=contact.get('settlement_level')
            if type(level) is int and 0<=level<len(SETTLEMENT_LEVELS):
                row['settlement_level']=SETTLEMENT_LEVELS[level]
                if level in worth:row['your_settlements_of_this_size_yield_a_turn']=worth[level]
        rows.append(row)
    rows.sort(key=lambda r:(not (r['rebels'] or r['required_for_victory']),r['tiles_from_nearest_own_settlement']))
    near=[r for r in rows if r['tiles_from_nearest_own_settlement']<=40]
    chosen=(near or rows)[:limit]
    if movers and chosen:
        # Only compute land_reach() and waypoint() for the final `limit` targets (same output, ~10x faster).
        for row in chosen:
            point=(row['x'],row['y'])
            army=min(movers,key=lambda c:distance(point,(c['x'],c['y'])))
            row['nearest_army']={'character_id':army['id'],'name':army['name'],'units':army['leading_units'],'tiles':distance(point,(army['x'],army['y']))}
            reachable=None
            if vision and cells is not None and row['nearest_army']['tiles']<=LAND_REACH-2 and \
                    not open_line(cells,vision['width'],(army['x'],army['y']),point):
                origin=(army['x'],army['y'])
                if origin not in reaches:
                    key=(digest,origin)
                    if key not in _REACH_CACHE:
                        if len(_REACH_CACHE)>=256:_REACH_CACHE.clear()
                        _REACH_CACHE[key]=land_reach(cells,vision['width'],vision['height'],origin,LAND_REACH)
                    reaches[origin]=_REACH_CACHE[key]
                reachable=reaches[origin];width=vision['width']
                if not any(0<=point[0]+dx<width and 0<=point[1]+dy<vision['height'] and (point[1]+dy)*width+point[0]+dx in reachable
                           for dx in (-1,0,1) for dy in (-1,0,1)):
                    row['nearest_army']['land_route']='none within %d tiles on the charted map (across water or blocked): needs a fleet or another route'%LAND_REACH
                    continue
            step=waypoint((army['x'],army['y']),point,vision,cells,blocked=blocked,reachable=reachable) if vision else None
            if step:row['nearest_army']['march_toward']=step
    return chosen


TAX=('low','normal','high','very_high')
# Public order points per tax level relative to low (measured over 499 native tax orders, all tiers).
TAX_ORDER=(0,-30,-50,-70)


def order_at(order,current,level):
    return order+TAX_ORDER[level]-TAX_ORDER[current]


def tax_target(action):
    words=action.get('description','').split()
    return TAX.index(words[-1]) if words and words[-1] in TAX else 99


def findings(state,offered):
    """Short ranked checklist; each line names the offered action ids that act on it."""
    by_city={}
    for action in offered:
        if action.get('city'):by_city.setdefault(action['city'],[]).append(action)
    lines=[]
    def ids(city,predicate):return [a['id'] for a in by_city.get(city,[]) if predicate(a)]
    for city in state.get('cities',[]):
        name=city['name'];levels={b['type']:b['level'] for b in city.get('buildings') or []}
        if levels.get('government',0)==0:
            fix=ids(name,lambda a:a['id'].startswith('build') and ' government ' in ' '+a.get('description','')+' ')
            lines.append({'priority':1,'city':name,'finding':'No real government: almost nothing can be built here until one is.' if 'government' not in levels
                else 'Only the government placeholder: choose a government type.','actions':fix})
        upgrade=ids(name,lambda a:a['id'].startswith('build') and 'core_building' in a.get('description',''))
        if upgrade:lines.append({'priority':2,'city':name,'finding':'Settlement upgrade (core_building) is offered: it unlocks the next tier.','actions':upgrade})
        economy=city.get('economy') or {};order=economy.get('public_order_percent')
        tax=(city.get('tax') or {}).get('current_level')
        if order is not None and order<=75:
            lower=ids(name,lambda a:a['id'].startswith('tax') and tax is not None and tax_target(a)<tax)
            forecast=', '.join(TAX[level]+' about '+str(order_at(order,tax,level))+'%' for level in range(tax)) if tax else ''
            lines.append({'priority':1,'city':name,'finding':'Public order '+str(order)+'%: riot risk. Lower the tax or add garrison before ending the turn.'
                +(' Lower tax gives: '+forecast+'.' if forecast else ' Tax is already low: add garrison or order buildings.'),'actions':lower})
        elif order is not None and tax is not None and tax<3 and order_at(order,tax,tax+1)>=100:
            higher=ids(name,lambda a:a['id'].startswith('tax') and tax_target(a)==tax+1)
            if higher:lines.append({'priority':3,'city':name,'finding':'Public order '+str(order)+'% leaves room: '+TAX[tax+1]+' tax would still give about '
                +str(order_at(order,tax,tax+1))+'%.','actions':higher})
        if city.get('under_siege'):lines.append({'priority':1,'city':name,'finding':'Under siege.','actions':[]})
    empty=[c['name'] for c in state.get('cities',[]) if not ((c.get('queues') or {}).get('construction')) and c.get('build_catalog')]
    if empty:lines.append({'priority':3,'city':None,'finding':'Empty construction queue in '+', '.join(empty)+'.','actions':[]})
    money=state.get('money') or 0
    history=state.get('economy_history') or {};budget=history.get('settlement_budget')
    expected=history.get('expected_cash_change_next_turn')
    change=expected if isinstance(expected,(int,float)) else history.get('observed_between_turn_cash_change')
    if isinstance(change,(int,float)) and change<0:
        left=int(money//-change)
        if left<=8:
            lines.append({'priority':1 if left<=3 else 2,'city':None,'finding':('Expected cash change next turn '+str(int(change)) if change is expected else 'Treasury fell by '+str(int(-change))+' between your turns')
                +': at this rate it lasts about '+str(left)+' turns. Cut costs (disband the weakest units, fewer agents) or raise income (tax where order allows, trade and farming buildings).','actions':[]})
    for city in state.get('cities',[]):
        ledger=city_ledger(city)
        if ledger and ledger['recurring_net']<0 and ledger['costs']:
            worst=max(ledger['costs'],key=ledger['costs'].get)
            lines.append({'priority':3,'city':city['name'],'finding':'Costs '+str(-ledger['recurring_net'])+' a turn more than it earns; largest cost: '
                +worst+' '+str(ledger['costs'][worst])+'.','actions':[]})
    costs=sum(budget['recurring_costs'].values()) if budget else \
        sum(((c.get('economy') or {}).get('wages') or 0)+((c.get('economy') or {}).get('upkeep') or 0) for c in state.get('cities',[]))
    idle=len(empty)
    if costs and money>3*costs and idle:
        lines.append({'priority':1,'city':None,'finding':'Treasury '+str(money)+' is over three turns of expenses ('+str(costs)+' a turn) while '+str(idle)+' settlements build nothing: invest it.','actions':[]})
    elif costs and money>4*costs and not (isinstance(change,(int,float)) and change<0):
        lines.append({'priority':2,'city':None,'finding':'Treasury '+str(money)+' is about '+str(money//costs)+' turns of expenses ('+str(costs)+' a turn). Keep about three turns as reserve and spend up to '
            +str(money-3*costs)+' this turn on income buildings, settlement upgrades and troops, unless you are saving for one named purchase.','actions':[]})
    generals=[c for c in state.get('characters',[]) if c.get('role')=='named_general']
    field=[c for c in generals if (c.get('leading_units') or 0)>1]
    if generals and not field:
        lines.append({'priority':1,'city':None,'finding':str(len(generals))+' family generals and no field army. Wars are won by armies that move: form at least one.','actions':[]})
    for c in generals:
        if (c.get('leading_units') or 0)>1 and c.get('order_idle') and not c.get('moving'):
            lines.append({'priority':2,'city':None,'finding':c['name']+' leads '+str(c['leading_units'])+' units and has no orders.','actions':[]})
    for c in generals:
        worn=[x for x in c.get('condition') or [] if x in ('wearied','exhausted')]
        if worn and (c.get('leading_units') or 0)>1:
            lines.append({'priority':2,'city':None,'finding':c['name']+' is '+worn[0]+' and leads '+str(c['leading_units'])+' units and loses movement every turn. Rest a turn in friendly land (end with most movement left) or give the army to a rested, vigorous general.','actions':[]})
    lines.extend(heir_findings(state,offered))
    lines.extend(diplomacy_findings(state,offered))
    lines.extend(agent_findings(state,offered))
    lines.extend(army_findings(state,offered))
    lines.extend(siege_findings(state,offered))
    lines.sort(key=lambda line:line['priority'])
    return lines[:24]


def army_findings(state,offered):
    """Concrete ways to raise and move armies: the military half of the checklist."""
    lines=[];armies={a.get('id'):a for a in state.get('armies',[])}
    goals=state.get('nearest_targets') or []
    for entry in state.get('garrison_march_catalog',[]):
        army=armies.get(entry.get('army_id')) or {}
        generals=[u['bodyguard_for']['name'] for u in army.get('units',[]) if u.get('bodyguard_for')]
        if not generals or entry.get('unit_count',0)<4:continue
        city=next((c for c in state.get('cities',[]) if c.get('id')==entry.get('city_id')),{})
        goal=min(goals,key=lambda g:distance((g['x'],g['y']),(city.get('x',0),city.get('y',0))),default=None)
        tile=min(entry.get('targets') or [],key=lambda t:distance((t['x'],t['y']),(goal['x'],goal['y'])) if goal else 0,default=None)
        if not tile:continue
        keep=2 if entry['unit_count']>6 else 1
        close=goal is not None and goal['tiles_from_nearest_own_settlement']<=20
        lines.append({'priority':1 if close else 2,'city':entry.get('city'),'finding':'Field army available: '+generals[0]+' and '+str(entry['unit_count'])+' units in '
            +str(entry.get('city'))+'. Lead it out with a garrison_march (keep the '+str(keep)+' cheapest units for order)'
            +(' toward '+goal['name']+' ('+str(goal['owner'])+', '+str(goal['tiles_from_nearest_own_settlement'])+' tiles)' if goal else '')+'.',
            'actions':[],'garrison_march':{'city_id':entry.get('city_id'),'target_x':tile['x'],'target_y':tile['y']}})
    cheap={}
    for action in offered:
        if not action.get('id','').startswith('recruit') or not action.get('soldiers') or not action.get('cost'):continue
        city=action.get('city');value=action['cost']/action['soldiers']
        if city not in cheap or value<cheap[city][0]:cheap[city]=(value,action['id'])
    if cheap:
        best=sorted(cheap.values())[:4]
        lines.append({'priority':2,'city':None,'finding':'Cheapest soldiers on offer (lowest cost per man), for filling armies with the cheap setup.','actions':[b[1] for b in best]})
    return lines


def siege_findings(state,offered):
    """Turn the siege state into a ready-or-not finding: the model should decide whether to assault,
    not scan built equipment counts or wonder whether another ram is needed."""
    lines=[]
    for army in state.get('armies',[]) or []:
        if not isinstance(army,dict):continue
        siege=army.get('siege')
        if not isinstance(siege,dict):continue
        commander=(army.get('commander') or {}).get('name')
        if not commander:continue
        settlement=siege.get('settlement')
        walls=next((c.get('walls') for c in (state.get('visible_contacts') or []) if isinstance(c,dict) and c.get('kind')=='city' and c.get('name')==settlement),None)
        ram_only=walls=='wooden_pallisade'
        built={k:int(v) for k,v in (siege.get('built') or {}).items() if isinstance(v,(int,float)) and v>0}
        usable_built={'ram':built['ram']} if (ram_only and 'ram' in built) else ({} if ram_only else built)
        def matches(action,prefix):
            desc=str(action.get('description') or '')
            return str(action.get('id','')).startswith(prefix) and commander in desc and (not settlement or settlement in desc)
        attacks=[a['id'] for a in offered if matches(a,'attack-') and a.get('siege_equipment_built')]
        if attacks and usable_built:
            equipment=', '.join(f'{k} x{v}' if v>1 else k for k,v in usable_built.items()) or 'siege equipment'
            lines.append({'priority':1,'city':None,'finding':commander+' is besieging '+str(settlement or 'a settlement')
                +' with '+equipment+' built ('+str(siege.get('build_points_per_turn'))+' build points a turn): the offered attack can assault now; more equipment is optional.',
                'actions':attacks})
        else:
            builds=[a['id'] for a in offered if matches(a,'siege_equipment-') and not a.get('already_built')]
            if builds and not usable_built:
                msg=(commander+' is besieging '+str(settlement or 'a settlement')+' (wooden_pallisade): build a ram before assaulting (ladders/towers do not spawn against palisades).'
                     if ram_only else commander+' is besieging '+str(settlement or 'a settlement')+' with no siege equipment built yet; build it before assaulting a walled settlement.')
                lines.append({'priority':3,'city':None,'finding':msg,'actions':builds[:4]})
    return lines


GRADES={'inferior':1,'average':2,'superior':3}


def doctrine_score(character):
    """The player's heir order: vigorous, then sharp, then charismatic; then younger."""
    rating=character.get('rating') or {}
    return tuple(GRADES.get(rating.get(key),0) for key in ('vigorous','sharp','charismatic'))+(-(character.get('age_estimate') or 99),)


DIPLOMACY_RANGE=8


def diplomacy_findings(state,offered):
    """Diplomats stood idle and no diplomacy was ever offered (2026-12-15: 3 diplomats in 20 factions, none moved in
    6 turns; offers need a diplomat within 8 tiles of the other faction's settlement). Name where each idle diplomat
    could negotiate, and with none, that one can be recruited. Trade rights open trade routes (the ledger's trade)."""
    relations={r['faction']:r for r in (state.get('diplomacy') or {}).get('relations',[]) if isinstance(r,dict)}
    if not relations:return []
    faction=state.get('faction');own=[(c['x'],c['y']) for c in state.get('cities',[])]
    if not own:return []
    def wanted(owner):
        r=relations.get(owner)
        if r is None or owner in (faction,20):return None
        if r.get('state')=='war':return 'ceasefire'
        if not r.get('trade_rights'):return 'trade rights'
        return None
    foreign=[]
    for known in (state.get('fog_of_war') or {}).get('known_settlements',[]):
        owner=known.get('current_owner') if known.get('currently_visible') else known.get('last_seen_owner')
        goal=wanted(owner) if owner is not None else None
        if goal:foreign.append((known['name'],known['x'],known['y'],owner,goal))
    if not foreign:return []
    name=lambda f:relations[f].get('faction_name') or str(f)
    lines=[];offered_diplomacy=any(str(a.get('id','')).startswith('diplomacy') for a in offered)
    diplomats=[c for c in state.get('characters',[]) if c.get('role')=='diplomat' and c.get('order_idle') and not c.get('moving')]
    for d in diplomats:
        near=min(foreign,key=lambda f:distance((d['x'],d['y']),(f[1],f[2])))
        tiles=distance((d['x'],d['y']),(near[1],near[2]))
        if tiles<=DIPLOMACY_RANGE and offered_diplomacy:continue
        lines.append({'priority':3,'city':None,'finding':d['name']+' (diplomat) is idle: '+near[0]+' of '+name(near[3])+' ('+near[4]+') is '+str(tiles)
                      +' tiles away; diplomacy is offered within '+str(DIPLOMACY_RANGE)+' tiles of their settlement. Trade rights open trade routes.','actions':[]})
    if not [c for c in state.get('characters',[]) if c.get('role')=='diplomat']:
        near=sorted({f[3] for f in foreign if min(distance((f[1],f[2]),o) for o in own)<=25})
        if near:
            recruit=[a['id'] for a in offered if 'agent:diplomat' in str(a.get('description',''))][:1]
            lines.append({'priority':3,'city':None,'finding':'No diplomat: neighbours without trade rights or at war: '+', '.join(name(f) for f in near)
                          +'. A diplomat within '+str(DIPLOMACY_RANGE)+' tiles of their settlement can negotiate; trade rights open trade routes.','actions':recruit})
    return lines


# Base agent wages per turn (EB data/descr_character.txt wage_base; traits can raise them).
AGENT_WAGES={'spy':100,'assassin':200,'diplomat':50}
PLURAL={'spy':'spies','assassin':'assassins','diplomat':'diplomats'}


def agent_findings(state,offered):
    """The player's rule: agents earn wages every turn, so keep few and keep them working. Spies scout, one diplomat
    usually does, and an assassin is rarely worth its wage (targets: an enemy's third-best commander or a high-influence
    diplomat; the leader and heir are well guarded)."""
    agents={role:[c for c in state.get('characters',[]) if c.get('role')==role] for role in AGENT_WAGES}
    total=sum(len(v) for v in agents.values())
    if not total:return []
    wages=sum(AGENT_WAGES[role]*len(v) for role,v in agents.items())
    idle=[c['name']+' ('+role+')' for role,v in agents.items() for c in v if c.get('order_idle') and not c.get('moving')]
    cities=len(state.get('cities',[]))
    many=[role for role,limit in (('diplomat',2),('spy',max(2,cities//3)),('assassin',1)) if len(agents[role])>limit]
    if not idle and not many:return []
    finding='Agents: '+', '.join(str(len(v))+' '+(PLURAL[role] if len(v)!=1 else role) for role,v in agents.items() if v)+', about '+str(wages)+' wages a turn.'
    if idle:finding+=' Idle: '+', '.join(idle)+': give each a task (spies scout borders and enemy armies, diplomats negotiate) or retire it.'
    if many:finding+=' More '+' and '.join(PLURAL[role] for role in many)+' than useful: recruit no more.'
    return [{'priority':3,'city':None,'finding':finding,'actions':[]}]


def heir_findings(state,offered):
    choices={a.get('character_id'):a['id'] for a in offered if a.get('id','').startswith('heir-')}
    people=[c for c in state.get('characters',[]) if c.get('role')=='named_general' and c.get('rating')]
    heir=next((c for c in people if c.get('faction_heir')),None)
    candidates=[c for c in people if c.get('id') in choices]
    if not candidates:return []
    best=max(candidates,key=doctrine_score)
    def label(c):
        r=c.get('rating') or {};return c['name']+' ('+', '.join(k+' '+str(r.get(k)) for k in ('vigorous','sharp','charismatic'))+', about '+str(c.get('age_estimate'))+')'
    if heir is not None and doctrine_score(best)[:3]<=doctrine_score(heir)[:3]:return []
    return [{'priority':2,'city':None,'finding':('No faction heir. ' if heir is None else 'Heir '+label(heir)+'. ')+'Better heir by vigorous, then sharp, then charismatic: '+label(best)+'.',
        'actions':[choices[best['id']]]}]
