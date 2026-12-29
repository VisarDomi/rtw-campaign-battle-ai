"""Read-only campaign boundary observations from the pinned Alexander layout.

Offsets come from the pinned RTWEOP disk layout; no orders or remote calls.
Actual private-campaign qualification is required before using this for control.
"""
import re
import struct


class UnstableCampaignState(RuntimeError):pass


def snapshot(read,*,details=False):
    """`read(address, count)` must be bound to the exact owned game process."""
    def u32(address):
        value=read(address,4)
        if len(value)!=4:raise RuntimeError('Short campaign memory read')
        return struct.unpack('<I',value)[0]
    root=u32(0x27381f0)
    if not root:return None
    campaign=u32(root)
    if not campaign:return None
    def boundary():
        return (u32(0x27381f0),u32(root),u32(campaign+0x210),u32(campaign+0x22c),u32(campaign+0x24c))
    before=boundary();count,current,turn=before[2:]
    if not count or not current:return None
    if not 1<=count<=21 or turn>100000:raise RuntimeError('Unqualified campaign header')
    factions=[];seen=set();current_id=None
    for slot in range(21):
        faction=u32(campaign+0x1bc+slot*4)
        if not faction:continue
        identifier=u32(faction+0xa0);descriptor=u32(faction+0xb4);player=u32(faction+0xb8)
        if identifier!=slot or identifier in seen or not descriptor or player not in (0,1):
            raise RuntimeError('Unqualified faction binding')
        name=read(u32(descriptor+4),96).split(b'\0',1)[0].decode('ascii')
        if not re.fullmatch('[a-z][a-z0-9_]{0,79}',name):raise RuntimeError('Unqualified faction name')
        seen.add(identifier)
        factions.append({'id':identifier,'name':name,'player_controlled':bool(player),
                         'armies':u32(faction+0x100),'settlements':u32(faction+0x118),
                         'money':struct.unpack('<i',read(faction+0x508,4))[0]})
        if details:
            def stamp():return tuple(u32(faction+off) for off in (0xf8,0x100,0x110,0x118,0x508))
            first=stamp();army_array,army_count,city_array,city_count,_=first
            if army_count>512 or city_count>256:raise RuntimeError('Unqualified detailed faction vectors')
            types={};unit_count=0;soldiers=0;observed={}
            def army_state(army):
                nonlocal unit_count,soldiers
                if army in observed:return observed[army]
                total=u32(army+0x64);units=u32(army+0x5c);army_men=0;army_types={}
                if total>20 or u32(army+0x54)!=faction:raise RuntimeError('Unqualified detailed army binding')
                for index in range(total):
                    unit=u32(units+4*index);men=u32(unit+0x280)
                    name=read(u32(u32(unit+0x50)),96).split(b'\0',1)[0].decode('ascii')
                    if men>10000 or not re.fullmatch('[A-Za-z0-9 _-]{1,95}',name):raise RuntimeError('Unqualified campaign unit observation')
                    types[name]=types.get(name,0)+men;unit_count+=1;soldiers+=men
                    army_types[name]=army_types.get(name,0)+men;army_men+=men
                if (u32(army+0x64),u32(army+0x5c))!=(total,units):raise UnstableCampaignState('Army changed during detailed read')
                observed[army]={'units':total,'soldiers':army_men,'types':army_types};return observed[army]
            for army_index in range(army_count):army_state(u32(army_array+4*army_index))
            listed_units=unit_count;listed_soldiers=soldiers
            city_states=[]
            for index in range(city_count):
                city=u32(city_array+4*index)
                if u32(city+0x194)!=faction:raise RuntimeError('Detailed city owner changed')
                garrison=u32(city+0x40);g=army_state(garrison) if garrison else {'units':0,'soldiers':0,'types':{}}
                city_states.append({'name':read(u32(city+0x188),96).split(b'\0',1)[0].decode('ascii'),
                    'x':u32(city+12),'y':u32(city+16),'construction_queue':u32(city+0x318+0x1dc),
                    'recruitment_queue':u32(city+0x1e0+0x128),'garrison_units':g['units'],
                    'garrison_soldiers':g['soldiers'],'garrison_unit_types':g['types']})
                if u32(city+0x40)!=garrison:raise UnstableCampaignState('City garrison changed during detailed read')
            if stamp()!=first:raise UnstableCampaignState('Faction changed during the detailed read')
            factions[-1].update(units=unit_count,campaign_soldiers=soldiers,soldiers_by_unit_type=types,cities=city_states,
                armies_including_garrisons=len(observed),listed_army_units=listed_units,listed_army_campaign_soldiers=listed_soldiers,
                army_count_scope='faction army vector plus independently checked city garrisons, deduplicated')
        if faction==current:current_id=identifier
    if current_id is None:raise RuntimeError('Current faction is outside the campaign roster')
    date=u32(campaign+0x2f8);season=u32(campaign+0x2fc)
    result={'turn':turn,'current_faction':current_id,'faction_count_raw':count,'factions':factions,
            'date_raw':date,'year':date if date<0x80000000 else date-0x100000000,'season_raw':season,'snapshot_schema':2}
    if boundary()!=before:raise UnstableCampaignState('Campaign advanced during the read-only snapshot')
    return result
