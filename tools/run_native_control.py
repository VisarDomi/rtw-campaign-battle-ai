#!/usr/bin/env python3
"""Native-AI control run: the original human ends turns with no strategy while
every NPC keeps stock campaign AI. No faction takeover, no model. Each human
turn is audited (treasuries, leader traits, controller policies) so EB's
AI-only help can be measured against the model-controlled lineage."""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
import time


async def run(args,record):
    from eb_ai.campaign.client import CampaignClient
    from eb_ai.campaign.bootstrap import load_campaign
    from eb_ai.campaign.validation import end_human_turn
    from eb_ai.campaign.terminal import CampaignTerminal,human_outcome
    from eb_ai.storage.receipt import atomic_json
    from eb_ai.runtime.session import stop,freeze_terminal
    directory=Path(record['run'])
    receipt=directory/'native-control.json'
    if receipt.exists():raise RuntimeError('This case already has a durable receipt')
    data=args.seed.read_bytes();destination=directory/'mutable/EB/saves'/args.start_save
    if Path(args.start_save).name!=args.start_save or not args.start_save.lower().endswith('.sav'):raise RuntimeError('One private save basename required')
    with destination.open('xb') as output:output.write(data);output.flush();os.fsync(output.fileno())
    result={'phase':'starting','milestone':args.milestone,'seed':str(args.seed),'seed_sha256':hashlib.sha256(data).hexdigest(),
            'target_turns':args.turns,'npc_control':'stock native campaign AI (no takeover, no model)','human_strategy':'none; End Season only',
            'battle_policy':'ordinary native autoresolve','genuine_saves_written':False,'turns':[],'test_player_ends':[],
            'unit':record['unit'],'invocation':record['invocation'],'created_at':time.time(),'replay_pending_after_reboot':False}
    atomic_json(receipt,result)
    began=time.monotonic();auto_task=None;human=None
    try:
        async with asyncio.timeout(args.seconds),CampaignClient(record,directory/'campaign-transport') as client:
            auto_task=asyncio.create_task(client.autoresolve_unmanaged_battles())
            def auto_done(task):
                if not task.cancelled() and task.exception():client.fail(task.exception())
            auto_task.add_done_callback(auto_done)
            async def audit(name,*,require_script_active=True):
                path=directory/name;started=time.monotonic()
                process=await asyncio.create_subprocess_exec('/usr/bin/python3',str(Path(__file__).with_name('read_campaign.py')),
                    '--session',str(args.session),'--output',str(path),'--details','--leader-traits','--controller-policies',
                    *(['--script'] if record.get('automatic_ebscript') else []),stdout=asyncio.subprocess.DEVNULL)
                if await process.wait()!=0:raise RuntimeError('Read-only campaign audit failed: '+str(path))
                value=json.loads(path.read_text())
                if record.get('automatic_ebscript') and require_script_active:
                    script=value['background_script']
                    if script['phase']!='active' or script['scheduler_entries']!=1 or script.get('native_initializer_active'):
                        raise RuntimeError('EBscript is not uniquely active at the audited turn')
                return value,time.monotonic()-started
            async def diagnose(reason):
                state=client.campaign_state or {'faction':-1,'turn':-1,'serial':-1}
                detail={'reason':reason,'state':state}
                for action in ('ui_state','inspect_ui','encounter'):
                    try:detail[action]=await client.request(state,action,require_ok=False,timeout=10)
                    except BaseException as error:detail[action]=type(error).__name__+': '+str(error)
                # Developer diagnosis only (never sent to a model): the
                # private game's screen at the stall, as start_campaign.py does.
                shot=directory/'native-control-stall.png'
                capture=await asyncio.create_subprocess_exec('/usr/bin/python3','-c',
                    'import sys;from PIL import ImageGrab;ImageGrab.grab(xdisplay=":0").save(sys.argv[1])',str(shot))
                detail['screenshot']=str(shot) if await capture.wait()==0 else None
                atomic_json(directory/'native-control-stall.json',detail)
            await load_campaign(client,args.session,args.start_save,Path(__file__).with_name('start_campaign.py'))
            loaded=json.loads((directory/'campaign-start.json').read_text())['snapshot']
            human=loaded['current_faction'];result.update(phase='running',human=human,start_turn=loaded['turn'])
            value,seconds=await audit('native-turn-'+str(loaded['turn'])+'-audit.json')
            result['turns'].append({'turn':loaded['turn'],'audit':'native-turn-'+str(loaded['turn'])+'-audit.json','audit_seconds':seconds})
            atomic_json(receipt,result)
            turn=loaded['turn']
            for index in range(1,args.turns+1):
                ended=time.monotonic()
                advance=await end_human_turn(client,human=human,turn=turn,expected_count=index,limit=args.turns,
                    receipt_path=directory/'blocked-player-end.json')
                result['test_player_ends'].append({'turn':turn,'attempts':len(advance['attempts'])})
                # Explicit deadline: a nested asyncio.timeout around the 2 s
                # polls below can be absorbed by their TimeoutError handler.
                deadline=time.monotonic()+args.round_seconds
                try:
                    if True:
                        quiet_since=time.monotonic();last_serial=None
                        while True:
                            if client.failure:raise client.failure
                            if time.monotonic()>deadline:raise TimeoutError
                            try:ready=await asyncio.wait_for(client.ready.get(),2)
                            except TimeoutError:
                                # Stock AI proposals to the player open a
                                # negotiation that waits for the human. After a
                                # quiet NPC phase, give the ordinary refusal.
                                state=client.campaign_state
                                if not state or state['faction'] in (human,20):continue
                                if state['serial']!=last_serial:last_serial=state['serial'];quiet_since=time.monotonic();continue
                                if time.monotonic()-quiet_since<6:continue
                                reply=await client.request(state,'decline_incoming_diplomacy',require_ok=False)
                                if reply.get('invoked'):
                                    result.setdefault('incoming_proposals',[]).append({'turn':state['turn'],'faction':state['faction'],'reason':reply.get('reason')})
                                    atomic_json(receipt,result);quiet_since=time.monotonic()-5
                                else:quiet_since=time.monotonic()-2
                                continue
                            if ready.get('human_turn') and ready['turn']>turn:break
                except TimeoutError:
                    await diagnose('NPC phase did not return to the human within '+str(args.round_seconds)+' s')
                    raise RuntimeError('Native NPC phase stalled; see native-control-stall.json')
                round_seconds=time.monotonic()-ended
                if not ready.get('player_controlled'):raise RuntimeError('Original human lost local control')
                turn=ready['turn'];name='native-turn-'+str(turn)+'-audit.json'
                value,seconds=await audit(name)
                snapshot=value['snapshot']
                if snapshot['current_faction']!=human or [f['id'] for f in snapshot['factions'] if f['player_controlled']]!=[human]:
                    raise RuntimeError('Native player ownership changed during the control run')
                result['turns'].append({'turn':turn,'audit':name,'npc_phase_seconds':round_seconds,'audit_seconds':seconds})
                atomic_json(receipt,result)
                print('turn',turn,'npc phase',round(round_seconds,1),'s audit',round(seconds,1),'s',flush=True)
            result.update(phase='passed-scoped',scope=str(args.turns)+' native-AI turns with an inactive human')
    except CampaignTerminal as terminal:
        result.update(phase='terminal-observed',terminal=terminal.observation,
            human_outcome=human_outcome(terminal.observation,human) if human is not None else 'unclassified')
        try:
            result['terminal_freeze']=freeze_terminal(record,terminal.observation)
            value,_=await audit('native-terminal-audit.json',require_script_active=False)
            result['terminal_audit']='native-terminal-audit.json'
        except Exception as error:
            result['terminal_audit_error']=type(error).__name__+': '+str(error)
    except BaseException as error:
        result.update(phase='failed',error=type(error).__name__+': '+str(error))
        raise
    finally:
        if auto_task:
            auto_task.cancel();await asyncio.gather(auto_task,return_exceptions=True)
        result['cleanup_confirmed']=stop(expected_unit=record['unit'],expected_invocation=record['invocation'])['cleanup_confirmed']
        result['seconds']=time.monotonic()-began
        atomic_json(receipt,result)
        print(json.dumps({k:result.get(k) for k in ('phase','error','human_outcome','cleanup_confirmed','seconds')}),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--session',type=Path,required=True)
    parser.add_argument('--seconds',type=int,required=True)
    parser.add_argument('--seed',type=Path,required=True)
    parser.add_argument('--start-save',default='AI_native_control.sav')
    parser.add_argument('--turns',type=int,required=True)
    parser.add_argument('--round-seconds',type=int,default=120,help='Bound for one NPC phase before the run stops with a diagnosis')
    parser.add_argument('--milestone',default='native-control')
    args=parser.parse_args();args.session=args.session.absolute()
    if not 120<=args.seconds<=6900 or not 1<=args.turns<=100 or not 60<=args.round_seconds<=900:parser.error('Finite bounds required')
    record=json.loads(args.session.read_text())
    sys.path.insert(0,str(Path(record['harness_source'])/'src') if (Path(record['harness_source'])/'src'/'eb_ai').is_dir() else record['harness_source'])
    try:
        if args.seconds>record['seconds']-30:raise RuntimeError('Driver bound must leave at least30seconds before the game hard stop')
        if record.get('scope')!='development' or record.get('roster_mode')!='sp' or record.get('campaign_factions')!='native' or \
           record.get('test_human_turns')!=args.turns or not record.get('autoresolve_all'):
            raise RuntimeError('One private native-control campaign with the exact turn budget and all-battle autoresolve is required')
        asyncio.run(run(args,record))
    except BaseException as error:
        from eb_ai.runtime.session import properties,stop
        from eb_ai.storage.receipt import atomic_json
        state=properties(record['unit'])
        if record.get('scope')=='development' and state.get('ActiveState')=='active' and state.get('InvocationID')==record['invocation']:
            cleanup=stop(expected_unit=record['unit'],expected_invocation=record['invocation'])['cleanup_confirmed']
        else:cleanup=state.get('MainPID')=='0' and not state.get('ControlGroup')
        if not (Path(record['run'])/'native-control.json').exists():
            atomic_json(Path(record['run'])/'driver-preflight-failure.json',{'phase':'failed','error':type(error).__name__+': '+str(error),'cleanup_confirmed':cleanup})
        raise
