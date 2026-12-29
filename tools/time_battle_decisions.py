#!/usr/bin/env python3
"""Time retained real battle-commander requests through Claude models and efforts.

Offline latency/token measurement only: no game or bridge is involved. Each
retained commander call holds the exact instructions and battle report a model
received. --format full asks for the whole Plan as the retained call did;
--format edit (the current battle general) asks for edits of the current plan
in the compact schema and merges them into a Plan.
"""
import argparse
import asyncio
import json
from pathlib import Path
import statistics
import sys
import time
from types import SimpleNamespace


def sources(commander,count):
    calls=sorted((p for p in Path(commander).iterdir() if (p/'battle-report.txt').exists() and (p/'receipt.json').exists()),
                 key=lambda p:p.stat().st_mtime)
    calls=[p for p in calls if json.loads((p/'receipt.json').read_text()).get('phase')=='validated']
    if len(calls)<count:raise SystemExit('Only '+str(len(calls))+' validated retained calls in '+str(commander))
    return calls[:count]


async def main(args):
    from eb_ai.transport.claude_transport import request_json
    from eb_ai.transport.model_choice import binary
    from rome_ai.plan import Plan
    from eb_ai.battle.battle_answer import ANSWER_FORMAT,BattleAnswer,compact_schema,current_plan,merge
    output=args.output.absolute();output.mkdir(parents=True,exist_ok=False)
    if args.format=='full':schema=Path(args.commander)/'plan.schema.json'
    else:
        schema=output/'answer.schema.json';schema.write_text(json.dumps(compact_schema()))
    rows=[]
    for model in args.models:
        for effort in args.efforts:
            for index,source in enumerate(sources(args.commander,args.count)):
                call=output/(model+'-'+effort+'-'+str(index));call.mkdir()
                owner=SimpleNamespace(backend='claude-code',bin=binary(model),model=model,effort=effort,schema=schema,timeout=args.timeout,proc=None)
                began=time.monotonic();row={'model':model,'effort':effort,'source':str(source)}
                try:
                    report=(source/'battle-report.txt').read_text();instructions=source/'instructions.txt'
                    if args.format=='edit':
                        instructions=call/'instructions.txt';instructions.write_text((source/'instructions.txt').read_text()+ANSWER_FORMAT)
                    text,usage=await request_json(owner,call,instructions,report)
                    if args.format=='edit':
                        answer=BattleAnswer.model_validate_json(text);plan,ignored=merge(current_plan(report),answer)
                        row.update(kept=len(plan.groups)-len(answer.groups),written=len(answer.groups),ignored=ignored)
                    else:Plan.model_validate_json(text)
                    row.update(phase='validated',usage=usage,answer_bytes=len(text))
                except Exception as error:
                    row.update(phase='failed',error=type(error).__name__+': '+str(error)[:300])
                row['seconds']=round(time.monotonic()-began,1);rows.append(row)
                usage=row.get('usage') or {}
                print(json.dumps({k:row.get(k) for k in ('model','effort','phase','seconds','error','answer_bytes','kept','written')}|
                    {k:usage.get(k) for k in ('output_tokens','cache_read_input_tokens','cache_creation_input_tokens','api_equivalent_usd')}),flush=True)
                (output/'battle-timing.json').write_text(json.dumps({'phase':'running','rows':rows},indent=1))
    summary={}
    for model in args.models:
        for effort in args.efforts:
            ok=[r for r in rows if r['model']==model and r['effort']==effort and r['phase']=='validated']
            summary[model+'/'+effort]={'validated':len(ok),'calls':args.count,
                'median_seconds':statistics.median([r['seconds'] for r in ok]) if ok else None,
                'max_seconds':max([r['seconds'] for r in ok]) if ok else None}
    (output/'battle-timing.json').write_text(json.dumps({'phase':'complete','summary':summary,'rows':rows},indent=1))
    print(json.dumps(summary,indent=1))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--commander',type=Path,required=True,help='Retained battle-logs/side-N/commander directory')
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--models',type=lambda v:v.split(','),default=['claude-haiku-5-5','claude-sonnet-5-5','claude-opus-5-5'])
    parser.add_argument('--efforts',type=lambda v:v.split(','),default=['low','medium','high'])
    parser.add_argument('--count',type=int,default=3)
    parser.add_argument('--format',choices=('full','edit'),default='edit')
    parser.add_argument('--timeout',type=float,default=120)
    args=parser.parse_args()
    sys.path.insert(0,str(Path(__file__).resolve().parents[1] / 'src'))
    asyncio.run(main(args))
