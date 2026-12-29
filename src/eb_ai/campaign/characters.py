"""Player-level summary of each own character for the model.

The bridge sends every trait of a named character as name:[level, points].
A player reads a few of them: the sharp/charismatic/vigorous rating, age,
ruler and heir, and the marching condition (tired, rested, supply, forced
march, winter). The rest stays out of the packet.
"""

RATING=(('sharp','IntellectRating'),('charismatic','CharismaRating'),('vigorous','EnergyRating'))
GRADE={1:'inferior',2:'average',3:'superior'}
# EB trait -> level names, in level order (export_descr_character_traits.txt).
CONDITION={'Tired':('tired','wearied','exhausted','exhausted'),'Rested':('rested',),
    'PoorlySupplied':('poorly supplied','very poorly supplied','extremely poorly supplied','extremely poorly supplied'),
    'ForcedMarching':('forced marching',),'WinterEffects':('winter effects','winter effects over')}


def quality(traits):
    """Rating, age, heir flag and marching condition from the native trait chain."""
    if not traits:return {}
    level=lambda name:(traits.get(name) or [0,0])[0]
    result={'faction_heir':level('Factionheir')>0}
    # Agents carry no rating traits; family members carry all three.
    if any(trait in traits for _,trait in RATING):
        result['rating']={label:GRADE.get(level(trait),'unknown') for label,trait in RATING}
        result['scv']=all(level(trait)==3 for _,trait in RATING)
    if 'TurnsAlive' in traits:
        # EB counts TurnsAlive from coming of age at 16, four turns a year.
        result['age_estimate']=16+traits['TurnsAlive'][1]//4
    condition=[]
    for trait,names in CONDITION.items():
        rank=level(trait)
        if rank>0 and not (trait=='WinterEffects' and rank>=2):condition.append(names[min(rank,len(names))-1])
    result['condition']=condition
    return result


def character_rows(characters,start_movement,roles):
    """Own characters for the model state; raw traits replaced by their summary."""
    rows=[]
    for c in characters:
        row={k:v for k,v in c.items() if k not in ('identity','move_candidates','army_identity','named_record_identity','traits')}
        row['role']=roles[c['kind']]
        start=start_movement.get(c['identity'])
        if start and start>0:row['movement_percent_left']=max(0,min(100,round(100*c['movement']/start)))
        if c.get('traits') is not None:row.update(quality(c['traits']))
        # The engine's own heir pointer counts before EB has added the trait.
        if c.get('faction_heir'):row['faction_heir']=True
        rows.append(row)
    return rows


def remember_start(store,key,characters):
    """The first movement seen for a character in a turn is its movement at turn start."""
    seen=store.setdefault(key,{})
    for c in characters:seen.setdefault(c['identity'],c['movement'])
    for old in [k for k in store if k!=key and k[0]==key[0]]:del store[old]
    return seen
