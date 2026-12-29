#!/usr/bin/env python3
"""Summarize retained campaign decisions, native receipts and round audits."""
import argparse
import collections
import json
from pathlib import Path
import statistics
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1] / 'src'))
from eb_ai.storage.receipt import atomic_json
from eb_ai.storage.session_store import stream_records


def analyze(run):
    qualification=json.loads((run/'campaign-turn-qualification.json').read_text())
    turns=[];findings=[];models=[];native_requests={};battle_counts=collections.Counter()
    for _,record in stream_records(run/'campaign-transport'):
        message=record['message']
        if message.get('type')=='campaign_request':native_requests[message['request']]=message
        elif message.get('type')=='campaign_reply' and message.get('ok') and message.get('invoked'):
            request=native_requests.get(message['request'],{})
            choice=request.get('choice')
            if request.get('action')=='autoresolve' or choice=='prebattle_auto_resolve_button':battle_counts['autoresolve_invocations']+=1
            elif choice=='post_battle_confirm':battle_counts['native_result_confirmations']+=1
            elif choice and choice.startswith('loot_settlement_'):battle_counts[choice]+=1
    from eb_ai.storage.session_store import glob_documents,read_document
    for path,value in glob_documents(run/'campaign-controller','faction-*/turn-*/turn.json'):
        context=value['context'];counts=collections.Counter();refusals=[];spending=0
        for outcome in value['outcomes']:
            result=outcome['result'];kind=outcome['kind']
            if result.get('ok') and result.get('invoked'):counts[kind]+=1
            if result.get('ok') is False:refusals.append({'kind':kind,'reason':result.get('reason'),'invoked':result.get('invoked')})
            if kind in ('build','repair','recruit','retrain') and result.get('ok'):
                spending+=result['actor_balance']-result['actor_balance_after']
        state=read_document(path.parent/'state-0.json',{})
        summary={'faction':context['faction'],'name':state.get('faction_name',context.get('name')),'turn':context['turn'],
            'phase':value['phase'],'starting_money':state.get('money'),'paid_spending':spending,
            'decisions':len(value['decisions']),'accepted_native_orders':dict(counts),'refusals':refusals,
            'intents':[plan['intent'] for plan in value['decisions']],'notes':[plan['note'] for plan in value['decisions']],
            'receipt':str(path)}
        turns.append(summary)
        if refusals:findings.append({'kind':'native_or_plan_refusals','faction':context['faction'],'turn':context['turn'],'details':refusals})
        for receipt in (path.parent/'model').glob('*/receipt.json'):
            model=json.loads(receipt.read_text());models.append({k:model.get(k) for k in ('model','effort','phase','seconds','usage')})
    snapshots=[qualification.get('initial_audit')]+[r['audit'] for r in qualification.get('rounds',[])]
    snapshots=[s for s in snapshots if s];factions=[]
    ids=sorted({f['id'] for snapshot in snapshots for f in snapshot['factions']})
    for fid in ids:
        points=[]
        for snapshot in snapshots:
            faction=next((f for f in snapshot['factions'] if f['id']==fid),None)
            if faction:points.append({'turn':snapshot['turn'],**{k:faction.get(k) for k in ('money','armies','settlements','units','campaign_soldiers')}})
        factions.append({'faction':fid,'points':points})
        if len(points)>=3 and all(p['money']<0 for p in points):
            findings.append({'kind':'persistent_debt','faction':fid,'balances':[p['money'] for p in points],
                'interpretation':'Inspect economy observations and available management tools; debt alone does not identify a model or harness fault.'})
        if len(points)>=2 and points[-1].get('settlements',0)<points[0].get('settlements',0):
            findings.append({'kind':'settlements_lost','faction':fid,'before':points[0]['settlements'],'after':points[-1]['settlements'],
                'interpretation':'Review exact attacks, autoresolve receipts and ownership changes before attributing cause.'})
    validated=[m['seconds'] for m in models if m['phase']=='validated' and m['seconds'] is not None]
    return {'scope':'Retained campaign baseline evidence; no model ranking or FPS claim',
        'qualification_phase':qualification['phase'],'completed_rounds':len(qualification.get('rounds',[])),
        'explicit_test_player_end_turns':len(qualification.get('test_player_ends',[])),
        'battle_pipeline':dict(battle_counts),'turns':turns,'faction_audits':factions,'findings_to_inspect':findings,
        'model_calls':{'total':len(models),'phases':dict(collections.Counter(m['phase'] for m in models)),
            'median_validated_seconds':statistics.median(validated) if validated else None},
        'checkpoints':[r['checkpoint'] for r in qualification.get('rounds',[]) if 'checkpoint' in r],
        'cleanup_confirmed':qualification.get('cleanup_confirmed'),
        'limits':['An invoked movement is not proof of arrival; inspect actual subsequent positions.',
                  'Global strength/money deltas include recruitment, upkeep, scripts and combat; they are not isolated battle losses.',
                  'Refusals remain failed actions. Partial rounds are not completed rounds.']}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run',type=Path,required=True)
    args=parser.parse_args();run=args.run.absolute()
    result=analyze(run);destination=run/'campaign-analysis.json';atomic_json(destination,result)
    print(json.dumps({'analysis':str(destination),'completed_rounds':result['completed_rounds'],
        'model_calls':result['model_calls'],'battle_pipeline':result['battle_pipeline'],'findings':len(result['findings_to_inspect'])}))
