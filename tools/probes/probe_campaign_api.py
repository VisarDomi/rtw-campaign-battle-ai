#!/usr/bin/env python3
"""One finite private NPC-turn command-pipe test; no models or paid orders."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import socket
import sys
import time
import uuid

sys.path.insert(0,str(Path(__file__).resolve().parents[2] / 'src'))
from eb_ai.storage.receipt import atomic_json
from eb_ai.runtime.session import properties,stop


async def campaign_decision(record,directory,context):
    from eb_ai.campaign.general import CampaignGeneral
    state=properties(record['unit'])
    if state.get('ActiveState')!='active' or state.get('InvocationID')!=record['invocation']:raise RuntimeError('Game changed before campaign decision')
    general=CampaignGeneral(model='gpt-6-luna',effort='low',directory=directory)
    pidfd=os.pidfd_open(int(state['MainPID']));loop=asyncio.get_running_loop();task=asyncio.current_task()
    def game_exited():
        loop.remove_reader(pidfd);task.cancel()
    loop.add_reader(pidfd,game_exited)
    try:return await general.choose(context)
    finally:
        loop.remove_reader(pidfd);os.close(pidfd);await general.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--session',type=Path,required=True)
    parser.add_argument('--seconds',type=int,required=True)
    parser.add_argument('--inspect-city',action='store_true',help='Inspect one owned city and its construction UI before ending the turn; no purchases')
    parser.add_argument('--purchase-type',help='One real native purchase of this offered building type, with wrong-quote and duplicate-delivery checks')
    parser.add_argument('--recruit-unit',help='One real offered unit/agent recruitment with quote, population and replay checks')
    parser.add_argument('--model-decision',action='store_true',help='Luna6/low chooses one real offered construction in this private integration case')
    args=parser.parse_args()
    recruitment=bool(args.recruit_unit);purchase=bool(args.purchase_type or args.model_decision or recruitment)
    if recruitment and args.model_decision:parser.error('This controlled model case currently exposes construction only')
    catalog_action='recruitment_options' if recruitment else 'construction_options'
    queue_action='queue_recruitment' if recruitment else 'queue_construction'
    if not 60<=args.seconds<=600:parser.error('A fixed60..600second bound is required')
    record=json.loads(args.session.read_text());run=Path(record['run']);target=record.get('hotseat_probe')
    if record.get('scope')!='development' or target is None or record.get('commander_unit'):
        raise RuntimeError('One exact private hotseat probe without a commander is required')
    p=properties(record['unit'])
    if p.get('InvocationID')!=record['invocation'] or p.get('ActiveState')!='active':raise RuntimeError('Exact game is not active')
    receipt={'phase':'listening','model_calls':0,'paid_orders':0,'replies':{},'events':[],'controls':[]}
    began=time.monotonic();deadline=began+args.seconds;pending={};context=None;sent={};purchase_request=None;quote=None;catalog_before=None
    stream=None;connection=None
    server=socket.socket();server.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);server.bind(('127.0.0.1',record['port']));server.listen(1);server.settimeout(60)
    atomic_json(run/'campaign-api-probe.json',receipt);print('Private campaign API probe listening',flush=True)
    try:
        connection,_=server.accept();connection.settimeout(10);stream=connection.makefile('rb')
        with (run/'campaign-api-stream.jsonl').open('x') as log:
            def send(label,action,**extra):
                request=uuid.uuid4().hex;pending[request]=label
                message={'type':'campaign_request','request':request,'faction':target,
                         'turn':context['turn'],'serial':context['serial'],'action':action,**extra}
                connection.sendall((json.dumps(message)+'\n').encode());log.write(json.dumps({'sent_at':time.time(),'message':message})+'\n');log.flush()
                print('Sent',label,flush=True)
                sent[request]=message;return request
            def quoted_payload(delta=0):
                fields={'city':0,'option':quote['id'],'cost':quote['cost']+delta}
                if recruitment:fields.update(unit=quote['unit'],soldiers=quote['soldiers'])
                else:fields.update(building=quote['type'],level=quote['level'])
                return fields
            while time.monotonic()<deadline:
                line=stream.readline()
                if not line:raise RuntimeError('Bridge disconnected')
                message=json.loads(line);kind=message['type'];log.write(json.dumps({'received_at':time.time(),'message':message})+'\n');log.flush()
                if kind=='campaign_api_unavailable':raise RuntimeError(str(message))
                if kind=='campaign_faction_start':
                    receipt['events'].append(message)
                    if message['faction']==target:context=message
                if kind=='campaign_control':
                    receipt['controls'].append(message)
                    if message['action']=='take-npc' and message['ok']:
                        send('status','status')
                if kind in ('campaign_reply','campaign_cities','campaign_ui_debug','campaign_construction_options','campaign_recruitment_options'):
                    label=pending.pop(message['request'],None)
                    if label is None and message['request']==purchase_request:label='purchase-replay'
                    if label is None:raise RuntimeError('Reply has no exact request binding')
                    receipt['replies'][label]=message
                    print('Reply',label,{k:message.get(k) for k in ('type','ok','reason','invoked','faction_after','turn_after')},flush=True)
                    if label=='cities':
                        if not message.get('ok') or not message.get('cities') or message['faction']!=target:raise RuntimeError('Owned city inventory failed')
                        receipt['owned_cities']=message['cities'];send('select-city','select_city',city=message['cities'][0]['id'])
                    elif label=='select-city':
                        if not message['ok'] or not message['invoked']:raise RuntimeError('Owned city selection failed')
                        time.sleep(.15)
                        if purchase:send('disable-automation','recruitment_automation' if recruitment else 'construction_automation',city=0,enabled=False)
                        else:send('open-panel','open_construction')
                    elif label=='disable-automation':
                        if not message['ok'] or not message['invoked']:raise RuntimeError('Native city automation setter failed')
                        time.sleep(.15);send('open-panel','open_recruitment' if recruitment else 'open_construction')
                    elif label=='open-panel':
                        if not message['ok'] or not message['invoked']:raise RuntimeError('Owned city panel invocation failed')
                        time.sleep(.2)
                        if purchase:send('purchase-options',catalog_action,city=0)
                        else:send('inspect-ui','inspect_ui')
                    elif label=='purchase-options':
                        choices=[o for o in message['options'] if o['enabled'] and (args.model_decision or
                            (o['unit']==args.recruit_unit if recruitment else o['type']==args.purchase_type))]
                        if not choices:raise RuntimeError('No enabled requested option')
                        if args.model_decision:
                            offered={f"build:0:{o['id']}:{o['type']}:{o['level']}:{o['cost']}":o for o in choices}
                            model_context={'faction':target,'turn':context['turn'],'money':message['money'],'city':receipt['owned_cities'][0],
                                'queue_count':message['queue_count'],'actions':[{**value,'id':key} for key,value in offered.items()]+[{'id':'end_turn'}]}
                            plan=asyncio.run(campaign_decision(record,run/'campaign-model',model_context))
                            receipt['model_calls']=1;receipt['model_plan']=plan.model_dump();quote=offered[plan.actions[0]]
                            print('Luna campaign plan:',plan.intent,flush=True)
                        else:
                            if len(choices)!=1:raise RuntimeError('Expected exactly one enabled requested construction option')
                            quote=choices[0]
                        catalog_before=message;receipt['quote']=quote
                        send('wrong-quote',queue_action,**quoted_payload(1))
                    elif label=='wrong-quote':
                        if message['ok'] or message['invoked'] or message['actor_balance_after']!=catalog_before['money']:raise RuntimeError('Wrong quote mutated the game')
                        purchase_request=send('purchase',queue_action,**quoted_payload())
                        duplicate=sent[purchase_request];connection.sendall((json.dumps(duplicate)+'\n').encode());log.write(json.dumps({'sent_at':time.time(),'message':duplicate,'duplicate_delivery_test':True})+'\n');log.flush()
                    elif label=='purchase':
                        if not message['ok'] or not message['invoked'] or message['actor_balance']-message['actor_balance_after']!=quote['cost']:raise RuntimeError('Native paid operation did not charge exactly the quote')
                    elif label=='purchase-replay':
                        if message!=receipt['replies']['purchase']:raise RuntimeError('Duplicate request did not return the original receipt')
                        send('purchase-effect',catalog_action,city=0)
                    elif label=='purchase-effect':
                        if catalog_before['money']-message['money']!=quote['cost'] or message['queue_count']!=catalog_before['queue_count']+1:
                            raise RuntimeError('Paid effect or duplicate suppression failed')
                        if recruitment and quote['kind']==0 and message['population_recruited']-catalog_before['population_recruited']!=quote['soldiers']:
                            raise RuntimeError('Recruitment did not apply the normal population expense')
                        receipt['paid_orders']=1;receipt['purchase_effect']=message;receipt['purchase_kind']='recruitment' if recruitment else 'construction'
                        send('end-turn-button','end_turn',route='button');send('duplicate-end-turn','end_turn',route='button')
                    elif label=='inspect-ui':
                        receipt['ui_debug']=message
                        send('end-turn-button','end_turn',route='button');send('duplicate-end-turn','end_turn',route='button')
                    elif label=='status':
                        if not message['ok'] or message['faction_before']!=target:raise RuntimeError('Managed status failed')
                        send('wrong-faction','status',faction=0 if target!=0 else 1)
                    elif label=='wrong-faction':
                        if message['ok'] or message['invoked']:raise RuntimeError('Human/other faction request was accepted')
                        send('wrong-serial','status',serial=context['serial']-1)
                    elif label=='wrong-serial':
                        if message['ok'] or message['invoked']:raise RuntimeError('Stale turn request was accepted')
                        if args.inspect_city or purchase:send('cities','cities')
                        else:
                            send('end-turn-button','end_turn',route='button');send('duplicate-end-turn','end_turn',route='button')
                    elif label=='duplicate-end-turn':
                        if message['ok'] or message['invoked']:raise RuntimeError('Duplicate turn completion was accepted')
                    elif label.startswith('end-turn'):
                        if not message['ok'] or not message['invoked']:raise RuntimeError('Named end-turn invocation was refused')
                returned=receipt['events'] and receipt['events'][-1]['faction']!=target and receipt['events'][-1]['player_controlled'] and receipt['events'][-1]['turn']>context['turn'] if context else False
                if returned and 'duplicate-end-turn' in receipt['replies'] and any(c['action']=='restore-human' and c['ok'] for c in receipt['controls']):
                    receipt.update(phase='passed-scoped',scope='Same-thread event-driven NPC status/end-turn and ownership/stale-context refusals; paid orders untested',
                        npc_turn=context['turn'],npc_faction=target,human_next_turn=receipt['events'][-1]['turn'],coordinator_clicked_npc_end_turn=False)
                    if receipt['paid_orders']:receipt['scope']='Native quoted paid '+receipt['purchase_kind']+', same-request replay protection and human return'
                    if receipt['model_calls']:receipt['scope']='One Luna6/low campaign construction choice, exact native purchase/queue verification and NPC end-turn/human return; other campaign actions remain unimplemented'
                    return
                atomic_json(run/'campaign-api-probe.json',receipt)
            raise TimeoutError('Native campaign API proof did not finish before bound')
    except BaseException as error:
        receipt.update(phase='failed',error=type(error).__name__+': '+str(error));raise
    finally:
        if stream:stream.close()
        if connection:connection.close()
        server.close();p=properties(record['unit'])
        if p.get('InvocationID')==record['invocation'] and p.get('ActiveState')=='active':receipt['cleanup_confirmed']=stop()['cleanup_confirmed']
        else:receipt['cleanup_confirmed']=p.get('MainPID')=='0' and not p.get('ControlGroup')
        receipt['elapsed_seconds']=time.monotonic()-began;atomic_json(run/'campaign-api-probe.json',receipt)
        print(json.dumps({k:receipt.get(k) for k in ('phase','error','cleanup_confirmed','elapsed_seconds')}|{'receipt':str(run/'campaign-api-probe.json')}),flush=True)


if __name__=='__main__':main()
