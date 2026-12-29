"""Read-only, bounded leader-trait observation from the Alexander layout.

An absent leader is unknown. An empty, validated trait chain is observed empty.
The faction roster, named-character membership and leader flags are checked
independently; a moving campaign boundary is never presented as a stable audit.
"""
import re
import struct
from eb_ai.campaign.state import UnstableCampaignState


def snapshot(read,*,known_traits):
    # These compact retail offsets are actual Alexander observations; the
    # reference header has a larger attribute prefix and cannot be copied verbatim.
    def raw(address,count):
        value=read(address,count)
        if len(value)!=count:raise RuntimeError('Short leader memory read')
        return value
    def u32(address):return struct.unpack('<I',raw(address,4))[0]
    def string(address):return raw(address,128).split(b'\0',1)[0].decode('cp1252')
    root=u32(0x27381f0)
    if not root:raise RuntimeError('Campaign is not loaded')
    campaign=u32(root)
    if not campaign:raise RuntimeError('Campaign is not loaded')
    def boundary():return (u32(root),u32(campaign+0x22c),u32(campaign+0x24c))
    before=boundary();leaders=[]
    for identifier in range(21):
        faction=u32(campaign+0x1bc+4*identifier)
        if not faction:continue
        if u32(faction+0xa0)!=identifier:raise RuntimeError('Leader roster binding differs')
        leader=u32(faction+0xac)
        if not leader:
            leaders.append({'faction':identifier,'phase':'no-leader','traits':None});continue
        array=u32(faction+0xe0);count=u32(faction+0xe8)
        if count>4096 or leader not in struct.unpack('<'+'I'*count,raw(array,4*count)):
            raise RuntimeError('Faction leader is outside its named-character roster')
        flags=u32(leader+0x1e0)
        if u32(leader+0x18c)!=faction:raise RuntimeError('Leader ownership is unqualified: faction='+str(identifier))
        if flags&9!=9:
            leaders.append({'faction':identifier,'phase':'inactive-leader','traits':None});continue
        head=u32(leader+0x108);tail=u32(leader+0x10c);node=head;previous=None;seen=set();traits={};stamps=[]
        while node:
            if node in seen or len(seen)>=1024:raise RuntimeError('Cyclic or oversized leader trait chain')
            seen.add(node);trait,prev,next_node=struct.unpack('<III',raw(node,12))
            if prev!=(previous or 0):raise UnstableCampaignState('Leader trait links changed')
            entry,level,points=struct.unpack('<IIi',raw(trait,12));name=string(u32(entry+4));rank=u32(level)
            if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,95}',name) or name not in known_traits or not 0<=rank<=10 or name in traits:
                raise RuntimeError('Leader trait does not match the pinned mod definitions')
            traits[name]={'level':rank,'points':points};stamps.append((node,trait,prev,next_node,entry,level,rank,points))
            previous=node;node=next_node
        if tail!=(previous or 0):raise UnstableCampaignState('Leader trait tail changed')
        for node,trait,prev,next_node,entry,level,rank,points in stamps:
            if struct.unpack('<III',raw(node,12))!=(trait,prev,next_node) or struct.unpack('<IIi',raw(trait,12))!=(entry,level,points) or u32(level)!=rank:
                raise UnstableCampaignState('Leader traits changed during observation')
        if u32(faction+0xac)!=leader or u32(leader+0x108)!=head or u32(leader+0x10c)!=tail or u32(leader+0x1e0)!=flags:
            raise UnstableCampaignState('Leader changed during observation')
        leaders.append({'faction':identifier,'phase':'observed','record_identity':leader,'name':string(u32(leader+0x24)),
                        'traits':traits,'alive':True,'faction_leader':True})
    if boundary()!=before:raise UnstableCampaignState('Campaign advanced during leader observation')
    return {'turn':before[2],'current_faction':u32(before[1]+0xa0),'leaders':leaders,'scope':'Current living faction leaders only; no victory declaration'}
