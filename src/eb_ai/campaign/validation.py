"""Explicitly budgeted private player-turn validation; never a strategy agent."""
import asyncio
from eb_ai.storage.receipt import atomic_json
from eb_ai.campaign.terminal import CampaignTerminal,raise_if_terminal


async def end_human_turn(client,*,human,turn,expected_count,limit,receipt_path,timeout=45,interval=.25):
    record=client.record
    ceiling=100 # rounds per episode in every private campaign mode (2026-12-14)
    if record.get('scope')!='development' or record.get('campaign_factions') not in ('all-npc','all','native') or record.get('test_human_turns')!=limit or not 1<=expected_count<=limit<=ceiling:
        raise RuntimeError('Exact private native human-turn budget required')
    attempts=[];stable=0;invoked=False;last_ui=None
    try:
        async with asyncio.timeout(timeout):
            while True:
                if client.failure:raise client.failure
                state=client.campaign_state
                if state and state.get('test_human_ends')==expected_count:
                    return {'attempts':attempts,'actual_advance':state}
                if not invoked and state and state['faction']==human and state['turn']==turn:
                    last_ui=await client.request(state,'ui_state',require_ok=False)
                    raise_if_terminal(last_ui)
                    stable=stable+1 if last_ui.get('ok') and last_ui.get('end_turn_ready') and not last_ui.get('pending_test_report') else 0
                    if stable>=2:
                        reply=await client.request(state,'test_end_turn',require_ok=False);attempts.append(reply)
                        if reply.get('ok'):
                            if not reply.get('invoked') or reply.get('test_human_end_limit')!=limit:
                                raise RuntimeError('Native test End Season lacks the exact invocation/budget proof')
                            # The pinned stock event gate can open a report or
                            # family offer and explicitly NOT queue a turn.
                            # Only that native proof permits a new attempt.
                            invoked=not reply.get('end_turn_blocked',False)
                            stable=0
                            if len(attempts)>=16:raise RuntimeError('Native pending-event End Season attempt bound exhausted')
                        elif reply.get('invoked'):raise RuntimeError('Human End Season has an uncertain effect; no replay')
                        else:stable=0
                # An invocation is not advancement. In particular, never
                # resend a new End Season request while the first is pending.
                await asyncio.sleep(interval)
    except CampaignTerminal as terminal:
        atomic_json(receipt_path,{'phase':'terminal-observed','terminal':terminal.observation,
            'attempts':attempts,'invoked':invoked,'actual_advance_observed':False,'replay_allowed':False})
        raise
    except BaseException as error:
        atomic_json(receipt_path,{'phase':'failed','error':type(error).__name__+': '+str(error),
            'attempts':attempts,'invoked':invoked,'actual_advance_observed':False,'last_ui':last_ui,
            'last_state':client.campaign_state,'replay_allowed':False})
        raise
