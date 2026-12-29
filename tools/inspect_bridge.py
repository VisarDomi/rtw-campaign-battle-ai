#!/usr/bin/env python3
"""Finite text-only diagnostic peer. JSON lines on stdin send native commands.

Run against an explicitly started private game without a commander. Every input
and output packet is recorded locally; the terminal prints compact summaries.
"""
import argparse
import collections
import json
from pathlib import Path
import select
import socket
import sys
import time

p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--port',type=int,default=7778)
p.add_argument('--seconds',type=int,required=True)
p.add_argument('--log',type=Path,required=True)
a=p.parse_args()
if not 1<=a.seconds<=3600:p.error('Select a fixed1..3600second diagnostic bound')
a.log.parent.mkdir(parents=True,exist_ok=True)
server=socket.socket();server.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
server.bind(('127.0.0.1',a.port));server.listen(1);server.settimeout(min(60,a.seconds))
print('Listening, no automatic control or model calls',flush=True)
connection,_=server.accept();connection.setblocking(False)
data=b'';deadline=time.monotonic()+a.seconds;last={}
try:
    with a.log.open('x') as out:
        while time.monotonic()<deadline:
            ready,_,_=select.select([connection,sys.stdin],[],[],min(1,max(0,deadline-time.monotonic())))
            if sys.stdin in ready:
                line=sys.stdin.readline()
                if not line:break
                msg=json.loads(line)
                if msg.get('type') not in ('observe','control','orders','inspect','campaign_request'):raise ValueError('Unknown diagnostic command')
                connection.sendall((json.dumps(msg)+'\n').encode())
                out.write(json.dumps({'sent_at':time.time(),'message':msg})+'\n');out.flush()
                print('SENT',json.dumps(msg),flush=True)
            if connection not in ready:continue
            chunk=connection.recv(1024*1024)
            if not chunk:break
            data+=chunk
            while b'\n' in data:
                line,data=data.split(b'\n',1);msg=json.loads(line);kind=msg.get('type')
                out.write(json.dumps({'received_at':time.time(),'message':msg})+'\n');out.flush()
                signature=msg.get('stage') if kind in ('state','raw_state','battle_status') else None
                if kind in last and last[kind]==signature:continue
                last[kind]=signature
                if kind in ('state','raw_state'):
                    print(kind,'stage',signature,'t',msg.get('t'),'units',len(msg['units']),
                          'controllers',dict(collections.Counter(u.get('raw',u).get('controller') for u in msg['units'])),
                          'withdraw',dict(collections.Counter(str(u.get('raw',{}).get('can_withdraw')) for u in msg['units'])),flush=True)
                elif kind=='terrain':print('terrain',msg['n'],'range',min(msg['heights_dm'])/10,max(msg['heights_dm'])/10,flush=True)
                elif kind=='building_debug':print(kind,'total',msg['total'],'kinds',dict(collections.Counter(i['kind'] for i in msg['items'])),flush=True)
                elif kind=='map_debug':print(kind,'stage',msg.get('stage'),'ford sources',msg.get('ford_sources'),flush=True)
                else:print('RECEIVED',json.dumps(msg)[:1800],flush=True)
finally:
    connection.close();server.close()
