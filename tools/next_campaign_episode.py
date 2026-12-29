#!/usr/bin/env python3
"""Derive (and optionally launch) the next bounded private until-defeat episode.

Protocol, from the latest retained case of one milestone lineage:
- passed-scoped with known cleanup: a new 10-round milestone carrying memory
  from its last checkpoint and requiring exact reload parity with that audit;
- failed with known cleanup and at least one checkpoint: an exact prior-run
  continuation of the remaining rounds from its last checkpoint;
- failed with no checkpoint: retry the same inputs as a new recovery case;
- terminal-observed: stop. Natural defeat is never restarted automatically.
Unknown cleanup, a loaded AI game unit, an existing start receipt or too
little time before a deadline refuse the launch. Nothing is replayed inside a
case; every launch is a new private case from a retained verified checkpoint.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[2]
BASE=ROOT/'runtime/battle-ai'


def qualification(case):
    return json.loads((Path(case)/'campaign-turn-qualification.json').read_text())


def derive(case,*,episode_name):
    case=Path(case).absolute();q=qualification(case)
    if q.get('cleanup_confirmed') is not True:raise RuntimeError('Latest case cleanup is not confirmed: '+str(case))
    phase=q.get('phase')
    if phase=='terminal-observed':
        return {'action':'stop','reason':'Terminal campaign result observed: '+str(q.get('human_outcome')),'case':str(case)}
    saved=[(i,r) for i,r in enumerate(q.get('rounds',[])) if r.get('checkpoint')]
    if phase=='passed-scoped':
        index,last=saved[-1]
        return {'action':'launch','mode':'memory-from','rounds':10,'source':str(case),'seed':last['checkpoint']['path'],
                'seed_sha256':last['checkpoint']['sha256'],'start_turn':last['checkpoint']['turn'],
                'expected_start_audit':str(case/('campaign-round-'+str(index+1)+'-audit.json')),'milestone':episode_name}
    if phase in ('failed','yielded-gpu'):
        # yielded-gpu: stopped on purpose when the GPU lease coordinator lent the GPU (eb_ai/runtime/resource_lease.py); continued the same way.
        if saved:
            index,last=saved[-1];completed=q.get('prior_completed_rounds',0)+len(saved);target=q.get('target_rounds',10)
            if completed>=target:raise RuntimeError('A failed case already holds its full budget; inspect it instead')
            return {'action':'launch','mode':'prior-run','rounds':target-completed,'source':str(case),'seed':last['checkpoint']['path'],
                    'seed_sha256':last['checkpoint']['sha256'],'start_turn':last['checkpoint']['turn'],
                    'milestone':q['milestone']+'-r','error':q.get('error')}
        # No round finished: repeat the same seed/memory inputs in a new case.
        start=json.loads((case/'campaign-start.json').read_text()) if (case/'campaign-start.json').exists() else None
        raise RuntimeError('Failed case has no checkpoint; derive its inputs manually: '+str(q.get('error'))+(' (loaded turn '+str(start['snapshot']['turn'])+')' if start else ''))
    raise RuntimeError('Latest case is not settled: phase '+str(phase))


def seconds_for(rounds):
    # session.start: >3 explicit human ends allow7200; otherwise3600.
    return (7200,6900) if rounds>3 else (3600,3300)


def bounded_seconds(rounds,deadline_unix,minimum_seconds,now=None):
    """Game/driver bounds, shortened so the episode itself ends before the
    authorized deadline: the driver's own timeout is the soft stop, keeping
    completed checkpoints and the exact-owner cleanup."""
    game,driver=seconds_for(rounds)
    if deadline_unix:
        remaining=int(deadline_unix-(time.time() if now is None else now))-150
        if remaining<minimum_seconds:raise RuntimeError('Too little time before the authorized deadline')
        driver=min(driver,remaining);game=min(game,driver+120)
    return game,driver


QUALIFIED_DLL=BASE/'build/campaign-city-manager-defaults-v1/eb_battle_ai.dll'


def launch(plan,*,deadline_unix,minimum_seconds,dll=QUALIFIED_DLL):
    if plan['action']!='launch':raise RuntimeError(plan.get('reason','Nothing to launch'))
    game_seconds,driver_seconds=bounded_seconds(plan['rounds'],deadline_unix,minimum_seconds)
    seed=Path(plan['seed'])
    if hashlib.sha256(seed.read_bytes()).hexdigest()!=plan['seed_sha256']:raise RuntimeError('Seed checkpoint hash changed')
    loaded=subprocess.run(['systemctl','--user','list-units','--plain','--no-legend','eb-ai-session-*','eb-ai-driver-*'],capture_output=True,text=True,check=True).stdout.strip()
    if loaded:raise RuntimeError('An AI game or driver unit is already loaded: '+loaded)
    name=plan['milestone'];start=BASE/(name+'-start.json');log=BASE/(name+'.log')
    if start.exists():raise RuntimeError(str(start)+' exists: reconcile that case instead of starting a duplicate')
    from eb_ai.storage.receipt import atomic_json
    if not Path(dll).absolute().is_relative_to(BASE/'build'):raise RuntimeError('Bridge DLL must be a captured private build')
    atomic_json(BASE/(name+'-plan.json'),{**plan,'game_seconds':game_seconds,'driver_seconds':driver_seconds,'dll':str(Path(dll).absolute()),'planned_at':time.time()})
    python=str(BASE/'venv/bin/python')
    with open(str(start)+'.pending','x') as output:
        subprocess.run([python,'-m','eb_ai','start','--image',str(BASE/'images/live-v1/RomeTW-ALX.exe'),
            '--dll',str(Path(dll).absolute()),'--seconds',str(game_seconds),'--mode','sp',
            '--campaign-observe','--campaign-all-npc','--autoresolve-all','--test-human-turns',str(plan['rounds'])],
            cwd=ROOT,env={**__import__('os').environ,'PYTHONPATH':str(ROOT/'battle-ai'/'src')},stdout=output,check=True)
    Path(str(start)+'.pending').replace(start)
    harness=json.loads(start.read_text())['harness_source']
    driver=[python,harness+'/tools/run_campaign_turn.py','--session',str(start),'--seconds',str(driver_seconds),'--turn-seconds','900',
            '--start-save','AI_arche_endurance.sav','--rounds',str(plan['rounds']),'--milestone',name,'--seed',plan['seed']]
    driver+=['--memory-from',plan['source'],'--expected-start-audit',plan['expected_start_audit']] if plan['mode']=='memory-from' else ['--prior-run',plan['source']]
    import os
    command=['systemd-run','--user','--wait','--collect','--quiet','--unit=eb-ai-driver-'+name,'--property=WorkingDirectory='+str(ROOT),
             '--property=RuntimeMaxSec='+str(driver_seconds+45),'--property=TimeoutStopSec=60',
             '--property=StandardOutput=append:'+str(log),'--property=StandardError=append:'+str(log),'--setenv=PATH='+os.environ['PATH'],*driver]
    print(json.dumps({'launched':name,'start':str(start),'run':json.loads(start.read_text())['run'],'rounds':plan['rounds'],'mode':plan['mode']}),flush=True)
    os.execvp(command[0],command)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case',type=Path,required=True,help='Latest retained case of the lineage')
    parser.add_argument('--name',required=True,help='Milestone name for a new memory-from episode')
    parser.add_argument('--launch',action='store_true',help='Open the private game and run the driver (waits for it)')
    parser.add_argument('--deadline-unix',type=float)
    parser.add_argument('--minimum-seconds',type=int,default=1800)
    parser.add_argument('--dll',type=Path,default=QUALIFIED_DLL,help='Captured private bridge build under runtime/battle-ai/build')
    args=parser.parse_args()
    sys.path.insert(0,str(ROOT/'battle-ai'/'src'))
    plan=derive(args.case,episode_name=args.name)
    if not args.launch:print(json.dumps(plan,indent=2));sys.exit(0)
    launch(plan,deadline_unix=args.deadline_unix,minimum_seconds=args.minimum_seconds,dll=args.dll)
