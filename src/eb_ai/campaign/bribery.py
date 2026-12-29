"""Payment-capped, currently perceived individual-agent bribes."""
import asyncio
from eb_ai.campaign.anomaly import UnexplainedStop,mover_evidence


async def offer_actions(controller,context,characters,targets,offer):
    pairs=[]
    for actor in characters:
        if actor['kind']!=2 or actor['movement']<32 or actor.get('moving') or actor.get('route_points') or actor.get('queued_route_segments'):continue
        for target in targets:
            if target['kind']!='agent' or target.get('agent_kind',99)>2 or max(abs(actor['x']-target['x']),abs(actor['y']-target['y']))>1:continue
            pairs.append((actor,target))
    if not pairs:return
    quotes=await asyncio.gather(*(controller.client.request(context,'bribe_agent_quote',character=actor['id'],identity=actor['identity'],
        target_faction=target['faction'],target=target['id'],target_identity=target['identity'],require_ok=False) for actor,target in pairs))
    for (actor,target),quote in zip(pairs,quotes):
        if not quote.get('ok') or not quote.get('eligible') or not quote.get('affordable'):continue
        offer('bribe','Attempt to bribe the perceived agent at '+str((target['x'],target['y']))+' with '+actor['name'],
            {'identity':actor['identity'],'actor_record_identity':actor['named_record_identity'],'target':target,'cost':quote['cost']},
            cost=quote['cost'],target_faction=target['faction'],
            risk='Ordinary native risk; only a successful conversion incurs the bound native price. Hidden loyalty and odds remain unknown.')


async def execute(controller,context,action):
    client=controller.client
    char_fn=getattr(controller,'char_read',None)
    read_chars=(lambda:char_fn(context)) if char_fn else (lambda:controller.rpc(context,'characters'))
    char_pkt,tgt_pkt=await asyncio.gather(read_chars(),controller.rpc(context,'nearby_targets'))
    actors=char_pkt['characters'];targets=tgt_pkt['targets']
    actor=next((a for a in actors if a['identity']==action['identity'] and a['named_record_identity']==action['actor_record_identity'] and a['kind']==2),None)
    target=next((t for t in targets if t['identity']==action['target']['identity'] and t['faction']==action['target']['faction'] and t['kind']=='agent'),None)
    if not actor or not target:return {'ok':False,'invoked':False,'reason':'Owned diplomat or perceived target changed; replan'}
    arguments={'character':actor['id'],'identity':actor['identity'],'target_faction':target['faction'],'target':target['id'],'target_identity':target['identity']}
    quote=await client.request(context,'bribe_agent_quote',**arguments,require_ok=False)
    if not quote.get('ok') or not quote.get('eligible') or not quote.get('affordable') or quote['cost']!=action['cost']:
        return {'ok':False,'invoked':False,'reason':'Native bribe quote or affordability changed; no mission invoked'}
    await controller.rpc(context,'select_character',character=actor['id']);await asyncio.sleep(.2)
    old=len(client.agent_results)
    reply=await client.request(context,'bribe_agent',**arguments,max_cost=quote['cost'],require_ok=False)
    if not reply.get('ok'):
        if reply.get('invoked'):raise RuntimeError('Native bribe has an uncertain effect; no replay')
        return reply
    stamp=None;unchanged=0;polls=0
    async with asyncio.timeout(90):
        while True:
            event=next((e for e in client.agent_results[old:] if e['mission']=='bribe' and e['owner']==context['faction'] and e['actor_record_identity']==actor['named_record_identity'] and e['target_faction']==target['faction']),None)
            if event:break
            if client.failure:raise client.failure
            await asyncio.sleep(.1);polls+=1
            if polls%3:continue
            # Accepted, the diplomat unmoved, no result, a ready map for ~4 s: no known cause produces this (the
            # spies' "order-pending" was the bridge withholding the human seat's results, fixed in peek-v81), so the
            # run stops with the evidence. Nothing is resent; the payment is the engine's (charged only with a result).
            char_pkt,ui=await asyncio.gather(read_chars(),controller.rpc(context,'ui_state'))
            mover=next((c for c in char_pkt['characters'] if c['identity']==actor['identity']),None)
            state=tuple((mover or {}).get(k) for k in ('x','y','movement','moving','route_points'))
            unchanged=unchanged+1 if state==stamp and ui.get('end_turn_ready') and not (mover or {}).get('moving') else 0;stamp=state
            if unchanged>=12:
                raise UnexplainedStop('A bribe was accepted but not carried out (diplomat unmoved, no result)',
                    {'target':{k:target.get(k) for k in ('faction','id','kind','x','y')},'diplomat':mover_evidence(mover,(actor['x'],actor['y'],actor.get('movement'))),
                     'quote':quote,'reply':reply.get('reason'),'results_since_order':client.agent_results[old:]})
    if event.get('guard_refused') or event['native_result'] not in (0,1):raise RuntimeError('Native payment/identity guard refused the conversion; no replay')
    if event['native_result']:
        if not event.get('guard_checked') or not 0<event['guard_price']<=quote['cost'] or event['observed_debit']!=event['guard_price']:
            raise RuntimeError('Successful bribe lacks exact native payment/cap proof')
    elif event['observed_debit']!=0:raise RuntimeError('Failed native bribe unexpectedly charged money')
    after_pkt,cities_pkt=await asyncio.gather(read_chars(),controller.rpc(context,'cities'))
    after=after_pkt['characters']
    if event['native_result'] and not any(a['named_record_identity']==event['target_record_identity'] for a in after):
        raise RuntimeError('Successful bribe did not transfer the exact agent record')
    balance=cities_pkt['money']
    await controller.settle_encounter(context)
    return {**reply,'actor_balance_after':balance,'mission_status':'completed','mission_succeeded':bool(event['native_result']),
        'native_result':event,'native_price_paid':event['observed_debit'],'after_characters':after}
