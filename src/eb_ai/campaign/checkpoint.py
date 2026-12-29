"""Finish only the exact native save owned by a private checkpoint request."""
import asyncio
from eb_ai.campaign.terminal import raise_if_terminal


def saved_rounds(receipt):
    return [(i,r) for i,r in enumerate(receipt.get('rounds',[])) if r.get('checkpoint')]


class CheckpointBlocked(Exception):
    """A mandatory report stayed pending and unopenable; no save was invoked."""


def checkpoint_memories(receipt,turn):
    """Reconstruct only completed notes before this checkpoint, never a tail."""
    result={}
    # In all-faction mode the model's turns for the original human are kept in human_turns.
    for value in [*receipt.get('turns',[]),*receipt.get('human_turns',[])]:
        context=value.get('context',{});faction=context.get('faction');completed_turn=context.get('turn')
        if value.get('phase')!='orders-completed' or completed_turn is None or completed_turn>=turn or not value.get('decisions'):continue
        endings=[o['result'] for o in value.get('outcomes',[]) if o.get('kind')=='end_turn' and o['result'].get('ok') and o['result'].get('invoked')]
        if not endings:continue
        if faction not in result or completed_turn>result[faction]['turn']:
            result[faction]={'turn':completed_turn,'note':value['decisions'][-1]['note'],'closing_balance':endings[-1].get('actor_balance_after')}
            if value.get('memory_observation'):result[faction].update(observation=value['memory_observation'],last_seen_owners=value.get('last_seen_owners',{}))
    seen=set()
    for record in receipt.get('diplomatic_records',[]):
        if record.get('native_state_verified') and record['turn']<turn and record['id'] not in seen:
            seen.add(record['id']);owner=record['owner']
            result.setdefault(owner,{}).setdefault('diplomatic_history',[]).append(record)
    for value in result.values():
        if 'diplomatic_history' in value:value['diplomatic_history']=value['diplomatic_history'][-24:]
    return result


async def request_checkpoint(client,ready,*,timeout=45,settle=None):
    """settle: when the model owns this turn, it opens and acknowledges a
    pending mandatory report exactly as in any other model turn. With settle,
    a report that stays pending and unopenable until the timeout raises
    CheckpointBlocked; no save has been invoked in that case."""
    seen={'unopenable':None,'invoked':False}
    try:
        async with asyncio.timeout(timeout):
            # The faction start (pushed at once) or the 1 s status push confirms the boundary. Waiting
            # for the push alone cost up to 1 s a round. (The 2026-12-14 failure blamed on starting
            # early was a notification hiding the save result: the file had been written 100 ms after
            # the request. complete_save now settles such notifications.)
            def at_boundary():
                for state in (getattr(client,'context',None),client.campaign_state):
                    if state and all(state.get(k)==ready[k] for k in ('faction','turn','serial')):return True
                return False
            while not at_boundary():
                if client.failure:raise client.failure
                await asyncio.sleep(.02)
            if not getattr(client,'mandatory_reports_supported',False):return await client.request(ready,'save_test_checkpoint')
            stable=0
            while True:
                if client.failure:raise client.failure
                ui=await client.request(ready,'ui_state')
                raise_if_terminal(ui)
                report=ui.get('pending_test_report')
                queued=ui.get('queued_notification')
                # A notification still queued would pop up over the save result: open and acknowledge it first.
                if not report and queued:report=queued
                if settle is not None and report and report.get('can_open'):
                    # The next ui_state read is itself a frame later (a fixed 0.1 s wall wait was ~20 frames
                    # once the frame sleep was shortened, 2026-12-15).
                    seen['unopenable']=None;await settle();stable=0;continue
                seen['unopenable']=report if report and not report.get('can_open') else None
                if settle is not None and seen['unopenable']:
                    # A family offer's scroll opens by itself a little later; the settler
                    # rejects it as soon as it is visible (no choice: returns at once, one read).
                    # Every poll: settling every 20th poll (2 s) was the whole family-offer wait
                    # at round boundaries (2026-12-15 probe, bridge peek-v15: the reject button
                    # was ready 0.1 s after the scroll opened, the reject came 1.8-2.2 s later).
                    seen['polls']=seen.get('polls',0)+1
                    await settle()
                stable=stable+1 if ui.get('end_turn_ready') and not report else 0
                if stable>=2:
                    seen['invoked']=True
                    reply=await client.request(ready,'save_test_checkpoint',require_ok=False)
                    if reply.get('ok'):return reply
                    if reply.get('invoked') or reply.get('reason') not in ('mandatory private report remains pending; checkpoint not invoked',
                                                                          'passive notification queued; checkpoint not invoked'):
                        raise RuntimeError('Private checkpoint refused: '+str(reply))
                    seen['invoked']=False;stable=0
                # Each read waits for a game frame; the former fixed 0.1 s per poll put >=0.2 s before every
                # checkpoint (two stable reads) once frames took ~5 ms (2026-12-15). Yield to the event loop.
                await asyncio.sleep(0)
    except TimeoutError:
        if settle is not None and seen['unopenable'] and not seen['invoked']:raise CheckpointBlocked(seen['unopenable']) from None
        raise


SAVE_SETTLE_POLLS=20 # polls (one frame apart) of a pending save result between two settles


async def complete_save(client,context,reply,*,timeout=45,settle=None):
    """settle: when the model owns this turn, notifications that pop up while the save result is
    pending are acknowledged as in any model turn. Notifications come in series 0.3-1.2 s apart;
    one that opened after the save hid the save result (2026-12-15, cheap-waits-10r-v1: 45 s timeout
    although the file was written 130 ms after the request)."""
    sequence=reply.get('save_sequence')
    if not reply.get('ok') or not reply.get('invoked') or type(sequence) is not int or sequence<1:
        raise RuntimeError('Native save invocation lacks an owned completion sequence')
    events=[];acknowledged=False;polls=0;status=None
    try:
      async with asyncio.timeout(timeout):
        while True:
            status=await client.request(context,'save_status')
            if not status.get('owned') or status.get('sequence')!=sequence:
                raise RuntimeError('Native save completion identity changed; no acknowledgment or replay')
            result=status.get('result')
            if result not in (-1,5):raise RuntimeError('Native save returned error/unknown result '+str(result)+'; notification remains untouched')
            if result==5 and status.get('acknowledge_ready') and not acknowledged:
                confirmation=await client.request(context,'acknowledge_test_save',sequence=sequence)
                if not confirmation.get('invoked'):raise RuntimeError('Successful-save confirmation was not invoked')
                events.append(confirmation);acknowledged=True
            elif result==5 and not status.get('pending'):
                return {'sequence':sequence,'native_result':5,'acknowledgments':events,'completed_status':status}
            elif result==-1 and settle is not None:
                polls+=1
                if polls%SAVE_SETTLE_POLLS==0:
                    handled=await settle()
                    if handled:events.append({'settled_during_save':handled})
            # Each status read waits for a game frame (a fixed 0.1 s per poll, 2026-12-15). Yield to the loop.
            await asyncio.sleep(0)
    except TimeoutError:
        # Evidence for the root cause: what was on screen while the result stayed pending.
        try:ui=await asyncio.wait_for(client.request(context,'ui_state',require_ok=False),5)
        except BaseException:ui=None
        roots=[(r.get('name') or r.get('kind'),r.get('priority'),r.get('event_type')) for r in (ui or {}).get('roots',[]) if (r.get('priority') or 0)>=5]
        raise RuntimeError('Native save result stayed pending: status='+str(status)+'; roots='+str(roots)+'; handled='+str(events)) from None
