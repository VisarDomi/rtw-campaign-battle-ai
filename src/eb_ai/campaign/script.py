"""Read-only EBscript proof for the pinned classic Alexander image."""
import struct


class UnstableScriptState(RuntimeError):pass


def snapshot(read):
    def u(address):
        data=read(address,4)
        if len(data)!=4:raise UnstableScriptState('Truncated native script state')
        return struct.unpack('<I',data)[0]
    def text(address):
        if address<0x10000:return ''
        return read(address,128).split(b'\0',1)[0].decode('ascii',errors='replace')
    count=u(0x124d5f0);slots=u(0x124d5f4)
    if not 0<count<=4096:return {'phase':'catalogue-unavailable'}
    matches=[]
    for index in range(count):
        slot=slots+index*0x44
        if text(u(slot))=='EBBS_Thread':matches.append(slot+8)
    if len(matches)!=1:raise UnstableScriptState('One EBBS advice definition required')
    thread=matches[0];items=u(thread+0x28)
    if u(thread+0x30)!=1 or text(u(items+0x38))!='EBBS_Text_01':
        raise UnstableScriptState('Unknown EBBS advice item')
    script=u(items+0x48)
    path=text(u(script+8))
    if u(script)!=0x29fd2fc or path.casefold()!='eb/data/scripts/show_me/ebbs_script.txt':
        raise UnstableScriptState('Unknown compiled EBscript')
    world=u(0x2738324)
    def linked(head,tail,previous_offset,next_offset,limit):
        nodes=[];seen=set();previous=0;node=u(head)
        while node:
            if len(nodes)>=limit or node in seen or u(node+previous_offset)!=previous:
                raise UnstableScriptState('Native script list changed or is cyclic')
            nodes.append(node);seen.add(node);previous=node;node=u(node+next_offset)
        if previous!=u(tail):raise UnstableScriptState('Native script list tail changed')
        return nodes
    queue=linked(world+0x2c0,world+0x2c4,8,12,1024)
    pending=linked(script+0x10,script+0x14,4,8,32768)
    entries=sum(u(node)==script for node in queue)
    if entries>1:raise UnstableScriptState('Duplicate EBscript scheduler entries')
    commands=u(script+0x20);begin=u(script+0x18);cursor=u(script+0x24)
    if not 0<commands<=65536 or not begin<=cursor<=begin+4*commands or (cursor-begin)%4:
        raise UnstableScriptState('Unknown compiled script cursor')
    return {'phase':'active' if entries==1 and pending else 'queued' if entries else 'inactive',
            'compiled_script':script,'source':path,'scheduler_entries':entries,
            'native_initializer_active':bool(u(world+0x2bc)),
            'active_yielding_commands':len(pending),'command_count':commands,
            'command_cursor':(cursor-begin)//4,'turn':u(world+0x24c),
            'year':struct.unpack('<i',read(world+0x2f8,4))[0]}
