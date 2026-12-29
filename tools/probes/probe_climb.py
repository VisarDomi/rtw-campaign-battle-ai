#!/usr/bin/env python3
"""Finite, model-free NPC ladder/tower test in one exact private siege.

Order the existing equipment onto a wall, then enter the plaza using ordinary
movement. Require surviving crew, equipment placement, direct ownership and
closed, undamaged gates throughout. Retain the entire stream for inspection.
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
from eb_ai.runtime.session import properties,stop


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--session',type=Path,required=True)
    parser.add_argument('--equipment',choices=['ladders','tower'],required=True)
    parser.add_argument('--seconds',type=int,required=True)
    args=parser.parse_args()
    if not 60<=args.seconds<=1800:parser.error('A finite60..1800second bound is required')
    record=json.loads(args.session.read_text());run=Path(record['run'])
    if record.get('scope')!='development' or not record.get('spectator') or record.get('commander_unit'):
        raise RuntimeError('One private spectator game without models is required')
    def fence():
        p=properties(record['unit'])
        if p.get('ActiveState')!='active' or p.get('InvocationID')!=record['invocation']:
            raise RuntimeError('Exact private game ended or changed')
    fence();began=time.monotonic();deadline=began+args.seconds
    receipt={'phase':'listening','equipment':args.equipment,'model_calls':0,
             'source_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    output=run/'climb-probe.json';atomic_json(output,receipt)
    buildings={};gates={};baseline_gates={};unit=None;target=None;plaza=None;actor=None;initial=None;placed=None;moved=False;last_progress=-100
    connection=None;stream=None
    server=socket.socket();server.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
    server.bind(('127.0.0.1',record['port']));server.listen(1);server.settimeout(min(60,args.seconds))
    print('Climbing probe listening',flush=True)
    try:
        connection,_=server.accept();connection.settimeout(10);stream=connection.makefile('rb')
        with (run/'climb-probe-stream.jsonl').open('x') as log:
            def send(message):
                fence();connection.sendall((json.dumps(message)+'\n').encode())
                log.write(json.dumps({'sent_at':time.time(),'message':message})+'\n');log.flush()
            while time.monotonic()<deadline:
                line=stream.readline()
                if not line:raise RuntimeError('Bridge disconnected')
                message=json.loads(line);kind=message['type']
                log.write(json.dumps({'received_at':time.time(),'message':message})+'\n');log.flush()
                if kind=='bridge_fault' or kind=='order_rejected':raise RuntimeError(str(message))
                if kind=='battle_start':
                    if not message.get('spectator') or message.get('battle_type')!=3:
                        raise RuntimeError('An actual custom assault is required')
                    actor=message['ai_alliance'];plaza=message['map']['plaza']
                    if message['side_defenders'][actor]!=0 or not plaza:raise RuntimeError('NPC must attack a known settlement')
                    receipt.update(battle_start=message,actor_side=actor)
                    send({'type':'control','owner_side':actor,'take':True})
                if kind=='buildings':buildings={b['id']:b for b in message['items']}
                if kind=='building_status':
                    for row in message['items']:
                        if row[0] in buildings and buildings[row[0]]['kind']==4:
                            gates[row[0]]=row
                            if row[0] not in baseline_gates:baseline_gates[row[0]]=row[1]
                            if row[1]!=baseline_gates[row[0]] or row[4]!=0:
                                raise RuntimeError('A gate was damaged/opened; climbing-only inference is invalid')
                if kind!='state' or message['stage']!=5 or actor is None:continue
                t=message['t'];receipt['last_battle_time']=t
                humans=[u for u in message['units'] if u['alliance']==receipt['battle_start']['human_alliance']]
                if not humans or any(u['raw']['controller']!=0 or u['raw']['model_controlled'] for u in humans):
                    raise RuntimeError('Human ownership changed')
                receipt['human_samples_checked']=receipt.get('human_samples_checked',0)+1
                if unit is None:
                    engine=1 if args.equipment=='ladders' else 2
                    carriers=[u for u in message['units'] if u['alliance']==actor and u['engines']>0 and u['engine_type']==engine]
                    walls=[b for b in buildings.values() if b['kind']==2 and b['damage']>0]
                    if not carriers or not walls:continue
                    unit,target=min(((u,b) for u in carriers for b in walls),key=lambda pair:math.hypot(pair[0]['x']-pair[1]['x'],pair[0]['y']-pair[1]['y']))
                    initial=unit['soldiers'];receipt.update(phase='approaching-wall',carrier=unit,wall=target)
                    if unit['game_ai'] or unit['raw']['controller']!=2:raise RuntimeError('Equipment is still delegated to native AI')
                    send({'type':'orders','orders':[{'unit':unit['id'],'owner_side':actor,'cmd':cmd,**fields}
                        for cmd,fields in [('skirmish',{'on':False}),('fire_at_will',{'on':False}),
                            ('attack_building',{'building':target['id'],'run':False})]]})
                    print('Ordered',args.equipment,'unit',unit['id'],'onto wall',target['id'],flush=True)
                actual=next((u for u in message['units'] if u['id']==unit['id']),None)
                if actual is None or actual['soldiers']<initial*.5:raise RuntimeError('Crew disappeared or suffered excessive losses; no climbing proof')
                if actual['raw']['controller']!=2 or actual['game_ai'] or not actual['raw']['model_controlled']:
                    raise RuntimeError('Direct equipment ownership lost')
                if actual['engines']==0 and placed is None:
                    placed=t;receipt.update(equipment_detached_at=t,phase='observing-climb')
                    print('Equipment placed/detached; waiting for interior entry',flush=True)
                if placed is not None and t-placed>=60 and not moved:
                    send({'type':'orders','orders':[{'unit':unit['id'],'owner_side':actor,'cmd':'move',
                        'x':plaza[0],'y':plaza[1],'coordinate_mode':3,'run':False}]})
                    moved=True;receipt['plaza_move_at']=t
                if placed is not None and moved and gates and all(r[4]==0 for r in gates.values()) and math.hypot(actual['x']-plaza[0],actual['y']-plaza[1])<plaza[2]/2:
                    receipt.update(phase='passed-scoped',carrier_final=actual,gates=gates,
                        scope='Direct equipment order, subsequent surviving unit formation at plaza, all observed gates closed and undamaged; inspect stream/visual proof for climbing animation')
                    return
                if t-last_progress>=30:
                    last_progress=t;receipt.update(carrier_latest=actual,gates=gates);atomic_json(output,receipt)
            raise TimeoutError('No qualified interior entry before the fixed bound')
    except BaseException as error:
        receipt.update(phase='failed',error=type(error).__name__+': '+str(error));raise
    finally:
        if stream:stream.close()
        if connection:connection.close()
        server.close()
        p=properties(record['unit'])
        if p.get('InvocationID')==record['invocation'] and p.get('ActiveState')=='active':receipt['cleanup_confirmed']=stop()['cleanup_confirmed']
        else:receipt['cleanup_confirmed']=p.get('MainPID')=='0'
        receipt['elapsed_seconds']=time.monotonic()-began;atomic_json(output,receipt);print(json.dumps(receipt),flush=True)


if __name__=='__main__':main()
