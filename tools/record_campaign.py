#!/usr/bin/env python3
"""Passively record the human player's campaign decisions in one exact game.

Reads the game's memory only. It never connects to the bridge, selects UI,
issues orders or ends turns, and it exits with the game.
"""
import argparse
import json
import os
from pathlib import Path
import select
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1] / 'src'))
from eb_ai.runtime.session import properties
from eb_ai.campaign.recorder import observe,changes
from eb_ai.campaign.state import UnstableCampaignState
from eb_ai.storage.receipt import atomic_json
from eb_ai.runtime.frontend_state import game_pid


def owned_window(record,deadline):
    """The game process in the exact unit's cgroup (no window list or X access)."""
    while time.monotonic()<deadline:
        state=properties(record['unit'])
        if state.get('ActiveState')!='active' or state.get('InvocationID')!=record['invocation']:return None
        pid=game_pid(state['ControlGroup']) if state.get('ControlGroup') else None
        if pid is not None:return pid
        time.sleep(2)
    return None


def merged(events):
    """One line per moved character: where the turn's travel started and ended."""
    result=[];moves={}
    for event in events:
        if event['kind']=='move':
            key=(event['name'],event['role'])
            if key in moves:moves[key].update(to=event['to'],movement_left=event['movement_left'],leading_units=event['leading_units'])
            else:moves[key]=dict(event);result.append(moves[key])
        elif event.get('decision'):result.append(event)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--session',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--interval',type=float,default=2.0)
    parser.add_argument('--window-seconds',type=int,default=300)
    args=parser.parse_args();record=json.loads(args.session.read_text())
    if not .5<=args.interval<=60:parser.error('Poll interval must be 0.5..60 seconds')
    output=args.output.absolute();output.mkdir(parents=True,exist_ok=True)
    summary={'phase':'waiting-for-game','unit':record['unit'],'invocation':record['invocation'],'scope':record.get('scope'),
             'started_at':time.time(),'turns_recorded':0,'events':0,'orders_issued':0,'reads_only':True}
    atomic_json(output/'recording.json',summary)
    pid=owned_window(record,time.monotonic()+args.window_seconds)
    if pid is None:
        summary.update(phase='no-game-window');atomic_json(output/'recording.json',summary);return
    pidfd=os.pidfd_open(pid);memory=os.open(f'/proc/{pid}/mem',os.O_RDONLY)
    read=lambda address,count:os.pread(memory,count,address)
    start=None;previous=None;turn_events=[];turn_began=None;log=(output/'events.jsonl').open('a');first_faction=[]
    def close_turn():
        nonlocal start,previous,turn_events
        if start is None:return
        # In normal play the human is always the same faction; a private
        # hotseat test switches local control, so keep each faction's file.
        suffix='' if start['faction']==first_faction[0] else '-faction-'+str(start['faction'])
        atomic_json(output/('turn-'+str(start['turn'])+suffix+'.json'),{'turn':start['turn'],'year':start['year'],'season':start['season'],
            'seconds':round(time.time()-turn_began,1),'treasury_start':start['money'],'treasury_end':previous['money'],
            'decisions':merged(turn_events),'world_changes':[event for event in turn_events if not event.get('decision') and event['kind']!='treasury'],
            'start':start,'end':previous})
        summary['turns_recorded']+=1;start=None;turn_events=[]
    summary.update(phase='recording',native_pid=pid);atomic_json(output/'recording.json',summary)
    try:
        while not select.select([pidfd],[],[],args.interval)[0]:
            try:value=observe(read)
            except (UnstableCampaignState,OSError,UnicodeDecodeError,ValueError):continue
            if value is None:continue
            if start is not None and (value['turn']!=start['turn'] or value['faction']!=start['faction'] or not value['human_turn']):close_turn()
            if not value['human_turn']:continue
            if start is None:
                start=previous=value;turn_began=time.time()
                if not first_faction:first_faction.append(value['faction'])
                atomic_json(output/'latest.json',{'turn':value['turn'],'recorded_at':time.time()});continue
            for event in changes(previous,value):
                row={'at':round(time.time()-turn_began,1),'turn':value['turn'],**event};turn_events.append(row)
                if event['kind']!='treasury':
                    log.write(json.dumps(row)+'\n');log.flush();summary['events']+=1
            previous=value
    finally:
        try:close_turn()
        finally:
            log.close();os.close(memory);os.close(pidfd)
            summary.update(phase='finished',finished_at=time.time());atomic_json(output/'recording.json',summary)


if __name__=='__main__':main()
