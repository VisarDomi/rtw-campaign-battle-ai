#!/usr/bin/env python3
"""Qualify native terminal-screen observation using an explicit private fixture."""
import argparse
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[2] / 'src'))
from eb_ai.campaign.bootstrap import load_campaign
from eb_ai.campaign.client import CampaignClient
from eb_ai.campaign.controller import CampaignController
from eb_ai.campaign.validation import end_human_turn
from eb_ai.campaign.terminal import terminal_observation,human_outcome
from eb_ai.storage.receipt import atomic_json
from eb_ai.runtime.session import ROOT,start,stop,freeze_terminal
from campaign_probe_memory import owned_memory


async def run(args):
    seed=args.seed.read_bytes()
    record=start(ROOT/'runtime/battle-ai/images/live-v1/RomeTW-ALX.exe',args.dll,seconds=600,
        control=False,port=7778,mode='sp',campaign_observe=True,campaign_factions='all-npc',
        autoresolve_all=True,test_human_turns=1,reject_player_family=True)
    case=Path(record['run']);binding=ROOT/'runtime/battle-ai/terminal-probe-start.json';atomic_json(binding,record)
    result={'phase':'running','unit':record['unit'],'invocation':record['invocation'],
        'model_calls':0,'human_turn_ends':0,'fixture_only':True,'natural_campaign_defeat_claimed':False};auto=None
    action='probe_terminal_elimination' if args.eliminate is not None else 'probe_terminal_victory'
    field='subject' if args.eliminate is not None else 'winner'
    subject=args.eliminate if args.eliminate is not None else args.winner
    result.update(recipe_arguments=vars(args)|{'seed':str(args.seed),'dll':str(args.dll)},pending_mutations_replayed=False)
    atomic_json(case/'terminal-probe.json',result)
    print(json.dumps({'case':str(case),'binding':str(binding)}),flush=True)
    try:
        (case/'mutable/EB/saves/AI_terminal.sav').write_bytes(seed)
        async with asyncio.timeout(480),CampaignClient(record,case/'campaign-transport') as client:
            auto=asyncio.create_task(client.autoresolve_unmanaged_battles())
            await load_campaign(client,binding,'AI_terminal.sav',ROOT/'battle-ai/tools/start_campaign.py')
            while not client.campaign_state:await asyncio.sleep(.1)
            context=client.campaign_state;human=context['faction']
            result['before']=await client.request(context,'ui_state')
            if terminal_observation(result['before']) is not None:raise RuntimeError('Fixture already has a terminal screen')
            # Finish existing family/passive reports, then let this component
            # own terminal inspection; the generic service treats it as stop.
            async with asyncio.timeout(45):
                stable=0
                while stable<2:
                    ui=await client.request(context,'ui_state')
                    stable=stable+1 if ui.get('end_turn_ready') and not ui.get('pending_test_report') else 0
                    await asyncio.sleep(.1)
            fixture='native-terminal-component-v1'
            if args.npc_context:
                await end_human_turn(client,human=human,turn=context['turn'],expected_count=1,limit=1,
                    receipt_path=case/'blocked-player-end.json')
                while True:
                    context=await asyncio.wait_for(client.ready.get(),120)
                    if context.get('managed'):break
                controller=CampaignController(client,case/'probe-controller',turn_seconds=60)
                await controller.await_interactive_map(context)
                result.update(human_turn_ends=1,current_context=context)
                fixture='native-terminal-managed-component-v1'
            auto.cancel();await asyncio.gather(auto,return_exceptions=True);auto=None
            result['invalid_winner']=await client.request(context,action,**{field:21},
                fixture=fixture,original_human=human,require_ok=False)
            if result['invalid_winner'].get('invoked') or result['invalid_winner'].get('ok'):
                raise RuntimeError('Invalid terminal fixture winner was not refused before invocation')
            result['fixture_subject']=subject;result['fixture_action']=action
            result['request']=await client.request(context,action,**{field:subject},
                fixture=fixture,original_human=human)
            atomic_json(case/'terminal-probe.json',result)
            async with asyncio.timeout(120):
                while True:
                    reply=await client.request(context,'ui_state');observed=terminal_observation(reply)
                    if observed is not None:break
                    result['last_ui']=reply;atomic_json(case/'terminal-probe.json',result)
                    await asyncio.sleep(.25)
            result['terminal']=observed;result['human_outcome']=human_outcome(observed,human)
            with owned_memory(record,context,terminal=observed) as (read,u,campaign):
                root=observed['root_identity'];widget=observed['result_identity']
                if u(root)!=0x2a5a540 or u(root+0x2e8)!=widget or u(widget)!=0x2a6e220:
                    raise RuntimeError('Terminal widget identity differs from independent inspection')
                raw_winner=u(widget+0x2bc);native_winner=raw_winner if raw_winner<21 else -1
                if (bool(read(widget+0x2c0,1)[0]),native_winner)!=(observed['screen_victory'],observed['winner_faction']):
                    raise RuntimeError('Terminal result differs from independent inspection')
                result['independent_campaign_boundary']={'current_faction':u(u(campaign+0x22c)+0xa0),'turn':u(campaign+0x24c)}
                if u(u(0x2738340))!=observed['viewer_faction']:raise RuntimeError('Native terminal recipient differs from independent inspection')
                if args.eliminate==human:
                    subject_faction=u(campaign+0x1bc+4*human)
                    if not u(subject_faction+0x17c) or u(subject_faction+0x118) or u(subject_faction+0x100):
                        raise RuntimeError('Original human elimination is not independently dead/empty')
                if observed.get('cause')=='declared-faction-victory':
                    message=u(root+0x2dc)
                    if message!=observed['message_identity'] or u(message)!=0x2a59780 or u(message+0x38)!=u(campaign+0x1bc+4*args.winner):
                        raise RuntimeError('Native declared-winner message differs from independent inspection')
                result['independent_result_matched']=True
            expected='defeat' if args.eliminate==human else 'victory' if args.winner==human else 'defeat'
            if result['human_outcome']!=expected or (args.winner is not None and observed['winner_faction']!=args.winner):
                raise RuntimeError('Native terminal fixture does not match its declared winner/outcome')
            result['blocked_mutation']=await client.request(context,'test_end_turn',require_ok=False)
            if result['blocked_mutation'].get('ok') or result['blocked_mutation'].get('invoked'):
                raise RuntimeError('Terminal screen did not stop further campaign orders')
            result['terminal_freeze']=freeze_terminal(record,observed)
            audit=case/'terminal-campaign-audit.json'
            process=await asyncio.create_subprocess_exec('/usr/bin/python3',str(ROOT/'battle-ai/tools/read_campaign.py'),
                '--session',str(binding),'--output',str(audit),'--details','--leader-traits','--controller-policies','--script',
                stdout=asyncio.subprocess.DEVNULL)
            if await process.wait()!=0:raise RuntimeError('Independent all-faction terminal campaign audit failed')
            result['terminal_campaign_audit']=str(audit)
            result['phase']='native-terminal-observer-qualified'
    except BaseException as error:result.update(phase='failed',error=type(error).__name__+': '+str(error))
    finally:
        if auto:auto.cancel();await asyncio.gather(auto,return_exceptions=True)
        atomic_json(case/'terminal-probe.json',result)
        result['cleanup_confirmed']=stop(expected_unit=record['unit'],expected_invocation=record['invocation'])['cleanup_confirmed']
        atomic_json(case/'terminal-probe.json',result)
        print(json.dumps({k:result.get(k) for k in ('phase','error','cleanup_confirmed','human_outcome')}),flush=True)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seed',type=Path,required=True);parser.add_argument('--dll',type=Path,required=True)
    target=parser.add_mutually_exclusive_group(required=True)
    target.add_argument('--winner',type=int,choices=range(20))
    target.add_argument('--eliminate',type=int,choices=range(20),help='Explicit stock faction-elimination fixture; no model or genuine save is involved')
    parser.add_argument('--npc-context',action='store_true',help='Qualify original-human terminal recognition during the first managed NPC turn')
    result=asyncio.run(run(parser.parse_args()))
    sys.exit(0 if result['phase']=='native-terminal-observer-qualified' and result['cleanup_confirmed'] else 1)
