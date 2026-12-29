"""Passive record of what the human player does in a normal campaign.

Pure reads of the game's memory through a caller-supplied `read(address,
count)`: no bridge request, no UI selection, no order, nothing on the game
thread. A read that races the game raises UnstableCampaignState and the caller
simply tries again at the next poll.
"""
import re
import collections
import struct

from eb_ai.campaign.state import UnstableCampaignState

ROLES=('spy','assassin','diplomat','admiral','general_or_captain','named_general')
TAX=('low','normal','high','very_high')
SEASONS=('spring','summer','autumn','winter')
# What only the player can cause in his own turn; everything else is the engine or the script.
DECISIONS=('build','recruit','tax','move','garrison','governor','heir','army_size','settlement_gained','build_removed_or_done','recruit_removed_or_done')
NAME=re.compile(r'[A-Za-z0-9 _\'+-]{1,95}')


def observe(read):
    def raw(address,count):
        value=read(address,count)
        if len(value)!=count:raise UnstableCampaignState('Short campaign memory read')
        return value
    def u32(address):return struct.unpack('<I',raw(address,4))[0]
    def i32(address):return struct.unpack('<i',raw(address,4))[0]
    def text(address,encoding='ascii'):
        if not address:raise UnstableCampaignState('Missing native string')
        return raw(address,128).split(b'\0',1)[0].decode(encoding,errors='replace')
    def checked(value):
        if not NAME.fullmatch(value):raise UnstableCampaignState('Unqualified native name')
        return value
    root=u32(0x27381f0)
    if not root:return None
    campaign=u32(root)
    if not campaign:return None
    def boundary():return (u32(root),u32(campaign+0x22c),u32(campaign+0x24c))
    before=boundary();current=before[1];turn=before[2]
    if not current or turn>100000:return None
    humans=[]
    for slot in range(21):
        faction=u32(campaign+0x1bc+4*slot)
        if faction and u32(faction+0xa0)==slot and u32(faction+0xb8)==1:humans.append(faction)
    if len(humans)!=1:raise UnstableCampaignState('Exactly one human faction expected')
    faction=humans[0];identifier=u32(faction+0xa0)

    def units_of(army):
        total=u32(army+0x64);array=u32(army+0x5c)
        if total>20 or u32(army+0x54)!=faction:raise UnstableCampaignState('Unqualified army')
        units=[]
        for index in range(total):
            unit=u32(array+4*index);men=u32(unit+0x280)
            if men>10000:raise UnstableCampaignState('Unqualified unit')
            units.append({'type':checked(text(u32(u32(unit+0x50)))),'men':men})
        return units

    def traits_of(named):
        node=u32(named+0x108);seen=set();traits={}
        while node:
            if node in seen or len(seen)>=1024:raise UnstableCampaignState('Trait chain changed')
            seen.add(node);trait,_,next_node=struct.unpack('<III',raw(node,12))
            entry,level,points=struct.unpack('<IIi',raw(trait,12));name=text(u32(entry+4),'cp1252');rank=u32(level)
            if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,95}',name) or not 0<=rank<=10:raise UnstableCampaignState('Trait changed')
            traits[name]={'level':rank,'points':points};node=next_node
        return traits

    characters=[];by_pointer={}
    count=u32(faction+0xf4);array=u32(faction+0xec)
    if count>512:raise UnstableCampaignState('Character roster bound')
    leader=u32(faction+0xac)
    for index in range(count):
        character=u32(array+4*index);kind=u32(u32(character+0x80));named=u32(character+0x78)
        if kind>5 or u32(u32(character+0x7c))!=faction:raise UnstableCampaignState('Unqualified character')
        movement=struct.unpack('<f',raw(character+0xc4,4))[0];army=u32(character+0xe4)
        # identity: the game's own character object, stable while the game runs. Names repeat (two
        # "Tryphon Syriakos" in the 2026-11-19 recording), so they cannot key a character.
        row={'identity':character,'name':text(u32(named+0x24),'cp1252') if named else None,'role':ROLES[kind],'x':u32(character+0xc),'y':u32(character+0x10),
             'movement':round(movement,1) if movement==movement and abs(movement)<1e6 else None,
             'leading_units':len(units_of(army)) if army and kind in (3,4,5) else 0}
        if named and u32(named+0x18c)==faction:
            traits=traits_of(named)
            row.update(command=i32(named+0x2c),influence=i32(named+0x30),management=i32(named+0x34),
                faction_leader=named==leader,faction_heir='Factionheir' in traits,traits=traits)
            # EB's TurnsAlive counts turns since coming of age at 16, four turns a year.
            if 'TurnsAlive' in traits:row['age_estimate']=16+traits['TurnsAlive']['points']//4
        characters.append(row);by_pointer[character]=row

    cities=[]
    count=u32(faction+0x118);array=u32(faction+0x110)
    if count>256:raise UnstableCampaignState('City roster bound')
    for index in range(count):
        city=u32(array+4*index)
        if u32(city+0x194)!=faction:raise UnstableCampaignState('City owner changed')
        level=u32(city+0x1b4);building_count=u32(city+0x704);tax=u32(city+0xac8)
        if level>5 or building_count>64 or tax>3:raise UnstableCampaignState('Unqualified city')
        buildings={}
        for slot in range(building_count):
            building=u32(city+0x604+4*slot);entry=u32(building+0x2c)
            buildings[checked(text(u32(entry+0x68)))]=raw(building+0x30,1)[0]
        build=city+0x318;build_count=u32(build+0x1dc);build_head=u32(build+0x1d4)
        recruit=city+0x1e0;recruit_count=u32(recruit+0x128);recruit_head=u32(recruit+0x120)
        if build_count>6 or recruit_count>9 or build_head>=6 or recruit_head>=9:raise UnstableCampaignState('Queue ring bounds')
        construction=[]
        for slot in range(build_count):
            data=struct.unpack('<14I',raw(build+0x84+((build_head+slot)%6)*0x38,56))
            if data[3]!=city:raise UnstableCampaignState('Construction item changed')
            construction.append({'type':checked(text(u32(data[1]+0x68))),'target_level':data[4],'cost':data[6],'turns':data[8]})
        recruitment=[]
        for slot in range(recruit_count):
            data=raw(recruit+((recruit_head+slot)%9)*0x20,32);entry=struct.unpack('<I',data[:4])[0];kind=data[0xd]
            if struct.unpack('<I',data[8:12])[0]!=city:raise UnstableCampaignState('Recruitment item changed')
            if kind<=1:name=checked(text(u32(entry)))
            elif kind==2 and entry<=2:name=('agent:spy','agent:assassin','agent:diplomat')[entry]
            elif kind in (3,4):name='retrain:'+checked(text(u32(u32(entry+0x50))))
            else:raise UnstableCampaignState('Unknown recruitment item')
            cost,men=struct.unpack('<HH',data[0x16:0x1a])
            recruitment.append({'unit':name,'cost':cost,'men':men,'turns':data[0x14]})
        manager=city+0xdd8;economy=None
        if u32(manager)==faction and u32(manager+4)==city and raw(manager+0x3d4,1)[0]==0:
            values=struct.unpack('<112i',raw(manager+0x214,448))
            if values[0]&0xffffffff==city and values[17]>=0 and -1000<=values[43]<=1000:
                economy={'population':values[17],'public_order':values[43],'income':values[61],'wages':values[53],'upkeep':values[54],'corruption':values[58]}
        garrison=u32(city+0x40);governor=by_pointer.get(u32(city+0xa98))
        cities.append({'name':checked(text(u32(city+0x188))),'x':u32(city+12),'y':u32(city+16),'tier':level,'tax':TAX[tax],
            'buildings':buildings,'construction':construction,'recruitment':recruitment,'economy':economy,
            'garrison':units_of(garrison) if garrison else [],'governor':governor['name'] if governor else None})
    # EB runs four turns a year from spring 272 BC; the engine's own season field alternates and is not the EB season.
    result={'turn':turn,'faction':identifier,'human_turn':current==faction,'money':i32(faction+0x508),
        'year':i32(campaign+0x2f8),'season':SEASONS[turn%4],'cities':cities,'characters':characters}
    if boundary()!=before:raise UnstableCampaignState('Campaign advanced during the record')
    return result


def changes(before,after):
    """Player decisions between two observations of the same turn."""
    events=[]
    old={city['name']:city for city in before['cities']};new={city['name']:city for city in after['cities']}
    for name,city in new.items():
        previous=old.get(name)
        if previous is None:events.append({'kind':'settlement_gained','city':name,'tier':city['tier']});continue
        if city['tax']!=previous['tax']:
            events.append({'kind':'tax','city':name,'from':previous['tax'],'to':city['tax'],'public_order':(city['economy'] or {}).get('public_order'),
                'population':(city['economy'] or {}).get('population')})
        for key,label in (('construction','build'),('recruitment','recruit')):
            was=[item.get('type') or item.get('unit') for item in previous[key]];now=[item.get('type') or item.get('unit') for item in city[key]]
            remaining=list(was)
            for item,detail in zip(now,city[key]):
                if item in remaining:remaining.remove(item)
                else:events.append({'kind':label,'city':name,'tier':city['tier'],'item':item,'cost':detail.get('cost'),'turns':detail.get('turns'),
                    **({'target_level':detail['target_level']} if 'target_level' in detail else {}),'treasury':after['money']})
            for item in remaining:events.append({'kind':label+'_removed_or_done','city':name,'item':item})
        if [unit['type'] for unit in city['garrison']]!=[unit['type'] for unit in previous['garrison']]:
            events.append({'kind':'garrison','city':name,'from':len(previous['garrison']),'to':len(city['garrison']),
                'units':sorted({unit['type'] for unit in city['garrison']})})
        if city['governor']!=previous['governor']:events.append({'kind':'governor','city':name,'from':previous['governor'],'to':city['governor']})
    for name in old:
        if name not in new:events.append({'kind':'settlement_lost','city':name})
    def key(person):
        return ('identity',person['identity']) if person.get('identity') else ('name',person['name'],person['role'])
    # An observation without identities (older format) keys by name only where the name is unique.
    names=collections.Counter((p['name'],p['role']) for p in before['characters']+after['characters'] if not p.get('identity'))
    was={key(person):person for person in before['characters'] if person.get('identity') or (person['name'] and names[(person['name'],person['role'])]<=2)}
    for person in after['characters']:
        if not person.get('identity') and names[(person['name'],person['role'])]>2:continue
        previous=was.get(key(person))
        if previous is None:
            if person['name']:events.append({'kind':'character_appeared','name':person['name'],'role':person['role']})
            continue
        if (person['x'],person['y'])!=(previous['x'],previous['y']):
            events.append({'kind':'move','name':person['name'],'role':person['role'],'from':[previous['x'],previous['y']],'to':[person['x'],person['y']],
                'movement_left':person['movement'],'movement_before':previous['movement'],'leading_units':person['leading_units']})
        if person.get('leading_units')!=previous.get('leading_units') and (person['x'],person['y'])==(previous['x'],previous['y']):
            events.append({'kind':'army_size','name':person['name'],'from':previous.get('leading_units'),'to':person.get('leading_units')})
        if person.get('faction_heir') and not previous.get('faction_heir'):
            events.append({'kind':'heir','name':person['name'],'age_estimate':person.get('age_estimate'),
                'rating':{key:person['traits'][key]['level'] for key in ('IntellectRating','CharismaRating','EnergyRating') if key in person.get('traits',{})}})
        gained=sorted(set(person.get('traits',{}))-set(previous.get('traits',{})))
        if gained:events.append({'kind':'traits_gained','name':person['name'],'traits':gained})
    if after['money']!=before['money']:events.append({'kind':'treasury','from':before['money'],'to':after['money']})
    for event in events:event['decision']=event['kind'] in DECISIONS
    return events
