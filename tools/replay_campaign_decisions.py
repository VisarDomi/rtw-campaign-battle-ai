#!/usr/bin/env python3
"""Replay retained real campaign decision reports through the current campaign model.

Offline model qualification only: no game, bridge or native order is involved.
Each retained report is the exact context a model received in a private case;
the current CampaignGeneral rebuilds its instructions and catalog grammar and
validates the answer against that turn's real offered actions and treasury.
"""
import argparse
import asyncio
import json
from pathlib import Path
import statistics
import sys
import time


def select(case,count,factions=None):
    from eb_ai.storage.session_store import read_document,glob_documents
    calls=[]
    # Older runs keep campaign-report.json files; newer ones keep each call's files in the store (call.json).
    reports={p.parent:json.loads(p.read_text()) for p in Path(case).glob('campaign-controller/faction-*/turn-*/model/*/campaign-report.json')}
    for path,record in glob_documents(Path(case)/'campaign-controller','faction-*/turn-*/model/*/call.json'):
        text=(record.get('files') or {}).get('campaign-report.json')
        if text:reports[path.parent]=json.loads(text)
    for order,(call,context) in enumerate(sorted(reports.items(),key=lambda item:str(item[0]))):
        receipt=read_document(call/'receipt.json',{})
        calls.append({'report':call/'campaign-report.json','context':context,'receipt':receipt,'bytes':receipt.get('prompt_bytes',0),'order':receipt.get('at',order)})
    if not calls:raise SystemExit('No retained campaign decision reports in '+str(case))
    if factions:
        # The first decision of each named faction's latest retained turn.
        latest={}
        for call in calls:
            key=call['receipt']['faction']
            if key in factions and (key not in latest or call['receipt']['turn']>latest[key]['receipt']['turn'] or
                    (call['receipt']['turn']==latest[key]['receipt']['turn'] and call['order']<latest[key]['order'])):
                latest[key]=call
        return [latest[key] for key in factions if key in latest][:count]
    # Largest reports, every faction once, the original failures, then spread.
    chosen={};by_faction={}
    for call in sorted(calls,key=lambda c:-c['bytes'])[:max(1,count//5)]:chosen[str(call['report'])]=call
    for call in calls:by_faction.setdefault(call['receipt']['faction'],call)
    for call in by_faction.values():
        if len(chosen)<count:chosen.setdefault(str(call['report']),call)
    for call in calls:
        if len(chosen)<count and call['receipt'].get('phase')!='validated':chosen.setdefault(str(call['report']),call)
    step=max(1,len(calls)//max(1,count))
    for call in calls[::step]:
        if len(chosen)<count:chosen.setdefault(str(call['report']),call)
    return list(chosen.values())[:count]


async def replay(args):
    from eb_ai.campaign.general import CampaignGeneral
    from eb_ai.transport.model_choice import CAMPAIGN_MODEL,CAMPAIGN_EFFORT
    from eb_ai.storage.receipt import atomic_json
    model=args.model or CAMPAIGN_MODEL;effort=args.effort or CAMPAIGN_EFFORT
    output=args.output.absolute();output.mkdir(parents=True,exist_ok=False)
    rows=[];summary_path=output/'replay-summary.json'
    rulebook=json.loads(args.rulebook.read_text()) if args.rulebook else None
    for index,call in enumerate(select(args.case,args.count,args.factions)):
        context=json.loads(json.dumps(call['context']))
        if args.advisor and 'advisor' not in context:
            from eb_ai.campaign.advisor import findings,targets,calendar
            from eb_ai.campaign.factions import FACTIONS
            labels={number:name for number,(_,name) in enumerate(FACTIONS)};labels[20]='Eleutheroi'
            required=(context.get('long_term_victory') or {}).get('required_settlements') or ()
            context['nearest_targets']=targets(context,labels,required)
            context={'calendar':calendar(context['turn']),'advisor':findings(context,context.get('actions',[])),**context}
        general=CampaignGeneral(model=model,effort=effort,directory=output/('call-'+str(index)),timeout=args.timeout,allow_failover=False)
        general.compact_view=not args.full_report
        if rulebook:
            from eb_ai.campaign.rulebook import text_for
            general.rulebook=text_for(rulebook,context['faction'])
        began=time.monotonic();row={'source':str(call['report']),'faction':context['faction'],'turn':context['turn'],
            'prompt_bytes':call['bytes'],'offered_actions':len(context['actions']),
            'original':{k:call['receipt'].get(k) for k in ('model','effort','phase','seconds','actions','error')}}
        try:
            plan=await general.choose(context)
            row.update(phase='validated',seconds=time.monotonic()-began,actions=plan.actions,
                garrison_marches=len(plan.garrison_marches),character_marches=len(plan.character_marches),
                ends_turn=bool(plan.actions) and plan.actions[-1]=='end_turn',intent=plan.intent[:300],
                chosen=[next((offer.get('description') for offer in context['actions'] if offer['id']==action),action) for action in plan.actions],
                money=context.get('money'),rulebook=bool(rulebook),compact_view=general.compact_view)
        except Exception as error:
            row.update(phase='failed',seconds=time.monotonic()-began,error=type(error).__name__+': '+str(error)[:500])
        finally:
            await general.close()
        receipt=next((output/('call-'+str(index))).glob('*/receipt.json'),None)
        if receipt:row['usage']=json.loads(receipt.read_text()).get('usage')
        rows.append(row);print(json.dumps({k:row.get(k) for k in ('faction','turn','prompt_bytes','phase','seconds','error')}),flush=True)
        atomic_json(summary_path,{'phase':'running','model':model,'effort':effort,'case':str(args.case),'rows':rows})
    seconds=[r['seconds'] for r in rows if r['phase']=='validated']
    usages=[r.get('usage') or {} for r in rows if r['phase']=='validated']
    summary={'phase':'complete','model':model,'effort':effort,'case':str(args.case),'calls':len(rows),
        'validated':sum(r['phase']=='validated' for r in rows),'failed':sum(r['phase']=='failed' for r in rows),
        'median_seconds':statistics.median(seconds) if seconds else None,'max_seconds':max(seconds) if seconds else None,
        'original_median_seconds':statistics.median([r['original']['seconds'] for r in rows if r['original'].get('seconds')] or [0]),
        'total_input_tokens':sum((u.get('input_tokens') or 0)+(u.get('cache_read_input_tokens') or 0)+(u.get('cache_creation_input_tokens') or 0) for u in usages),
        'total_output_tokens':sum(u.get('output_tokens') or 0 for u in usages),
        'total_reasoning_tokens':sum(u.get('reasoning_tokens') or 0 for u in usages),
        'total_api_equivalent_usd':round(sum(u.get('api_equivalent_usd') or u.get('cost') or 0 for u in usages),5),
        'scope':'Offline replay of retained real reports; validates grammar, offered-action and treasury constraints. No game was run; not a strategy-quality or in-game qualification.',
        'rows':rows}
    atomic_json(summary_path,summary)
    print(json.dumps({k:summary[k] for k in ('model','effort','calls','validated','failed','median_seconds','max_seconds','total_output_tokens','total_reasoning_tokens','total_api_equivalent_usd')}))
    return summary


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case',type=Path,required=True,help='Retained private campaign session directory')
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--count',type=int,default=20)
    parser.add_argument('--rulebook',type=Path,help='Built campaign-rulebook.json to add to the instructions')
    parser.add_argument('--advisor',action='store_true',help='Add the computed advisor, calendar and target list to older retained reports')
    parser.add_argument('--factions',type=lambda value:[int(item) for item in value.split(',')],help='Replay only the latest turn of these faction IDs')
    parser.add_argument('--full-report',action='store_true',help='Send the raw controller report instead of the compact model view')
    parser.add_argument('--model');parser.add_argument('--effort')
    parser.add_argument('--timeout',type=float,help='Per-request bound in seconds (default: the model\'s own bound)')
    args=parser.parse_args()
    if not 1<=args.count<=200:parser.error('count must be1..200')
    sys.path.insert(0,str(Path(__file__).resolve().parents[1] / 'src'))
    summary=asyncio.run(replay(args))
    sys.exit(0 if summary['failed']==0 else 1)
