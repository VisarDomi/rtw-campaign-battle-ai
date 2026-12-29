"""Player-level game knowledge for the campaign model, grounded in the installed mod.

Two parts reach the model: SHARED rules that hold for every faction, and one
generated brief per faction (government ladder, best buildings per goal,
temples, military buildings). Every number quoted in SHARED is bound to an
anchor in the mod files; a changed mod fails the build instead of silently
teaching stale rules. Engine facts that are not in the files carry their
source in SOURCES.
"""
import hashlib
import re
from pathlib import Path

from eb_ai.campaign.buildings import block,extract
from eb_ai.campaign.factions import FACTIONS
from eb_ai.campaign.objectives import decode

TIERS=('village','town','large_town','city','large_city','huge_city')
TIER_POPULATION={1:0,2:2000,3:6000,4:12000,5:24000}
GOVERNMENT_ORDER=('gov_feeder','govnomad','gov4','gov3','gov2','govparthian','gov1')
# Dol Guldur, "The Complete EDB Guide" (forums.totalwar.org t-50439).
NO_EFFECT=('population_loyalty_bonus','recruits_morale_bonus','construction_cost_bonus_military','construction_time_bonus_military')
SOURCES={
    'settlement_tiers':'Upgrade offers in retained private campaign states: enabled from 2,000, 6,000, 12,000 and 24,000 inhabitants.',
    'capability_units':'Dol Guldur, The Complete EDB Guide, forums.totalwar.org t-50439: happiness, law and health 5% per point; growth 0.5%; trade base income 10% of land trade and sea exports; negative law/happiness/growth only cancel positive bonuses.',
    'no_effect':'Same guide: population_loyalty_bonus "does not appear to work", recruits_morale_bonus "does not seem to work", construction cost/time bonus military "does not seem to work"; matches the player\'s own observation.',
    'riots':'Player observation in EB 1.2 (docs/player-doctrine.md), not from the files.',
    'tax_steps':'Measured 2026-11-17 over 499 tax orders in private runs (settlement levels 1-4): the native recalculated public order moved by -30 (low to normal), -20 (normal to high), -20 (high to very high), within 5 points.',
    'local_rules':'reports/script-local-faction-audit.json: a model faction is the local faction in its own turn.'}

# (file, pattern, expected groups). The pattern must match exactly once.
ANCHORS=(
    ('traits',r'Trait FriendlyTerritory\b.*?Effect MovementPoints\s+(-?\d+)',('4',)),
    ('traits',r'Trait EnemyTerritory\b.*?Effect MovementPoints\s+(-?\d+)',('-4',)),
    ('traits',r'Trait WinterEffects\b.*?Effect MovementPoints\s+(-?\d+)',('-9',)),
    ('traits',r'Trait Rested\b.*?Effect MovementPoints\s+(-?\d+)',('2',)),
    ('traits',r'Trigger forced_marching_flag_set_cavalry_general_has_infantry\b.*?RemainingMPPercentage < (\d+)',('32',)),
    ('traits',r'Trigger forced_marching_flag_set_cavalry_general_has_no_infantry\b.*?RemainingMPPercentage < (\d+)',('10',)),
    ('traits',r'Trigger forcedmarching_not_high_energy\b.*?Trait EnergyRating < (\d+).*?Affects Tired\s+1\s+Chance\s+(\d+)',('3','75')),
    ('traits',r'Trigger resting_recovers_energy\b.*?RemainingMPPercentage > (\d+)',('75',)),
    ('traits',r'Trait Tired\b.*?Level Tired\b.*?Effect MovementPoints\s+(-?\d+).*?Level Exhausted\b.*?Effect MovementPoints\s+(-?\d+)',('-1','-5')),
    ('traits',r'Trigger Army_PoorlySupplied_while_campaigning\b.*?InEnemyLands.*?Affects PoorlySupplied\s+(\d+)\s+Chance\s+(\d+)',('1','90')),
    ('traits',r'Trigger Army_PoorlySupplied_while_campaigning_cold_winter\b.*?Affects PoorlySupplied\s+(\d+)\s+Chance\s+(\d+)',('2','100')),
    ('traits',r'Trait PoorlySupplied\b.*?Level Poorly_Supplied\b.*?Threshold\s+(\d+).*?Level Very_Poorly_Supplied\b.*?Threshold\s+(\d+).*?Level Extremely_Poorly_Supplied\b.*?Threshold\s+(\d+)',('4','8','12')),
    ('traits',r'Trait TurnsAlive\b.*?Level Youth\b.*?Effect MovementPoints\s+(-?\d+).*?Level Middle_Aged\b.*?Threshold\s+(\d+)',('2','96')),
    ('traits',r'Trait Type4Governor\b.*?Effect MovementPoints\s+(-?\d+)',('-8',)),
    ('traits',r'Trigger governing2_high_taxes_low_loyalty_equals_CivilDisturbance\b.*?GovernorTaxLevel > (\w+).*?GovernorLoyaltyLevel < (\w+)',('tax_normal','loyalty_disillusioned')),
    ('traits',r'Trait CivilDisturbance\b.*?Level Civil_Disturbance2\b.*?Effect Unrest\s+(\d+)',('15',)),
    ('traits',r'Trait Impostor\b.*?Level Impostor_1\b.*?Effect Unrest\s+(\d+)',('4',)),
    ('ancillaries',r'Ancillary chirurgeon\b.*?Effect BattleSurgery\s+(\d+)',('10',)),
    ('ancillaries',r'Ancillary doctor\b.*?Effect BattleSurgery\s+(\d+)',('5',)),
    ('characters',r'type\s+named character\b.*?wage_base\s+(\d+)',('200',)),
    ('characters',r'type\s+spy\b.*?wage_base\s+(\d+)',('100',)),
    ('characters',r'type\s+assassin\b.*?wage_base\s+(\d+)',('200',)),
    ('characters',r'type\s+diplomat\b.*?wage_base\s+(\d+)',('50',)),
)

SHARED='''GAME RULES YOU PLAY UNDER (Europa Barbarorum 1.2). You play by the human player's rules: no hidden help, and every penalty below applies to you.

GOALS. Long term: your victory conditions (long_term_victory). Mid term, the next 10-20 turns: a positive income, every settlement with a real government, your capital and homeland growing toward the next tier, one field army strong enough to take the next settlement you need. Short term, this turn: fix what is broken (no government, riots, deficit, a siege), then spend. Money in the treasury wins nothing: beyond a reserve for emergencies and for one named purchase you are saving for, put it into buildings and troops every turn. Holding more than about three turns of total expenses with nothing queued is a mistake.

SETTLEMENT TIERS follow the governor's building (core_building): tier 1 below 2,000 people, tier 2 from 2,000, tier 3 from 6,000, tier 4 from 12,000, tier 5 from 24,000. When the population reaches the next threshold the core_building upgrade is offered: take it first, it unlocks that tier's buildings. settlement_level in your data is this tier.

GOVERNMENT comes first. A settlement with no government building, or only the placeholder (government level 0), can build almost nothing. After a capture the old government is destroyed: build the cheap placeholder, then choose a government type. The type decides which buildings and troops that settlement can ever have (your faction brief lists what each type opens). Higher types need the right region status (hinterland_precursor: 1 outlying, 2 expansion, 3 homeland).

PUBLIC ORDER. Each point of happiness or law from a building or a governor is 5% order. Law also cuts corruption, so law is worth more than happiness. Other levers: garrison size, the tax level, a governor with influence. Riots start when order falls to about 65%; low tax holds a settlement at 70% without riots. On any tax level above low, a second riot in a row is a revolt and you lose the settlement. So: when order is at or below 75%, lower the tax or add garrison before ending the turn; never raise tax in a settlement below 90%. Squalor grows with population and slowly eats order.

TAXES. Each tax step changes public order by a fixed amount at every settlement size: low to normal -30 points, normal to high -20, high to very high -20 (very high to low is +70). Use the highest tax level that keeps order at 80% or more, and change a settlement's tax at most one step per turn: read the new order next turn before changing it again. Low tax also speeds growth: use it in settlements you want to push to the next tier. A governor in a settlement on high or very high tax while its order is low gains Civil Disturbance (+15% unrest).

BUILD ORDER for a normal settlement: government, core_building upgrade when offered, then income (roads, market, port, mines where offered), then law and order (law buildings, the temple with the most order), then health for growth, then military buildings where you recruit. Health buildings are the way to grow a population; their order gain is temporary because the bigger population brings squalor. Farms are usually a poor buy: take them only to reach tier 4 faster. Public games exist only from tier 4 with a high enough government. Building effects that DO NOTHING in this engine, so never pay for them: population_loyalty_bonus, recruits_morale_bonus, construction cost/time bonus "military". A negative law, happiness or growth bonus only cancels positive ones.

MILITARY BUILDINGS. Put the factional barracks (MIC), the smith (armour and weapons) and experience buildings and temples in the capital and one or two large homeland cities, and recruit your good troops there. Elsewhere build only what order and income need. Experience from buildings is permanent for every unit recruited there.

ARMIES. Upkeep is paid every turn: an army that sits unused is pure cost. Keep full armies (20 units) that act, each led by a family member, and garrisons of the cheapest unit that still holds order. Start with the cheap setup in your faction brief so you can field a full army on every front; as income grows, replace units with the medium setup, then the expensive one. A family-member general is heavy cavalry almost for free: his bodyguard has no upkeep and he costs only 200 wage a turn. The bodyguard is about half a heavy cavalry unit, which would cost about 1,100 a turn, so every general in an army saves about 550 a turn. In cheap armies the generals are the heavy cavalry, so put every spare family member of fighting age into an army. When two armies can move together, attack with both. Large pike units give the most men for the money and hold a line; cavalry and bodyguards win the fight around them.

MOVEMENT. Friendly territory gives +4 movement points, enemy territory -4. Winter gives -9 to every general without a winter-campaigning trait, and in enemy land winter doubles supply loss. A general in enemy land outside a settlement gains Poorly Supplied points each turn (90%; 2 points in a cold winter); at 4, 8 and 12 points his troops lose 1, 2 and 3 morale. Capturing a settlement or returning to your own land restores supply. So gather at the border and cross in spring, not in autumn.

FORCED MARCH. A general who ends his turn with less than 32% of his movement left (less than 10% for an all-cavalry force) is forced marching. From the next turn he becomes Tired with 75% chance (movement -1, up to -5 when Exhausted) unless his energy rating is the highest. Ending a turn with more than 75% movement left makes him Rested (+2 movement). Do not arrive at a battle after a forced march; stop one turn short and attack rested.

CHARACTERS. The three-letter rating is Sharp/Dull, Charismatic/Uncharismatic, Vigorous/Languorous. Sharp governs and learns, Charismatic leads men and keeps order, Vigorous moves and does not tire. For the leader, the heir and every army commander: Vigorous is a must, then Sharp, then Charismatic; all three is best. Languorous men govern the settled core. The best heir is young and commands an army; about 30 years younger than the leader is fine. Men come of age at 16 and die around 60 to 70. Age: a youth has +2 movement; from 96 turns after coming of age (about 40 years old) movement falls (-1, later down to -5). The leader and the heir lead your two main fronts. A general with a healer saves casualties after battle: a chirurgeon recovers 10, a doctor, physician or herbalist 5, and one healer excludes the others.

GOVERNORS. A family member sitting in an allied (type 4) government settlement, or an allied or client general governing a higher-type settlement, causes unrest (+4% and more). A governor who hates his settlement's government type becomes a bad administrator. Generals idle in a town get bored (-1 movement). Winter outside a town can make a general ill.

AGENTS AND SIGHT. Every agent draws a wage each turn (spy 100, diplomat 50, assassin 200), so keep only the agents you use; never recruit them in numbers. Spies are for scouting: one per front, ahead of the army, to see what is beyond the border. A spy who opens a settlement's gates is no reason to assault it: attack walls only with enough siege equipment (SIEGES). Assassins are rarely worth their wages (a spy to find the target plus the assassin): the enemy faction leader and heir are too well guarded; the sensible targets are a high-influence enemy diplomat or the enemy's third-best commander (by command). One diplomat is enough. A diplomat within 8 tiles of another faction's settlement can open talks: you propose terms with a short message, their ruler accepts, rejects or counters once, you accept or reject the counter, and the game applies what is agreed. Terms: ceasefire, trade rights (trade routes: income in both settlements), map information, payments either way, yearly tribute, a ceasefire bought with a payment, buying one of their settlements for money, alliance, and protectorate. The game decides which exist: a protectorate only while at war (for the losing side), military access only between allies, an alliance only where relations allow it. A more influential envoy carries more weight. Keep your word: broken treaties are remembered. Watchtowers on the border and inside your land remove the fog of war; a large empire needs them to keep everything in view: they cost money but act as permanent spies. Forts are useless: do not build them.

ANCILLARIES are a general's retinue (listed with their effects). A transfer is offered only when both generals are already together: use the offered Give ... from A to B directly whenever it is listed, and do not order a join just to move an ancillary. A general holds at most 8; ancillaries that exclude each other cannot be held together, and each ancillary can be given only once per plan. Build good generals with them: the faction leader and the heir first (command, influence, law, management, personal security; the chirurgeon), then the commanders of your main fronts; move ancillaries away from men who only govern or who are old.

FLEETS are expensive: use them only to carry an army to an island or across a strait, then disband, or keep them in port.

SIEGES. Walls of any kind, wooden ones too, are taken only with siege equipment (rams, ladders, siege towers) built while besieging, and only infantry can carry and work it. Always build enough siege equipment before you assault, and bring enough infantry to work it and enough men to win inside the walls. Elephants and artillery are expensive and slow on the campaign map: use elephants only against enemy units, never as a way through a gate (arrows from the walls whittle them down). Without the equipment, besiege and wait: the defenders' supplies run down and the town may surrender. A settlement without walls (walls none) can be attacked directly.'''


def strip_comments(raw):
    return re.sub(r'"(?:\\.|[^"\\])*"|;[^\n]*',lambda match:'' if match[0].startswith(';') else match[0],raw.decode('latin-1'))


def verify_anchors(traits,ancillaries,characters=''):
    texts={'traits':traits,'ancillaries':ancillaries,'characters':characters};result=[]
    for name,pattern,expected in ANCHORS:
        found=re.findall(pattern,texts[name],re.S)
        # A lazy cross-trait match would bind a number to the wrong rule.
        first=re.search(pattern,texts[name],re.S)
        if not first:raise ValueError('Rulebook anchor missing in the installed mod: '+pattern[:60])
        head=texts[name][first.start():first.end()]
        if len(re.findall(r'(?m)^(?:Trait|Trigger|Ancillary|type)\s',head))>1:raise ValueError('Rulebook anchor spans several definitions: '+pattern[:60])
        groups=first.groups()
        if tuple(groups)!=tuple(expected):raise ValueError('Installed mod differs from the rulebook: '+pattern[:60]+' -> '+repr(groups))
        result.append({'file':name,'pattern':pattern,'values':list(groups),'matches':len(found)})
    return result


def cultures(sm_factions):
    result={};current=None
    for line in sm_factions.splitlines():
        line=line.split(';',1)[0].strip()
        if match:=re.match(r'faction\s+(\w+)',line):current=match[1]
        elif (match:=re.match(r'culture\s+(\w+)',line)) and current:result[current]=match[1]
    return result


def faction_test(text,code,culture):
    """None when the text has no faction condition, else whether it admits the faction."""
    match=re.search(r'factions\s*\{([^}]*)\}',text)
    if not match:return None
    tokens={token.strip() for token in match[1].split(',') if token.strip()}
    return bool(tokens&{code,culture,'all'})


def requirement(text):
    rest=re.sub(r'requires\s+','',re.sub(r'factions\s*\{[^}]*\}','',text))
    gate={'government':None,'buildings':[],'regional':False,'resource':None}
    for term in [re.sub(r'^and\s+','',part.strip()) for part in rest.split(' and ') if part.strip()]:
        if match:=re.fullmatch(r'building_present_min_level government (\w+)',term):gate['government']=match[1]
        elif match:=re.fullmatch(r'building_present_min_level (\w+) ([\w+]+)',term):gate['buildings'].append(match[1]+' '+match[2])
        elif match:=re.fullmatch(r'building_present (\w+)',term):
            if match[1]!='government':gate['buildings'].append(match[1])
        elif term=='not hidden_resource not_here':pass
        elif match:=re.fullmatch(r'resource (\w+)',term):gate['resource']=match[1]
        elif term.startswith(('hidden_resource','not hidden_resource','not building_present','not resource')):gate['regional']=True
        else:gate['regional']=True
    return gate


def effects(level,code,culture):
    result={};conditional=set()
    for line in (level.get('capability') or [])+(level.get('faction_capability') or []):
        if faction_test(line,code,culture) is False:continue
        match=re.match(r'(\w+)\s+(?:bonus\s+)?(-?\d+)',line)
        if not match:continue
        name,value=match[1],int(match[2])
        rest=re.sub(r'requires\s+factions\s*\{[^}]*\}','',line[match.end():]).strip()
        if rest and rest!='requires':conditional.add(name)
        result[name]=max(result.get(name,value),value) if name in result else value
    return result,conditional


GOALS=(
    ('public order (each happiness or law point is 5%; law also cuts corruption)',('law_bonus','happiness_bonus')),
    ('games and races (only where offered: tier 4 and up)',('stage_games','stage_races')),
    ('population growth and health',('population_health_bonus','population_growth_bonus','farming_level')),
    ('trade and trade routes',('trade_base_income_bonus','trade_fleet','road_level','trade_level_bonus')),
    ('mining',('mine_resource',)),
    ('tax income',('taxable_income_bonus',)),
    ('better troops (experience, armour, weapons)',('recruits_exp_bonus','armour','weapon_simple','weapon_bladed','weapon_missile','weapon_siege')),
)
SHORT={'law_bonus':'law','happiness_bonus':'happiness','stage_games':'games','stage_races':'races','population_health_bonus':'health',
       'population_growth_bonus':'growth','farming_level':'farming','trade_base_income_bonus':'trade','trade_fleet':'trade fleets','road_level':'roads',
       'trade_level_bonus':'trade level','mine_resource':'mining','taxable_income_bonus':'tax','recruits_exp_bonus':'experience','armour':'armour',
       'weapon_simple':'light weapons','weapon_bladed':'heavy weapons','weapon_missile':'missiles','weapon_siege':'siege weapons'}


def label(names,level,code,culture=None):
    # EB names a level per faction or per culture; the bare key is often a placeholder.
    return names.get(level+'_'+code) or (culture and names.get(level+'_'+culture)) or names.get(level) or level


def tier(level):
    name=level.get('settlement_min')
    return max(1,TIERS.index(name)) if name in TIERS else 1


SPECIAL=('uniques','hinterland_uniques','hinterland_reforms','hinterland_precursor','generic','loyltyvariants','minimumbuilding')


def faction_levels(buildings,code,culture,names):
    """Every ordinary building level the faction can build, with its gate and effects."""
    rows=[]
    for chain,levels in buildings.items():
        root=faction_test(levels[0]['requirements'],code,culture)
        if root is False or chain.startswith(SPECIAL):continue
        for level in levels:
            own=faction_test(level['requirements'],code,culture)
            # EB labels a level another faction's variant "Should not be visible".
            if own is False or 'not be visible' in label(names,level['name'],code,culture).lower():continue
            found,conditional=effects(level,code,culture)
            rows.append({'chain':chain,'index':level['level'],'name':level['name'],'tier':tier(level),'cost':level.get('cost'),
                'turns':level.get('construction'),'gate':requirement(level['requirements']),'effects':found,'conditional':conditional})
    return rows


def gate_text(row):
    gate=row['gate'];parts=['tier '+str(row['tier'])]
    if gate['government']:parts.append('government '+gate['government']+' or higher')
    if gate['buildings']:parts.append('needs '+', '.join(gate['buildings'][:2]))
    if gate['resource']:parts.append('needs resource '+gate['resource'])
    if gate['regional']:parts.append('some regions only')
    return ', '.join(parts)


def effect_text(row,wanted=None):
    items=[]
    for name,value in row['effects'].items():
        if name in NO_EFFECT or (wanted and name not in wanted) or name not in SHORT:continue
        items.append(SHORT[name]+' '+('+' if value>0 else '')+str(value)+('*' if name in row['conditional'] else ''))
    return ', '.join(items)


def recruit_index(raw):
    """Units each building level offers, with the factions of every recruit line."""
    text=strip_comments(raw);result={};position=0
    while match:=re.search(r'(?m)^\s*building\s+([A-Za-z_][A-Za-z0-9_]*)\s*$',text[position:]):
        chain=match[1];body,position=block(text,text.find('{',position+match.end()))
        levels=re.search(r'(?m)^\s*levels\s+([^\n{]+)',body)
        container,_=block(body,body.index('{',levels.end()));cursor=0
        while cursor<len(container):
            line_end=container.find('\n',cursor)
            if line_end<0:line_end=len(container)
            header=container[cursor:line_end].strip()
            if not header:cursor=line_end+1;continue
            definition,cursor=block(container,container.find('{',line_end))
            pairs={}
            for unit,factions in re.findall(r'(?m)^\s*recruit\s+"([^"]+)"\s+\d+\s+requires factions \{([^}]*)\}',definition):
                pairs.setdefault(unit,set()).update(token.strip() for token in factions.split(',') if token.strip())
            if pairs:result[(chain,header.split()[0])]=pairs
    return result


def recruits(index,code):
    """Units each military building level offers the faction somewhere on the map."""
    return {key:[unit for unit,factions in pairs.items() if code in factions] for key,pairs in index.items()}


def units(edu,localized):
    names=dict(re.findall(r'(?m)^\s*\{([^}\r\n]+)\}[ \t]*([^\r\n{]*)',localized));result={}
    for entry in re.split(r'(?m)^(?=type\s)',edu):
        kind=re.match(r'type\s+(.+)',entry)
        if not kind:continue
        fields={key:value.split(';',1)[0].strip() for key,value in re.findall(r'(?m)^(\w+)[ \t]+([^\r\n]*)',entry)}
        try:
            soldier=fields['soldier'].split(',');cost=fields['stat_cost'].split(',')
            result[kind[1].split(';',1)[0].strip()]={'name':names.get(fields.get('dictionary',''),'').strip() or kind[1].strip(),
                'category':fields.get('category'),'class':fields.get('class'),'men':int(soldier[1]),'cost':int(cost[1]),'upkeep':int(cost[2]),
                'phalanx':'phalanx' in fields.get('formation',''),'general':'general_unit' in fields.get('attributes','')}
        except (KeyError,IndexError,ValueError) as error:raise ValueError('Unreadable unit entry '+kind[1].strip()+' in export_descr_unit.txt: '+repr(error)) from None
    return result


ROLES=(('line',lambda unit:unit['category']=='infantry' and unit['class'] in ('spearmen','heavy')),
       ('skirmishers',lambda unit:unit['category']=='infantry' and unit['class']=='light'),
       ('missiles',lambda unit:unit['category']=='infantry' and unit['class']=='missile'),
       ('horse archers',lambda unit:unit['category']=='cavalry' and unit['class']=='missile'),
       ('cavalry',lambda unit:unit['category']=='cavalry' and unit['class'] in ('heavy','light')))
# name, highest barracks level used, when. Generals fill the rest of a 20-unit stack.
SETUPS=(('cheap',1,'early game: one full army on every front; the generals are the heavy cavalry'),
        ('medium',2,'when income covers it'),
        ('expensive',4,'late game, main armies only'))
COUNTS={'settled':{'cheap':{'line':10,'skirmishers':4,'missiles':4},'medium':{'line':8,'skirmishers':4,'missiles':4,'cavalry':2},
                   'expensive':{'line':8,'skirmishers':4,'missiles':4,'cavalry':2}},
        'nomad':{'cheap':{'horse archers':12,'line':4,'missiles':2},'medium':{'horse archers':10,'cavalry':4,'line':4},
                 'expensive':{'horse archers':10,'cavalry':6,'line':2}}}
# The player's own saved armies take priority over computed picks.
SAVED_SETUPS={
    'romans_julii':{'expensive':(('greek infantry hypaspistai',8),('greek infantry pheraspidai',4),('hellenistic missile cretan archers merc',4),
                                 ('hellenistic cavalry successor hetairoi',2))},
    'romans_brutii':{'expensive':(('greek infantry kleruchoi hoplitai',4),('greek infantry pheraspidai',2),('eastern missile parasupattyasreni',2),
                                  ('eastern missile indian longbowmen',4),('hellenistic cavalry hippeis baktrioi',1),
                                  ('hellenistic cavalry hellenikoi kataphraktoi',1),('indian elephant armored',1))}}
UNIT_SCALE=4 # huge unit size, as in the saved armies (base men x 4)
GENERAL_WAGE=200


def setups(code,culture,military,offered,roster):
    """Three full-stack compositions: the player's saved armies, else picks from the faction's own barracks ladder."""
    own=[row for row in military if not re.fullmatch(r'Barracks_[T-Z]',row['chain'])] or military
    lines=[];counts=COUNTS['nomad' if culture=='nomad' else 'settled']
    for name,ceiling,when in SETUPS:
        saved=SAVED_SETUPS.get(code,{}).get(name);parts=[];cost=upkeep=0
        if saved:
            for unit,number in saved:
                if unit not in roster:raise ValueError('Saved army unit is not in the installed roster: '+unit)
                entry=roster[unit];parts.append(str(number)+' '+entry['name']);cost+=number*entry['cost'];upkeep+=number*entry['upkeep']
        else:
            candidates={}
            for row in own:
                position=[other['index'] for other in own if other['chain']==row['chain']].index(row['index'])
                if position>ceiling:continue
                for unit in offered.get((row['chain'],row['name']),[]):
                    entry=roster.get(unit)
                    # Elephants, chariots and engines are support, not a line.
                    if entry and entry['men']>=20 and not entry.get('general'):candidates[unit]=entry
            for role,test in ROLES:
                number=counts[name].get(role)
                if not number:continue
                pool=[entry for entry in candidates.values() if test(entry)]
                if role=='line' and any(entry.get('phalanx') for entry in pool):pool=[entry for entry in pool if entry.get('phalanx')]
                if not pool:continue
                pick=min(pool,key=lambda entry:(entry['upkeep']/entry['men'],-entry['men'])) if name=='cheap' else max(pool,key=lambda entry:entry['cost'])
                parts.append(str(number)+' '+pick['name']);cost+=number*pick['cost'];upkeep+=number*pick['upkeep']
        if parts:lines.append(' - '+name+(' (the player\'s saved army' if saved else ' (')+('; ' if saved else '')+when+'): '+', '.join(parts)
            +', plus 2 family generals; recruit about '+str(cost)+', upkeep about '+str(upkeep+2*GENERAL_WAGE)+' a turn')
    return lines


def brief(code,display,culture,buildings,names,offered,roster):
    rows=faction_levels(buildings,code,culture,names);lines=['YOUR FACTION: '+display+'. Building ids below are the ones in your catalogs: chain, then level index.']
    government=[row for row in rows if row['chain']=='government' and row['index']>0]
    if government:
        lines.append('GOVERNMENT TYPES (level index in the government chain; a higher index also satisfies every lower requirement):')
        order={name:index for index,name in enumerate(GOVERNMENT_ORDER)}
        for row in government:
            opened=[other for other in rows if other['gate']['government']==row['name'] and other['chain']!='government']
            chains=[];[chains.append(other['chain']) for other in opened if other['chain'] not in chains]
            region={'gov1':'homeland region','gov2':'expansion or homeland region'}.get(row['name'],'any region')
            lines.append(' - government '+str(row['index'])+' '+label(names,row['name'],code,culture)+': '+region+', cost '+str(row['cost'])+', '+str(row['turns'])+' turns'
                +('; effects: '+effect_text(row) if effect_text(row) else '')+('; first opens: '+', '.join(chains[:12]) if chains else ''))
    for title,wanted in GOALS:
        chosen=[row for row in rows if any(row['effects'].get(name,0)>0 for name in wanted) and not row['chain'].startswith(('temple_of_','government'))]
        chosen.sort(key=lambda row:(-sum(max(row['effects'].get(name,0),0) for name in wanted),row['tier'],row['cost'] or 0))
        if not chosen:continue
        lines.append('BEST BUILDINGS FOR '+title.upper()+':')
        for row in chosen[:7]:
            lines.append(' - '+row['chain']+' '+str(row['index'])+' '+label(names,row['name'],code,culture)+': '+effect_text(row,wanted)+' ('+gate_text(row)+', cost '+str(row['cost'])+')')
    temples={}
    for row in rows:
        if row['chain'].startswith('temple_of_'):temples.setdefault(row['chain'],[]).append(row)
    if temples:
        lines.append('TEMPLES (one temple chain per settlement; effects by level 0-4, tiers 1,2,2,3,3). Most order for ordinary settlements, experience for recruiting cities:')
        for chain,levels in temples.items():
            totals=[effect_text(row) or '-' for row in levels]
            lines.append(' - '+chain+' '+label(names,levels[0]['name'],code,culture)+': '+' | '.join(totals))
    military=[row for row in rows if row['chain'].lower().startswith('barracks') or row['chain'] in ('nomadcamp','nomadsett','nomadherd')]
    if military:
        found=setups(code,culture,military,offered,roster)
        if found:
            lines.append('ARMY SETUPS (a full stack is 20 units; unit names are in your recruit catalogs where the barracks level exists):')
            lines.extend(found)
        lines.append('BARRACKS (units listed appear at that level in at least one region; your recruit catalogs show what a given settlement really offers; men are at huge unit size):')
        seen={}
        for row in military:
            known=seen.setdefault(row['chain'],set())
            new=[unit for unit in offered.get((row['chain'],row['name']),[]) if unit not in known]
            known.update(new)
            new.sort(key=lambda unit:-(roster.get(unit,{}).get('cost') or 0))
            limit=5 if len(new)<=12 else 3
            shown=[(roster[unit]['name']+' ('+str(roster[unit]['men']*UNIT_SCALE)+' men, cost '+str(roster[unit]['cost'])+', upkeep '+str(roster[unit]['upkeep'])+')') for unit in new[:limit] if unit in roster]
            lines.append(' - '+row['chain']+' '+str(row['index'])+' '+label(names,row['name'],code,culture)+' ('+gate_text(row)+', cost '+str(row['cost'])+')'
                +(': '+'; '.join(shown)+(' and '+str(len(new)-limit)+' more' if len(new)>limit else '') if shown else ''))
    return '\n'.join(lines)


def build(game:Path):
    from core import resolve
    def read(relative):return resolve(game,relative).read_bytes()
    raw=read('EB/data/export_descr_buildings.txt');traits=decode(read('EB/data/export_descr_character_traits.txt'))
    ancillaries=decode(read('EB/data/export_descr_ancillaries.txt'));edu=decode(read('EB/data/export_descr_unit.txt'))
    names=dict(re.findall(r'(?m)^\s*\{([^}\r\n]+)\}[ \t]*([^\r\n{]*)',decode(read('EB/data/text/export_buildings.txt'))))
    names={key:value.strip() for key,value in names.items() if value.strip()}
    culture=cultures(decode(read('EB/data/descr_sm_factions.txt')));buildings=extract(raw)['buildings']
    roster=units(edu,decode(read('EB/data/text/export_units.txt')))
    anchors=verify_anchors(traits,ancillaries,decode(read('EB/data/descr_character.txt')));briefs={};offered=recruit_index(raw)
    for index,(code,display) in enumerate(FACTIONS):
        if code not in culture:raise ValueError('Faction culture missing: '+code)
        briefs[str(index)]=brief(code,display,culture[code],buildings,names,recruits(offered,code),roster)
    return {'v':1,'shared':SHARED,'factions':briefs,'anchors':anchors,'sources':SOURCES,'no_effect_capabilities':list(NO_EFFECT),
        'source_sha256':{'buildings':hashlib.sha256(raw).hexdigest(),'traits':hashlib.sha256(traits.encode()).hexdigest()}}


def shared_text(packet):
    """Faction-independent EB 1.2 game rules (identical across all 20 factions for prompt caching)."""
    return packet['shared']


def faction_brief(packet,faction):
    """Static per-faction rulebook brief (government ladder, buildings, army setups)."""
    brief_text=packet['factions'].get(str(faction))
    if brief_text is None:raise ValueError('No rulebook brief for faction '+str(faction))
    return brief_text


def text_for(packet,faction):
    return shared_text(packet)+'\n\n'+faction_brief(packet,faction)
