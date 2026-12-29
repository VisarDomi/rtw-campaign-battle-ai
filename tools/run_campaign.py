"""Start a private model campaign: the model preset is the only choice.

    run_campaign.py --model cheap|fast [--rounds N] [--battles] [--continue CASE]

cheap = Haiku 5.5 / medium (slower, about $0.13 per 20-faction round without
plan-ahead), fast = Sonnet 5.5 / medium (about twice as fast, $1.8-2.6 per round).
Everything else - bridge build, plan-ahead, battle speed, fixture - comes from
config/campaign-ai.json, the fastest verified settings.

The private game and the driver run as systemd user units (eb-ai-session-*,
eb-ai-driver-<name>), so they survive this command, a closed terminal and the
agent session. Nothing is replayed after a reboot: a stopped run is continued
with --continue from its last native checkpoint. The user's own game and saves
are never touched (session.py private prefix and saves).
"""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[2]
RUNTIME=ROOT/'runtime'/'battle-ai'
PY=RUNTIME/'venv'/'bin'/'python'


def config()->dict:
    return json.loads((ROOT/'config'/'campaign-ai.json').read_text())


def busy()->list[str]:
    """Private game, driver and lease keeper units still loaded: one private game at a time."""
    out=subprocess.run(['systemctl','--user','list-units','eb-ai-session-*','eb-ai-driver-*','eb-ai-gpu-lease-*','--no-legend','--plain','--state=active,activating,deactivating'],
                       capture_output=True,text=True,timeout=10).stdout
    return [line.split()[0] for line in out.splitlines() if line.strip()]


def last_checkpoint(case:Path)->tuple[Path,int]:
    found=[(int(m.group(1)),p) for p in (case/'checkpoints').glob('AI_baseline_round_*.sav') if (m:=re.fullmatch(r'AI_baseline_round_(\d+)\.sav',p.name))]
    if not found:raise SystemExit('No native round checkpoint in '+str(case))
    round_,path=max(found)
    return path,round_


def plan(args,cfg)->dict:
    from eb_ai.transport.model_choice import CAMPAIGN_PRESETS
    if args.model in CAMPAIGN_PRESETS:
        model,effort=CAMPAIGN_PRESETS[args.model]
    elif ':' in args.model:
        model,_,effort=args.model.partition(':')
    else:
        raise SystemExit('Unknown --model preset (use default|deepseek|deepseek-none|deepseek-high|deepseek-low|free-high|free-low|cheap|fast or model:effort): '+args.model)
    safe_model=args.model.replace('/','_').replace(':','-')
    name=args.name or 'campaign-'+safe_model+'-'+time.strftime('%Y%m%d-%H%M%S')
    if args.continue_from:
        prior=Path(args.continue_from)
        if not (prior/'session.json').exists():
            prior=Path(json.loads((RUNTIME/(args.continue_from+'-start.json')).read_text())['run'])
        seed,_=last_checkpoint(prior)
        # The driver continues the exact retained budget: the rounds left of the original target.
        from eb_ai.campaign.checkpoint import saved_rounds
        receipt=json.loads((prior/'campaign-turn-qualification.json').read_text())
        committed=saved_rounds(receipt)
        if not committed:raise SystemExit('No completed round checkpoint in '+str(prior))
        done=receipt.get('prior_completed_rounds',0)+committed[-1][0]+1
        rounds=receipt.get('target_rounds',done)-done
        if rounds<1:raise SystemExit('That case already completed its '+str(done)+' rounds')
        if args.rounds and args.rounds!=rounds:raise SystemExit('A continuation plays the '+str(rounds)+' rounds left of its budget')
        seed=Path(committed[-1][1]['checkpoint']['path']);start_save=seed.name
    elif args.extend:
        # A finished campaign played further: a new budget from its last verified checkpoint, the factions' memory
        # carried over (driver --memory-from: exact seed and its round audit are checked).
        source=Path(args.extend)
        if not (source/'session.json').exists():
            source=Path(json.loads((RUNTIME/(args.extend+'-start.json')).read_text())['run'])
        from eb_ai.campaign.checkpoint import saved_rounds
        receipt=json.loads((source/'campaign-turn-qualification.json').read_text())
        committed=saved_rounds(receipt)
        if not committed or not receipt.get('cleanup_confirmed'):raise SystemExit('No completed round checkpoint with known cleanup in '+str(source))
        last_index,last_round=committed[-1]
        seed=Path(last_round['checkpoint']['path']);start_save=seed.name
        extend_audit=source/('campaign-round-'+str(last_index+1)+'-audit.json')
        prior=None;done=receipt.get('prior_completed_rounds',0)+last_index+1
        rounds=args.rounds or 10
        if not 1<=rounds<=100:raise SystemExit('A campaign runs 1 to 100 rounds')
    else:
        prior=None;seed=ROOT/cfg['fixture'];start_save=cfg['fixture_start_save'];done=0
        rounds=args.rounds or 10
        if not 1<=rounds<=100:raise SystemExit('A campaign runs 1 to 100 rounds')
    # Private games lease the shared GPU through the GPU lease coordinator with low priority (eb_ai/runtime/resource_lease.py). Another holder
    # blocks the launch; a stale low-priority lease of our own key is renewed by session.start. One private game
    # at a time is enforced below via systemd units.
    from eb_ai.runtime.resource_lease import current_lease,GpuLeaseHeld,is_private_lease
    holder=current_lease()
    if holder is not None and not args.dry_run and not is_private_lease(holder):raise SystemExit(str(GpuLeaseHeld(holder)))
    # Session bound: 3600 s, or 7200 s for more than three rounds (session.py); the driver ends 300 s earlier.
    seconds=7200 if rounds>3 else 3600
    start=[str(PY),'-m','eb_ai','start','--image',str(ROOT/cfg['image']),'--dll',str(ROOT/cfg['bridge']),
           '--seconds',str(seconds),'--mode','sp','--campaign-observe','--campaign-all-factions','--autoresolve-all',
           '--test-human-turns',str(rounds)]
    if args.battles or cfg.get('fight_battles'):start+=['--campaign-battles','--battle-speed',str(cfg['battle_speed'])]
    if cfg.get('campaign_map_speed'):start+=['--campaign-map-speed',str(cfg['campaign_map_speed'])]
    driver=['--seconds',str(seconds-300),'--turn-seconds',str(cfg['turn_seconds']),'--start-save',start_save,
            '--rounds',str(rounds),'--milestone',name,'--seed',str(seed),'--model',model+':'+effort]
    if prior:driver+=['--prior-run',str(prior)]
    if args.extend:driver+=['--memory-from',str(source),'--expected-start-audit',str(extend_audit)]
    if cfg.get('fast_joins'):driver+=['--fast-joins']
    if cfg.get('unselected_orders'):driver+=['--unselected-orders']
    if cfg.get('speculative_catalog'):driver+=['--speculative-catalog']
    if cfg.get('batch_static_orders'):driver+=['--batch-static-orders']
    if args.replay_plan:driver+=['--replay-plan',str(Path(args.replay_plan).absolute())]
    if cfg.get('probe_siege_scroll'):driver+=['--probe-siege-scroll']
    if cfg.get('probe_queue_siege'):driver+=['--probe-queue-siege']
    if not cfg.get('plan_ahead',True):driver+=['--no-plan-ahead']
    return {'name':name,'model':model,'effort':effort,'rounds':rounds,'after_round':done,'seconds':seconds,'start':start,'driver':driver,'no_failover':bool(args.no_failover)}


def launch(p:dict)->dict:
    env={**os.environ,'PYTHONPATH':str(ROOT/'battle-ai'/'src')}
    start_json=RUNTIME/(p['name']+'-start.json')
    if start_json.exists():raise SystemExit('A case named '+p['name']+' exists already')
    reply=subprocess.run(p['start'],capture_output=True,text=True,env=env,cwd=ROOT,timeout=900)
    if reply.returncode:raise SystemExit('Private game start failed: '+reply.stderr[-2000:])
    pending=start_json.with_name(start_json.name+'.pending');pending.write_text(reply.stdout);os.replace(pending,start_json)
    record=json.loads(reply.stdout)
    log=RUNTIME/(p['name']+'.log')
    unit='eb-ai-driver-'+p['name']
    subprocess.run(['systemd-run','--user','--collect','--quiet','--unit='+unit,'--property=WorkingDirectory='+str(ROOT),
        '--property=RuntimeMaxSec='+str(p['seconds']-255),'--property=TimeoutStopSec=60',
        '--property=StandardOutput=append:'+str(log),'--property=StandardError=append:'+str(log),
        '--setenv=PATH='+os.environ.get('PATH',''),'--setenv=PYTHONPATH='+(str(Path(record['harness_source'])/'src') if (Path(record['harness_source'])/'src'/'eb_ai').is_dir() else record['harness_source']),
        *(['--setenv=EB_AI_OPENCODE_CONCURRENCY='+os.environ['EB_AI_OPENCODE_CONCURRENCY']] if os.environ.get('EB_AI_OPENCODE_CONCURRENCY') else []),
        *(['--setenv=EB_AI_NO_FAILOVER=1'] if p.get('no_failover') else []),
        str(PY),str(Path(record['harness_source'])/'tools'/'run_campaign_turn.py'),'--session',str(start_json),*p['driver']],
        check=True,timeout=60)
    return {'name':p['name'],'model':p['model']+' / '+p['effort'],'rounds':p['rounds'],'case':record['run'],'driver_unit':unit,'log':str(log),
            'metrics':'battle-ai/tools/campaign_run_metrics.py '+record['run']}


def main():
    parser=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--model',default='default',help='Preset (default|deepseek|deepseek-none|deepseek-high|deepseek-low|free-high|free-low|cheap|fast) or explicit model:effort')
    parser.add_argument('--no-failover',action='store_true',help='Pin the requested model and fail on provider limits instead of failing over (for benchmarks)')
    parser.add_argument('--rounds',type=int,help='Rounds to play, 1-100 (default 10); one episode stops at its 2 h bound and --continue resumes it')
    parser.add_argument('--battles',action='store_true',help='Fight battles with model commanders instead of autoresolve')
    parser.add_argument('--continue',dest='continue_from',help='Continue a stopped case (its name or run directory) from its last checkpoint')
    parser.add_argument('--extend',help='Play a finished case further: --rounds more from its last checkpoint, with its memory')
    parser.add_argument('--name',help='Case name (default campaign-<model>-<time>)')
    parser.add_argument('--replay-plan',help='Diagnostic only: JSON {faction, turn, actions:[descriptions]} replayed instead of that turn\'s first model call (crash reproduction)')
    parser.add_argument('--dry-run',action='store_true',help='Print the commands, start nothing')
    args=parser.parse_args()
    sys.path.insert(0,str(ROOT/'battle-ai'/'src'))
    p=plan(args,config())
    if args.dry_run:print(json.dumps(p,indent=1));return
    if units:=busy():raise SystemExit('A private game or driver is running (one at a time): '+', '.join(units))
    # Clean up after earlier private runs before starting another (tools/session_retention.py: uncited finished
    # sessions are removed, cited ones keep their evidence and checkpoints but lose their scratch copies).
    # Measured building effects are taken from finished sessions before retention may prune them.
    subprocess.run([sys.executable,str(ROOT/'battle-ai/tools/building_effects.py'),'--collect'],cwd=ROOT,timeout=900,check=False)
    subprocess.run([sys.executable,str(ROOT/'battle-ai/tools/session_retention.py'),'--apply'],cwd=ROOT,timeout=900,check=False)
    print(json.dumps(launch(p),indent=1))


if __name__=='__main__':main()
