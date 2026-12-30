"""The campaign report as the model reads it: the same facts in far fewer tokens.

The controller's report is built for the harness: every offered action is an
object with a 22-character hash id, null fields, its city repeated and a long
scope string copied into every entry; the building reference lists effects
for every faction. A 20-faction round was 1.63M input tokens (2026-12-10
matrix), which made each decision slow and a Sonnet round cost $3.38. This
view renders the same report for one faction:

- offered actions get short ids (b1, r3, t2 ...) and one line each, grouped
  by city; the plan's ids are mapped back before validation, so the native
  catalog, grammar check and execution are unchanged;
- null and empty fields are left out;
- a long string repeated three or more times is written once in notes and
  referenced as [nN];
- building effects and requirements limited to other factions are dropped,
  and the faction lists of the ones that apply are removed.

Nothing is summarized or chosen for the model: every offered action and
every observation field of the original report is still present.
"""
from __future__ import annotations
import collections
import re

from eb_ai.campaign.factions import FACTIONS

PREFIX={'build':'b','recruit':'r','retrain':'rt','tax':'t','demolish':'d','disband':'x','move':'m','garrison':'g',
        'attack':'a','besiege':'s','heir':'h','repair':'p'}
NOTE_MIN_CHARS=60
NOTE_MIN_REPEATS=3
FACTION_CLAUSE=re.compile(r'factions \{([^}]*)\}\s*(and\s+)?')

FORMAT=('\n\nREPORT FORMAT: the report is compact JSON. Fields that are absent are null or empty. '
        'Absent booleans are false. An army unit line is "<index> <type>: <men>m, mv <points>, upk <upkeep>". actions maps each city (or "faction" for orders not tied to a city) to one line per offered action: '
        '"<action_id> <what it does> | <field> <value> | ...". Use exactly the action_id at the start of a line. '
        'Settlement action lines are shorter: "b<n> <building> <cost> <turns>t", "r<n> <unit> <cost> <soldiers>men" (plus "<turns>t" when not 1), "rt<n> <unit> <cost>" (retrain), "t<n> <tax level>", "d<n> <building> +<refund>" (demolish), "x<n> army <id> <unit> <soldiers>men upkeep <u/t>" (disband), "an<n> <ancillary> <from> -> <to>" (ancillary transfer; effects are on characters[].ancillaries). Settlement queues are strings "<type/unit> <cost> [<men>men] [<turns>t]". previous_outcomes is history, never an offer list. '
        'unit_type_reference keys are short unit codes (u1, u2, ...); each value is <full name> | <category> | <class> | attr attributes | p primary | pa primary attributes | s secondary | sa secondary attributes | a armour | b secondary armour | h health | m morale | mnt mount | mx mount effect | f formation | costs base costs. The same codes appear in army rosters, recruit/retrain/disband lines and the not-available lists. '
        'building_effect_reference levels are lines: "<type> <level> <name>: cost <cost>, <turns>t, <smallest settlement> | <effects> | <requirements> | upgrades <next> | measured <effect seen in earlier campaigns>". '
        'A settlement\'s money line is "income <source amounts> (<trade partners>); costs <kind amounts>; net <recurring net> a turn"; public_order is "<percent>: +<what raises it> -<what lowers it>". '
        'action_notes gives fields shared by every action of a kind (by id prefix). A string written as [nN] is notes["nN"], an explanation shared by several entries. building_effect_reference '
        'lists only effects and requirements that apply to your faction. garrison_march_catalog entries carry movable_unit_indices and targets as [x,y] pairs. '
        'city tax is "<current>; can set <levels>" (comma-separated choices). fog_of_war.known_settlements entries are '
        '"<name> <x>,<y> <visible|known> [owner <id>]" (omitted owner means unknown). characters[].attributes lists only nonzero ratings '
        '(absent is 0); omitted character route_points/queued_route_segments/native_order_type are 0, omitted movement_percent_left is 100, and army_movement is omitted when equal to movement. '
        'When planning_ahead is "next_turn" or "peek_next_turn", you are planning your NEXT turn before it starts (before income arrives, constructions finish and other factions move): your orders run at turn start if still offered and affordable, invalid ones are dropped, and major changes trigger a fresh prompt; plan the whole next turn ending with end_turn, reacting to since_this_plan_was_asked when present. '
        'The harness precomputes mechanical totals for you: '
        'armies[].unit_count/men/base_upkeep, cities[].garrison_men/garrison_base_upkeep, military_summary, economy_history; '
        'use them rather than summing unit lines or counting troops yourself.\n')


def short_ids(actions:list[dict])->dict[str,str]:
    """Original action id -> short id; end_turn keeps its name."""
    counts=collections.Counter();out={}
    for action in actions:
        key=action['id']
        if key=='end_turn':out[key]=key;continue
        kind=key.split('-',1)[0]
        prefix=PREFIX.get(kind,kind[:2])
        counts[prefix]+=1;out[key]=prefix+str(counts[prefix])
    return out


def _strip(value):
    if isinstance(value,dict):
        return {k:_strip(v) for k,v in value.items() if v is not None and v is not False and v!=[] and v!={} and v!=''}
    if isinstance(value,list):return [_strip(v) for v in value]
    return value


from eb_ai.campaign.ledger import city_ledger


def _scalar(value):
    if isinstance(value,float) and value.is_integer():return str(int(value))
    if isinstance(value,(dict,list)):
        import json
        return json.dumps(value,separators=(',',':'),ensure_ascii=False)
    return str(value)


def _compact(action:dict,short:str,text:str)->str|None:
    """The short form of a settlement action (FORMAT gives the shapes); None for other kinds."""
    kind=action['id'].split('-',1)[0];used={'id','description','city','city_id','cost','soldiers','turns'}
    turns='' if action.get('turns') in (None,1) else ' '+str(action['turns'])+'t'
    if kind=='build' and text.startswith('build '):
        line=f"{short} {text[6:]} {action.get('cost')} {action.get('turns')}t"
    elif kind=='recruit' and text.startswith('recruit '):
        line=f"{short} {text[8:]} {action.get('cost')} {action.get('soldiers')}men{turns}"
    elif kind=='retrain' and text.startswith('retrain '):
        line=f"{short} {text[8:]} {action.get('cost')}"
    elif kind=='tax' and ' tax to ' in text:
        line=f"{short} {text.rsplit(' tax to ',1)[1]}";used|={'policy'}
    elif kind=='demolish' and text.startswith('Remove ') and action.get('refund') is not None:
        line=f"{short} {text[7:]} +{action['refund']}";used|={'refund'}
    elif kind=='disband' and action.get('army') is not None and action.get('unit'):
        upkeep=f" upkeep {action['base_upkeep']}" if action.get('base_upkeep') is not None else ''
        line=f"{short} army {action['army']} {action['unit']} {action.get('soldiers')}men{upkeep}"
        used|={'army','unit','base_upkeep'}
    elif kind=='ancillary' and text.startswith('Give ') and ' from ' in text and ' to ' in text:
        body=text[5:]
        item,_,rest=body.partition(' from ')
        item_name=item.split(' (',1)[0]
        giver,_,receiver=rest.rpartition(' to ')
        line=f"{short} {item_name} {giver} -> {receiver}"
    else:return None
    extra=[f'{k} {_scalar(v)}' for k,v in action.items() if k not in used and v is not None and v!=[] and v!={}]
    return ' | '.join([line,*extra])


def _line(action:dict,short:str)->str:
    text=action.get('description') or action['id']
    city=action.get('city')
    if city and text.endswith(' in '+city):text=text[:-len(' in '+city)]
    if city and text.endswith(' from '+city):text=text[:-len(' from '+city)]
    compact=_compact(action,short,text)
    if compact is not None:return compact
    def said(k,v):
        # A value the description already states (the unit of a disband, its soldiers, its army).
        if isinstance(v,str):return v in text
        return isinstance(v,int) and not isinstance(v,bool) and re.search(r'\b'+str(v)+r'\b',text) and k in text
    fields=[f'{k} {_scalar(v)}' for k,v in action.items()
            if k not in ('id','description','city','city_id') and v is not None and v!=[] and v!={}
            and not (k=='cost' and v==0) and not said(k,v)]
    return ' | '.join([short+' '+text,*fields])


CHARACTER_ZERO_DEFAULTS=('route_points','queued_route_segments','native_order_type')


def _character(character):
    """One character without default zeros or repeated army movement; subject fields are documented in FORMAT."""
    if not isinstance(character,dict):return character
    out=dict(character);attrs=out.get('attributes')
    if isinstance(attrs,dict):
        nonzero={k:v for k,v in attrs.items() if v not in (0,None)}
        if nonzero:out['attributes']=nonzero
        else:out.pop('attributes',None)
    for key in CHARACTER_ZERO_DEFAULTS:
        if out.get(key)==0:out.pop(key,None)
    if out.get('movement_percent_left')==100:out.pop('movement_percent_left',None)
    if out.get('army_movement')==out.get('movement'):out.pop('army_movement',None)
    return out


def _contact(contact):
    """Compact visible contact: omit empty/unknown military_intel boilerplate and zero counters."""
    if not isinstance(contact,dict):return contact
    out=dict(contact);intel=contact.get('military_intel')
    if isinstance(intel,dict):
        intel={k:v for k,v in intel.items() if k!='source' and v not in (None,False,'',[],{})}
        if set(intel)<={'native_army_level'} and intel.get('native_army_level',-1)<0:out.pop('military_intel',None)
        elif intel:out['military_intel']=intel
        else:out.pop('military_intel',None)
    if out.get('siege_count')==0:out.pop('siege_count',None)
    out.pop('region',None)
    return out


def _queue_item(item):
    if not isinstance(item,dict):return item
    name=item.get('type') or item.get('unit')
    parts=[]
    if name is not None:parts.append(str(name))
    if item.get('original_quote_cost') is not None:parts.append(str(item['original_quote_cost']))
    if item.get('soldiers') is not None:parts.append(str(item['soldiers'])+'men')
    turns=item.get('quoted_total_turns')
    if turns not in (None,1):parts.append(str(turns)+'t')
    known={'type','unit','original_quote_cost','soldiers','quoted_total_turns','operation_raw','kind','target_level'}
    extra={k:v for k,v in item.items() if k not in known and v not in (None,False,0,'',[],{})}
    if item.get('target_level') not in (None,0):extra={'level':item['target_level'],**extra}
    line=' '.join(parts)
    return line+(' '+_scalar(extra) if extra else '') if line else item


def _city(city:dict,faction:int)->dict:
    city=dict(city)
    if isinstance(city.get('queues'),dict):
        city['queues']={kind:[_queue_item(i) for i in items] if isinstance(items,list) else items
                        for kind,items in city['queues'].items() if items}
    if isinstance(city.get('buildings'),list):
        rows=[]
        for b in city['buildings']:
            if not isinstance(b,dict) or 'type' not in b:rows.append(b);continue
            extra={k:v for k,v in b.items() if k not in ('type','level','health_raw','original_faction_id')}
            # A pristine level-0 placeholder has no active effect; repairs/builds are offered elsewhere.
            if b.get('level')==0 and b.get('health_raw') in (None,100) and b.get('original_faction_id') in (None,faction) and not extra:continue
            row=f"{b['type']} {b.get('level')}"
            if b.get('health_raw') not in (None,100):row+=f" health {b['health_raw']}%"
            if b.get('original_faction_id') not in (None,faction):row+=f" (built by faction {b['original_faction_id']})"
            rows.append(row+(' '+_scalar(extra) if extra else ''))
        city['buildings']=rows
    ledger=city_ledger(city)
    for raw in ('ledger_lines','last_ledger_lines','order_lines','trade_partners','sea_trade_partners','trade_map_matches_audit'):city.pop(raw,None)
    economy=city.get('economy')
    if isinstance(economy,dict):
        # The itemized ledger replaces the game's own totals (campaign_ledger); keep population and order.
        city['economy']={k:v for k,v in economy.items() if k in ('population','last_population','public_order_percent')} if ledger else \
            {k:v for k,v in economy.items() if not (k.endswith('_expense') and v==0) and not (k.endswith('_income') and v==0)}
    if ledger:
        city['money']=_money_line(ledger)
        order=ledger.get('public_order')
        if isinstance(city.get('economy'),dict) and order is not None:
            percent=city['economy'].pop('public_order_percent',None)
            parts=[f'+{k} {v}' for k,v in order['raising'].items()]+[f'-{k} {v}' for k,v in order['lowering'].items()]
            city['public_order']=f"{percent}%"+(': '+' '.join(parts) if parts else '')
        if isinstance(city.get('economy'),dict) and city['economy'].get('last_population')==city['economy'].get('population'):
            city['economy'].pop('last_population',None)
    if isinstance(city.get('build_not_available_now'),list):
        city['build_not_available_now']=', '.join(f"{b.get('type')} {b.get('level')} {b.get('cost')}" if isinstance(b,dict) else str(b) for b in city['build_not_available_now'])
    for key in ('recruit_not_available_now','retrain_not_available_now','repair_not_available_now'):
        if isinstance(city.get(key),list):city[key]=', '.join(str(u) if not isinstance(u,dict) else ' '.join(str(v) for v in u.values()) for u in city[key])
    if isinstance(city.get('buildings'),list):city['buildings']=', '.join(str(b) for b in city['buildings'])
    # Zero counters, the stock "nothing to repair" text and the internal region index say nothing to the model.
    for key in ('siege_count','siege_duration','build_queue','recruit_queue','retrain_queue','repair_queue'):
        if city.get(key)==0:city.pop(key)
    if city.get('repair_unavailable')=='no damaged building':city.pop('repair_unavailable')
    city.pop('region_id',None)
    if isinstance(city.get('queues'),dict):
        city['queues']={k:v for k,v in city['queues'].items() if v}
        if not city['queues']:city.pop('queues')
    tax=city.get('tax')
    if isinstance(tax,dict) and isinstance(tax.get('options'),list):
        names={o.get('level'):o.get('name') for o in tax['options']}
        current=names.get(tax.get('current_level'),tax.get('current_level'))
        can_set=[o.get('name') for o in tax['options'] if o.get('enabled') and o.get('level')!=tax.get('current_level')]
        city['tax']=str(current)+'; can set '+', '.join(str(x) for x in can_set)
        if city.get('tax_level_raw')==tax.get('current_level'):city.pop('tax_level_raw',None)
    return city


UNIT_FIELDS=(('category',''),('class',''),('attributes','attr '),('stat_pri','p '),('stat_pri_attr','pa '),
             ('stat_sec','s '),('stat_sec_attr','sa '),('stat_pri_armour','a '),('stat_sec_armour','b '),
             ('stat_health','h '),('stat_mental','m '),('mount','mnt '),('mount_effect','mx '),('formation','f '))


def _unit_line(unit):
    """One unit type as a compact line of its EDU fields (labels in FORMAT); base_costs replaces the repeated stat_cost."""
    if not isinstance(unit,dict) or 'base_costs' not in unit or set(unit)-{k for k,_ in UNIT_FIELDS}-{'base_costs','stat_cost'}:return unit
    parts=[label+re.sub(r'\s*,\s*',',',str(unit[k]).strip()) for k,label in UNIT_FIELDS if unit.get(k) not in (None,'','no')]
    costs=unit.get('base_costs')
    if isinstance(costs,dict):parts.append('costs '+', '.join(f'{k} {v}' for k,v in costs.items()))
    return ' | '.join(parts)


def _money_line(ledger:dict)->str:
    trade=ledger.get('trade_by_partner')
    partners=(' ('+', '.join(f'{k} {v}' for k,v in trade.items())+(f"; partner rows sum {ledger['trade_partner_rows_cover']}" if 'trade_partner_rows_cover' in ledger else '')+')') if trade else ''
    income=', '.join(f'{k} {v}'+(partners if k=='trade' else '') for k,v in ledger['income'].items()) or 'none'
    costs=', '.join(f'{k} {v}' for k,v in ledger['costs'].items()) or 'none'
    line=f"income {income}; costs {costs}; net {ledger['recurring_net']} a turn"
    if 'last_turn_recurring_net' in ledger:line+=f" (last turn {ledger['last_turn_recurring_net']})"
    if ledger.get('one_off_this_turn'):line+='; this turn once: '+', '.join(f'{k} {v}' for k,v in ledger['one_off_this_turn'].items())
    return line


def _army(army:dict,reference:dict|None=None)->dict:
    """One line per unit: index, type, men, movement and upkeep; category and class are in unit_type_reference.
    Mechanical totals (unit_count, men, base_upkeep) are precomputed so the model need not sum unit lines."""
    army=dict(army)
    if not army.get('fort_garrison'):
        army.pop('fort_x',None);army.pop('fort_y',None)
    if isinstance(army.get('units'),list):
        rows=[];count=0;men=0;base_upkeep=0
        for u in army['units']:
            if not isinstance(u,dict) or 'type' not in u:rows.append(u);continue
            count+=1
            soldiers=u.get('campaign_soldiers')
            if isinstance(soldiers,(int,float)):men+=int(soldiers)
            row=f"{u.get('index')} {u['type']}: {u.get('campaign_soldiers')}m"
            if u.get('movement_points') is not None:row+=f", mv {_scalar(u['movement_points'])}"
            upkeep=(((reference or {}).get(u['type']) or {}).get('base_costs') or {}).get('upkeep')
            if upkeep is not None:
                row+=f", upk {upkeep}"
                if isinstance(upkeep,(int,float)):base_upkeep+=int(upkeep)
            extra={k:v for k,v in u.items() if k not in ('index','type','category','class','campaign_soldiers','movement_points')
                   and v is not None and v is not False}
            rows.append(row+(' '+_scalar(extra) if extra else ''))
        army['units']=rows
        army['unit_count']=count;army['men']=men;army['base_upkeep']=base_upkeep
    return army


def _military_summary(view:dict)->dict:
    """Faction totals calculated from the report: no troop or upkeep arithmetic is left to the model."""
    armies=[a for a in view.get('armies') or [] if isinstance(a,dict)]
    field=[];garrison=[];other=[]
    for army in armies:
        loc=army.get('location') if isinstance(army.get('location'),dict) else {}
        kind=loc.get('kind')
        (field if kind=='field' else garrison if kind=='city_garrison' else other).append(army)
    def total(rows,key):return sum(int(r.get(key) or 0) for r in rows if isinstance(r.get(key),(int,float)))
    summary={'field_armies':len(field),'field_units':total(field,'unit_count'),'field_men':total(field,'men'),
             'field_base_upkeep':total(field,'base_upkeep'),'garrison_armies':len(garrison),'garrison_men':total(garrison,'men'),
             'garrison_base_upkeep':total(garrison,'base_upkeep'),'total_men':total(armies,'men'),'total_base_upkeep':total(armies,'base_upkeep')}
    if other:summary['other_armies']=len(other)
    roles={}
    for character in view.get('characters') or []:
        if isinstance(character,dict) and character.get('role') in ('spy','assassin','diplomat'):
            role=character['role'];roles[role]=roles.get(role,0)+1
    if roles:summary['agents']=roles
    generals=[c for c in view.get('characters') or [] if isinstance(c,dict) and c.get('role')=='named_general']
    summary['generals']=len(generals)
    summary['field_generals']=sum(1 for c in generals if (c.get('leading_units') or 0)>1)
    victory=view.get('long_term_victory')
    if isinstance(victory,dict) and isinstance(victory.get('required_settlements_not_owned'),list):
        summary['victory_required_not_owned']=len(victory['required_settlements_not_owned'])
    sieges=[]
    for army in field:
        siege=army.get('siege')
        if not isinstance(siege,dict):continue
        built={k:v for k,v in (siege.get('built') or {}).items() if isinstance(v,int) and v>0}
        sieges.append({'army_id':army.get('id'),'commander':(army.get('commander') or {}).get('name'),
                       'settlement':siege.get('settlement'),'turns_besieged':siege.get('turns_besieged'),
                       'build_points_per_turn':siege.get('build_points_per_turn'),'built':built,
                       'equipment_costs':siege.get('equipment_costs')})
    if sieges:summary['active_sieges']=sieges
    return summary


VICTORY_REDUNDANT=('script_conditions','description','effects_description','assignment_triggers','grounding')


def _victory(objective:dict)->dict:
    """Victory conditions without the script text that repeats required_settlements and destroy_or_outlast."""
    objective={k:v for k,v in objective.items() if k not in VICTORY_REDUNDANT}
    labels=objective.pop('engine_faction_labels',None) or {}
    if isinstance(objective.get('destroy_or_outlast'),list):
        objective['destroy_or_outlast']=[labels.get(n,n) for n in objective['destroy_or_outlast']]
    required,owned=objective.get('required_settlements'),objective.get('owned_required_settlements')
    if isinstance(required,list) and isinstance(owned,list):
        have={n.replace('_',' ') for n in owned}
        objective['required_settlements_not_owned']=[n for n in required if n.replace('_',' ') not in have]
        objective.pop('required_settlements')
    traits=objective.get('current_leader_traits')
    if isinstance(traits,dict):
        # Keep only the victory condition trait entry (and non-observed phase if any), not 50+ internal EB traits.
        trait_name=objective.get('trait')
        raw_traits=traits.get('traits') if isinstance(traits.get('traits'),dict) else {}
        compact={}
        if trait_name and trait_name in raw_traits:compact['traits']={trait_name:raw_traits[trait_name]}
        if traits.get('phase') not in (None,'observed'):compact['phase']=traits['phase']
        if compact:objective['current_leader_traits']=compact
        else:objective.pop('current_leader_traits',None)
    return objective


def _shared_fields(actions:list[dict])->dict[str,dict]:
    """Per action kind, the fields every action of that kind has with one and the same value."""
    kinds:dict[str,list[dict]]={}
    for action in actions:kinds.setdefault(action['id'].split('-',1)[0],[]).append(action)
    out={}
    for kind,group in kinds.items():
        if len(group)<2:continue
        same={k:v for k,v in group[0].items() if k not in ('id','description','city','city_id','cost') and
              isinstance(v,str) and all(a.get(k)==v for a in group)}
        if same:out[kind]=same
    return out


def _actions(actions:list[dict],ids:dict[str,str])->tuple[dict[str,list[str]],dict]:
    shared=_shared_fields(actions)
    grouped:dict[str,list[str]]={}
    for action in actions:
        common=shared.get(action['id'].split('-',1)[0],{})
        grouped.setdefault(action.get('city') or 'faction',[]).append(
            _line({k:v for k,v in action.items() if k not in common},ids[action['id']]))
    notes={PREFIX.get(kind,kind[:2])+' ('+kind+')':fields for kind,fields in shared.items()}
    return grouped,notes


def _faction_clause(text:str,faction:str)->str|None:
    """The text without its faction clauses, or None when a clause excludes this faction."""
    for match in FACTION_CLAUSE.finditer(text):
        names={n.strip() for n in match.group(1).split(',') if n.strip()}
        if faction not in names:return None
    text=FACTION_CLAUSE.sub('',text)
    text=re.sub(r'\brequires\s*$','',text).strip()
    return re.sub(r'\s+',' ',text)


def _buildings(reference:dict,faction:str)->dict:
    levels=[]
    for level in reference.get('levels',[]):
        level=dict(level)
        requirement=level.get('requirements')
        if isinstance(requirement,str):
            kept=_faction_clause(requirement,faction)
            level['requirements']=kept if kept is not None else 'not buildable by your faction'
            if level['requirements'] in ('','requires'):level.pop('requirements')
        for key in ('capability','faction_capability'):
            if isinstance(level.get(key),list):
                level[key]=[c for c in (_faction_clause(c,faction) if isinstance(c,str) else c for c in level[key]) if c]
        levels.append(_building_line(level))
    return {**reference,'levels':levels}


def _building_line(level:dict)->str|dict:
    """One building level as a line: "<type> <level> <name>: cost <c>, <turns>t, <settlement_min> | <capability> | requires
    ... | upgrades ... | measured ..." (FORMAT); a level with unknown fields stays an object."""
    known={'type','level','name','requirements','cost','construction','settlement_min','upgrades','capability','faction_capability',
           'measured_in_earlier_campaigns'}
    if not isinstance(level,dict) or set(level)-known:return level
    head=f"{level.get('type')} {level.get('level')} {level.get('name')}: cost {level.get('cost')}, {level.get('construction')}t"
    if level.get('settlement_min'):head+=', '+str(level['settlement_min'])
    parts=[head]
    effects=[*(level.get('capability') or []),*(level.get('faction_capability') or [])]
    if effects:parts.append('; '.join(str(e) for e in effects))
    if level.get('requirements'):parts.append(str(level['requirements']))
    if level.get('upgrades'):parts.append('upgrades '+', '.join(level['upgrades']))
    if level.get('measured_in_earlier_campaigns'):parts.append('measured '+_scalar(level['measured_in_earlier_campaigns']))
    return re.sub(r'\s*,\s*',',',' | '.join(parts))


DIPLOMACY_MESSAGE_LIMIT=240
DIPLOMACY_RECENT_MESSAGES=4


def _short_diplomacy_message(value):
    if isinstance(value,str) and len(value)>DIPLOMACY_MESSAGE_LIMIT:return value[:DIPLOMACY_MESSAGE_LIMIT-3]+'...'
    return value


def _diplomacy_entry(entry,*,keep_message=True):
    if not isinstance(entry,dict):return entry
    out={k:v for k,v in entry.items() if k not in ('id','owner','native_state_verified','human_diplomacy_answer','talk')}
    if keep_message:
        ans=entry.get('human_diplomacy_answer')
        if isinstance(ans,dict) and ans.get('message') and 'message' not in out:
            out['message']=ans['message']
        if 'message' in out:out['message']=_short_diplomacy_message(out['message'])
    else:
        out.pop('message',None)
    talk=entry.get('talk')
    if isinstance(talk,dict):
        compact={}
        if talk.get('envoy_influence') is not None:compact['envoy_influence']=talk['envoy_influence']
        offer=talk.get('offer')
        if isinstance(offer,dict):
            if offer.get('option') is not None:compact['option']=offer['option']
            if keep_message and offer.get('message'):compact['offer_message']=_short_diplomacy_message(offer['message'])
        reply=talk.get('reply')
        if isinstance(reply,dict):
            item={k:v for k,v in (('choice',reply.get('choice')),('counter_option',reply.get('counter_option'))) if v not in (None,'none')}
            if keep_message and reply.get('message'):item['message']=_short_diplomacy_message(reply['message'])
            if item:compact['reply']=item
        final=talk.get('final')
        if isinstance(final,dict):
            compact['final']={k:v for k,v in (('choice',final.get('choice')),('terms',final.get('terms'))) if v not in (None,[])}
        if compact:out['talk']=compact
    if isinstance(out.get('terms'),list):
        terms=[]
        for term in out['terms']:
            if isinstance(term,dict):
                label=term.get('label')
                if label is None:terms.append(term);continue
                text=str(label)
                if term.get('amount') is not None:text+=' '+str(term['amount'])
                if term.get('side'):text+=' (other side)' if term['side']==1 else ''
                terms.append(text)
            else:terms.append(term)
        out['terms']=terms
    return out


def _line_values(view):
    """Field values inside action lines also count as repeated strings."""
    out=[]
    for lines in (view.get('actions') or {}).values():
        for line in lines:
            for part in line.split(' | ')[1:]:
                if ' ' in part:out.append(part.split(' ',1)[1])
    return out


STATIC_PREFIX_KEYS=('mode','faction','faction_name','faction_description','faction_rulebook',
                    'unit_type_reference','building_effect_reference')
# Slow-changing dynamic fields placed immediately after STATIC_PREFIX_KEYS (before per-decision volatile
# fields like advisor, money, cities, actions) so intra-turn replans and quiet turns keep longer KV prefixes.
SLOW_DYNAMIC_KEYS=('long_term_victory','diplomacy','private_diplomatic_history',
                   'city_policies','standing_orders','since_your_last_turn','strategic_memory',
                   'economy_history','fog_of_war')


def _apply_unit_codes(view:dict):
    """Replace long repeated unit names with short codes (u1, u2, ...) and put the name once in
    unit_type_reference, preserving insertion order so append-only references never shift earlier codes."""
    reference=view.get('unit_type_reference')
    if not isinstance(reference,dict) or not reference:return view
    names=[name for name in reference if isinstance(name,str) and name]
    if not names:return view
    codes={name:'u'+str(i+1) for i,name in enumerate(names)}
    ordered=sorted(names,key=len,reverse=True)
    skip={'unit_type_reference','faction_description','faction_rulebook','building_effect_reference'}
    def replace(value):
        if isinstance(value,str):
            for name in ordered:
                if name in value:value=value.replace(name,codes[name])
            return value
        if isinstance(value,dict):return {k:replace(v) for k,v in value.items()}
        if isinstance(value,list):return [replace(v) for v in value]
        return value
    out={}
    for key,value in view.items():
        if key=='unit_type_reference':
            converted={}
            for name in names:
                line=value[name]
                converted[codes[name]]=name+' | '+(_scalar(line) if not isinstance(line,str) else line)
            out[key]=converted
        elif key in skip:out[key]=value
        else:out[key]=replace(value)
    return out


WIRE_ACTION_ID=re.compile(r'\b([a-z_]+)-[0-9a-f]{16}\b')


PAST_OUTCOME_NOISE=frozenset({'action_id','characters_after','request','faction_before','turn_before',
    'faction_after','turn_after','thread','serial','test_human_ends','test_human_end_limit','save_sequence',
    'end_turn_blocked','actor_balance','actor_balance_after'})


def _past_outcomes(value):
    """Previous-turn outcomes without raw wire action ids or redundant repeated rosters: they are history,
    not current offers. The model once copied an executed attack-<hash> from previous_outcomes into an
    ahead plan, where it was no longer offered and the call failed with no usable order. Native move
    results repeat the whole character roster after every order (8 x 2.5 KB in one Carthage turn) while
    the fresh current characters list is already in the same report."""
    if isinstance(value,dict):
        return {k:_past_outcomes(v) for k,v in value.items() if k not in PAST_OUTCOME_NOISE}
    if isinstance(value,list):return [_past_outcomes(v) for v in value]
    if isinstance(value,str):return WIRE_ACTION_ID.sub(lambda m:m.group(1),value)
    return value


def model_view(context:dict)->tuple[dict,dict[str,str]]:
    """(compact report, short id -> original id) for one decision.

    Keys are ordered strictly for prefix prompt caching: static / slow-changing
    per-faction reference fields (STATIC_PREFIX_KEYS, deterministically sorted)
    come first and are never rewritten by turn-varying [nN] notes; all per-turn
    dynamic observations and offered actions follow."""
    actions=context.get('actions') or []
    ids=short_ids(actions)
    back={s:o for o,s in ids.items()}
    def rename(value):
        if isinstance(value,dict):return {k:rename(v) for k,v in value.items()}
        if isinstance(value,list):return [rename(v) for v in value]
        if isinstance(value,str) and value in ids:return ids[value]
        return value
    view={k:rename(v) for k,v in context.items() if k not in ('actions','treasury_raw')}
    if isinstance(view.get('previous_outcomes'),list):view['previous_outcomes']=_past_outcomes(view['previous_outcomes'])
    faction=context.get('faction')
    if isinstance(view.get('building_effect_reference'),dict) and isinstance(faction,int) and 0<=faction<len(FACTIONS):
        view['building_effect_reference']=_buildings(view['building_effect_reference'],FACTIONS[faction][0])
    if isinstance(view.get('cities'),list):view['cities']=[_city(c,faction) if isinstance(c,dict) else c for c in view['cities']]
    if isinstance(view.get('armies'),list):
        reference=view.get('unit_type_reference') if isinstance(view.get('unit_type_reference'),dict) else None
        view['armies']=[_army(a,reference) if isinstance(a,dict) else a for a in view['armies']]
        cities_by_id={c.get('id'):c for c in view.get('cities') or [] if isinstance(c,dict)}
        for army in view['armies']:
            if not isinstance(army,dict):continue
            location=army.get('location') if isinstance(army.get('location'),dict) else {}
            if location.get('kind')!='city_garrison':continue
            city=cities_by_id.get(location.get('city_id'))
            if city is None:continue
            city['garrison_men']=int(city.get('garrison_men') or 0)+int(army.get('men') or 0)
            city['garrison_base_upkeep']=int(city.get('garrison_base_upkeep') or 0)+int(army.get('base_upkeep') or 0)
    if isinstance(view.get('unit_type_reference'),dict):
        # stat_cost repeats base_costs field by field; unit codes in _apply_unit_codes sort the reference deterministically.
        view['unit_type_reference']={n:_unit_line(view['unit_type_reference'][n]) for n in view['unit_type_reference']}
    if isinstance(view.get('garrison_march_catalog'),list):
        catalog=[]
        for entry in view['garrison_march_catalog']:
            if not isinstance(entry,dict):catalog.append(entry);continue
            row=dict(entry)
            if isinstance(row.get('targets'),list):row['targets']=[[t['x'],t['y']] if isinstance(t,dict) else t for t in row['targets']]
            catalog.append(row)
        view['garrison_march_catalog']=catalog
    if isinstance(view.get('long_term_victory'),dict):view['long_term_victory']=_victory(view['long_term_victory'])
    if isinstance(view.get('fog_of_war'),dict):
        fog={k:v for k,v in view['fog_of_war'].items() if k not in ('type','request','ok','faction')}
        if isinstance(fog.get('known_settlements'),list):
            rows=[]
            for entry in fog['known_settlements']:
                if not isinstance(entry,dict):
                    rows.append(entry);continue
                owner=entry.get('current_owner')
                vis='visible' if entry.get('currently_visible') else 'known'
                label=str(entry.get('name'))+' '+str(entry.get('x'))+','+str(entry.get('y'))+' '+vis
                if owner is not None:label+=' owner '+str(owner)
                last=entry.get('last_seen_turn')
                if last is not None:label+=' last '+str(last)
                rows.append(label+(' ' + str(entry['note']) if entry.get('note') else ''))
            fog['known_settlements']=rows
        view['fog_of_war']=fog
    if isinstance(view.get('private_diplomatic_history'),list):
        recent=view['private_diplomatic_history'][-16:]
        cutoff=max(0,len(recent)-DIPLOMACY_RECENT_MESSAGES)
        view['private_diplomatic_history']=[_diplomacy_entry(e,keep_message=(i>=cutoff)) for i,e in enumerate(recent)]
    if isinstance(view.get('planning_ahead'),str):
        from eb_ai.campaign.ahead import PLANNING_AHEAD,PEEKING_AHEAD
        if view['planning_ahead']==PLANNING_AHEAD:view['planning_ahead']='next_turn'
        elif view['planning_ahead']==PEEKING_AHEAD:view['planning_ahead']='peek_next_turn'
    if isinstance(view.get('visible_contacts'),list):
        view['visible_contacts']=[_contact(c) for c in view['visible_contacts']]
    if isinstance(view.get('characters'),list):
        view['characters']=[_character(c) for c in view['characters']]
    if isinstance(view.get('armies'),list) or isinstance(view.get('cities'),list):
        view['military_summary']=_military_summary(view)
    view['actions'],common=_actions(actions,ids)
    if common:view['action_notes']=common
    view=_strip(view)
    view=_apply_unit_codes(view)
    static_part={k:view[k] for k in STATIC_PREFIX_KEYS if k in view}
    slow_part={k:view[k] for k in SLOW_DYNAMIC_KEYS if k in view}
    fast_part={k:v for k,v in view.items() if k not in STATIC_PREFIX_KEYS and k not in SLOW_DYNAMIC_KEYS}
    # Repeated long values inside the fast-changing tail join notes, leaving static_part and
    # slow_part byte-identical across intra-turn replans and quiet turns for prefix caching.
    extra=collections.Counter(v for v in _line_values(fast_part) if len(v)>=NOTE_MIN_CHARS)
    fast_part=_notes_with(fast_part,extra)
    return {**static_part,**slow_part,**fast_part},back


def _notes_with(view,extra:collections.Counter):
    counts=collections.Counter(extra)
    def count(value):
        if isinstance(value,dict):
            for v in value.values():count(v)
        elif isinstance(value,list):
            for v in value:count(v)
        elif isinstance(value,str) and len(value)>=NOTE_MIN_CHARS and ' | ' not in value:counts[value]+=1
    count(view)
    shared=[text for text,n in counts.most_common() if n>=NOTE_MIN_REPEATS]
    if not shared:return view
    names={text:'n'+str(i) for i,text in enumerate(shared,1)}
    def part(p):
        key,_,value=p.partition(' ')
        return key+' ['+names[value]+']' if value in names else p
    def replace(value):
        if isinstance(value,dict):return {k:replace(v) for k,v in value.items()}
        if isinstance(value,list):return [replace(v) for v in value]
        if isinstance(value,str):
            if value in names:return '['+names[value]+']'
            if ' | ' in value:
                head,*fields=value.split(' | ')
                return ' | '.join([head,*map(part,fields)])
        return value
    return {'notes':{n:t for t,n in names.items()},**replace(view)}
