#!/usr/bin/env python3
"""Qualify one model faction turn or one all-NPC season in a private copy."""
import argparse
import asyncio
import hashlib
import json
import os
import shutil
from pathlib import Path
import sys
import time

NATIVE_TURN_SECONDS=600


def slim_turn(turn,directory):
    """What the run receipt keeps of a turn: what a continuation needs (eb_ai/campaign_checkpoint.py
    checkpoint_memories: context, phase, the last note, the end-turn result, the remembered observation and
    owners) and where the full turn receipt is. The full turns made the receipt grow ~1.3 MB a round and its
    rewrite at each round boundary cost 0.63 s by round 14 (2026-12-15)."""
    context=turn.get('context') or {}
    decisions=turn.get('decisions') or []
    return {'context':context,'phase':turn.get('phase'),'seconds':turn.get('seconds'),'error':turn.get('error'),
        'decisions':[{'note':decisions[-1].get('note')}] if decisions else [],
        'outcomes':[o for o in turn.get('outcomes',[]) if o.get('kind')=='end_turn'],
        'memory_observation':turn.get('memory_observation'),'last_seen_owners':turn.get('last_seen_owners'),
        'turn_receipt':str(directory/'campaign-controller'/('faction-'+str(context.get('faction')))/
                           ('turn-'+str(context.get('turn'))+'-'+str(context.get('serial')))/'turn.json')}


def game_crash(path,tail=8<<20):
    """The last Wine unhandled-exception report in the game log, if any: summary, register and stack lines."""
    try:
        with open(path,'rb') as stream:
            stream.seek(0,2);size=stream.tell();stream.seek(max(0,size-tail));text=stream.read().decode('utf-8','replace')
    except OSError:return None
    # Wine's own report ("wine: Unhandled page fault ...", "Unhandled exception: ..."); not DXVK's
    # "Unhandled render state" warnings, which every run logs at startup (2026-12-15 false positive).
    # Wine's own services.exe can page-fault during prefix startup while the game runs normally
    # (2026-12-18 ds-none-long-v15d: services.exe fault at startup, game played a full round). Ignore
    # a report that names only a Wine system process; a game crash names the game/bridge or has no
    # process attribution. Search backwards for the latest non-system unhandled report.
    search_end=len(text)
    while True:
        at=max(text.rfind('wine: Unhandled ',0,search_end),text.rfind('Unhandled exception',0,search_end))
        if at<0:return None
        lines=[l for l in text[at:].splitlines() if 'setjmp' not in l and 'NtGetContextThread' not in l][:40]
        block='\n'.join(lines[:30])
        wine_system=('services.exe' in block or 'winedevice.exe' in block or 'plugplay.exe' in block) and \
                    'RomeTW-ALX' not in block and 'eb_battle_ai' not in block
        if not wine_system:return {'summary':lines[0].strip()[:300],'report':lines}
        if at<=0:return None
        search_end=at


async def run(args,record):
    from eb_ai.campaign.client import CampaignClient
    from eb_ai.campaign.controller import CampaignController
    from eb_ai.campaign.checkpoint import complete_save,saved_rounds,checkpoint_memories,request_checkpoint
    from eb_ai.campaign.bootstrap import load_campaign
    from eb_ai.campaign.validation import end_human_turn
    from eb_ai.storage.receipt import atomic_json
    from eb_ai.runtime.session import properties,stop,freeze_terminal
    from eb_ai.campaign.terminal import CampaignTerminal,human_outcome
    from eb_ai.transport.model_choice import CAMPAIGN_MODEL,CAMPAIGN_EFFORT
    directory=Path(record['run'])
    if (directory/'campaign-turn-qualification.json').exists():
        raise RuntimeError('This case already has a durable receipt; reconcile it rather than starting a duplicate controller')
    prior=None;completed_before=0;target_rounds=args.rounds;memory_source=args.prior_run
    if args.memory_from:
        if args.prior_run or not args.seed or not args.expected_start_audit:raise RuntimeError('New-milestone memory needs one seed and its exact source checkpoint audit')
        origin=json.loads((args.memory_from/'campaign-turn-qualification.json').read_text())
        committed=saved_rounds(origin)
        if not committed or not origin.get('cleanup_confirmed'):raise RuntimeError('Memory source has no completed checkpoint or known cleanup')
        last_index,last_round=committed[-1];checkpoint=last_round['checkpoint']
        expected_audit=args.memory_from/('campaign-round-'+str(last_index+1)+'-audit.json')
        if args.seed.resolve()!=Path(checkpoint['path']).resolve() or hashlib.sha256(args.seed.read_bytes()).hexdigest()!=checkpoint['sha256'] or args.expected_start_audit.resolve()!=expected_audit.resolve():
            raise RuntimeError('Memory source must match the exact retained seed and audit')
        memory_source=args.memory_from
    if args.prior_run:
        prior=json.loads((args.prior_run/'campaign-turn-qualification.json').read_text())
        if prior.get('cleanup_confirmed') is not True:raise RuntimeError('Checkpoint continuation requires known prior-game cleanup')
        committed=saved_rounds(prior)
        if not committed or not args.seed:raise RuntimeError('Resume needs a completed round checkpoint and its source run')
        checkpoint=committed[-1][1]['checkpoint']
        if args.seed.resolve()!=Path(checkpoint['path']).resolve() or hashlib.sha256(args.seed.read_bytes()).hexdigest()!=checkpoint['sha256']:
            raise RuntimeError('Resume seed does not match the retained completed round')
        # Every round up to the last saved checkpoint is complete, even one whose own save was skipped.
        completed_before=prior.get('prior_completed_rounds',0)+committed[-1][0]+1;target_rounds=prior.get('target_rounds',3)
        if type(target_rounds) is not int or not 1<=target_rounds<=100 or completed_before+args.rounds!=target_rounds:
            raise RuntimeError('Continuation must finish the exact retained bounded round budget')
    if args.seed:
        data=args.seed.read_bytes();destination=directory/'mutable/EB/saves'/args.start_save
        if Path(args.start_save).name!=args.start_save or not args.start_save.lower().endswith('.sav'):
            raise RuntimeError('One private save basename required')
        with destination.open('xb') as output:output.write(data);output.flush();os.fsync(output.fileno())
    from eb_ai.transport.model_choice import SCHEDULE_ENABLED,campaign_override
    override=campaign_override()
    result={'phase':'starting','model':override[0] if override else 'usage-scheduled' if SCHEDULE_ENABLED else CAMPAIGN_MODEL,'effort':override[1] if override else 'opus xhigh >20% / sonnet medium >10% / haiku low' if SCHEDULE_ENABLED else CAMPAIGN_EFFORT,'turns':[],'rounds':[], 'test_player_ends':[],
            'milestone':args.milestone,
            'genuine_saves_written':False,'battle_policy':'ordinary native autoresolve',
            'excluded_model_factions':['original human','Eleutheroi'],'target_rounds':target_rounds,'episode_rounds':args.rounds}
    if prior:result.update(prior_run=str(args.prior_run),prior_completed_rounds=completed_before)
    if args.memory_from:result['memory_from']=str(args.memory_from)
    began=time.monotonic();all_npc=record.get('campaign_factions') in ('all-npc','all');auto_task=None;human=None;controller=None;client=None
    model_human=record.get('campaign_factions')=='all'
    result.update(unit=record['unit'],invocation=record['invocation'],boot=record['boot'],
                  created_at=time.time(),deadline_at=time.time()+args.seconds,
                  replay_pending_after_reboot=False)
    atomic_json(directory/'campaign-turn-qualification.json',result)
    async def refresh_dashboard():
        script=Path(record['project_root'])/'scripts/campaign_dashboard.py'
        if not script.is_file():return
        process=None
        try:
            process=await asyncio.create_subprocess_exec('/usr/bin/python3',str(script),'--refresh',stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.PIPE)
            # In the background; never blocks a turn (2026-12-16: a refresh over 247 runs took 12 s and was killed at 10).
            _,error=await asyncio.wait_for(process.communicate(),60)
            if process.returncode:atomic_json(directory/'dashboard-refresh-error.json',{'error':error.decode(errors='replace')[-2000:]})
        except BaseException as error:
            if process and process.returncode is None:process.kill();await process.wait()
            if isinstance(error,asyncio.CancelledError):raise
            atomic_json(directory/'dashboard-refresh-error.json',{'error':type(error).__name__+': '+str(error)})
    dashboard_task=None
    def refresh_in_background():
        # The dashboard is for people watching; it never holds the game (a refresh is ~4 s of CPU).
        nonlocal dashboard_task
        if dashboard_task is None or dashboard_task.done():dashboard_task=asyncio.create_task(refresh_dashboard())
    try:
        await refresh_dashboard()
        async with asyncio.timeout(args.seconds),CampaignClient(record,directory/'campaign-transport') as client:
            print('Private campaign model controller listening',flush=True)
            if record.get('autoresolve_all') or record.get('reject_player_family'):
                auto_task=asyncio.create_task(client.autoresolve_unmanaged_battles())
                def auto_done(task):
                    if not task.cancelled() and task.exception():client.fail(task.exception())
                auto_task.add_done_callback(auto_done)
            async def audit(name,*,require_script_active=True):
                path=directory/name
                process=await asyncio.create_subprocess_exec('/usr/bin/python3',str(Path(__file__).with_name('read_campaign.py')),
                    '--session',str(args.session),'--output',str(path),'--details','--leader-traits','--controller-policies',
                    *(['--script'] if record.get('automatic_ebscript') else []),stdout=asyncio.subprocess.PIPE)
                output,_=await process.communicate()
                if process.returncode!=0:raise RuntimeError('Read-only campaign audit failed: '+str(path))
                value=json.loads(path.read_text());snapshot=value['snapshot']
                snapshot['controller_policies']=value['controller_policies']
                if record.get('automatic_ebscript'):
                    script=value['background_script']
                    if require_script_active and (script['phase']!='active' or script['scheduler_entries']!=1 or script.get('native_initializer_active')):
                        raise RuntimeError('EBscript is not uniquely active after native initialization at the campaign checkpoint')
                    snapshot['background_script']=script
                return snapshot
            async def play_human(ready):
                # All-faction run: the model plays the original human's turn
                # like any other faction; its own end turn spends the budget.
                context=next((e for e in reversed(client.events) if e['type']=='campaign_faction_start' and e['serial']==ready['serial']),None)
                if context is None:
                    # A loaded checkpoint starts inside the human's turn, with no faction-start event.
                    snapshot=json.loads((directory/'campaign-start.json').read_text())['snapshot']
                    context={'type':'campaign_faction_start','serial':ready['serial'],'faction':human,'turn':ready['turn'],'player_controlled':True,
                        'name':next(f['name'] for f in snapshot['factions'] if f['id']==human)}
                context={**context,**ready}
                print('Model faction',context['faction'],context.get('name'),'(original human) turn',ready['turn'],flush=True)
                turn=await controller.run_turn(context)
                result.setdefault('human_turns',[]).append(slim_turn(turn,directory))
                result['test_player_ends'].append({'model_human_turn':ready['turn'],'phase':turn.get('phase')})
                atomic_json(directory/'campaign-turn-qualification.json',result)
            async def test_end_human(turn):
                advance=await end_human_turn(client,human=human,turn=turn,expected_count=len(result['test_player_ends'])+1,
                    limit=args.rounds,receipt_path=directory/'blocked-player-end.json')
                result['test_player_ends'].append(advance)
                atomic_json(directory/'campaign-turn-qualification.json',result)
            async def save_checkpoint(round_number,ready):
                turn=ready['turn']
                saves=directory/'mutable/EB/saves'
                before={p.name:(p.stat().st_size,p.stat().st_mtime_ns) for p in saves.iterdir() if p.is_file()}
                async with asyncio.timeout(130):
                    reply=await request_checkpoint(client,ready,timeout=100 if model_human else 35,settle=(lambda:controller.settle_encounter(ready)) if model_human else None)
                    # The native result (5) comes after the write; the file is then only checked to be
                    # the one new, unchanging quicksave (2026-12-14: 0.25 s polls before the result cost ~1 s).
                    completion=await complete_save(client,ready,reply,settle=(lambda:controller.settle_encounter(ready)) if model_human else None)
                    previous=None;stable=0
                    while True:
                        candidates=[p for p in saves.iterdir() if p.is_file() and p.name.casefold()=='quicksave.sav' and
                                    (p.stat().st_size,p.stat().st_mtime_ns)!=before.get(p.name)]
                        if len(candidates)==1 and candidates[0].stat().st_size>1024:
                            source=candidates[0];signature=(source.stat().st_size,source.stat().st_mtime_ns)
                            stable=stable+1 if signature==previous else 0;previous=signature
                            if stable>=2:break
                        await asyncio.sleep(.02) # the native result already confirmed the write; this is the file check
                    data=source.read_bytes();destination=directory/'checkpoints'/('AI_baseline_round_'+str(round_number)+'.sav')
                    destination.parent.mkdir(exist_ok=True)
                    with destination.open('xb') as output:output.write(data);output.flush();os.fsync(output.fileno())
                    checkpoint={'path':str(destination),'sha256':hashlib.sha256(data).hexdigest(),'bytes':len(data),
                        'human_faction':human,'turn':turn,'native_reply':reply,'native_completion':completion,'genuine_saves_written':False}
                    atomic_json(destination.with_suffix('.json'),checkpoint)
                    return checkpoint
            if args.start_save:
                await load_campaign(client,args.session,args.start_save,Path(__file__).with_name('start_campaign.py'))
                loaded=json.loads((directory/'campaign-start.json').read_text())['snapshot']
                result['phase']='running'
                human=loaded['current_faction'];result['starting_snapshot']=loaded
                result['initial_audit']=await audit('campaign-initial-audit.json')
                if prior or args.expected_start_audit:
                    if prior and args.expected_start_audit:raise RuntimeError('One exact reload reference required')
                    if prior:previous=saved_rounds(prior)[-1][1]['audit']
                    else:
                        previous=json.loads(args.expected_start_audit.read_text());previous=previous.get('snapshot',previous)
                    actual=result['initial_audit']
                    if previous.get('snapshot_schema',1)!=actual.get('snapshot_schema',1):raise RuntimeError('Checkpoint audit schema differs; no silent partial parity claim')
                    differences=[]
                    if (previous['turn'],previous['current_faction'])!=(actual['turn'],actual['current_faction']):differences.append('human/turn')
                    for before in previous['factions']:
                        after=next(f for f in actual['factions'] if f['id']==before['id'])
                        for key in ('money','armies','settlements','units','campaign_soldiers','cities'):
                            if before.get(key)!=after.get(key):differences.append({'faction':before['id'],'field':key,'before':before.get(key),'after':after.get(key)})
                    from eb_ai.campaign.policies import same_policy_observation,npc_tax_reset_on_load
                    reset=[]
                    if 'controller_policies' in previous:
                        if not same_policy_observation(previous['controller_policies'],actual['controller_policies'],human):
                            differences.append({'field':'controller_policies','reason':'native controller/city policies differ from the saved checkpoint audit'})
                        reset=npc_tax_reset_on_load(previous['controller_policies'],actual['controller_policies'],human)
                    result['checkpoint_reload']={'exact_observed_state_match':not differences,'differences':differences,'npc_tax_reset_on_load':reset}
                    atomic_json(directory/'campaign-turn-qualification.json',result)
                    if differences:raise RuntimeError('Checkpoint reload changed audited campaign state')
                atomic_json(directory/'campaign-turn-qualification.json',result)
                await refresh_dashboard()
                expected={f['id'] for f in loaded['factions'] if f['id'] not in (human,20) and (f['armies'] or f['settlements'])}
                if record.get('test_human_turns') and model_human:
                    if not client.model_controller_hold_supported:
                        raise RuntimeError('Exclusive native model-controller ownership is unavailable; no player turn may be ended')
                    state=client.campaign_state
                    taken=await client.request(state,'take_human_turn',require_ok=False)
                    if not taken.get('ok'):raise RuntimeError('Original human turn was not handed to the model: '+str(taken.get('reason')))
                    pending_human_start={'type':'campaign_turn_ready','serial':state['serial'],'faction':human,'turn':state['turn'],
                        'player_controlled':True,'human_turn':True,'managed':True}
                elif record.get('test_human_turns'):
                    if all_npc and not client.model_controller_hold_supported:
                        raise RuntimeError('Exclusive native model-controller ownership is unavailable; no player turn may be ended')
                    await test_end_human(loaded['turn'])
                else:
                    raise RuntimeError('A native player-turn budget (--test-human-turns) is required; the clicked End Season was removed')
            else:
                raise RuntimeError('Qualification requires one explicit private seed; no automatic player input')
            controller=CampaignController(client,directory/'campaign-controller',turn_seconds=args.turn_seconds,factions=loaded['factions'])
            # The controller's records go into campaign-controller/controller.sqlite (eb_ai/session_store.py).
            from eb_ai.storage.session_store import register
            controller.documents=register(directory/'campaign-controller');result['controller_store']=str(controller.documents.base/'controller.sqlite')
            controller.plan_ahead=args.plan_ahead;result['plan_ahead']=args.plan_ahead
            controller.verify_native_options=args.verify_native_options;result['verify_native_options']=args.verify_native_options
            controller.fast_joins=args.fast_joins;result['fast_joins']=args.fast_joins
            controller.unselected_orders=args.unselected_orders;result['unselected_orders']=args.unselected_orders
            controller.speculative_catalog=args.speculative_catalog;result['speculative_catalog']=args.speculative_catalog
            controller.batch_static_orders=args.batch_static_orders;result['batch_static_orders']=args.batch_static_orders
            controller.defer_turn_write=True
            if args.replay_plan:controller.replay_plan=json.loads(args.replay_plan.read_text());result['replay_plan']=controller.replay_plan
            controller.probe_siege_scroll=args.probe_siege_scroll
            controller.probe_queue_siege=args.probe_queue_siege
            if memory_source:
                history=json.loads((memory_source/'campaign-turn-qualification.json').read_text())
                for faction,value in checkpoint_memories(history,loaded['turn']).items():
                    destination=directory/'campaign-controller'/('faction-'+str(faction))/'memory.json'
                    atomic_json(destination,{**value,'source_checkpoint':str(args.seed)})
                    controller.diplomatic_records.extend(value.get('diplomatic_history',[]))
            result['diplomatic_records']=controller.diplomatic_records
            first_turn=loaded['turn'];completed=set()
            if model_human:await play_human(pending_human_start)
            waiting_since=None
            while True:
                if client.failure:raise client.failure
                try:ready=await asyncio.wait_for(client.ready.get(),.5)
                except TimeoutError:
                    # Continuous time spent waiting for the next turn, not
                    # counting the model's own turns handled below.
                    if waiting_since is None:waiting_since=time.monotonic()
                    state=client.campaign_state
                    if state and not state.get('managed') and time.monotonic()-waiting_since>NATIVE_TURN_SECONDS:
                        # Native turns take seconds; one this long waits on
                        # something nobody answers. Fail, never hold the episode.
                        encounter=await client.request(state,'encounter',require_ok=False)
                        atomic_json(directory/'native-turn-stall.json',{'state':state,'encounter':encounter,
                            'seconds':time.monotonic()-waiting_since,'unit':record['unit'],'invocation':record['invocation']})
                        raise RuntimeError('Native turn of faction '+str(state['faction'])+' made no progress in '+str(NATIVE_TURN_SECONDS)+' s')
                    # End Season ACK is not advancement. A queued army order
                    # can open its encounter after the planning task returns.
                    # Its existing owner keeps resolving that exact pending
                    # turn, without reissuing End Season or planning again.
                    state=client.campaign_state
                    if all_npc and state and state.get('managed') and state['faction'] in completed and client.context and client.context.get('serial')==state['serial']:
                        encounter=await client.request(state,'encounter',require_ok=False)
                        if encounter.get('ok') and (encounter.get('choices') or encounter.get('pending') or encounter.get('test_notification')):
                            await controller.settle_encounter(state,allow_turn_advance=True)
                    # Eleutheroi retains stock campaign AI. Resolve a player-
                    # involving encounter in that phase only; never plan for it.
                    context=client.context
                    if all_npc and not record.get('autoresolve_all') and context and context['faction']==20:
                        encounter=await client.request(context,'encounter',require_ok=False)
                        if encounter.get('ok') and 'prebattle_auto_resolve_button' in encounter['choices']:
                            await client.request(context,'autoresolve')
                    continue
                waiting_since=None
                if ready.get('human_turn') and ready['turn']>first_turn:
                    if not ready.get('player_controlled'):raise RuntimeError('Original human was not restored')
                    await controller.flush_writes()
                    result['human_return']=ready
                    # The read-only audit (process memory) and the native checkpoint save observe the same
                    # unchanged boundary: they run together. A save is recorded only after the checks pass.
                    from eb_ai.campaign.checkpoint import CheckpointBlocked
                    save_task=asyncio.create_task(save_checkpoint(completed_before+len(result['rounds'])+1,ready)) if record.get('test_human_turns') else None
                    # The threat recheck and peeks for plans the native Eleutheroi turn made stale go out with the
                    # save and the audit (read-only), not after them at Arche's turn start (2026-12-15: factions
                    # re-planned there waited 2-7 s in 20 s rounds).
                    early_recheck=asyncio.create_task(controller.boundary_recheck(ready)) if model_human else None
                    try:
                        final=await audit('campaign-round-'+str(len(result['rounds'])+1)+'-audit.json')
                        # Host load next to each round: timings from a busy machine are not comparable (2026-12-15:
                        # requests ran 3x slower for hours while other jobs held the CPUs at load ~25).
                        atomic_json(directory/('campaign-round-'+str(len(result['rounds'])+1)+'-host.json'),{'loadavg':list(os.getloadavg()),'cpus':os.cpu_count()})
                        from eb_ai.campaign.policies import require_model_ownership
                        require_model_ownership(final['controller_policies'],human,completed)
                        if final['current_faction']!=human or [f['id'] for f in final['factions'] if f['player_controlled']]!=[human]:
                            raise RuntimeError('Native player ownership differs from human-return event')
                        alive={f['id'] for f in final['factions'] if f['id'] not in (human,20) and (f['armies'] or f['settlements'])}
                        if all_npc and (completed-expected or ((expected-completed)&alive)):
                            raise RuntimeError('Full season omitted/repeated live factions: '+str({'expected':sorted(expected),'completed':sorted(completed),'alive':sorted(alive)}))
                        if not all_npc and completed!={record['hotseat_probe']}:raise RuntimeError('One-faction proof did not complete exactly its selected NPC')
                    except BaseException:
                        if save_task:await asyncio.gather(save_task,return_exceptions=True)
                        if early_recheck:early_recheck.cancel();await asyncio.gather(early_recheck,return_exceptions=True)
                        raise
                    from eb_ai.campaign.policies import tax_policy_summary
                    result['rounds'].append({'starting_turn':first_turn,'human_return':ready,'completed_factions':sorted(completed),
                        'eliminated_before_their_turn':sorted(expected-completed) if all_npc else [],'audit':final,
                        'tax_policy':tax_policy_summary(final['controller_policies'],human)})
                    if save_task:
                        try:result['rounds'][-1]['checkpoint']=await save_task
                        except CheckpointBlocked as blocked:
                            # No save was invoked; a later resume replays from the previous checkpoint.
                            result['rounds'][-1]['checkpoint_skipped']={'reason':'mandatory report pending and not openable','report':blocked.args[0]}
                    result['final_snapshot']=final
                    atomic_json(directory/'campaign-turn-qualification.json',result)
                    refresh_in_background()
                    if early_recheck is not None:
                        try:result['rounds'][-1]['boundary_recheck']=await early_recheck
                        except Exception as error:result['rounds'][-1]['boundary_recheck_error']=type(error).__name__+': '+str(error)
                    if len(result['rounds'])==args.rounds:break
                    first_turn=ready['turn'];completed=set();expected=alive
                    if model_human:await play_human(ready)
                    else:await test_end_human(first_turn)
                    continue
                if not ready.get('managed'):continue
                faction=ready['faction']
                if faction in (human,20):raise RuntimeError('Excluded faction was offered to the model')
                if faction in completed:raise RuntimeError('Duplicate faction turn in one season')
                context=next(e for e in reversed(client.events) if e['type']=='campaign_faction_start' and e['serial']==ready['serial'])
                context={**context,**ready}
                print('Model faction',faction,context.get('name'),'turn',ready['turn'],flush=True)
                turn=await controller.run_turn(context)
                result['turns'].append(slim_turn(turn,directory));completed.add(faction)
                result['diplomatic_records']=controller.diplomatic_records
                # The run receipt (10+ MB by round 10, 0.45 s to rewrite) is written at round boundaries and at the
                # end; each turn's own receipt is its turn.json, and a continuation starts from a round checkpoint.
                if not all_npc and faction!=record['hotseat_probe']:raise RuntimeError('Wrong one-faction handoff')
            result.update(phase='passed-scoped',scope=str(args.rounds)+' complete all-NPC rounds' if all_npc else 'One complete model-directed NPC turn',
                          completed_factions=sorted(completed),automatic_player_turns_disabled_after_test=True)
    except CampaignTerminal as terminal:
        result.update(phase='terminal-observed',terminal=terminal.observation,
            human_outcome=human_outcome(terminal.observation,human) if human is not None else 'unclassified',automatic_player_turns_disabled_after_test=True)
        try:
            result['terminal_freeze']=freeze_terminal(record,terminal.observation)
            result['terminal_audit']=await audit('campaign-terminal-audit.json',require_script_active=False)
            result['terminal_audit_scope']='Actual terminal boundary, possibly a partial season; no completed-round/checkpoint claim'
        except Exception as error:
            result['terminal_audit_error']=type(error).__name__+': '+str(error)
    except BaseException as error:
        result.update(phase='failed',error=type(error).__name__+': '+str(error))
        evidence=getattr(error,'evidence',None) or getattr(getattr(error,'__cause__',None),'evidence',None)
        if evidence is not None:result['unexplained_stop']={'what':getattr(error,'what',None) or getattr(error.__cause__,'what',None),'evidence':evidence}
        # A dead game shows up only as a silent bridge (a request timeout). Name the crash when Wine
        # logged one (2026-12-15, cheap-long-20r-v1: "TimeoutError" was a page fault in game code).
        # The GPU was lent through the GPU lease coordinator: the private game was stopped on purpose (eb_ai/runtime/resource_lease.py). Say so
        # first and plainly; the bridge timeout or disconnect that follows is only its consequence.
        from eb_ai.runtime.resource_lease import yield_record
        yielded=yield_record(record['run'])
        if yielded:
            result.update(phase='yielded-gpu',gpu_yield=yielded,error='GPU yielded: '+yielded['detail']+' (driver saw: '+result['error'][:200]+')')
            print('GPU YIELDED:',yielded['detail'],flush=True)
        crash=None if yielded else game_crash(Path(record['run'])/'game.log')
        if crash:
            result['game_crash']=crash;result['error']+=' (game crashed: '+crash['summary']+')'
            print('Game crashed:',crash['summary'],flush=True)
        raise
    finally:
        if auto_task:
            auto_task.cancel();await asyncio.gather(auto_task,return_exceptions=True)
        if controller is not None:
            await controller.flush_writes()
            await controller.close_ahead()
        # Idempotent exact-owner cleanup also settles an external soft stop;
        # an intermediate "deactivating" observation is not the final proof.
        result['cleanup_confirmed']=stop(expected_unit=record['unit'],expected_invocation=record['invocation'])['cleanup_confirmed']
        result['seconds']=time.monotonic()-began
        # The bridge's engine guards seen at the last faction start (null AI record writes skipped: known cause,
        # docs/campaign-harness-issues.md; capture guard: ends the run when it fires).
        if client is not None and getattr(client,'guards',None) is not None:result['engine_guards']=client.guards
        if controller is not None and controller.peek_refused:result['plan_ahead_refused']=controller.peek_refused
        if controller is not None and controller.close_errors:result['model_close_errors']=controller.close_errors
        atomic_json(directory/'campaign-turn-qualification.json',result)
        if dashboard_task:await asyncio.gather(dashboard_task,return_exceptions=True)
        await refresh_dashboard()
        print(json.dumps({k:result.get(k) for k in ('phase','error','completed_factions','cleanup_confirmed','seconds')}),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--session',type=Path,required=True)
    parser.add_argument('--seconds',type=int,required=True)
    parser.add_argument('--turn-seconds',type=int,required=True)
    parser.add_argument('--start-save',required=True)
    parser.add_argument('--rounds',type=int,choices=range(1,101),default=1)
    parser.add_argument('--milestone',default='functional-validation',help='Durable name of this bounded validation scope')
    parser.add_argument('--seed',type=Path,help='Inject one independently preserved private checkpoint; never touches genuine saves')
    parser.add_argument('--prior-run',type=Path,help='Continue the exact retained bounded budget from its last saved checkpoint')
    parser.add_argument('--memory-from',type=Path,help='Start a new bounded milestone from its exact retained checkpoint/audit while carrying same-faction notes and cash history')
    parser.add_argument('--expected-start-audit',type=Path,help='Require exact observed reload parity with the fresh fixture audit before ending any player turn')
    parser.add_argument('--model',help="This run's campaign model as model:effort (comparisons); default: model_choice.py")
    parser.add_argument('--probe-queue-siege',action='store_true',help='Live test: queue one ladder at the first three siege scrolls')
    parser.add_argument('--probe-siege-scroll',action='store_true',help='Read-only layout probe of each siege scroll (siege-equipment work)')
    parser.add_argument('--replay-plan',type=Path,help='Diagnostic: JSON {faction, turn, actions:[descriptions]} replayed instead of that turn\'s first model call')
    parser.add_argument('--unselected-orders',action='store_true',help='Moves, attacks, sieges and garrisons without selecting the character first')
    parser.add_argument('--batch-static-orders',action='store_true',help='Send consecutive native paid and tax orders in one dispatch; the bridge checks each in order')
    parser.add_argument('--speculative-catalog',action='store_true',help='Send the catalog reads with the turn-start waits; used only if those waits handled nothing')
    parser.add_argument('--fast-joins',action='store_true',help='Joins without selection at full animation speed; an exchange panel is closed and the turn replans')
    parser.add_argument('--verify-native-options',action='store_true',help='Also read the settlement panels and log differences from the native option lists')
    parser.add_argument('--plan-ahead',action='store_true',default=True,help='Plan each faction\'s next turn in the background at the end of its turn (eb_ai/campaign_ahead.py); the default since 2026-12-14')
    parser.add_argument('--no-plan-ahead',dest='plan_ahead',action='store_false',help='Ask every faction fresh at its turn (comparisons)')
    args=parser.parse_args();args.session=args.session.absolute()
    if args.model:os.environ['EB_AI_CAMPAIGN_MODEL']=args.model
    if not 120<=args.seconds<=6900 or not 30<=args.turn_seconds<=900:parser.error('Finite case and per-turn bounds required')
    record=json.loads(args.session.read_text())
    sys.path.insert(0,str(Path(record['harness_source'])/'src') if (Path(record['harness_source'])/'src'/'eb_ai').is_dir() else record['harness_source'])
    async def _run_guarded():
        # systemctl stop (SIGTERM) runs the same cleanup as any other end: cancel the main task so
        # run()'s except/finally writes the receipt and stops the game, even if the signal arrives
        # during synchronous work inside a task (pydantic schema generation): raising KeyboardInterrupt
        # directly can land inside another task and skip the cleanup block.
        import signal
        loop=asyncio.get_running_loop();task=asyncio.current_task()
        for sig in (signal.SIGTERM,signal.SIGINT):
            try:loop.add_signal_handler(sig,task.cancel)
            except (NotImplementedError,RuntimeError):pass
        try:return await run(args,record)
        except asyncio.CancelledError:return None
    try:
        if args.seconds>record['seconds']-30:raise RuntimeError('Driver bound must leave at least30seconds before the game hard stop')
        if record.get('scope')!='development' or record.get('roster_mode')!='sp' or not(record.get('campaign_factions') in ('all-npc','all') or record.get('hotseat_probe') is not None):
            raise RuntimeError('One explicitly configured private campaign is required')
        if args.rounds>1 and (record.get('campaign_factions') not in ('all-npc','all') or record.get('test_human_turns')!=args.rounds or not record.get('autoresolve_all')):
            raise RuntimeError('Multiple rounds require the exact private human-turn budget and all-battle autoresolve')
        if record.get('test_human_turns') and record['test_human_turns']!=args.rounds:
            raise RuntimeError('The requested rounds must match the native test budget before any player input')
        asyncio.run(_run_guarded())
    except BaseException as error:
        # A source/seed/argument preflight can fail before run() enters its
        # normal cleanup block. Never leave that already-started private game
        # alive until its hard deadline because setup itself was invalid.
        from eb_ai.runtime.session import properties,stop
        from eb_ai.storage.receipt import atomic_json
        state=properties(record['unit'])
        if record.get('scope')=='development' and state.get('ActiveState')=='active' and state.get('InvocationID')==record['invocation']:
            cleanup=stop(expected_unit=record['unit'],expected_invocation=record['invocation'])['cleanup_confirmed']
        else:cleanup=state.get('MainPID')=='0' and not state.get('ControlGroup')
        if record.get('scope')=='development' and not (Path(record['run'])/'campaign-turn-qualification.json').exists():
            atomic_json(Path(record['run'])/'driver-preflight-failure.json',{'phase':'failed','error':type(error).__name__+': '+str(error),'cleanup_confirmed':cleanup})
        raise
