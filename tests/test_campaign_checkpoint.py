import tempfile
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock,patch
from eb_ai.campaign.checkpoint import complete_save,saved_rounds,checkpoint_memories,request_checkpoint,CheckpointBlocked


class SaveCompletionTests(unittest.IsolatedAsyncioTestCase):
    async def test_mandatory_report_is_completed_before_checkpoint_and_native_race_refusal_is_not_a_save_replay(self):
        ready={'faction':0,'turn':16,'serial':42};checks=[];saves=[]
        client=SimpleNamespace(campaign_state=ready,failure=None,mandatory_reports_supported=True)
        async def request(context,action,**kwargs):
            if action=='ui_state':
                checks.append(action)
                return {'ok':True,'end_turn_ready':True,'pending_test_report':{'identity':10} if len(checks)<3 else None}
            saves.append(action);self.assertGreaterEqual(len(checks),4)
            if len(saves)==1:return {'ok':False,'invoked':False,'reason':'mandatory private report remains pending; checkpoint not invoked'}
            return {'ok':True,'invoked':True,'save_sequence':1}
        client.request=request
        with patch('eb_ai.campaign.checkpoint.asyncio.sleep',new=AsyncMock()):
            reply=await request_checkpoint(client,ready)
        self.assertEqual(reply['save_sequence'],1);self.assertEqual(len(saves),2)

    async def test_model_owned_turn_settles_a_report_that_would_never_clear(self):
        ready={'faction':0,'turn':1,'serial':21};state={'report':True};saves=[]
        async def settle():state['report']=False
        async def request(context,action,**kwargs):
            if action=='ui_state':return {'ok':True,'end_turn_ready':True,'pending_test_report':{'identity':7,'event_type':84,'can_open':True} if state['report'] else None}
            saves.append(action);return {'ok':True,'invoked':True,'save_sequence':1}
        client=SimpleNamespace(campaign_state=ready,failure=None,mandatory_reports_supported=True,request=request)
        settled=AsyncMock(side_effect=settle)
        with patch('eb_ai.campaign.checkpoint.asyncio.sleep',new=AsyncMock()):
            reply=await request_checkpoint(client,ready,settle=settled)
        settled.assert_awaited_once();self.assertEqual(saves,['save_test_checkpoint']);self.assertEqual(reply['save_sequence'],1)

    async def test_human_turn_memory_is_carried_in_all_faction_mode(self):
        turn={'phase':'orders-completed','context':{'faction':0,'turn':0},'decisions':[{'note':'hold Sardis'}],
            'outcomes':[{'kind':'end_turn','result':{'ok':True,'invoked':True,'actor_balance_after':1200}}]}
        memories=checkpoint_memories({'turns':[],'human_turns':[turn]},1)
        self.assertEqual(memories[0]['note'],'hold Sardis');self.assertEqual(memories[0]['closing_balance'],1200)

    async def test_an_unopenable_report_blocks_without_invoking_a_save(self):
        ready={'faction':0,'turn':4,'serial':63};saves=[]
        async def request(context,action,**kwargs):
            if action=='ui_state':
                await asyncio.sleep(.01);return {'ok':True,'end_turn_ready':True,'pending_test_report':{'identity':5,'event_type':84,'can_open':False}}
            saves.append(action);return {'ok':True}
        client=SimpleNamespace(campaign_state=ready,failure=None,mandatory_reports_supported=True,request=request)
        with self.assertRaises(CheckpointBlocked) as blocked:
            await request_checkpoint(client,ready,timeout=.2,settle=AsyncMock())
        self.assertEqual(saves,[]);self.assertEqual(blocked.exception.args[0]['event_type'],84)

    async def test_a_late_family_offer_is_settled_while_waiting(self):
        ready={'faction':0,'turn':6,'serial':80};state={'report':True};saves=[]
        async def settle():state['report']=False
        async def request(context,action,**kwargs):
            if action=='ui_state':return {'ok':True,'end_turn_ready':True,'pending_test_report':{'identity':5,'event_type':84,'can_open':False} if state['report'] else None}
            saves.append(action);return {'ok':True,'invoked':True,'save_sequence':2}
        client=SimpleNamespace(campaign_state=ready,failure=None,mandatory_reports_supported=True,request=request)
        settled=AsyncMock(side_effect=settle)
        with patch('eb_ai.campaign.checkpoint.asyncio.sleep',new=AsyncMock()):
            reply=await request_checkpoint(client,ready,settle=settled)
        settled.assert_awaited_once();self.assertEqual(saves,['save_test_checkpoint']);self.assertEqual(reply['save_sequence'],2)

    async def test_checkpoint_waits_for_the_ready_serial_not_just_faction_and_turn(self):
        ready={'faction':0,'turn':16,'serial':42};client=SimpleNamespace(campaign_state={**ready,'serial':41},failure=None,request=AsyncMock(return_value={'ok':True}))
        task=asyncio.create_task(request_checkpoint(client,ready,timeout=1))
        await asyncio.sleep(.01);client.request.assert_not_awaited()
        client.campaign_state=dict(ready);await task
        client.request.assert_awaited_once_with(ready,'save_test_checkpoint')

    async def test_known_success_acknowledged_once_then_waits_for_close(self):
        states=[{'owned':True,'sequence':3,'result':-1,'pending':True},
                {'owned':True,'sequence':3,'result':5,'pending':True,'acknowledge_ready':True},
                {'owned':True,'sequence':3,'result':5,'pending':True,'acknowledge_ready':True},
                {'owned':True,'sequence':3,'result':5,'pending':False}]
        calls=[]
        async def request(context,action,**args):
            calls.append((action,args))
            return states.pop(0) if action=='save_status' else {'ok':True,'invoked':True}
        with patch('eb_ai.campaign.checkpoint.asyncio.sleep',new=AsyncMock()):
            r=await complete_save(SimpleNamespace(request=request),{'faction':0},{'ok':True,'invoked':True,'save_sequence':3})
        self.assertEqual(sum(a=='acknowledge_test_save' for a,_ in calls),1)
        self.assertEqual((r['sequence'],r['native_result']),(3,5));self.assertFalse(states)

    async def test_error_or_wrong_identity_is_never_dismissed(self):
        for status in ({'owned':True,'sequence':3,'result':2},
                       {'owned':False,'sequence':3,'result':5},
                       {'owned':True,'sequence':4,'result':5}):
            request=AsyncMock(return_value=status)
            with self.subTest(status=status),self.assertRaises(RuntimeError):
                await complete_save(SimpleNamespace(request=request),{}, {'ok':True,'invoked':True,'save_sequence':3})
            request.assert_awaited_once_with({},'save_status')

    async def test_already_closed_native_success_needs_no_extra_input(self):
        request=AsyncMock(return_value={'owned':True,'sequence':1,'result':5,'pending':False})
        r=await complete_save(SimpleNamespace(request=request),{}, {'ok':True,'invoked':True,'save_sequence':1})
        self.assertEqual(r['acknowledgments'],[]);request.assert_awaited_once_with({},'save_status')

    async def test_invocation_without_completion_identity_is_refused(self):
        request=AsyncMock()
        with self.assertRaises(RuntimeError):await complete_save(SimpleNamespace(request=request),{}, {'ok':True,'invoked':True})
        request.assert_not_awaited()


class SavedRecoveryTests(unittest.TestCase):
    def test_unsaved_tail_is_not_counted_as_a_recoverable_round(self):
        q={'rounds':[{'checkpoint':{'path':'turn15'}},{'audit':{'turn':16}}]}
        self.assertEqual(saved_rounds(q),[(0,q['rounds'][0])])

    def test_notes_and_cash_do_not_come_from_future_unsaved_turns(self):
        def turn(number,note,cash):return {'phase':'orders-completed','context':{'faction':16,'turn':number},
            'decisions':[{'note':note}],'outcomes':[{'kind':'end_turn','result':{'ok':True,'invoked':True,'actor_balance_after':cash}}]}
        q={'turns':[turn(14,'saved strategy',1000),turn(15,'unsaved future',0)]}
        result=checkpoint_memories(q,15)
        self.assertEqual(result[16],{'turn':14,'note':'saved strategy','closing_balance':1000})


class SaveNotificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_notification_during_the_save_is_settled_and_the_result_then_read(self):
        statuses=[{'owned':True,'sequence':2,'result':-1,'pending':True}]*21+[
            {'owned':True,'sequence':2,'result':5,'pending':True,'acknowledge_ready':True},
            {'owned':True,'sequence':2,'result':5,'pending':False}]
        async def request(context,action,**kw):
            if action=='save_status':return statuses.pop(0)
            return {'ok':True,'invoked':True}
        settled=[]
        async def settle():
            settled.append(1);return [{'notification':{'identity':5,'event_type':49}}]
        with patch('eb_ai.campaign.checkpoint.asyncio.sleep',new=AsyncMock()):
            result=await complete_save(SimpleNamespace(request=request),{'faction':0},{'ok':True,'invoked':True,'save_sequence':2},settle=settle)
        self.assertEqual(result['native_result'],5);self.assertEqual(len(settled),1)

    async def test_a_save_that_stays_pending_reports_the_screen(self):
        async def request(context,action,**kw):
            if action=='save_status':return {'owned':True,'sequence':2,'result':-1,'pending':True}
            return {'ok':True,'roots':[{'name':'','kind':9,'priority':9,'event_type':49}]}
        with self.assertRaisesRegex(RuntimeError,'stayed pending.*49'):
            await complete_save(SimpleNamespace(request=request),{'faction':0},{'ok':True,'invoked':True,'save_sequence':2},timeout=.3)


class FamilyOfferWaitTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_offer_that_opens_by_itself_is_settled_at_the_next_poll(self):
        # 2026-12-15: settling every 20th poll made each such offer wait ~2 s at the round boundary.
        ready={'faction':0,'turn':6,'serial':80};state={'calls':0};polls=[]
        async def settle():
            state['calls']+=1
        async def request(context,action,**kwargs):
            if action=='ui_state':
                polls.append(1)
                return {'ok':True,'end_turn_ready':True,'pending_test_report':{'identity':5,'event_type':84,'can_open':False} if state['calls']<2 else None}
            return {'ok':True,'invoked':True,'save_sequence':2}
        client=SimpleNamespace(campaign_state=ready,failure=None,mandatory_reports_supported=True,request=request)
        with patch('eb_ai.campaign.checkpoint.asyncio.sleep',new=AsyncMock()):
            await request_checkpoint(client,ready,settle=settle)
        self.assertEqual(state['calls'],2);self.assertLessEqual(len(polls),5)


class QueuedNotificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_queued_notification_is_drained_before_the_save(self):
        ready={'faction':0,'turn':6,'serial':80};state={'queued':True};sent=[]
        async def settle():state['queued']=False
        async def request(context,action,**kwargs):
            if action=='ui_state':
                return {'ok':True,'end_turn_ready':True,'pending_test_report':None,
                        'queued_notification':{'identity':9,'event_type':49,'can_open':True} if state['queued'] else None}
            sent.append(action);return {'ok':True,'invoked':True,'save_sequence':2}
        client=SimpleNamespace(campaign_state=ready,failure=None,mandatory_reports_supported=True,request=request)
        with patch('eb_ai.campaign.checkpoint.asyncio.sleep',new=AsyncMock()):
            await request_checkpoint(client,ready,settle=AsyncMock(side_effect=settle))
        self.assertFalse(state['queued']);self.assertEqual(sent,['save_test_checkpoint'])

    async def test_a_queued_notification_refusal_is_read_again(self):
        ready={'faction':0,'turn':6,'serial':80};saves=[]
        async def request(context,action,**kwargs):
            if action=='ui_state':return {'ok':True,'end_turn_ready':True,'pending_test_report':None,'queued_notification':None}
            saves.append(action)
            if len(saves)==1:return {'ok':False,'invoked':False,'reason':'passive notification queued; checkpoint not invoked'}
            return {'ok':True,'invoked':True,'save_sequence':3}
        client=SimpleNamespace(campaign_state=ready,failure=None,mandatory_reports_supported=True,request=request)
        with patch('eb_ai.campaign.checkpoint.asyncio.sleep',new=AsyncMock()):
            reply=await request_checkpoint(client,ready,settle=AsyncMock())
        self.assertEqual(reply['save_sequence'],3);self.assertEqual(len(saves),2)
