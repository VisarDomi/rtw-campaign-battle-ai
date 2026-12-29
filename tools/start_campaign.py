#!/usr/bin/env python3
"""Load one preserved private campaign seed; no campaign strategy/UI replay.

Moves other private save copies aside without touching genuine saves. Waits for
the game's own main menu (read from its memory), tells the parent, which asks
the bridge for the native quick-load, then waits for the loaded campaign map.
No synthetic input, screenshots or window focus; a finite startup deadline.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1] / 'src'))
from eb_ai.storage.receipt import atomic_json
from eb_ai.runtime.session import properties
from eb_ai.campaign.state import snapshot
from eb_ai.campaign.script import snapshot as script_snapshot,UnstableScriptState
from eb_ai.runtime.frontend_state import frontend,game_pid,main_menu_ready,UnstableFrontendState,process_sample,gpu_memory


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--session',type=Path,required=True)
    parser.add_argument('--save',required=True)
    parser.add_argument('--seconds',type=int,required=True)
    parser.add_argument('--native-bootstrap',action='store_true',help='Parent requests native loading after the frontend-ready signal (required)')
    args=parser.parse_args()
    if not args.native_bootstrap:parser.error('Menu clicks were removed; the parent must request the native quick-load')
    if not 30<=args.seconds<=300:parser.error('Fixed30..300second startup bound required')
    if Path(args.save).name!=args.save or not args.save.lower().endswith('.sav'):parser.error('One private save basename is required')
    r=json.loads(args.session.read_text());run=Path(r['run'])
    if r.get('scope')!='development' or r.get('roster_mode')!='sp':raise RuntimeError('Private SP only')
    selected=run/'mutable/EB/saves'/args.save
    if not selected.is_file():raise RuntimeError('Selected private seed is absent')
    receipt={'phase':'preparing','selected_save':args.save,'sha256':hashlib.sha256(selected.read_bytes()).hexdigest(),'genuine_saves_written':False}
    preserved=run/'preserved-campaign-seeds';preserved.mkdir(exist_ok=False)
    receipt['other_private_copies_preserved']=[]
    for p in selected.parent.iterdir():
        if p!=selected and p.suffix.lower()=='.sav':
            receipt['other_private_copies_preserved'].append({'name':p.name,'sha256':hashlib.sha256(p.read_bytes()).hexdigest()});p.rename(preserved/p.name)
    began=time.monotonic();native_pid=None;memory=None;states=open(run/'frontend-states.jsonl','a')
    last_state=None;read_counts={'ok':0,'unstable':0};last_heartbeat=0.0
    def startup_diagnostics():
        report={'elapsed_seconds':round(time.monotonic()-began,2),'last_state':last_state,
                'frontend_reads':dict(read_counts),'process':process_sample(native_pid),'gpu':gpu_memory()}
        game_log=run/'game.log'
        if game_log.is_file():
            report['game_log_bytes']=game_log.stat().st_size
            try:
                lines=game_log.read_text(errors='replace').splitlines()
                report['game_log_tail']=[line[:200] for line in lines if 'trace:' not in line][-8:]
            except OSError:pass
        return report
    def fence():
        if time.monotonic()-began>=args.seconds:raise TimeoutError('Private campaign startup bound exhausted')
        p=properties(r['unit'])
        if p.get('InvocationID')!=r['invocation'] or p.get('ActiveState')!='active':raise RuntimeError('Exact private game ended')
        return p
    try:
        # The game's own menu manager says when the main menu is the settled
        # top page (eb_ai/frontend_state.py): no screenshot, focus or pointer.
        last=None
        while True:
            p=fence()
            if memory is None:
                native_pid=game_pid(p['ControlGroup'])
                if native_pid is None:time.sleep(.25);continue
                memory=os.open('/proc/'+str(native_pid)+'/mem',os.O_RDONLY)
            try:state=frontend(lambda a,n:os.pread(memory,n,a));read_counts['ok']+=1
            except (UnstableFrontendState,OSError):state=None;read_counts['unstable']+=1
            if state!=last_state:
                states.write(json.dumps({'t':round(time.monotonic()-began,2),'state':state})+'\n');states.flush();last_state=state
            now=time.monotonic()
            if now-last_heartbeat>=15:
                last_heartbeat=now
                print(json.dumps({'startup_heartbeat':round(now-began,2),'last_state':last_state,
                                  'process':process_sample(native_pid),'gpu':gpu_memory()}),flush=True)
            if main_menu_ready(state):break
            time.sleep(.25)
        receipt['frontend_ready_seconds']=round(time.monotonic()-began,2)
        print('Campaign frontend ready',flush=True)
        while True:
            fence()
            mode=struct.unpack('<I',os.pread(memory,4,0x27421c4))[0];flags=struct.unpack('<I',os.pread(memory,4,0x27421e8))[0]
            # Campaign headers become populated before the loader finishes
            # filling the faction arrays. Wait for the actual map cursor first.
            if mode!=5 or not flags&0x40:time.sleep(.5);continue
            value=snapshot(lambda a,n:os.pread(memory,n,a))
            if value:break
            time.sleep(.5)
        if r.get('automatic_ebscript'):
            while True:
                fence()
                try:script=script_snapshot(lambda a,n:os.pread(memory,n,a))
                except UnstableScriptState:time.sleep(.1);continue
                if script['phase']=='active':break
                time.sleep(.1)
            receipt['background_script']=script
        # The private preferences carry the game's own campaign speed-up
        # (session record campaign_map_speed_up); no synthetic key press.
        receipt.update(phase='campaign-loaded',snapshot=value,native_pid=native_pid,space_presses_after_load=0,campaign_map_speed_up=r.get('campaign_map_speed_up'),cursor_mode=mode,cursor_flags=flags)
        print(json.dumps({'phase':receipt['phase'],'save':args.save,'turn':value['turn'],
            'current_faction':value['current_faction'],'receipt':str(run/'campaign-start.json')}),flush=True)
    except BaseException as error:
        receipt.update(phase='failed',error=type(error).__name__+': '+str(error),startup=startup_diagnostics());raise
    finally:
        if memory is not None:os.close(memory)
        states.close()
        receipt['elapsed_seconds']=time.monotonic()-began;atomic_json(run/'campaign-start.json',receipt)


if __name__=='__main__':main()
