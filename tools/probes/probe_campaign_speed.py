#!/usr/bin/env python3
"""Read-only: sample the engine's campaign animation-speed state in the one private game.

    probe_campaign_speed.py NAME OUT.jsonl

NAME is the run name (runtime/battle-ai/NAME-start.json). Writes one JSON line per change:
movement-queue count, the speed object's flags (+0x239 speed-up on, +0x23a speed-up suppressed,
+0x23b animation clock paused; object at [0x02738324], read by FUN_00455814/FUN_00455870), the
fast-forward flags (0x273842c, [0x2738430]+0x46/+0x4c/+0x50), campaign mode ([0x2738430]+0x20) and
the CAMPAIGN_MAP_GAME_SPEED byte (0x1025060). Reads /proc/PID/mem of the owned game only; no writes.
"""
import json,os,struct,subprocess,sys,time
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]


def main():
    name,out=sys.argv[1],Path(sys.argv[2])
    start=json.loads((ROOT/'runtime/battle-ai'/(name+'-start.json')).read_text());unit=start['unit']
    group=subprocess.check_output(['systemctl','--user','show',unit,'-p','ControlGroup','--value'],text=True).strip()
    pid=None
    while pid is None:
        for line in subprocess.check_output(['wmctrl','-lp'],text=True).splitlines():
            p=line.split(None,4)
            if len(p)==5 and p[4]=='Rome: Total War - Alexander':
                if any(r.split(':',2)[2].startswith(group) for r in Path(f'/proc/{p[2]}/cgroup').read_text().splitlines()):pid=int(p[2])
        if pid is None:time.sleep(2)
    fd=os.open(f'/proc/{pid}/mem',os.O_RDONLY)
    def u32(a):return struct.unpack('<I',os.pread(fd,4,a))[0]
    def u8(a):return os.pread(fd,1,a)[0]
    last=None
    with out.open('w') as f:
        while subprocess.run(['systemctl','--user','is-active','--quiet',unit]).returncode==0:
            try:
                speed=u32(0x2738324);ff=u32(0x2738430)
                v={'queue':u32(u32(0x2738348)+0x6c+8),'battles':u32(u32(0x2738338)+4),
                   'speed_up':u8(speed+0x239),'suppressed':u8(speed+0x23a),'paused':u8(speed+0x23b),
                   'ff':u8(0x273842c),'ff46':u8(ff+0x46),'ff4c':u8(ff+0x4c),'ff50':round(struct.unpack('<f',os.pread(fd,4,ff+0x50))[0],3),
                   'mode':u32(ff+0x20),'game_speed':u8(0x1025060)}
            except OSError:v=None
            if v!=last:f.write(json.dumps({'t':time.time(),**(v or {'unreadable':True})})+'\n');f.flush();last=v
            time.sleep(.02)


if __name__=='__main__':main()
