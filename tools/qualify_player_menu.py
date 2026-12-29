#!/usr/bin/env python3
"""Bounded menu-only qualification of ordinary-player launch/save lifecycle.

Uses genuine saves, without loading a campaign or restoring any file. Ordinary
play itself keeps an unlimited lifetime. Only this qualification is bounded.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1] / 'src'))
from eb_ai.runtime import session
from eb_ai.transport.model_choice import BATTLE_MODEL,BATTLE_EFFORT
from eb_ai.storage.receipt import atomic_json
from eb_ai.runtime.frontend_state import frontend,game_pid,main_menu_ready,UnstableFrontendState
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'scripts'))
from save_backup import inventory,verify


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image',type=Path,required=True)
    parser.add_argument('--dll',type=Path,required=True)
    parser.add_argument('--seconds',type=int,required=True)
    parser.add_argument('--public-launch',action='store_true',help='Exercise normal eb routing instead of the direct preparation API')
    args=parser.parse_args()
    if not 60<=args.seconds<=300:parser.error('A fixed60..300second qualification bound is required')
    before=inventory(session.GAME);began=time.monotonic();record=None;receipt={'phase':'starting','campaign_loaded':False,'save_restoration':False}
    try:
        if args.public_launch:
            result=subprocess.run([str(session.ROOT/'scripts/eb'),'--no-hud'],cwd=session.ROOT,capture_output=True,text=True,timeout=90)
            if result.returncode:raise RuntimeError('Public eb launch failed: '+result.stderr[-1000:])
            record=session.status()
            if not record.get('active') or record.get('scope')!='player' or Path(record['dll'])!=args.dll.absolute():
                raise RuntimeError('Public launch did not select the exact AI player payload')
            receipt['public_launch']='scripts/eb --no-hud'
        else:record=session.start(args.image,args.dll,seconds=None,control=True,port=7778,mode='sp',player=True)
        record=session.attach_commander(record,model=BATTLE_MODEL,effort=BATTLE_EFFORT);run=Path(record['run'])
        receipt.update(unit=record['unit'],invocation=record['invocation'],before_backup=record['before_player_backup'])
        # The game's own menu manager says when the main menu is settled
        # (eb_ai/frontend_state.py): read-only memory, no screenshot or focus.
        memory=None
        try:
            while time.monotonic()-began<args.seconds:
                p=session.properties(record['unit'])
                if p.get('ActiveState')!='active' or p.get('InvocationID')!=record['invocation']:raise RuntimeError('Exact player qualification game ended')
                if memory is None:
                    pid=game_pid(p['ControlGroup'])
                    if pid is None:time.sleep(.5);continue
                    memory=os.open('/proc/'+str(pid)+'/mem',os.O_RDONLY)
                try:state=frontend(lambda a,n:os.pread(memory,n,a))
                except (UnstableFrontendState,OSError):state=None
                if main_menu_ready(state):
                    receipt.update(menu_state=state,phase='menu-ready');break
                time.sleep(.5)
            else:raise TimeoutError('Player menu qualification bound exhausted')
        finally:
            if memory is not None:os.close(memory)
        runtime=subprocess.check_output(['systemctl','--user','show',record['unit'],'-p','RuntimeMaxUSec','-p','MainPID'],text=True)
        if 'RuntimeMaxUSec=infinity' not in runtime:raise RuntimeError('Ordinary game inherited a development timeout')
        record=session.stop_commander();p=session.properties(record['unit'])
        if p.get('ActiveState')!='active' or p.get('InvocationID')!=record['invocation']:raise RuntimeError('Disabling commander stopped the player game')
        receipt['commander_disable_preserved_game']=True
        old=record['commander_unit'];record=session.attach_commander(record,model=BATTLE_MODEL,effort=BATTLE_EFFORT)
        if record['commander_unit']==old:raise RuntimeError('Explicit re-enable did not attach a fresh commander')
        receipt['explicit_reenable_same_game']=True
        receipt['ordinary_runtime_limit']='infinity'
        deadline=time.monotonic()+10
        while True:
            ready=json.loads(Path(record['commander_ready']).read_text())
            arena=run/'battle-logs/arena.json'
            if arena.is_file():
                value=json.loads(arena.read_text())
                if value.get('started_at',0)>=ready['ready_at'] and value.get('native_hello',{}).get('game')=='eb-alexander':
                    receipt['native_connection_after_reenable']=True;break
            if time.monotonic()>=deadline:raise TimeoutError('Native bridge did not connect to re-enabled commander')
            time.sleep(.1)
    except BaseException as error:
        receipt.update(phase='failed',error=type(error).__name__+': '+str(error));raise
    finally:
        if record is not None:
            run=Path(record['run']);p=session.properties(record['unit'])
            if p.get('ActiveState')=='active' and p.get('InvocationID')==record['invocation']:
                cleanup=session.stop();receipt['cleanup_confirmed']=cleanup['cleanup_confirmed'] and cleanup.get('commander_cleanup_confirmed',False)
            else:receipt['cleanup_confirmed']=p.get('MainPID')=='0' and not p.get('ControlGroup')
            lifecycle=run/'player-lifecycle.json'
            if lifecycle.exists():
                value=json.loads(lifecycle.read_text());receipt['player_lifecycle']=value
                if value.get('after_backup'):
                    after=verify(Path(value['after_backup']));receipt['after_backup_verified_files']=len(after['files'])
            receipt['genuine_save_files_unchanged']=inventory(session.GAME)==before
            receipt['elapsed_seconds']=time.monotonic()-began
            if receipt.get('phase')=='menu-ready':
                receipt['phase']='passed' if receipt.get('cleanup_confirmed') and receipt['genuine_save_files_unchanged'] and receipt.get('after_backup_verified_files')==len(before) else 'failed'
            atomic_json(run/'player-menu-qualification.json',receipt);print(json.dumps(receipt),flush=True)


if __name__=='__main__':main()
