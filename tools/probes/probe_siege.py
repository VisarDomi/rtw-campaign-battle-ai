#!/usr/bin/env python3
"""One finite ram-versus-gate qualification using native, paid-for equipment.

No models, altered hit points, unit spawning, automatic victory or production
writes. A lower native gate HP after the bound ram order is the required pass.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import socket
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[2] / 'src'))
from eb_ai.storage.receipt import atomic_json
from eb_ai.runtime.session import properties, stop


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--session',type=Path,required=True)
    parser.add_argument('--seconds',type=int,required=True)
    parser.add_argument('--native-equipment',action='store_true',help='Observe the explicit NPC siege delegation; do not order the native crew')
    parser.add_argument('--npc-attacker',action='store_true',help='Order only the actual NPC attacker; keep the human army untouched')
    args=parser.parse_args()
    if not 30<=args.seconds<=1200:parser.error('Choose a fixed30..1200second probe bound')
    record=json.loads(args.session.read_text());run=Path(record['run'])
    if record.get('scope','development')!='development' or not record.get('spectator') or record.get('commander_unit'):
        raise RuntimeError('An explicit private spectator game without models is required')
    current=properties(record['unit'])
    if current.get('ActiveState')!='active' or current.get('InvocationID')!=record['invocation']:
        raise RuntimeError('Exact game is not active')
    receipt={'phase':'listening','model_calls':0,'native_equipment':args.native_equipment,'npc_attacker':args.npc_attacker,'source_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    atomic_json(run/'siege-probe.json',receipt)
    began=time.monotonic();connection=None;stream=None;buildings={};target=None;unit=None;last_sent=-100;actor=0
    server=socket.socket();server.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
    server.bind(('127.0.0.1',record['port']));server.listen(1);server.settimeout(30)
    print('Native siege probe listening',flush=True)
    try:
        connection,_=server.accept();connection.settimeout(10);stream=connection.makefile('rb')
        with (run/'siege-probe-stream.jsonl').open('x') as log:
            def send(message):
                connection.sendall((json.dumps(message)+'\n').encode())
                log.write(json.dumps({'sent_at':time.time(),'message':message})+'\n');log.flush()
            while time.monotonic()-began<args.seconds:
                line=stream.readline()
                if not line:raise RuntimeError('Bridge disconnected before gate-damage proof')
                message=json.loads(line);kind=message['type']
                log.write(json.dumps({'received_at':time.time(),'message':message})+'\n');log.flush()
                if kind=='bridge_fault':raise RuntimeError(str(message))
                if kind=='battle_start':
                    if not message.get('spectator') or message.get('battle_type') not in (3,4):
                        raise RuntimeError('Expected an actual siege battle')
                    receipt['battle_start']=message
                    if args.native_equipment or args.npc_attacker:
                        actor=message['ai_alliance']
                        if message['side_defenders'][actor]!=0:raise RuntimeError('The NPC must be the actual attacking side')
                    receipt['actor_side']=actor
                    send({'type':'control','owner_side':actor,'take':True})
                if kind=='buildings':buildings={b['id']:b for b in message['items']}
                if kind=='building_status' and target is not None:
                    for row in message['items']:
                        if row[0]==target['id']:
                            receipt['latest_gate_hp']=row[1]
                            if row[1]<receipt['initial_gate_hp']:
                                receipt.update(phase='passed',elapsed_seconds=time.monotonic()-began)
                                print('Actual gate damage',receipt['initial_gate_hp'],'->',row[1],flush=True)
                                return
                if kind!='state' or message['stage']!=5:continue
                if args.npc_attacker:
                    humans=[u for u in message['units'] if u['alliance']==receipt['battle_start']['human_alliance']]
                    if not humans or any(u['raw']['controller']!=0 or u['raw']['model_controlled'] for u in humans):
                        raise RuntimeError('Human army ownership changed during NPC-only equipment test')
                    receipt['human_samples_checked']=receipt.get('human_samples_checked',0)+1
                receipt['last_battle_time']=message['t']
                if unit is None:
                    carriers=[u for u in message['units'] if u['alliance']==actor and u['engines']>0 and u['engine_type']==0]
                    gates=[b for b in buildings.values() if b['kind']==4 and b['damage']>0 and b.get('owner')!=actor]
                    if not carriers or not gates:continue
                    unit,target=min(((u,b) for u in carriers for b in gates),key=lambda pair:math.hypot(pair[0]['x']-pair[1]['x'],pair[0]['y']-pair[1]['y']))
                    receipt.update(phase='ram-approaching',carrier=unit,gate=target,initial_gate_hp=target['damage'])
                    print('Ram unit',unit['id'],'attacks gate',target['id'],flush=True)
                actual=next((u for u in message['units'] if u['id']==unit['id']),None)
                if (actual is None or actual['engines']==0) and 'equipment_detached_at' not in receipt:
                    # A zero count alone cannot distinguish destruction,
                    # dropping and completed placement. Continue observing the
                    # actual gate within the original fixed bound.
                    receipt.update(equipment_detached_at=message['t'],carrier_at_detachment=actual,
                                   phase='observing-gate-after-detachment')
                    atomic_json(run/'siege-probe.json',receipt)
                    print('Equipment detached; observing actual gate health',flush=True)
                if last_sent<0:
                    if args.native_equipment:
                        if actual.get('game_ai') is not True or actual['raw']['controller']!=1 or actual['raw']['model_controlled'] is not True:
                            raise RuntimeError('Native siege delegation lacks its exact ownership markers')
                        receipt['delegation_observed']=True
                    else:
                        if args.npc_attacker and (actual.get('game_ai') or actual['raw']['controller']!=2 or actual['raw']['model_controlled'] is not True):
                            raise RuntimeError('Ram crew is not directly model-owned')
                        send({'type':'orders','owner_side':actor,'orders':[
                            {'unit':unit['id'],'cmd':'skirmish','on':False,'owner_side':actor},
                            {'unit':unit['id'],'cmd':'fire_at_will','on':False,'owner_side':actor},
                            {'unit':unit['id'],'cmd':'attack_building','building':target['id'],'run':False,'owner_side':actor}]})
                        receipt['carrier_modes']={'skirmish':False,'fire_at_will':False}
                    receipt['order_battle_time']=message['t']
                    last_sent=message['t']
                if message['t']-receipt.get('last_progress_time',-100)>=30:
                    receipt.update(last_progress_time=message['t'],carrier_latest=actual)
                    atomic_json(run/'siege-probe.json',receipt)
            raise TimeoutError('No actual gate damage before the fixed probe bound')
    except BaseException as error:
        receipt.update(phase='failed',error=type(error).__name__+': '+str(error));raise
    finally:
        if stream:stream.close()
        if connection:connection.close()
        server.close()
        latest=properties(record['unit'])
        if latest.get('ActiveState')=='active' and latest.get('InvocationID')==record['invocation']:
            cleanup=stop();receipt['cleanup_confirmed']=cleanup['cleanup_confirmed']
        else:receipt['cleanup_confirmed']=latest.get('MainPID')=='0'
        receipt['elapsed_seconds']=time.monotonic()-began;atomic_json(run/'siege-probe.json',receipt)
        print(json.dumps(receipt),flush=True)


if __name__=='__main__':main()
