"""Quarantined read-only mechanics inspection; never a model observation API."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import select
import struct
import subprocess

from eb_ai.runtime.session import properties,boot_binding


@contextmanager
def owned_memory(record,context,*,terminal=None):
    before=properties(record['unit'])
    if before.get('ActiveState')!='active' or before.get('InvocationID')!=record['invocation'] or record['boot']['id']!=boot_binding()['id']:
        raise RuntimeError('Exact private probe invocation/boot is not active')
    if record.get('scope')!='development' or hashlib.sha256(Path(record['image']).read_bytes()).hexdigest()!=record['image_sha256']:
        raise RuntimeError('Private probe image binding differs')
    group=before.get('ControlGroup')
    if not group:raise RuntimeError('Probe has no owned control group')
    candidates=[]
    for line in subprocess.check_output(['wmctrl','-lp'],text=True).splitlines():
        parts=line.split(None,4)
        if len(parts)!=5 or parts[4]!='Rome: Total War - Alexander':continue
        paths=[row.split(':',2)[2] for row in Path('/proc',parts[2],'cgroup').read_text().splitlines()]
        if any(p==group or p.startswith(group+'/') for p in paths):candidates.append(int(parts[2]))
    if len(candidates)!=1:raise RuntimeError('One exact owned probe window required')
    pidfd=os.pidfd_open(candidates[0]);fd=None
    try:
        fd=os.open(f'/proc/{candidates[0]}/mem',os.O_RDONLY)
        def read(address,count):
            value=os.pread(fd,count,address)
            if len(value)!=count:raise RuntimeError('Short independent probe read')
            return value
        def u(address):return struct.unpack('<I',read(address,4))[0]
        campaign=u(u(0x27381f0));faction=u(campaign+0x22c)
        def fence():
            after=properties(record['unit'])
            if select.select([pidfd],[],[],0)[0] or any(after.get(k)!=before.get(k) for k in ('InvocationID','ControlGroup','ActiveState','MainPID')):
                raise RuntimeError('Owned probe invocation changed during inspection')
            if terminal is None:
                if (u(campaign+0x22c),u(faction+0xa0),u(campaign+0x24c))!=(faction,context['faction'],context['turn']):
                    raise RuntimeError('Probe campaign boundary changed during inspection')
            else:
                # A stock loss may finish the NPC phase beneath the defeat
                # scroll. Bind this read to the actual terminal object and
                # recipient, rather than a prior managed-turn event.
                root=terminal['root_identity'];widget=terminal['result_identity'];message=terminal['message_identity']
                winner=u(widget+0x2bc);winner=winner if winner<21 else -1
                if u(u(0x27381f0))!=campaign or terminal.get('phase')!='observed' or u(root)!=0x2a5a540 or u(root+0x2e8)!=widget or u(widget)!=0x2a6e220 or read(root+0x28,1)[0]&0x18!=0x18 or u(root+0x2dc)!=message or u(message)!=terminal['message_vtable']:
                    raise RuntimeError('Exact active terminal object/message changed during inspection')
                if (u(u(0x2738340)),bool(read(widget+0x2c0,1)[0]),winner)!=(terminal['viewer_faction'],terminal['screen_victory'],terminal['winner_faction']):
                    raise RuntimeError('Native terminal recipient/result changed during inspection')
        fence()
        try:yield read,u,campaign
        finally:fence()
    finally:
        if fd is not None:os.close(fd)
        os.close(pidfd)


def city_buildings(record,context,target):
    with owned_memory(record,context) as (read,u,campaign):
        faction=u(campaign+0x1bc+4*target['faction']);count=u(faction+0x118)
        if count>256 or not 0<=target['id']<count:raise RuntimeError('Probe target city vector changed')
        city=u(u(faction+0x110)+4*target['id'])
        if city!=target['identity'] or u(city+0x194)!=faction:raise RuntimeError('Probe target city identity changed')
        count=u(city+0x704)
        if count>64:raise RuntimeError('Probe building vector is unqualified')
        result=[]
        for index in range(count):
            building=u(city+0x604+4*index)
            if u(building+0x60)!=city:raise RuntimeError('Probe building owner differs')
            entry=u(building+0x2c)
            result.append({'identity':building,'type':read(u(entry+0x68),96).split(b'\0',1)[0].decode('ascii'),
                'level':read(building+0x30,1)[0],'health_raw':struct.unpack('<i',read(building+0x4c,4))[0]})
        return result


def pending_events(record,context):
    with owned_memory(record,context) as (read,u,campaign):
        manager=u(0x2738484);result=[]
        for array_offset,count_offset in ((0xc,0x14),(0x30,0x38)):
            count=u(manager+count_offset);array=u(manager+array_offset)
            if count>512:raise RuntimeError('Probe event vector is unqualified')
            for index in range(count):
                event=u(array+4*index);name=read(u(event+0x1c),96).split(b'\0',1)[0].decode('ascii',errors='replace') if u(event+0x1c) else ''
                result.append({'identity':event,'vtable':u(event),'event_type':u(event+0x34c),
                    'nested_event_type':u(event+0xb0+0x34c) if u(event)==0x2a704c0 else None,
                    'flags':read(event+0x28,1)[0],'requires_acknowledgment':read(event+0x441,1)[0],
                    'display_method':u(u(event)+0x94),'name':name,'vector':array_offset})
        return result
