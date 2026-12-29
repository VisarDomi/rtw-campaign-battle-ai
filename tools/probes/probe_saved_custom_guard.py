#!/usr/bin/env python3
"""Check legacy-custom native fallback without issuing a tactical order."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import select
import struct
import subprocess
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[2] / 'src'))
from eb_ai.storage.receipt import atomic_json
from eb_ai.runtime.session import properties,stop
from eb_ai.battle.server import serve
from rome_ai import server as upstream


class NoOrders:
    rules='';strategy=''
    async def plan(self,*args):raise RuntimeError('Legacy negative case reached a planner; tactical orders are forbidden')
    async def close(self):pass


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--session',type=Path,required=True)
    parser.add_argument('--seconds',type=int,required=True)
    args=parser.parse_args()
    if not 30<=args.seconds<=300:parser.error('Fixed30..300second bound required')
    record=json.loads(args.session.read_text());run=Path(record['run']);receipt={'phase':'listening','model_calls':0,'tactical_orders':0}
    if record.get('scope')!='development' or record.get('spectator') or record.get('commander_unit'):
        raise RuntimeError('An exact private one-side game without a commander is required')
    def fence():
        p=properties(record['unit'])
        if p.get('ActiveState')!='active' or p.get('InvocationID')!=record['invocation']:
            raise RuntimeError('Exact game is not alive')
        return p
    fence();began=time.monotonic();upstream.LOG_DIR=run/'battle-logs';upstream.LOG_DIR.mkdir(exist_ok=True)
    print('Legacy custom negative case listening; no model calls or tactical orders',flush=True)
    try:
        asyncio.run(asyncio.wait_for(serve('127.0.0.1',record['port'],NoOrders(),8,
            record['unit'],record['invocation'],False),timeout=args.seconds))
        arena=json.loads((upstream.LOG_DIR/'arena.json').read_text())
        if 'legacy saved-custom metadata' not in str(arena.get('fault')):raise RuntimeError('Expected native legacy-metadata refusal was not observed')
        p=fence();pids=[]
        for line in subprocess.check_output(['wmctrl','-lp'],text=True).splitlines():
            fields=line.split(None,4)
            if len(fields)==5 and fields[4]=='Rome: Total War - Alexander' and p['ControlGroup'] in Path('/proc',fields[2],'cgroup').read_text():pids.append(int(fields[2]))
        if len(pids)!=1:raise RuntimeError('Expected one exact owned native window')
        pid=pids[0];pidfd=os.pidfd_open(pid);memory=os.open('/proc/'+str(pid)+'/mem',os.O_RDONLY)
        try:
            def word(address):return struct.unpack('<I',os.pread(memory,4,address))[0]
            battle=word(0x2738430);sides=word(battle+0xe24c)
            if sides!=2 or word(battle+4) not in (3,4,5):raise RuntimeError('Expected a live two-army deployment/combat')
            counts={}
            for side in range(sides):
                rows=[]
                for i in range(64):
                    army=word(battle+0x98+side*0x1c2c+0x58+i*0x6c+4)
                    if not army:continue
                    n=word(army+0x64);array=word(army+0x5c)
                    if n>64:raise RuntimeError('Unit array bounds invalid')
                    for j in range(n):
                        unit=word(array+j*4)
                        if word(unit+0x40)!=army or word(unit+0x5c)!=side:raise RuntimeError('Unit binding changed')
                        rows.append(word(unit+0x2c))
                counts[str(side)]={str(v):rows.count(v) for v in set(rows)}
            if set(tuple(c) for c in counts.values())!={('0',),('1',)}:raise RuntimeError('Original human/native AI control was not preserved')
            if select.select([pidfd],[],[],0)[0]:raise RuntimeError('Game exited during readback')
            fence();receipt.update(phase='passed',native_fault=arena['fault'],same_game_alive=True,controllers=counts,native_pid=pid)
        finally:os.close(memory);os.close(pidfd)
    except BaseException as error:
        receipt.update(phase='failed',error=type(error).__name__+': '+str(error));raise
    finally:
        p=properties(record['unit'])
        if p.get('InvocationID')==record['invocation'] and p.get('ActiveState')=='active':receipt['cleanup_confirmed']=stop()['cleanup_confirmed']
        else:receipt['cleanup_confirmed']=p.get('MainPID')=='0' and not p.get('ControlGroup')
        receipt['elapsed_seconds']=time.monotonic()-began;atomic_json(run/'saved-custom-guard.json',receipt);print(json.dumps(receipt),flush=True)


if __name__=='__main__':main()
