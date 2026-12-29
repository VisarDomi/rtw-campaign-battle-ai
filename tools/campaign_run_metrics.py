#!/usr/bin/env python3
"""Speed, cost and outcome numbers of one retained private campaign case.

Reads only files the driver already wrote: per faction turn phase spans and
turn.json, every model call's receipt, the initial and per-round audits.
Usage: campaign_run_metrics.py SESSION_DIR [--json OUT]

speed: wall seconds per round and the split into model / catalog (state
read) / execute (native orders) / other; cost: tokens and the CLI's
API-equivalent list price per round; outcome: settlements, soldiers and
treasury of the 20 playable factions after each round, refusals and failed
model calls.
"""
import argparse
import collections
import glob
import json
from pathlib import Path
import statistics
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1] / 'src'))
from eb_ai.storage.session_store import read_document,read_lines,glob_documents

PLAYABLE=range(20)


def load(path):
    try:return read_document(path)
    except (OSError,ValueError):return None


def audit_totals(audit):
    snapshot=(audit or {}).get('snapshot',audit) or {}
    factions=[f for f in snapshot.get('factions',[]) if f.get('id') in PLAYABLE]
    if not factions:return None
    return {'turn':snapshot.get('turn'),'settlements':sum(f['settlements'] for f in factions),
            'soldiers':sum(f.get('campaign_soldiers',0) for f in factions),'money':sum(f.get('money',0) for f in factions),
            'alive':sum(1 for f in factions if f['settlements']>0),
            'by_faction':{f['id']:{'settlements':f['settlements'],'soldiers':f.get('campaign_soldiers',0),'money':f.get('money',0)} for f in factions}}


def metrics(run):
    run=Path(run)
    spans=collections.defaultdict(lambda:collections.Counter());walls=collections.defaultdict(list)
    turn_seconds=collections.defaultdict(float);decisions=collections.Counter();refusals=collections.Counter()
    orders=collections.defaultdict(list) # execute seconds by order kind
    marches=collections.Counter() # character marches by outcome
    entries=collections.Counter() # armies sent into own settlements: stock enter action, or a march into an empty one
    controller=run/'campaign-controller'
    for turn_file,value in glob_documents(controller,'faction-*/turn-*/turn.json'):
        if not value:continue
        turn=value['context']['turn'];turn_seconds[turn]+=value.get('seconds') or 0
        decisions[turn]+=len(value.get('decisions',[]))
        refusals[turn]+=sum(1 for o in value.get('outcomes',[]) if (o.get('result') or {}).get('ok') is False)
        for o in value.get('outcomes',[]):
            if o.get('kind')=='garrison' or o.get('enter_city'):
                r=o.get('result') or {}
                entries[('empty settlement march ' if o.get('enter_city') else 'enter ')+('issued' if r.get('invoked') else (r.get('reason') or 'refused')[:60])]+=1
            if o.get('kind')=='move' and str(o.get('action_id','')).startswith('travel-'):
                r=o.get('result') or {}
                marches[('moved, nearest usable tile' if 'nearest usable' in (r.get('reason') or '') else 'moved') if r.get('ok') else (r.get('reason') or 'refused')[:80]]+=1
        for event in read_lines(Path(turn_file).parent/'phase-spans.jsonl'):
            if event['event']=='finished':
                spans[turn][event['phase']]+=event['seconds'];walls[turn]+=[event['started_at'],event['finished_at']]
                if event['phase']=='execute':orders[event.get('kind') or 'unknown'].append(event['seconds'])
    calls=collections.defaultdict(list)
    for _,receipt in glob_documents(controller,'faction-*/turn-*/model/*/receipt.json'):
        if receipt:calls[receipt.get('turn')].append(receipt)
    # Background plans (plan-ahead, event replans) are made in a faction's turn directory for its next turn.
    background=collections.defaultdict(float)
    # A plan made ahead in a turn is for the faction's next turn (+1); a peek-ahead plan made during
    # another faction's turn is for the current turn (no shift). Earlier versions omitted peek-ahead
    # background calls entirely, under-counting model spend (2026-12-17: v9 $0.021 vs $0.051/round).
    for pattern,shift in (('faction-*/turn-*/ahead/*/receipt.json',1),
                          ('faction-*/turn-*/ahead-replan-*/*/receipt.json',1),
                          ('faction-*/peek-*/ahead/*/receipt.json',0),
                          ('faction-*/peek-*/ahead-replan-*/*/receipt.json',0),
                          ('faction-*/peek-*/ahead/*/*/receipt.json',0)):
        seen=set()
        for path,receipt in glob_documents(controller,pattern):
            if not receipt or path in seen:continue
            seen.add(path)
            background[(receipt.get('turn') or 0)+shift]+=((receipt.get('usage') or {}).get('api_equivalent_usd') or 0)
    initial=audit_totals(load(run/'campaign-initial-audit.json'))
    rounds=[];index=1
    while (run/f'campaign-round-{index}-audit.json').exists():
        rounds.append(audit_totals(load(run/f'campaign-round-{index}-audit.json')));index+=1
    hosts=[];index=1
    while (run/f'campaign-round-{index}-host.json').exists():
        host=load(run/f'campaign-round-{index}-host.json')
        if host:hosts.append(host)
        index+=1
    turns=sorted(set(spans)|set(calls))
    rows=[]
    for turn in turns:
        phase=spans[turn];receipts=calls.get(turn,[])
        usage=[r.get('usage') or {} for r in receipts]
        seconds=[r['seconds'] for r in receipts if r.get('phase')=='validated' and r.get('seconds')]
        wall=max(walls[turn])-min(walls[turn]) if walls[turn] else None
        rows.append({'turn':turn,'wall_seconds':round(wall,1) if wall else None,
            'phases':{k:round(v,1) for k,v in phase.most_common()},
            'model_calls':len(receipts),'failed_calls':sum(1 for r in receipts if r.get('phase')!='validated'),
            'median_call_seconds':round(statistics.median(seconds),1) if seconds else None,
            'input_tokens':sum(u.get('input_tokens',0)+u.get('cache_creation_input_tokens',0)+u.get('cache_read_input_tokens',0) for u in usage),
            'output_tokens':sum(u.get('output_tokens',0) for u in usage),
            'reasoning_tokens':sum(u.get('reasoning_tokens',0) for u in usage),
            'failover_calls':sum(1 for r in receipts if r.get('failover')),
            'usd':round(sum(u.get('api_equivalent_usd') or u.get('cost') or 0 for u in usage),4),
            'background_usd':round(background.get(turn,0.0),4),
            'decisions':decisions[turn],'refusals':refusals[turn]})
    complete=[r for r in rows if r['wall_seconds']]
    summary={}
    if complete:
        total=collections.Counter()
        for r in complete:total.update(r['phases'])
        n=len(complete)
        summary={'rounds':n,'wall_seconds_per_round':round(sum(r['wall_seconds'] for r in complete)/n,1),
            'phase_seconds_per_round':{k:round(v/n,1) for k,v in total.most_common()},
            **({'host_load_1min_median':statistics.median(h['loadavg'][0] for h in hosts),'host_cpus':hosts[0].get('cpus'),
                **({'host_busy':'other work held the CPUs during this run: timings are not comparable with an idle machine'}
                   if statistics.median(h['loadavg'][0] for h in hosts)>(hosts[0].get('cpus') or 1)/2 else {})} if hosts else {}),
            'model_calls_per_round':round(sum(r['model_calls'] for r in complete)/n,1),
            'failed_calls':sum(r['failed_calls'] for r in complete),
            'failover_calls':sum(r['failover_calls'] for r in complete),
            'median_call_seconds':statistics.median([r['median_call_seconds'] for r in complete if r['median_call_seconds']] or [0]),
            'input_tokens_per_round':round(sum(r['input_tokens'] for r in complete)/n),
            'output_tokens_per_round':round(sum(r['output_tokens'] for r in complete)/n),
            'reasoning_tokens_per_round':round(sum(r['reasoning_tokens'] for r in complete)/n),
            'usd_per_round':round(sum(r['usd'] for r in complete)/n,4),
            'background_usd_per_round':round(sum(r['background_usd'] for r in complete)/n,4),
            'total_usd_per_round':round(sum(r['usd']+r['background_usd'] for r in complete)/n,4),
            'refusals_per_round':round(sum(r['refusals'] for r in complete)/n,1),
            'march_outcomes':dict(marches.most_common()),'settlement_entries':dict(entries.most_common()),
            # Native order time by kind: where the execute phase goes (count, total, median, max seconds).
            'execute_by_kind':{k:{'count':len(v),'seconds_per_round':round(sum(v)/n,2),'median':round(statistics.median(v),3),'max':round(max(v),2)}
                for k,v in sorted(orders.items(),key=lambda x:-sum(x[1]))}}
    outcome=None
    if initial and rounds and rounds[-1]:
        last=rounds[-1]
        outcome={'from_turn':initial['turn'],'to_turn':last['turn'],
            'settlements':[initial['settlements'],last['settlements']],'soldiers':[initial['soldiers'],last['soldiers']],
            'money':[initial['money'],last['money']],'alive':[initial['alive'],last['alive']],
            'per_round':[{k:r[k] for k in ('turn','settlements','soldiers','money','alive')} for r in rounds if r]}
    battles=[]
    for directory in sorted(glob.glob(str(run/'campaign-controller/battles/*/'))):
        receipt=load(Path(directory)/'campaign-battle.json') or load(Path(directory)/'arena.json') or {}
        usd=0.0;plans=0
        for log in glob.glob(str(Path(directory)/'side-*'/'*.jsonl')):
            for line in Path(log).read_text().splitlines():
                try:event=json.loads(line)
                except ValueError:continue
                if event.get('event')=='plan':plans+=1;usd+=((event.get('usage') or {}).get('api_equivalent_usd') or 0)
        first=last=None
        stream=Path(directory)/'battle-stream.jsonl'
        for line in stream.read_text().splitlines() if stream.exists() else []:
            try:message=json.loads(line).get('message',{})
            except ValueError:continue
            if message.get('units'):
                first=first or message;last=message
        men=lambda m,side:sum(max(0,u.get('soldiers',0)) for u in m['units'] if u.get('alliance')==side) if m else None
        battles.append({'battle':Path(directory).name,'phase':receipt.get('phase'),'fault':receipt.get('fault'),
            'men':{str(side):[men(first,side),men(last,side)] for side in (0,1)},'game_seconds':(last or {}).get('t'),
            'winner_alliance':(receipt.get('qualified_outcome') or {}).get('winner_alliance'),
            'defenders':(receipt.get('battle_start') or {}).get('side_defenders'),'wall_seconds':receipt.get('seconds'),
            'battle_speed':(receipt.get('battle_speed') or {}).get('level'),'plans':plans,'usd':round(usd,3),
            'objectives':{k:v.get('goal') for k,v in (receipt.get('objectives') or {}).items()}})
    if battles:summary['battles']={'count':len(battles),'wall_seconds':round(sum(b['wall_seconds'] or 0 for b in battles),1),
        'usd':round(sum(b['usd'] for b in battles),3),'faults':sum(1 for b in battles if b['fault'])}
    qualification=load(run/'campaign-turn-qualification.json') or {}
    return {'run':str(run),'model':qualification.get('model'),'effort':qualification.get('effort'),'phase':qualification.get('phase'),
            'error':qualification.get('error'),'summary':summary,'outcome':outcome,'turns':rows,'battles':battles}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run',type=Path);parser.add_argument('--json',type=Path)
    args=parser.parse_args()
    value=metrics(args.run)
    if args.json:args.json.write_text(json.dumps(value,indent=1)+'\n')
    print(json.dumps({k:value[k] for k in ('model','effort','phase','error','summary','outcome')},indent=1))
