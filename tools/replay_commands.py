#!/usr/bin/env python3
"""Replay an exact recorded battle command stream against one private session.

This diagnoses native execution without further model calls. Original and live
packets are retained; a replay is not evidence of model strength or full battle
qualification. The source fixture and image must match the retained session.
"""
import argparse
import bisect
import hashlib
import json
from pathlib import Path
import socket
import subprocess
import time
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1] / 'src'))
from eb_ai.storage.receipt import atomic_json
from eb_ai.runtime.session import properties

p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--source-run',type=Path,required=True)
p.add_argument('--session',type=Path,required=True)
p.add_argument('--seconds',type=int,required=True)
p.add_argument('--tail-game-seconds',type=float,default=45)
p.add_argument('--allow-ui-normalization',action='store_true',help='Explicitly compare a game-written normalization of the identical fixture')
a=p.parse_args()
if not 1<=a.seconds<=1800:p.error('Select a fixed1..1800second replay bound')
r=json.loads(a.session.read_text());original=json.loads((a.source_run/'session.json').read_text())
if not r.get('spectator') or not r['control']:raise RuntimeError('Explicit private spectator session required')
fixture=Path(r['setup']).read_bytes();source_fixture=Path(original['setup']).read_bytes();translation=None
if r['image']!=original['image']:raise RuntimeError('Replay image binding differs')
if fixture!=source_fixture:
    if not a.allow_ui_normalization:raise RuntimeError('Replay fixture binding differs')
    from eb_ai.runtime.custom_setup import read_battle
    h,armies,footer=read_battle(fixture);oh,old,old_footer=read_battle(source_fixture)
    if h[:61]!=oh[:61] or h[67:]!=oh[67:] or footer!=old_footer:raise RuntimeError('Normalization changed scenario data outside UI metadata')
    for current,prior in zip(armies,old):
        if current.units or prior.units:
            if current!=prior:raise RuntimeError('Normalization changed an active army')
        elif (current.faction,current.human,current.team,current.unknown,current.flag)!=(prior.faction,prior.human,prior.team,prior.unknown,prior.flag):
            raise RuntimeError('Normalization changed inactive slot semantics')
    translation={'reason':'explicit game-written UI normalization, identical active armies and scenario',
                 'source_sha256':hashlib.sha256(source_fixture).hexdigest(),'target_sha256':hashlib.sha256(fixture).hexdigest(),
                 'header_differences':[(i,x,y) for i,(x,y) in enumerate(zip(oh,h)) if x!=y]}
live=properties(r['unit'])
if live['ActiveState']!='active' or live['InvocationID']!=r['invocation']:raise RuntimeError('Exact session not active')
rows=[json.loads(l) for l in (a.source_run/'battle-logs/battle-stream.jsonl').read_text().splitlines()]
states=[(x['received_at'],x['message']['t']) for x in rows if x['message']['type']=='state' and x['message']['stage']==5]
walls=[x[0] for x in states]
schedule=[]
for file in sorted((a.source_run/'battle-logs').glob('wire-*.jsonl')):
    for line in file.read_text().splitlines():
        row=json.loads(line);msg=row['message']
        if msg['type']!='orders':continue
        i=bisect.bisect_right(walls,row['sent_at'])-1
        t=0 if i<0 else states[i][1]+min(.6,max(0,row['sent_at']-walls[i]))
        schedule.append((t,msg))
schedule.sort(key=lambda x:x[0]);last=schedule[-1][0]
run=Path(r['run']);receipt={'source_run':str(a.source_run),'source_wire_messages':len(schedule),
    'last_source_game_time':last,'phase':'listening','model_calls':0,'script_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
receipt['fixture_translation']=translation
atomic_json(run/'replay-receipt.json',receipt)
server=socket.socket();server.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);server.bind(('127.0.0.1',r['port']));server.listen(1);server.settimeout(30)
print('replay listening',len(schedule),'messages, last t',round(last,2),flush=True)
c=None;stream=None;index=0;latest=None;began=time.monotonic()
try:
    c,_=server.accept();c.settimeout(10);stream=c.makefile('rb')
    with (run/'replay-stream.jsonl').open('x') as log:
        while time.monotonic()-began<a.seconds:
            line=stream.readline()
            if not line:raise RuntimeError('Native bridge disconnected before replay completion')
            msg=json.loads(line);log.write(json.dumps({'received_at':time.time(),'message':msg})+'\n');log.flush()
            if msg['type']=='battle_start':
                if msg.get('spectator') is not True:raise RuntimeError('Spectator authority missing')
                for side in (0,1):c.sendall((json.dumps({'type':'control','owner_side':side,'take':True})+'\n').encode())
                receipt['phase']='awaiting-combat';atomic_json(run/'replay-receipt.json',receipt)
            if msg['type']=='bridge_fault':raise RuntimeError('Native fault: '+str(msg))
            if msg['type']!='state' or msg['stage']!=5:continue
            latest=msg
            while index<len(schedule) and schedule[index][0]<=msg['t']:
                order=schedule[index][1];c.sendall((json.dumps(order)+'\n').encode());log.write(json.dumps({'sent_at':time.time(),'source_t':schedule[index][0],'message':order})+'\n');log.flush();index+=1
            if receipt.get('last_progress_t',-60)+30<=msg['t']:
                receipt.update(phase='replaying',last_progress_t=msg['t'],sent=index)
                atomic_json(run/'replay-receipt.json',receipt);print('t',msg['t'],'sent',index,'context',msg.get('engine_context_depth'),flush=True)
            if index==len(schedule) and msg['t']>=last+a.tail_game_seconds:
                receipt.update(phase='passed',last_state_t=msg['t'],sent=index,units=len(msg['units']))
                break
        else:raise TimeoutError('Fixed replay wall bound exhausted')
except BaseException as error:
    receipt.update(phase='failed',error=type(error).__name__+': '+str(error),sent=index,last_state_t=latest['t'] if latest else None)
    raise
finally:
    receipt['elapsed_seconds']=time.monotonic()-began
    if stream:stream.close()
    if c:c.close()
    server.close()
    live=properties(r['unit'])
    if live.get('InvocationID')==r['invocation'] and live.get('ActiveState') in ('active','activating'):
        subprocess.run(['systemctl','--user','stop',r['unit']],check=True,timeout=35)
    live=properties(r['unit']);receipt['cleanup_confirmed']=live.get('MainPID')=='0' and live.get('ActiveState') not in ('active','activating','deactivating')
    atomic_json(run/'replay-receipt.json',receipt);print(json.dumps(receipt),flush=True)
