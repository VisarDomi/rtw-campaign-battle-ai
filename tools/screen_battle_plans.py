#!/usr/bin/env python3
"""Offline screening: can a model plan a battle objective at all?

Each retained real battle situation (instructions + battle report of a past
commander call) is sent with one objective, in the current answer format
(edits of the current plan) and with an OBJECTIVE STATUS block computed from
the report. The merged plan is checked by rules that say whether it acts on
the objective (e.g. some group attacks the enemy general). No game runs;
this costs seconds and cents per check, so live battles only confirm
finalists.
"""
import argparse
import asyncio
import json
import math
from pathlib import Path
import re
import statistics
import sys
import time
from types import SimpleNamespace

sys.path.insert(0,str(Path(__file__).resolve().parents[1] / 'src'))

UNIT=re.compile(r'^\s+#(\d+) .*? ([A-Za-z]+)/\w+ \((-?\d+),(-?\d+)\) (\d+)/(\d+)')


def parse_units(report):
    """(own, enemy) lists of dicts from the YOUR UNITS / ENEMY UNITS sections."""
    own,enemy,section=[],[],None
    for line in report.splitlines():
        if line.startswith('YOUR UNITS'):section=own;continue
        if line.startswith('ENEMY UNITS'):section=enemy;continue
        if line and not line.startswith(' '):section=None;continue
        match=UNIT.match(line)
        if section is not None and match:
            uid,cat,x,y,men,top=match.groups()
            if 'bodyguard' in line.split('(')[0]:cat='GENERAL' # older reports marked only one's own general
            section.append({'id':int(uid),'cat':cat,'x':int(x),'y':int(y),'men':int(men),'max':int(top)})
    return own,enemy


def status_text(goal,own,enemy):
    from eb_ai.battle.battle_objective import BRIEF
    lines=['YOUR OBJECTIVE: '+BRIEF[goal]+' Every order should serve it.',f'OBJECTIVE STATUS ({goal}): your units {len(own)}, enemy units {len(enemy)}']
    if goal=='kill_general':
        cavalry=[u for u in own if u['cat'] in ('cav','GENERAL')]
        for g in (u for u in enemy if u['cat']=='GENERAL'):
            near=min(cavalry,key=lambda c:math.dist((c['x'],c['y']),(g['x'],g['y'])),default=None)
            lines.append(f"  enemy general #{g['id']}: {g['men']}/{g['max']} men at ({g['x']},{g['y']})"+
                         (f"; your nearest cavalry #{near['id']} is {math.dist((near['x'],near['y']),(g['x'],g['y'])):.0f} m away" if near else ''))
    return '\n'+'\n'.join(lines)+'\n'


def orders_of(plan):
    """Every (group, order-like) pair: the group's task and each of its reflex orders."""
    for group in plan.groups:
        yield group,{'type':group.task,'target_unit':group.target_unit,'melee':group.melee}
        reflexes=list(group.reflexes or [])+[l.reflex for l in group.lookahead if l.reflex is not None]
        for reflex in reflexes:
            targets=reflex.enemy_target.units or []
            yield group,{'type':reflex.order.type,'target_unit':targets[0] if len(targets)==1 else None,'melee':reflex.order.melee,
                         'event':reflex.event.type}


def check(goal,plan,own,enemy):
    generals={u['id'] for u in enemy if u['cat']=='GENERAL'}
    missile={u['id'] for u in own if u['cat']=='msl'}
    orders=list(orders_of(plan))
    if goal=='kill_general':
        hunters=[g.name for g,o in orders if o['type']=='attack' and o['target_unit'] in generals]
        return {'pass':bool(hunters),'detail':'attacks the general: '+(', '.join(sorted(set(hunters))) or 'no group')}
    if goal=='harass_withdraw':
        shooters=[g for g in plan.groups if set(g.unit_ids)&missile]
        ranged=all((g.keep_range_m or 0)>=40 or g.skirmish for g in shooters) if shooters else False
        # A planned charge is a pitched melee; a reflex that answers an enemy
        # coming near (self-defence) is not.
        melee=[g.name for g,o in orders if o['type']=='attack' and (o['melee'] or (not set(g.unit_ids)<=missile and o.get('event')!='near'))]
        out=[g.name for g,o in orders if o['type']=='withdraw']
        # The exit may come in a later plan; a first plan must not fight.
        passed=ranged and not melee
        return {'pass':passed,'withdrawal_planned':bool(out),'detail':f'missile groups keep range: {ranged}; melee attacks: {melee or "none"}; withdraw orders: {len(out)}'}
    attacks=[g.name for g,o in orders if o['type']=='attack']
    return {'pass':bool(attacks),'detail':'attacking groups: '+str(len(set(attacks)))}


def situations(paths,count):
    calls=[]
    for commander in paths:
        found=sorted((p for p in Path(commander).iterdir() if (p/'battle-report.txt').exists() and (p/'receipt.json').exists()
                      and json.loads((p/'receipt.json').read_text()).get('phase')=='validated'),key=lambda p:p.stat().st_mtime)
        # Spread over the battle: early, approach, contact, late.
        for i in range(4):
            if found:calls.append(found[min(len(found)-1,i*len(found)//4+1)])
    return calls[:count]


async def main(args):
    from eb_ai.transport.codex_transport import request_json
    from eb_ai.transport.model_choice import backend,binary,request_timeout
    from eb_ai.battle.battle_answer import ANSWER_FORMAT,BattleAnswer,compact_schema,merge,current_plan
    from eb_ai.battle.battle_objective import BattleObjective,instructions as objective_instructions
    output=args.output.absolute();output.mkdir(parents=True,exist_ok=False)
    schema=output/'answer.schema.json';schema.write_text(json.dumps(compact_schema()))
    cases=situations(args.commanders,args.count)
    async def run_model(spec):
        model,effort=spec.split(':');rows=[]
        safe_dir=model.replace('/','_')+'-'+effort
        for index,source in enumerate(cases):
            for goal in args.goals:
                call=output/safe_dir/(str(index)+'-'+goal);call.mkdir(parents=True)
                report=(source/'battle-report.txt').read_text();own,enemy=parse_units(report)
                # The retained plan was made without this objective; in a real
                # battle the objective holds from the first plan, so the model
                # plans afresh here instead of keeping objective-blind groups.
                if args.fresh:report=re.sub(r'\n\nYOUR CURRENT PLAN[^\n]*\n[^\n]*','',report)
                instructions=call/'instructions.txt'
                instructions.write_text((source/'instructions.txt').read_text()+objective_instructions(BattleObjective(goal=goal))+ANSWER_FORMAT)
                prompt=report+status_text(goal,own,enemy)
                owner=SimpleNamespace(backend=backend(model),bin=binary(model),model=model,effort=effort,schema=schema,
                                      timeout=request_timeout(model,effort),proc=None,allow_failover=False)
                row={'case':index,'source':str(source),'goal':goal};began=time.monotonic()
                try:
                    text,usage=await request_json(owner,call,instructions,prompt)
                    answer=BattleAnswer.model_validate_json(text);plan,_=merge(current_plan(report),answer)
                    row.update(valid=True,check=check(goal,plan,own,enemy),
                               usage={k:usage.get(k) for k in ('input_tokens','cache_read_input_tokens','output_tokens','reasoning_tokens','api_equivalent_usd','api_equivalent_basis') if usage.get(k) is not None},
                               tool_requests=answer.tool_requests)
                except Exception as error:
                    row.update(valid=False,error=type(error).__name__+': '+str(error)[:300])
                row['seconds']=round(time.monotonic()-began,1);rows.append(row)
                print(json.dumps({'model':spec,'case':index,'goal':goal,'valid':row['valid'],'pass':row.get('check',{}).get('pass'),'seconds':row['seconds'],
                                  'reasoning':(row.get('usage') or {}).get('reasoning_tokens'),'out':(row.get('usage') or {}).get('output_tokens')}),flush=True)
        return spec,rows
    results=dict(await asyncio.gather(*(run_model(spec) for spec in args.models)))
    summary={}
    for spec,rows in results.items():
        valid=[r for r in rows if r['valid']]
        summary[spec]={'calls':len(rows),'valid':len(valid),
            'objective_pass':{goal:f"{sum(r['check']['pass'] for r in valid if r['goal']==goal)}/{sum(r['goal']==goal for r in rows)}" for goal in args.goals},
            'median_seconds':statistics.median([r['seconds'] for r in valid]) if valid else None,
            'max_seconds':max([r['seconds'] for r in valid]) if valid else None,
            'api_equivalent_usd_per_call':round(statistics.mean([r['usage'].get('api_equivalent_usd') or 0 for r in valid]),5) if valid else None,
            'median_input_tokens':statistics.median([r['usage'].get('input_tokens') or 0 for r in valid]) if valid else None,
            'median_output_tokens':statistics.median([r['usage'].get('output_tokens') or 0 for r in valid]) if valid else None,
            'median_reasoning_tokens':statistics.median([r['usage'].get('reasoning_tokens') or 0 for r in valid]) if valid else None,
            'median_total_output_tokens':statistics.median([(r['usage'].get('output_tokens') or 0)+(r['usage'].get('reasoning_tokens') or 0) for r in valid]) if valid else None,
            'tool_requests':[t for r in valid for t in (r.get('tool_requests') or [])]}
    (output/'screening.json').write_text(json.dumps({'cases':[str(c) for c in cases],'summary':summary,'rows':results},indent=1))
    print(json.dumps(summary,indent=1))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--commanders',type=Path,nargs='+',required=True,help='Retained battle-logs/side-N/commander directories')
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--models',nargs='+',default=['claude-haiku-5-5:medium','claude-haiku-5-5:low','claude-sonnet-5-5:low','claude-sonnet-5-5:medium'])
    parser.add_argument('--goals',nargs='+',default=['decisive_win','kill_general','harass_withdraw'])
    parser.add_argument('--count',type=int,default=10)
    parser.add_argument('--fresh',action='store_true',help='Drop the retained current plan: every answer is a first plan for the objective')
    asyncio.run(main(parser.parse_args()))
