#!/usr/bin/env python3
"""Run a series of private model-vs-model battles unattended, score each one.

One fresh private game per battle (the proven way: one injected fixture per
session). The game starts the injected custom battle natively, both sides
are model commanders with their objectives, the scorer grades the result,
the game is stopped and the result appended to the series file. The series
lives in files: re-running the same command after a stop, crash or reboot
continues with the next battle; an interrupted battle is recorded as such
and never resumed or replayed. The user's normal game always wins: the
series stops when it is running.

Series config (JSON):
  {"setup": "runtime/battle-ai/generated-setups/<fixture>/AI_field_test.cbt",
   "battles": 8,
   "models": ["claude-haiku-5-5:medium", "claude-haiku-5-5:medium"],
   "swap_models_each_battle": true,
   "objectives": {"0": {"goal": "decisive_win"}, "1": {"goal": "hold"}},
   "battle_seconds": 1800,
   "schedule": optional list, one entry per battle: {"models": [...], "objectives": {...}}
               (overrides models/objectives/swap for that battle; "battles" is its length),
   "dll": "optional bridge build (default: runtime/battle-ai/qualified.json)", "image": "optional"}
"""
import argparse
import json
import os
from pathlib import Path
import sys
import time

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'battle-ai'/'src'));sys.path.insert(0,str(ROOT/'scripts'))
from eb_ai.runtime import session
from eb_ai.storage.receipt import atomic_json
from score_battle import score

STARTUP_SECONDS=300 # game start, frontend and native battle start, deployment


def normal_game_running():
    import core
    return bool(core.game_processes())


def weekly_usage():
    """Last seven-day utilization the Claude CLI reported (0 when unknown or reset)."""
    try:
        window=json.loads((Path.home()/'.local/state/eb-ai/claude-usage.json').read_text())['windows']['seven_day']
        return 0.0 if window.get('resetsAt') and time.time()>=window['resetsAt'] else float(window.get('utilization') or 0)
    except (OSError,ValueError,KeyError,TypeError):return 0.0


def wait_for_battle(record,battle_seconds):
    run=Path(record['run']);arena=run/'battle-logs/arena.json';began=time.monotonic();started=None
    clock,clock_moved=None,time.monotonic()
    while True:
        p=session.properties(record['unit'])
        if p.get('ActiveState')!='active' or p.get('InvocationID')!=record['invocation']:return 'game-ended'
        receipt=json.loads(arena.read_text()) if arena.exists() else {}
        if receipt.get('fault'):return 'fault: '+str(receipt['fault'])
        if receipt.get('qualified_outcome'):
            time.sleep(5) # keep the final native states of the results screen
            return 'finished'
        if receipt.get('phase')=='battle' and started is None:started=time.monotonic()
        # A battle clock that stops moving for 60 s mid-combat (a hung or
        # modal-blocked game) ends the battle; it is scored on points.
        status=receipt.get('last_engine_status') or {}
        if started is not None and status.get('t')!=clock:clock,clock_moved=status.get('t'),time.monotonic()
        if started is not None and clock and clock>=60 and time.monotonic()-clock_moved>60:return f'battle clock stopped at {clock:.0f} s'
        if started is None and time.monotonic()-began>STARTUP_SECONDS:return 'no battle started'
        if started is not None and time.monotonic()-started>battle_seconds:return 'battle time bound'
        if normal_game_running():return 'user game started'
        time.sleep(2)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,required=True)
    parser.add_argument('--series',type=Path,required=True,help='Series directory (created; re-run to continue)')
    args=parser.parse_args()
    config=json.loads(args.config.read_text());series=args.series.absolute();series.mkdir(parents=True,exist_ok=True)
    state_path=series/'series.json'
    state=json.loads(state_path.read_text()) if state_path.exists() else {'config':config,'battles':[]}
    if state['config']!=config:raise SystemExit('This series was started with a different config; use a new series directory')
    for battle in state['battles']:
        if battle.get('phase')=='running':battle.update(phase='interrupted',note='Stopped before a result; not resumed or replayed')
    atomic_json(state_path,state)
    if config.get('no_failover'):os.environ['EB_AI_NO_FAILOVER']='1'
    schedule=config.get('schedule')
    total=len(schedule) if schedule else config['battles']
    while len(state['battles'])<total:
        if normal_game_running():raise SystemExit('The normal game is running; the series waits for a later run')
        if session.status().get('active'):raise SystemExit('Another private game is active; one at a time')
        index=len(state['battles'])
        if schedule:models,battle_objectives=list(schedule[index]['models']),schedule[index]['objectives']
        else:
            models,battle_objectives=list(config['models']),config['objectives']
            if config.get('swap_models_each_battle') and index%2:models.reverse()
        uses_claude=any(m.startswith('claude-') for m in models) or not config.get('no_failover')
        if uses_claude and weekly_usage()>=config.get('max_weekly_usage',0.95):raise SystemExit('The weekly subscription window is nearly used; the series waits for a later run')
        objectives=series/('objectives-'+str(index)+'.json');atomic_json(objectives,battle_objectives)
        entry={'index':index,'phase':'running','side_models':models,'objectives':battle_objectives,'started_at':time.time()}
        state['battles'].append(entry);atomic_json(state_path,state)
        record=None
        try:
            record=session.play(Path(config['image']) if config.get('image') else None,Path(config['dll']) if config.get('dll') else None,seconds=STARTUP_SECONDS+config.get('battle_seconds',1800)+120,port=7778,
                                model=models[0].split(':')[0],effort=models[0].split(':')[1],setup=ROOT/config['setup'],
                                spectator=True,side_models=','.join(models),side_objectives=objectives)
            entry.update(run=record['run'],unit=record['unit']);atomic_json(state_path,state)
            entry['end']=wait_for_battle(record,config.get('battle_seconds',1800))
        except Exception as error:
            entry['end']='error: '+type(error).__name__+': '+str(error)[:300]
        finally:
            try:
                if record is not None:session.stop(expected_unit=record['unit'],expected_invocation=record['invocation'])
                entry['cleanup_confirmed']=True
            except Exception as error:
                entry['cleanup_confirmed']=False;entry['cleanup_error']=str(error)[:300]
        try:
            if record is not None:entry['score']=score(record['run'])
        except BaseException as error:
            entry['score_error']=str(error)[:300]
        scored=entry.get('score',{})
        entry['phase']=('scored' if scored.get('winner_alliance') is not None else
                        'scored on points' if scored.get('sides') and scored.get('battle_seconds',0)>=120 else 'no result')
        atomic_json(state_path,state)
        print(json.dumps({'index':index,'models':models,'end':entry['end'],
                          'verdict':entry.get('score',{}).get('verdict')}),flush=True)
        if not entry.get('cleanup_confirmed'):raise SystemExit('Cleanup unknown; the series stops (AGENTS.md)')
        if entry['end']=='user game started':raise SystemExit('The normal game started; the series stops')


if __name__=='__main__':
    main()
