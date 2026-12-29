"""Read-only native controller and city-automation audit; never model input."""
import struct
from eb_ai.campaign.state import UnstableCampaignState


def snapshot(read):
    def u(address):
        value=read(address,4)
        if len(value)!=4:raise RuntimeError('Short native policy read')
        return struct.unpack('<I',value)[0]
    campaign=u(u(0x27381f0));current=u(campaign+0x22c);turn=u(campaign+0x24c)
    factions=[]
    for identifier in range(21):
        faction=u(campaign+0x1bc+4*identifier)
        if not faction:continue
        if u(faction+0xa0)!=identifier:raise RuntimeError('Policy faction roster differs')
        dead=u(faction+0x17c);controller=u(faction+0xbc);kind=None
        if not controller and not dead:raise RuntimeError('Live faction has no native controller')
        method=u(u(controller)+0x20) if controller else 0
        if method:
            code=read(method,6)
            if len(code)==6 and code[0]==0xb8 and code[5]==0xc3:kind=int.from_bytes(code[1:5],'little')
            elif code[:3] in (b'\x31\xc0\xc3',b'\x33\xc0\xc3'):kind=0
        count=u(faction+0x118)
        if count>256:raise RuntimeError('Policy city vector exceeds the qualified bound')
        cities=[]
        for index in range(count):
            city=u(u(faction+0x110)+4*index)
            if u(city+0x194)!=faction:raise UnstableCampaignState('Policy city ownership changed')
            manager=u(city+0xa74);flags=u(manager+0x60)
            cities.append({'name':read(u(city+0x188),96).split(b'\0',1)[0].decode('ascii'),
                'auto_recruit_raw':(flags>>8)&255,'auto_build_raw':(flags>>16)&255,
                'manager_policy_raw':u(manager+0x10),'auto_tax_raw':(flags>>24)&255,'tax_level_raw':u(city+0xac8)})
        factions.append({'faction':identifier,'controller_type':kind,'native_player_flag':u(faction+0xb8),
            'native_dead_state':dead,'cities':cities})
    if (u(campaign+0x22c),u(campaign+0x24c))!=(current,turn):raise UnstableCampaignState('Campaign advanced during the policy audit')
    return {'v':1,'turn':turn,'current_faction':u(current+0xa0),'factions':factions}


def tax_policy_summary(packet,human):
    """Model-owned cities still under a stock automatic policy (taxes re-picked
    at end of turn). Observation only: a city captured after its owner's turn
    keeps its prior policy until that faction's next retention."""
    automatic=[{'faction':f['faction'],'city':c['name'],'policy':c.get('manager_policy_raw'),'auto_tax':c.get('auto_tax_raw')}
        for f in packet['factions'] if f['faction'] not in (human,20) and not f['native_dead_state']
        for c in f['cities'] if 'manager_policy_raw' in c and (c['manager_policy_raw']!=5 or c['auto_tax_raw'])]
    human_cities=[c for f in packet['factions'] if f['faction']==human for c in f['cities'] if 'manager_policy_raw' in c]
    return {'model_cities_with_automatic_tax':automatic,'human_cities':len(human_cities),
        'human_manual_cities':sum(c['manager_policy_raw']==5 and not c['auto_tax_raw'] for c in human_cities)}


def same_policy_observation(previous,actual,human=None):
    """Reload parity over exactly the fields the earlier audit recorded; a newer
    audit may add fields, but every recorded value must match."""
    # Harness-managed manual policy is re-asserted at every model turn, so it
    # is reported per round rather than gated at reload. The original human's
    # tax levels are gated. Loading puts every AI-held city on automatic tax at
    # low (observed 2026-11-17, run 611170f0), so NPC tax levels are reported by
    # npc_tax_reset_on_load instead; the model sees them in its next turn.
    retained={'manager_policy_raw','auto_tax_raw'}
    def projected(before,after,skip):return {k:after.get(k) for k in before if k not in skip}
    if projected({k:v for k,v in previous.items() if k!='factions'},actual,retained)!={k:v for k,v in previous.items() if k!='factions'}:return False
    if [f['faction'] for f in previous['factions']]!=[f['faction'] for f in actual['factions']]:return False
    for before,after in zip(previous['factions'],actual['factions']):
        skip=retained if human is None or before['faction']==human else retained|{'tax_level_raw'}
        fields={k:v for k,v in before.items() if k!='cities'}
        if projected(fields,after,retained)!=fields or len(before['cities'])!=len(after['cities']):return False
        if any(projected(b,a,skip)!={k:v for k,v in b.items() if k not in skip} for b,a in zip(before['cities'],after['cities'])):return False
    return True


def npc_tax_reset_on_load(previous,actual,human):
    """NPC cities whose tax level the load changed: (faction, city, before, after)."""
    rows=[]
    for before,after in zip(previous['factions'],actual['factions']):
        if before['faction']==human:continue
        for b,a in zip(before['cities'],after['cities']):
            if 'tax_level_raw' in b and b['tax_level_raw']!=a.get('tax_level_raw'):rows.append([before['faction'],b.get('name'),b['tax_level_raw'],a.get('tax_level_raw')])
    return rows


def require_model_ownership(packet,human,completed):
    if packet['current_faction']!=human:raise RuntimeError('Policy audit is not at the original-human return')
    for faction in packet['factions']:
        identifier=faction['faction']
        if faction['native_player_flag']!=(1 if identifier==human else 0):raise RuntimeError('Native player ownership marker differs from the original-human gate')
        if identifier not in completed or faction['native_dead_state']:continue
        if faction['controller_type']!=3:raise RuntimeError('Model faction reverted to a native AI controller: '+str(identifier))
        if any(c['auto_recruit_raw'] or c['auto_build_raw'] for c in faction['cities']):
            raise RuntimeError('Model faction city automation was re-enabled: '+str(identifier))
