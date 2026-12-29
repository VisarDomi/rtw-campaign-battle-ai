#!/usr/bin/env python3
"""Score one finished model battle from its retained native stream.

Reads battle-logs/battle-stream.jsonl (2 Hz native unit states) and the
arena receipt. The winner comes only from the engine's side results; the
margin is how much of each army was still fighting at the end, so a narrow
win and a rout can be told apart. Model cost and latency come from the
per-side commander receipts. No game, model or screenshot is involved.
"""
import argparse
import json
from pathlib import Path
import statistics
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1] / 'src'))

GONE=('dead','routing','left_map')


def states(stream):
    for line in stream.read_text().splitlines():
        try:message=json.loads(line)['message']
        except (ValueError,KeyError):continue
        if message.get('type')=='state' and message.get('units'):yield message


def clock_rate(stream):
    """Game seconds per wall second during combat, overall and the slowest
    minute. Below ~0.9 the private game was starved of frames (in Dec 2026 a
    monitor switched off by screen-off-guard slowed battles to 0.4x) and the
    battle's real-time model pacing is not comparable."""
    rows=[]
    for line in stream.read_text().splitlines():
        try:entry=json.loads(line);message=entry['message']
        except (ValueError,KeyError):continue
        if message.get('type')=='battle_status' and message.get('stage')==5 and message.get('t') is not None:rows.append((entry['received_at'],message['t']))
    if len(rows)<2 or rows[-1][0]-rows[0][0]<30:return None
    minutes=[]
    j=0
    for i in range(len(rows)):
        while j<len(rows) and rows[j][0]-rows[i][0]<60:j+=1
        if j>=len(rows):break
        minutes.append((rows[j][1]-rows[i][1])/(rows[j][0]-rows[i][0]))
    overall=(rows[-1][1]-rows[0][1])/(rows[-1][0]-rows[0][0])
    return {'overall':round(overall,2),'slowest_minute':round(min(minutes),2) if minutes else round(overall,2)}


def side_strength(units):
    sides={}
    for unit in units:
        side=sides.setdefault(unit['alliance'],{'men':0,'fighting_men':0,'units':0,'fighting_units':0,'routing_units':0,'left_map_men':0})
        men=max(0,unit['soldiers']);fighting=unit['action'] not in GONE and men>0
        side['men']+=men;side['units']+=1
        if fighting:side['fighting_men']+=men;side['fighting_units']+=1
        if unit['action']=='routing':side['routing_units']+=1
        if unit['action']=='left_map':side['left_map_men']+=men
    return sides


def commander(directory):
    rows=[]
    for receipt in sorted(Path(directory).glob('*/receipt.json')):
        r=json.loads(receipt.read_text());u=r.get('usage') or {}
        rows.append((r.get('phase'),r.get('seconds'),u.get('api_equivalent_usd') or u.get('cost') or 0,
                     u.get('output_tokens') or 0,u.get('reasoning_tokens') or 0,
                     u.get('input_tokens') or 0,u.get('cache_read_input_tokens') or 0,
                     r.get('model'),r.get('effort'),bool(r.get('failover'))))
    ok=[r for r in rows if r[0]=='validated']
    first=(ok or rows or [(None,)*10])[0]
    return {'model':first[7],'effort':first[8],'plans':len(ok),'failed':sum(r[0]=='failed' for r in rows),
            'failovers':sum(r[9] for r in rows),
            'median_seconds':round(statistics.median([r[1] for r in ok]),1) if ok else None,
            'api_equivalent_usd':round(sum(r[2] for r in rows),4),
            'input_tokens':sum(r[5] for r in rows),'cache_read_input_tokens':sum(r[6] for r in rows),
            'output_tokens':sum(r[3] for r in rows),'reasoning_tokens':sum(r[4] for r in rows)}


def score(run):
    logs=Path(run)/'battle-logs'
    arena=json.loads((logs/'arena.json').read_text()) if (logs/'arena.json').exists() else {}
    first=last=None;seen={}
    for message in states(logs/'battle-stream.jsonl'):
        if first is None:first=message
        last=message
        for unit in message['units']:seen[unit['id']]=unit
    if first is None:raise SystemExit('No unit states in '+str(logs))
    # A unit missing from the last state left the field: native state 7
    # (withdrawing) or routing means it left alive with its last seen men;
    # any other (cut down in melee) was destroyed.
    present={unit['id'] for unit in last['units']}
    def departed(unit):
        alive=unit['raw'].get('state')==7 or unit['action']=='routing'
        return dict(unit,action='left_map' if alive else 'dead',soldiers=unit['soldiers'] if alive else 0)
    final=list(last['units'])+[departed(unit) for uid,unit in seen.items() if uid not in present]
    start,end=side_strength(first['units']),side_strength(final)
    sides={}
    for side in sorted(start):
        s,e=start[side],end.get(side,{'men':0,'fighting_men':0,'units':0,'fighting_units':0,'routing_units':0,'left_map_men':0})
        sides[side]={'start_men':s['men'],'alive_men':e['men'],'losses_pct':round(100*(1-e['men']/s['men']),1) if s['men'] else None,
                     'still_fighting_pct':round(100*e['fighting_men']/s['men'],1) if s['men'] else None,
                     'left_map_men':e['left_map_men'],'units':s['units'],'units_still_fighting':e['fighting_units'],'units_routing_at_end':e['routing_units']}
        directory=logs/('side-'+str(side))/'commander'
        if directory.is_dir():sides[side]['commander']=commander(directory)
    outcome=arena.get('qualified_outcome')
    margin=None
    if len(sides)==2:
        a,b=(sides[k]['still_fighting_pct'] for k in sorted(sides))
        margin=round(a-b,1)
    winner=outcome.get('winner_alliance') if outcome else None
    # A battle stopped at the time bound has no engine result; the side that
    # lost clearly less (5+ points) leads on points. Objectives are graded
    # against the engine winner, or this points leader when there is none.
    points_leader=None
    if winner is None and len(sides)==2:
        a,b=(sides[k]['losses_pct'] for k in sorted(sides))
        if abs(a-b)>=5:points_leader=sorted(sides)[0] if a<b else sorted(sides)[1]
    if winner is None and len(sides)==2:
        verdict=('no engine result (time bound); '+(f'side {points_leader} ahead on points: ' if points_leader is not None else 'even: ')+
                 ', '.join(f"side {k} losses {v['losses_pct']}%" for k,v in sorted(sides.items())))
    elif winner is None:verdict='no engine result'
    else:
        loser=next(k for k in sides if k!=winner);w,l=sides[winner],sides[loser]
        how=('was destroyed' if l['alive_men']<.1*l['start_men'] else
             'left the field' if l['left_map_men']>=.5*l['start_men'] else
             'broke' if l['still_fighting_pct']<25 else 'gave up the field')
        gap=l['losses_pct']-w['losses_pct']
        size=('a rout' if gap>=40 else 'a clear win' if gap>=15 else 'a close win' if gap>=0 else 'a costly win')
        verdict=f"side {winner} won ({size}): losses {w['losses_pct']}% vs {l['losses_pct']}%; side {loser} {how}"
    objectives_file=logs/'objectives.json'
    if objectives_file.exists():
        from eb_ai.battle.battle_objective import BattleObjective,evaluate
        for side,objective in json.loads(objectives_file.read_text()).items():
            if int(side) in sides:
                sides[int(side)]['objective']=evaluate(BattleObjective.model_validate(objective),int(side),first['units'],final,
                                                       winner if winner is not None else points_leader)
    rate=clock_rate(logs/'battle-stream.jsonl')
    return {'run':str(run),'battle_seconds':round(last['t'],1),'clock_rate':rate,
            'clock_slowed':bool(rate and rate['slowest_minute']<0.9),'winner_alliance':winner,'points_leader':points_leader,'outcome':outcome,'verdict':verdict,
            'margin_still_fighting_pct_side0_minus_side1':margin,'loss_gap_pct':None if winner is None else round(sides[next(k for k in sides if k!=winner)]['losses_pct']-sides[winner]['losses_pct'],1),'sides':sides,'fault':arena.get('fault')}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run',type=Path,help='Session directory (runtime/battle-ai/sessions/<id>)')
    print(json.dumps(score(parser.parse_args().run),indent=1))
