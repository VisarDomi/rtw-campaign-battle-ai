"""Read-only wall-time accounting from retained campaign receipts.

The controller/model clocks measure elapsed time, not CPU time. Native spans
measure socket send to reply. Residuals are deliberately not called engine time.
"""
import collections
import json
from collections import defaultdict


def union_seconds(spans):
    right=float('-inf');total=0.0
    for start,end in sorted(spans):
        if end<start:raise ValueError('Native wall clock moved backwards')
        total+=max(0,end-max(start,right));right=max(right,end)
    return total


def read_transport(directory):
    """The message stream of a run's transport directory (SQLite store or an older native-stream.jsonl)."""
    from eb_ai.storage.session_store import stream_records
    sent={};replies={};returns={}
    for _,event in stream_records(directory):
        message=event['message'];request=message.get('request')
        if request and 'sent_at' in event:sent[request]=(event['sent_at'],message)
        if request and 'received_at' in event:replies.setdefault(request,event['received_at'])
        if message.get('type')=='campaign_turn_ready' and message.get('human_turn') and 'received_at' in event:
            returns[(message['turn'],message['serial'])]=event['received_at']
    return sent,replies,returns


def profile_rounds(directory,qualification):
    """Only checkpointed returns; partial/rejected episodes cannot become samples."""
    from eb_ai.storage.session_store import NAME,timing_records
    transport=directory/'campaign-transport'
    if not (transport/NAME).exists() and not (transport/'native-stream.jsonl').exists():return []
    recovered=set();marker=directory/'coordinator-interventions.json'
    if marker.exists():
        intervention=json.loads(marker.read_text())
        if any(intervention.get(k)!=qualification.get(k) for k in ('unit','invocation')):raise ValueError('Intervention receipt belongs to another game invocation')
        recovered={x['turn'] for x in intervention.get('interventions',[])}
    sent,replies,returns=read_transport(transport);turns=[]
    request_metrics=timing_records(transport)
    from eb_ai.storage.session_store import glob_documents
    receipts=collections.defaultdict(list)
    for path,value in glob_documents(directory/'campaign-controller','faction-*/turn-*/model/*/receipt.json'):receipts[path.parents[2]].append(value)
    for path,value in glob_documents(directory/'campaign-controller','faction-*/turn-*/turn.json'):
        if value.get('phase')!='orders-completed':continue
        models=receipts.get(path.parent,[])
        turns.append((value,models))
    result=[]
    for index,round in enumerate(qualification.get('rounds',[])):
        if round.get('starting_turn') in recovered:continue # Retained save/progress, never an autonomous timing sample.
        if not round.get('checkpoint'):continue
        if index>=len(qualification.get('test_player_ends',[])):continue
        advance=qualification['test_player_ends'][index];ready=round['human_return']
        starts=[sent[a['request']][0] for a in advance['attempts']
                if a.get('ok') and a.get('invoked') and a.get('request') in sent]
        end=returns.get((ready['turn'],ready['serial']))
        if not starts or end is None:continue
        start=min(starts);seconds=end-start
        owned=[(t,m) for t,m in turns if t['context']['turn']==round['starting_turn']
               and t['context']['faction'] in round['completed_factions']]
        serials={t['context']['serial'] for t,_ in owned};actions=defaultdict(lambda:{'seconds':0.0,'count':0});spans=[]
        for request,(begin,message) in sent.items():
            finish=replies.get(request)
            if message.get('serial') not in serials or finish is None or begin<start or finish>end:continue
            duration=finish-begin
            if duration<0:raise ValueError('Native wall clock moved backwards')
            actions[message['action']]['seconds']+=duration;actions[message['action']]['count']+=1;spans.append((begin,finish))
        model=sum(m.get('seconds',0) for _,models in owned for m in models)
        controller=sum(t['seconds'] for t,_ in owned);rpc=union_seconds(spans)
        host=controller-model-rpc;between=seconds-controller
        complete=len(owned)==len(round['completed_factions']) and min(host,between)>=-0.01
        item={'turn':ready['turn'],'seconds':seconds,'model_seconds':model,
              'npc_turns':len(round['completed_factions']),'case':directory.name,
              'endpoint':'Accepted player End Season invocation to native player-turn-ready event',
              'checkpoint_verified':True,'starting_turn':round['starting_turn'],
              'breakdown_complete':complete,'model_calls':sum(len(m) for _,m in owned),
              'native_requests':sum(a['count'] for a in actions.values()),
              'native_actions':sorted(({'action':k,**v} for k,v in actions.items()),key=lambda a:a['seconds'],reverse=True)}
        if complete:item.update(native_rpc_seconds=rpc,host_and_wait_seconds=max(0,host),between_faction_seconds=max(0,between))
        metrics=[m for m in request_metrics if m.get('serial') in serials and m.get('reply_received')]
        if complete and metrics and len(metrics)==item['native_requests']:
            overhead={key:sum(m.get(key,0) or 0 for m in metrics) for key in
                      ('fence_seconds','pending_receipt_seconds','received_receipt_seconds')}
            remainder=host-sum(overhead.values())
            if remainder>=-0.01:item['host_detail']={'requests':len(metrics),**overhead,
                'other_host_and_wait_seconds':max(0,remainder),
                'scope':'Measured request checks and durable writes are subsets of host work/waits; the remainder still includes planned delays, Python work and other unprofiled work.'}
        item['factions']=sorted(({'faction':t['context']['faction'],'name':t['context']['name'],'seconds':t['seconds'],
                                 'model_seconds':sum(m.get('seconds',0) for m in models),'model_calls':len(models)}
                                for t,models in owned),key=lambda f:f['seconds'],reverse=True)
        result.append(item)
    return result
